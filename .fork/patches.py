#!/usr/bin/env python3
"""Apply this fork's patches to an infinidysk source tree.

The fork stays byte-identical to upstream: the image workflow checks out
infinidysk/infinidysk@main, runs this script over it, then builds. Nothing to rebase.

Two kinds of patch:
  required  - a functional change this fork exists for. Missing pattern = build fails.
  optional  - cosmetics (doc wording, UI labels). Missing pattern = a warning, build goes on.

That split matters: upstream rewording a doc comment used to fail the daily build for ten
days straight. Cosmetic drift must never stop the image from building.
"""
from __future__ import annotations

import pathlib
import re
import sys

IMPORT_RS = "crates/queue/src/import.rs"
IMPORT_DIR = "crates/queue/src/import"
ARTICLES_RS = f"{IMPORT_DIR}/articles.rs"
CHECK_RS = f"{IMPORT_DIR}/check.rs"
TESTS_RS = f"{IMPORT_DIR}/tests.rs"
CONFIG_RS = "crates/infinidysk/src/config.rs"
SETTINGS_TSX = "ui/src/pages/settings.tsx"


def sub_once(text: str, pattern: str, repl: str, flags: int = 0) -> tuple[str, bool]:
    """Replace the first match of `pattern`. Returns (text, changed)."""
    new, n = re.subn(pattern, repl, text, count=1, flags=flags)
    return (new, True) if n else (text, False)


def apply(root: pathlib.Path, rel: str, name: str, pattern: str, repl: str,
          required: bool, already: str | None = None, flags: int = 0) -> bool:
    path = root / rel
    if not path.is_file():
        if required:
            raise SystemExit(f"{rel}: missing file")
        print(f"  ~ {name}: {rel} absent, skipped")
        return False
    text = path.read_text(encoding="utf-8")
    new, changed = sub_once(text, pattern, repl, flags)
    if not changed:
        if already and already in text:
            print(f"  = {name} (already applied)")
            return True
        if required:
            raise SystemExit(
                f"{rel}: {name}: pattern not found — upstream moved it. "
                f"Update .fork/patches.py ({pattern[:60]!r})"
            )
        print(f"  ~ {name}: pattern not found, skipped (optional)")
        return False
    path.write_text(new, encoding="utf-8", newline="\n")
    print(f"  + {name}")
    return True


def apply_anywhere(root: pathlib.Path, rels: list[str], name: str, pattern: str, repl: str,
                   required: bool, already: str | None = None, flags: int = 0,
                   all_matches: bool = False) -> bool:
    """Apply a patch to the first candidate file that carries the pattern.

    Upstream moves code between modules (import.rs was split into import/*.rs), so a
    functional patch names every path it may live at instead of a single one. Missing
    files are skipped; a required patch that matches nowhere still fails the build.
    """
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new, n = re.subn(pattern, repl, text, count=0 if all_matches else 1, flags=flags)
        if n:
            path.write_text(new, encoding="utf-8", newline="\n")
            print(f"  + {name} ({rel})")
            return True
        if already and already in text:
            print(f"  = {name} (already applied, {rel})")
            return True
    if required:
        raise SystemExit(
            f"{name}: pattern not found in {rels} — upstream moved it. "
            f"Update .fork/patches.py ({pattern[:60]!r})"
        )
    print(f"  ~ {name}: pattern not found in {rels}, skipped (optional)")
    return False


def main() -> None:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    print(f"patching {root}")

    # --- concurrency: make the per-import request cap tunable per host -------------
    apply(root, IMPORT_RS, "concurrency-const",
          r"/// Requests in flight per import, across all its steps\.\nconst CONCURRENCY: usize = \d+;",
          "/// Requests in flight per import, across all its steps.\n"
          "const CONCURRENCY: usize = 16;\n"
          "/// [`CONCURRENCY`], overridable per host with `INFD_IMPORT_CONCURRENCY` (1-256).\n"
          "/// Named outside the `INFINIDYSK__*` namespace, which the settings loader rejects.\n"
          "static IMPORT_CONCURRENCY: LazyLock<usize> = LazyLock::new(|| {\n"
          '    std::env::var("INFD_IMPORT_CONCURRENCY")\n'
          "        .ok()\n"
          "        .and_then(|v| v.trim().parse::<usize>().ok())\n"
          "        .map_or(CONCURRENCY, |n| n.clamp(1, 256))\n"
          "});",
          required=True, already="static IMPORT_CONCURRENCY")

    apply(root, IMPORT_RS, "concurrency-semaphore",
          r"requests: Semaphore::new\(CONCURRENCY\)",
          "requests: Semaphore::new(*IMPORT_CONCURRENCY)",
          required=True, already="Semaphore::new(*IMPORT_CONCURRENCY)")

    apply(root, IMPORT_RS, "window-const",
          r"/// Futures one \[`join_all`\] runs at once: enough to keep every request slot busy\.\nconst WINDOW: usize = 4 \* CONCURRENCY;",
          "/// Futures one [`join_all`] runs at once: enough to keep every request slot busy.\n"
          "static WINDOW: LazyLock<usize> = LazyLock::new(|| 4 * *IMPORT_CONCURRENCY);",
          required=True, already="static WINDOW")

    apply_anywhere(root, [ARTICLES_RS, IMPORT_RS], "window-read",
                   r"while set\.len\(\) < WINDOW \{",
                   "while set.len() < *WINDOW {", required=True,
                   already="while set.len() < *WINDOW {")

    apply_anywhere(root, [TESTS_RS, IMPORT_RS], "window-tests",
                   r"(?<!\*)\bWINDOW\b", "*WINDOW", required=False, all_matches=True)

    # --- article checking can be turned off (percent == 0) ------------------------
    apply_anywhere(root, [CHECK_RS, IMPORT_RS], "check-skip",
          r"(async fn check_articles\(\s*job: &Arc<Job>,\s*outputs: Vec<Output>,\s*percent: u8,\s*\) -> Result<Vec<Output>, Error> \{)",
          r"\1\n"
          "    // 0 turns the existence sample off: for callers that already know the release is\n"
          "    // sound (a health-checking indexer proxy, or triage upstream).\n"
          "    if percent == 0 {\n"
          "        return Ok(outputs);\n"
          "    }",
          required=True, already="if percent == 0 {")

    # --- validation: allow 0 through for the sample-size fields -------------------
    apply(root, CONFIG_RS, "check-percent-range",
          r"const CHECK_PERCENT: RangeInclusive<u8> = 5\.\.=100;",
          "const CHECK_PERCENT: RangeInclusive<u8> = 0..=100;",
          required=True, already="const CHECK_PERCENT: RangeInclusive<u8> = 0..=100;")

    # --- cosmetics: never fail the build -----------------------------------------
    apply(root, CONFIG_RS, "check-percent-doc",
          r"/// Share of segments (each|the) health check probes, 5 to 100",
          "/// Share of segments each health check probes, 0 to 100; 0 skips checking",
          required=False)
    apply(root, CONFIG_RS, "import-percent-doc",
          r"/// Share of segments an import probes, 5 to 100",
          "/// Share of segments an import probes, 0 to 100; 0 skips the existence sample",
          required=False)

    apply(root, SETTINGS_TSX, "import-slider-min",
          r'(id="health-import-percent"[\s\S]{0,600}?)min=\{5\}',
          r"\1min={0}", required=False, already="min={0}")
    apply(root, SETTINGS_TSX, "import-slider-label",
          r'\{draft\.health\.import_check_percent === 100 \? "Every segment"',
          '{draft.health.import_check_percent === 0 ? "Off" : draft.health.import_check_percent === 100 ? "Every segment"',
          required=False)

    print("done")


if __name__ == "__main__":
    main()

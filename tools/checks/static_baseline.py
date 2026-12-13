#!/usr/bin/env python3
"""Ratchet gate for pyright (strict, per pyproject.toml) and ruff (lint rules in pyproject.toml).

The codebase had findings before these gates existed. Instead of suppressing them in the code,
their counts are frozen per (tool, file, rule) in ``static_baseline.json`` next to this file:

* a NEW finding (a count above its baseline, or a new file/rule pair) fails the check;
* a FIXED finding (count below baseline) passes and is reported; run with ``--update`` to lower
  the baseline so it cannot come back.

Counts per file and rule, not line numbers, so unrelated edits that shift lines don't trip it.

Usage:
    python tools/checks/static_baseline.py            # check (CI and before committing)
    python tools/checks/static_baseline.py --update   # rewrite the baseline to current counts
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("static_baseline.json")

Key = Tuple[str, str, str]


def _rel(path: str) -> str:
    p = Path(path)
    try:
        p = p.resolve().relative_to(ROOT)
    except ValueError:
        pass
    return p.as_posix()


def _run_json(cmd: list[str]) -> Any:
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads(proc.stdout or "null")
    except json.JSONDecodeError:
        sys.stderr.write(f"Could not parse output of {' '.join(cmd)}:\n{proc.stdout}\n{proc.stderr}\n")
        raise SystemExit(2)


def collect() -> Counter[Key]:
    counts: Counter[Key] = Counter()

    # --pythonpath: resolve imports against the interpreter running this script, so the result
    # is the same in CI (no ./venv) and on the DEV machine.
    pyright = _run_json([sys.executable, "-m", "pyright", "--outputjson", "--pythonpath", sys.executable])
    for d in (pyright or {}).get("generalDiagnostics", []):
        if d.get("severity") == "error":
            counts[("pyright", _rel(d["file"]), d.get("rule") or "error")] += 1

    ruff = _run_json([sys.executable, "-m", "ruff", "check", ".", "--output-format", "json", "--no-cache"])
    for d in ruff or []:
        counts[("ruff", _rel(d["filename"]), d.get("code") or "syntax")] += 1
    return counts


def load_baseline() -> Counter[Key]:
    if not BASELINE.exists():
        return Counter()
    data: Dict[str, Dict[str, Dict[str, int]]] = json.loads(BASELINE.read_text(encoding="utf-8"))
    return Counter({(tool, f, r): n for tool, files in data.items() for f, rules in files.items() for r, n in rules.items()})


def save_baseline(counts: Counter[Key]) -> None:
    data: Dict[str, Dict[str, Dict[str, int]]] = {}
    for (tool, f, r), n in sorted(counts.items()):
        data.setdefault(tool, {}).setdefault(f, {})[r] = n
    BASELINE.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--update", action="store_true", help="rewrite the baseline to the current counts")
    args = ap.parse_args()

    current = collect()
    if args.update:
        save_baseline(current)
        print(f"Baseline written: {sum(current.values())} findings in {BASELINE.relative_to(ROOT).as_posix()}")
        return 0

    baseline = load_baseline()
    new = {k: current[k] - baseline.get(k, 0) for k in current if current[k] > baseline.get(k, 0)}
    fixed = {k: baseline[k] - current.get(k, 0) for k in baseline if current.get(k, 0) < baseline[k]}

    for (tool, f, r), n in sorted(fixed.items()):
        print(f"fixed  {tool:7} {f}  {r}  -{n}")
    for (tool, f, r), n in sorted(new.items()):
        print(f"NEW    {tool:7} {f}  {r}  +{n}")
    if new:
        print(f"\nFAIL: {sum(new.values())} new finding(s). Run `pyright <file>` / `ruff check <file>` for "
              "details and fix them (do not raise the baseline to make this pass).")
        return 1
    if fixed:
        print("\nOK, and some findings were fixed: run with --update and commit static_baseline.json.")
    else:
        print(f"OK: no new pyright/ruff findings ({sum(current.values())} baselined).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

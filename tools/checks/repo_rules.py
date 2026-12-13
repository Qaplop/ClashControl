#!/usr/bin/env python3
"""Mechanical checks for AGENTS.md rules that used to rely on someone remembering them.

Checks (each can be run alone with --only NAME):
  bot-build   Rule 17: a change to a shipped .py file must bump BOT_BUILD in QBcore.py.
  comments    shipped .py files: no comment block over 20 lines, and a changed file may not
              gain comment lines carrying a YYYY-MM-DD date (AGENTS.md, Code quality).
  infra       Rule 16: no real infrastructure names in tracked files. The patterns are NOT in
              the repo (that would leak them): one regex per line in the gitignored file
              tools/checks/infra_denylist.local.txt, or in the INFRA_DENYLIST environment
              variable (CI: a repository secret). Skipped with a notice when neither exists.
  row-index   Rule 14: positional row access (row[0]) in non-test code needs an inline
              "# positional-ok: <reason>" marker (explicit SELECT list, PRAGMA, param tuple).
  changelog   changelog.txt has no stray CR bytes (CRLF/LF mix) and starts with a dated entry.
  agents-size AGENTS.md stays at or under MAX_AGENTS_LINES lines: new how-tos and narratives go to a
              doc it links to (AGENTS.md, "Keep this file short").
  i18n-keys   every clashcontrol/translations/*.json has exactly the key set of en.json (Rule 6).
  doc-links   every relative Markdown link in tracked .md files points at an existing file
              (plans/implemented/ is exempt: frozen history).

Scope of bot-build and of the comments date ratchet:
  --staged         compare the index with HEAD (the pre-commit hook uses this)
  --base REF       compare REF..HEAD (CI: the push's or pull request's base commit)
  neither          compare the working tree with HEAD

Exit code 1 if any check fails.
"""
from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
DENYLIST_FILE = Path(__file__).with_name("infra_denylist.local.txt")
BUILD_RE = re.compile(r"^BOT_BUILD: int = (\d+)", re.M)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout


def tracked(*patterns: str) -> List[str]:
    return [p for p in git("ls-files", "-z", *patterns).split("\0") if p]


# --------------------------------------------------------------------------- bot-build
def is_shipped_py(path: str) -> bool:
    """Rule 17's scope: repo-root modules and the whole clashcontrol package."""
    if not path.endswith(".py"):
        return False
    return "/" not in path or path.startswith("clashcontrol/")


def check_bot_build(staged: bool, base: Optional[str]) -> List[str]:
    if base:
        if set(base) == {"0"}:  # first push of a new branch: GitHub sends an all-zero "before"
            return []
        changed = git("diff", "--name-only", f"{base}..HEAD").split()
        old = git("show", f"{base}:QBcore.py")
        new = git("show", "HEAD:QBcore.py")
    elif staged:
        changed = git("diff", "--cached", "--name-only").split()
        old = git("show", "HEAD:QBcore.py")
        new = git("show", ":QBcore.py")
    else:
        changed = git("diff", "--name-only", "HEAD").split()
        old = git("show", "HEAD:QBcore.py")
        new = (ROOT / "QBcore.py").read_text(encoding="utf-8")

    shipped = [p for p in changed if is_shipped_py(p) and p != "QBcore.py"]
    if not shipped:
        return []
    m_old, m_new = BUILD_RE.search(old), BUILD_RE.search(new)
    if not (m_old and m_new):
        return ["bot-build: BOT_BUILD line not found in QBcore.py"]
    if int(m_new.group(1)) <= int(m_old.group(1)):
        return [f"bot-build: {len(shipped)} shipped .py file(s) changed ({', '.join(shipped[:5])}"
                f"{' ...' if len(shipped) > 5 else ''}) but BOT_BUILD is still {m_new.group(1)}. "
                "Bump it by one in QBcore.py and add the build to the changelog entry (Rule 17)."]
    return []


# --------------------------------------------------------------------------- infra
def load_denylist() -> List[str]:
    raw = os.environ.get("INFRA_DENYLIST", "")
    if not raw and DENYLIST_FILE.exists():
        raw = DENYLIST_FILE.read_text(encoding="utf-8")
    return [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def check_infra() -> List[str]:
    patterns = load_denylist()
    if not patterns:
        print("infra: skipped (no tools/checks/infra_denylist.local.txt and no INFRA_DENYLIST)")
        return []
    args = ["grep", "-n", "-I", "-i", "-P"]
    for p in patterns:
        args += ["-e", p]
    proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    hits = [ln for ln in proc.stdout.splitlines() if ln]
    # Print only file:line, never the matched text: CI logs are public on a public repo.
    return [f"infra: real infrastructure detail at {':'.join(h.split(':', 2)[:2])} (Rule 16)" for h in hits]


# --------------------------------------------------------------------------- row-index
ROW_RE = re.compile(r"\brow\[\d+\]")


def check_row_index() -> List[str]:
    out: List[str] = []
    for path in tracked("*.py"):
        if path.startswith("tests/") or path.startswith("tools/"):
            continue
        for n, line in enumerate((ROOT / path).read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            code = line.split("#", 1)[0]
            if ROW_RE.search(code) and "positional-ok:" not in line:
                out.append(f"row-index: {path}:{n} positional row access without "
                           "'# positional-ok: <reason>' (Rule 14: use row[\"column\"])")
    return out


# --------------------------------------------------------------------------- changelog
DATE_HEAD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}( \(\d+\))?", re.M)


def check_changelog() -> List[str]:
    data = (ROOT / "changelog.txt").read_bytes()
    out: List[str] = []
    stray = data.replace(b"\r\n", b"").count(b"\r")
    if stray:
        out.append(f"changelog: {stray} stray CR byte(s) in changelog.txt (CRLF/LF mix)")
    lines = data.decode("utf-8", errors="replace").splitlines()
    seps = [i for i, ln in enumerate(lines[:30]) if ln.strip() and set(ln.strip()) == {"="}]
    body = "\n".join(lines[seps[-1] + 1:] if seps else lines).lstrip("\n")
    if not DATE_HEAD_RE.match(body):
        out.append("changelog: the first entry after the header must start with a 'YYYY-MM-DD (n)' line")
    return out


# --------------------------------------------------------------------------- i18n-keys
def _flat_keys(d: object, prefix: str = "") -> set[str]:
    out: set[str] = set()
    if isinstance(d, dict):
        for k, v in d.items():  # type: ignore[union-attr]
            key = f"{prefix}.{k}" if prefix else str(k)
            out |= _flat_keys(v, key) if isinstance(v, dict) else {key}
    return out


def check_i18n_keys() -> List[str]:
    import json
    files = sorted((ROOT / "clashcontrol/translations").glob("*.json"))
    sets = {f.name: _flat_keys(json.loads(f.read_text(encoding="utf-8"))) for f in files}
    ref = sets.get("en.json", set())
    out: List[str] = []
    for name, keys in sets.items():
        missing, extra = sorted(ref - keys), sorted(keys - ref)
        if missing:
            out.append(f"i18n-keys: {name} lacks {len(missing)} key(s) of en.json, e.g. {missing[:3]}")
        if extra:
            out.append(f"i18n-keys: {name} has {len(extra)} key(s) en.json lacks, e.g. {extra[:3]}")
    return out


# --------------------------------------------------------------------------- doc-links
LINK_RE = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE_RE = re.compile(r"^(```|~~~)")


def check_doc_links() -> List[str]:
    out: List[str] = []
    for path in tracked("*.md"):
        if path.startswith("plans/implemented/"):
            continue  # frozen historical records: their links describe the tree as it was then
        in_fence = False
        base = (ROOT / path).parent
        for n, line in enumerate((ROOT / path).read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if FENCE_RE.match(line.lstrip()):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for target in LINK_RE.findall(re.sub(r"`[^`]*`", "", line)):
                if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("#", "<")):
                    continue  # URL, mailto:, in-page anchor, placeholder
                file_part = target.split("#", 1)[0]
                if not file_part or not re.search(r"[./]", file_part):
                    continue  # placeholder text such as "(url)", not a path
                if not (base / file_part).exists():
                    out.append(f"doc-links: {path}:{n} broken link -> {target}")
    return out


# --------------------------------------------------------------------------- comments
MAX_COMMENT_BLOCK = 20
COMMENT_DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
COMMENTS_HINT = ("keep the current why in the code; dates, incidents and old values go to the "
                 "changelog, a plan or clashcontrol/docs/history/ (AGENTS.md, Code quality)")


def _comments(source: str) -> List[Tuple[int, bool, str]]:
    """Return (line, is_full_line, text) for every comment token of a Python source.

    Args:
        source: The module's text.

    Returns:
        One tuple per comment; a file that does not tokenize yields the comments read so far.
    """
    out: List[Tuple[int, bool, str]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                out.append((tok.start[0], not tok.line[:tok.start[1]].strip(), tok.string))
    except (tokenize.TokenError, SyntaxError):
        pass
    return out


def _git_show(spec: str) -> Optional[str]:
    """`git show REF:PATH` (":PATH" for the index), or None when the path doesn't exist there."""
    proc = subprocess.run(["git", "show", spec], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return proc.stdout if proc.returncode == 0 else None


def _long_comment_blocks(source: str, limit: int = MAX_COMMENT_BLOCK) -> List[Tuple[int, int]]:
    """Return (first_line, size) of every run of consecutive full-line comments over `limit` lines.

    A blank line or a code line ends a run; an inline comment after code does not count.
    """
    found: List[Tuple[int, int]] = []
    start, prev, size = 0, -1, 0
    for n, full, _ in _comments(source) + [(-1, False, "")]:
        if full and n == prev + 1:
            size += 1
        else:
            if size > limit:
                found.append((start, size))
            start, size = n, (1 if full else 0)
        prev = n if full else -1
    return found


def _dated(source: str) -> List[Tuple[int, str]]:
    return [(n, text) for n, _, text in _comments(source) if COMMENT_DATE_RE.search(text)]


def check_comments(staged: bool, base: Optional[str]) -> List[str]:
    """Comment hygiene for shipped .py files (AGENTS.md, Code quality).

    1. No block of consecutive full-line comments longer than MAX_COMMENT_BLOCK lines (whole tree).
    2. Ratchet: a changed file may not gain comment lines that carry a YYYY-MM-DD date, compared
       with the same scope as bot-build (--staged / --base / working tree against HEAD).
    """
    out: List[str] = []
    for path in tracked("*.py"):
        if not is_shipped_py(path):
            continue
        source = (ROOT / path).read_text(encoding="utf-8-sig", errors="replace")
        for start, size in _long_comment_blocks(source):
            out.append(f"comments: {path}:{start} comment block of {size} lines "
                       f"(limit {MAX_COMMENT_BLOCK}): {COMMENTS_HINT}")

    if base and set(base) == {"0"}:
        return out
    if base:
        changed = git("diff", "--name-only", "--diff-filter=AM", f"{base}..HEAD").split()
        old_ref, new_of = base, (lambda p: _git_show(f"HEAD:{p}"))
    elif staged:
        changed = git("diff", "--cached", "--name-only", "--diff-filter=AM").split()
        old_ref, new_of = "HEAD", (lambda p: _git_show(f":{p}"))
    else:
        changed = git("diff", "--name-only", "--diff-filter=AM", "HEAD").split()
        old_ref, new_of = "HEAD", (lambda p: (ROOT / p).read_text(encoding="utf-8-sig", errors="replace"))
    for path in changed:
        if not is_shipped_py(path):
            continue
        new = new_of(path) or ""
        old = _git_show(f"{old_ref}:{path}") or ""
        new_dated, old_dated = _dated(new), _dated(old)
        if len(new_dated) > len(old_dated):
            old_texts = {t for _, t in old_dated}
            lines = [str(n) for n, t in new_dated if t not in old_texts][:5]
            out.append(f"comments: {path} gains {len(new_dated) - len(old_dated)} dated comment "
                       f"line(s) (new: line {', '.join(lines) or '?'}): {COMMENTS_HINT}")
    return out


# --------------------------------------------------------------------------- agents-size
MAX_AGENTS_LINES = 330


def check_agents_size() -> List[str]:
    """AGENTS.md is loaded into every session, so its length is a budget, not a style choice."""
    n = len((ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines())
    if n > MAX_AGENTS_LINES:
        return [f"agents-size: AGENTS.md has {n} lines (limit {MAX_AGENTS_LINES}): move how-tos and "
                "incident detail to a doc under clashcontrol/docs/ and link it (\"Keep this file short\")"]
    return []


CHECKS: Dict[str, Callable[[argparse.Namespace], List[str]]] = {
    "bot-build": lambda a: check_bot_build(a.staged, a.base),
    "comments": lambda a: check_comments(a.staged, a.base),
    "agents-size": lambda a: check_agents_size(),
    "infra": lambda a: check_infra(),
    "row-index": lambda a: check_row_index(),
    "changelog": lambda a: check_changelog(),
    "i18n-keys": lambda a: check_i18n_keys(),
    "doc-links": lambda a: check_doc_links(),
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--staged", action="store_true", help="bot-build: compare the index with HEAD")
    ap.add_argument("--base", help="bot-build: compare BASE..HEAD")
    ap.add_argument("--only", action="append", choices=sorted(CHECKS), help="run only these checks")
    args = ap.parse_args()

    problems: List[str] = []
    for name in args.only or CHECKS:
        problems += CHECKS[name](args)
    for p in problems:
        print(p)
    if problems:
        print(f"\nFAIL: {len(problems)} rule violation(s).")
        return 1
    print("OK: repo rule checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

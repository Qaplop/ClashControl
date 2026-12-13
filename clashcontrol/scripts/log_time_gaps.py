"""log_time_gaps.py — Find the biggest time gaps between consecutive log lines.

A gap is the time between two consecutive timestamped lines. A long gap inside an update cycle
means one step ran silently for that long: a slow awaited call, a thread, or blocking code. Gaps
that start at the inter-cycle "Sleeping for N seconds" line are planned idle time and are skipped
unless --include-sleep is given. Event-loop stalls themselves are logged directly by the
[LOOP-LAG] watchdog; this script finds slow *steps*, blocking or not.

Usage:
    python clashcontrol/scripts/log_time_gaps.py [--log PATH [PATH ...]] [--top N]
        [--since-marker TEXT] [--in-cycle] [--group] [--include-sleep]

Examples:
    # biggest gaps inside update cycles since the last restart
    python clashcontrol/scripts/log_time_gaps.py --in-cycle --since-marker "Version:"
    # gaps that recur cycle after cycle (systemic slow steps), over two rotated files
    python clashcontrol/scripts/log_time_gaps.py --in-cycle --group \\
        --log data/logs/clashcontrol.log.2026-12-12 data/logs/clashcontrol.log
"""

import argparse
import heapq
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

# Windows consoles may use a legacy codepage that can't encode emoji or non-ASCII names; replace
# such characters instead of crashing mid-report. No-op on a UTF-8 stream.
try:
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
except (AttributeError, ValueError):
    pass  # stdout isn't a reconfigurable text stream (e.g. redirected to certain pipes)

TIMESTAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})")
TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S,%f"
# "<timestamp> [LEVEL] " prefix of a log line, any level name length.
PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\s+(?:\[[A-Z]+\]\s+)?")
SLEEP_MARKER = "Sleeping for "
CYCLE_START_MARKER = "[CYCLE-START]"
CYCLE_END_MARKER = "Update cycle completed in"
# Volatile parts replaced when grouping gaps by their FROM line: tags, numbers, ids.
_TAG_RE = re.compile(r"#[0-9A-Z]{3,}")
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass(order=True)
class Gap:
    """One gap between two consecutive timestamped lines."""

    seconds: float
    ts_from: str = field(compare=False)
    ts_to: str = field(compare=False)
    line_from: str = field(compare=False)
    line_to: str = field(compare=False)
    cycle_start: Optional[str] = field(default=None, compare=False)


@dataclass
class ScanStats:
    """Counters of a scan, for the report header."""

    lines: int = 0
    timestamped: int = 0
    cycles: int = 0
    skipped_sleep: int = 0
    start_line: int = 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse the command line.

    Args:
        argv: Arguments without the program name; None reads sys.argv.

    Returns:
        The parsed namespace.
    """
    parser = argparse.ArgumentParser(description="Find biggest time gaps in ClashControl log files.")
    parser.add_argument(
        "--log",
        nargs="+",
        default=["data/logs/clashcontrol.log"],
        help="Log file(s), scanned in the given order (oldest first). Default: data/logs/clashcontrol.log",
    )
    parser.add_argument("--top", type=int, default=20, help="Number of gaps (or groups) to report (default: 20)")
    parser.add_argument(
        "--since-marker",
        default=None,
        help="Only consider lines from the LAST line containing this text on (e.g. 'Version:' for "
             "the most recent restart). Searched across all given files.",
    )
    parser.add_argument(
        "--in-cycle",
        action="store_true",
        help="Only count gaps inside an update cycle ([CYCLE-START] .. 'Update cycle completed in').",
    )
    parser.add_argument(
        "--group",
        action="store_true",
        help="Group gaps by their FROM line (numbers and tags masked) and rank groups by total time: "
             "a step that is slow on every cycle shows up as one big group.",
    )
    parser.add_argument(
        "--group-by",
        choices=("from", "to"),
        default="from",
        help="With --group: group by the line before the gap ('from', what started the slow step) "
             "or after it ('to', the line that ended it, often a step's own timing line). Default: from",
    )
    parser.add_argument(
        "--min-gap",
        type=float,
        default=0.5,
        help="With --group: ignore gaps shorter than this many seconds (default: 0.5)",
    )
    parser.add_argument(
        "--include-sleep",
        action="store_true",
        help="Also count gaps that start at the inter-cycle 'Sleeping for N seconds' line.",
    )
    return parser.parse_args(argv)


def _iter_lines(paths: Iterable[Path]) -> Iterator[str]:
    """Yield the lines of all files in order, without line endings."""
    for path in paths:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                yield raw.rstrip("\r\n")


def _find_start_line(paths: List[Path], since_marker: Optional[str]) -> Optional[int]:
    """Return the global index of the last line containing since_marker, or None if absent."""
    if not since_marker:
        return 0
    last: Optional[int] = None
    for i, line in enumerate(_iter_lines(paths)):
        if since_marker in line:
            last = i
    return last


def iter_gaps(
    paths: List[Path],
    since_marker: Optional[str] = None,
    in_cycle: bool = False,
    include_sleep: bool = False,
    stats: Optional[ScanStats] = None,
) -> Iterator[Gap]:
    """Yield every gap between consecutive timestamped lines that passes the filters.

    Args:
        paths: Log files, oldest first; scanned as one stream.
        since_marker: Start at the last line containing this text; None scans everything. If the
            marker is absent, a warning is printed and everything is scanned.
        in_cycle: Only yield gaps whose both lines lie inside one update cycle.
        include_sleep: Also yield gaps that start at the "Sleeping for" line.
        stats: Optional counters, filled while scanning.

    Yields:
        Gap objects in log order.
    """
    st = stats if stats is not None else ScanStats()
    start = _find_start_line(paths, since_marker)
    if start is None:
        print(f"WARNING: --since-marker {since_marker!r} not found — reporting all lines.")
        start = 0
    st.start_line = start

    prev_ts: Optional[datetime] = None
    prev_line = ""
    cycle_start: Optional[str] = None  # timestamp text of the open cycle's start line
    for i, line in enumerate(_iter_lines(paths)):
        if i < start:
            continue
        st.lines += 1
        m = TIMESTAMP_RE.match(line)
        if not m:
            continue  # continuation line (traceback, stack sample)
        st.timestamped += 1
        ts = datetime.strptime(m.group(1), TIMESTAMP_FMT)
        starts_cycle = CYCLE_START_MARKER in line
        if prev_ts is not None:
            gap = Gap((ts - prev_ts).total_seconds(), prev_ts.isoformat(sep=" "),
                      ts.isoformat(sep=" "), prev_line, line, cycle_start)
            # A gap from the sleep line, or into a cycle start, is the planned inter-cycle wait.
            if (SLEEP_MARKER in prev_line or starts_cycle) and not include_sleep:
                st.skipped_sleep += 1
            elif not in_cycle or (cycle_start is not None and not starts_cycle):
                yield gap
        if starts_cycle:
            cycle_start = m.group(1)
            st.cycles += 1
        if CYCLE_END_MARKER in line:
            cycle_start = None
        prev_ts, prev_line = ts, line


def top_gaps(gaps: Iterable[Gap], top_n: int) -> List[Gap]:
    """Return the top_n largest gaps, largest first.

    Args:
        gaps: Gaps in any order.
        top_n: How many to keep.

    Returns:
        At most top_n gaps, sorted by duration descending.
    """
    heap: List[Gap] = []
    for gap in gaps:
        if len(heap) < top_n:
            heapq.heappush(heap, gap)
        elif gap.seconds > heap[0].seconds:
            heapq.heapreplace(heap, gap)
    return sorted(heap, reverse=True)


def gap_signature(line: str) -> str:
    """Return a line's message with timestamp, level, tags and numbers masked, for grouping.

    Args:
        line: A full log line.

    Returns:
        The normalised message text.
    """
    body = PREFIX_RE.sub("", line, count=1)
    body = _TAG_RE.sub("#TAG", body)
    return _NUM_RE.sub("N", body)[:120]


def group_gaps(
    gaps: Iterable[Gap], min_gap: float, by: str = "from"
) -> List[Tuple[str, int, float, Gap]]:
    """Group gaps by the signature of their FROM (or TO) line.

    Args:
        gaps: Gaps to group.
        min_gap: Gaps shorter than this many seconds are ignored.
        by: "from" groups by the line before the gap, "to" by the line after it.

    Returns:
        (signature, count, total_seconds, largest_gap) per group, by total_seconds descending.
    """
    groups: Dict[str, Tuple[int, float, Gap]] = {}
    for gap in gaps:
        if gap.seconds < min_gap:
            continue
        key = gap_signature(gap.line_to if by == "to" else gap.line_from)
        count, total, largest = groups.get(key, (0, 0.0, gap))
        groups[key] = (count + 1, total + gap.seconds, max(largest, gap))
    rows = [(key, c, t, g) for key, (c, t, g) in groups.items()]
    rows.sort(key=lambda r: r[2], reverse=True)
    return rows


def _snippet(line: str, max_len: int = 90) -> str:
    """Return the message part of a log line (without timestamp and level), truncated."""
    body = PREFIX_RE.sub("", line, count=1).strip()
    if len(body) > max_len:
        return body[:max_len] + "…"
    return body


def _fmt_secs(secs: float) -> str:
    """Format a duration as '1h 02m 03.00s', '2m 03.00s' or '3.000s'."""
    h = int(secs // 3600)
    m_ = int((secs % 3600) // 60)
    s_ = secs % 60
    if h:
        return f"{h}h {m_:02d}m {s_:05.2f}s"
    if m_:
        return f"{m_}m {s_:05.2f}s"
    return f"{s_:.3f}s"


def main(argv: Optional[List[str]] = None) -> int:
    """Run the report.

    Args:
        argv: Arguments without the program name; None reads sys.argv.

    Returns:
        Process exit code: 0 on success, 1 if a log file is missing.
    """
    args = parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    paths = [p if p.is_absolute() else root / p for p in (Path(x) for x in args.log)]
    missing = [p for p in paths if not p.exists()]
    if missing:
        print(f"ERROR: log file not found: {', '.join(str(p) for p in missing)}")
        return 1

    stats = ScanStats()
    gaps = iter_gaps(paths, args.since_marker, args.in_cycle, args.include_sleep, stats)
    groups: List[Tuple[str, int, float, Gap]] = []
    ranked: List[Gap] = []
    if args.group:
        groups = group_gaps(gaps, args.min_gap, args.group_by)[: args.top]
    else:
        ranked = top_gaps(gaps, args.top)

    print(f"Log file(s): {', '.join(str(p) for p in paths)}")
    scope = f" from line {stats.start_line:,} (marker {args.since_marker!r})" if stats.start_line else ""
    print(f"Lines      : {stats.lines:,} scanned{scope}, {stats.timestamped:,} with timestamps, "
          f"{stats.cycles} cycle start(s), {stats.skipped_sleep} sleep gap(s) skipped")
    mode = "inside update cycles" if args.in_cycle else "all lines"
    print("=" * 72)
    if args.group:
        print(f"Top {args.top} recurring gaps >= {args.min_gap}s ({mode}), by total time")
        for rank, (sig, count, total, largest) in enumerate(groups, 1):
            print(f"\n#{rank:>2}  {count}x  total {_fmt_secs(total)}  avg {total / count:.2f}s  "
                  f"max {_fmt_secs(largest.seconds)} at {largest.ts_from}")
            if args.group_by == "to":
                print(f"        ENDED BY: {sig}")
                print(f"  STARTED AFTER e.g.: {_snippet(largest.line_from)}")
            else:
                print(f"   STARTED AFTER: {sig}")
                print(f"     ENDED BY e.g.: {_snippet(largest.line_to)}")
    else:
        print(f"Top {args.top} time gaps ({mode}), largest first")
        for rank, gap in enumerate(ranked, 1):
            cyc = f"  (cycle from {gap.cycle_start})" if gap.cycle_start else ""
            print(f"\n#{rank:>2}  GAP: {_fmt_secs(gap.seconds)}{cyc}")
            print(f"      FROM: {gap.ts_from}  {_snippet(gap.line_from)}")
            print(f"        TO: {gap.ts_to}  {_snippet(gap.line_to)}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

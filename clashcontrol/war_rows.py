"""Compact storage of the current-war player rows (``CACHE.temp_war_stats``).

The cache holds one row per player of every running war of every polled clan, about 700,000 rows
after a day on PROD. As dicts they were 90 % of the live objects, and every full garbage
collection walked them all. Tuples of strings and numbers are dropped from the collector's
lists once it has seen them, so packed rows cost it nothing and take about half the memory
(tracker #0167, clashcontrol/docs/PERFORMANCE_TUNING.md).

A packed clan is ``(column names, player tags, rows)``. It must stay a plain tuple: a tuple
subclass, dataclass or list would be tracked by the collector again.
"""
from typing import Any, Dict, Iterable, Tuple, Union

PackedWarRows = Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[Tuple[Any, ...], ...]]
StoredWarRows = Union[PackedWarRows, Dict[str, Any]]

# One shared tuple per row shape instead of one per clan (there are only two or three shapes).
_COLUMN_SETS: Dict[Tuple[str, ...], Tuple[str, ...]] = {}


def pack_war_rows(rows: Dict[str, Any]) -> StoredWarRows:
    """Pack one clan's rows for storage.

    Args:
        rows: Player tag -> stats row.

    Returns:
        The packed tuple, or ``rows`` itself when it is empty or its rows are not dicts with the
        same columns in the same order.
    """
    first = next(iter(rows.values()), None)
    if not isinstance(first, dict):
        return rows
    columns = tuple(first)
    for row in rows.values():
        if not isinstance(row, dict) or tuple(row) != columns:
            return rows
    columns = _COLUMN_SETS.setdefault(columns, columns)
    return columns, tuple(rows), tuple(tuple(row.values()) for row in rows.values())


def unpack_war_rows(stored: StoredWarRows) -> Dict[str, Any]:
    """Rebuild one clan's rows.

    Args:
        stored: A value returned by :func:`pack_war_rows`.

    Returns:
        Player tag -> stats row. For packed rows these are new dicts: changing them does not
        change the cache, store them again with ``CACHE.set_temp_war_stats()``.
    """
    if isinstance(stored, dict):
        return stored
    columns, player_tags, rows = stored
    return {tag: dict(zip(columns, row, strict=True)) for tag, row in zip(player_tags, rows, strict=True)}


def war_row_player_tags(stored: StoredWarRows) -> Iterable[str]:
    """The player tags of one clan's stored rows, without rebuilding the rows.

    Args:
        stored: A value returned by :func:`pack_war_rows`.

    Returns:
        The player tags, with ``#``.
    """
    return stored if isinstance(stored, dict) else stored[1]

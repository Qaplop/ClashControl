"""Tracker #0160: a 10062 on any UI view is an INFO line, never an ERROR traceback."""
import ast
import glob
import logging
from unittest.mock import MagicMock

import discord
import pytest

from clashcontrol.ui_common import ExpiredSafeView, TrackedView


def _not_found(code: int) -> discord.NotFound:
    resp = MagicMock(status=404, reason="Not Found")
    return discord.NotFound(resp, {"code": code, "message": "x"})


@pytest.mark.asyncio
@pytest.mark.parametrize("base", [ExpiredSafeView, TrackedView])
async def test_10062_downgraded_to_info(base, caplog):
    view = base()
    item = MagicMock(label="Save")
    with caplog.at_level(logging.INFO):
        await view.on_error(MagicMock(), _not_found(10062), item)
    assert [r.levelno for r in caplog.records if "10062" in r.getMessage()] == [logging.INFO]


def test_no_ui_module_subclasses_bare_view():
    """Structural: every View in the ui_* modules derives from ExpiredSafeView/TrackedView."""
    offenders = []
    for path in glob.glob("clashcontrol/ui_*.py"):
        if path.endswith("ui_common.py"):
            continue
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            if isinstance(node, ast.ClassDef):
                for b in node.bases:
                    if ast.unparse(b) == "discord.ui.View":
                        offenders.append(f"{path}:{node.name}")
    assert not offenders, offenders

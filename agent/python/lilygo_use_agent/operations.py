"""Device operations shared by the CLI and the MCP server."""

import subprocess

from . import interactive, personal
from .protocol import ControlError

OPERATION_ERRORS = (KeyError, ValueError, EOFError, OSError, ControlError, subprocess.SubprocessError)
OK = ("ok", "dispatched")


def devices(discover=False):
    result = {"paired": personal.paired()}
    if discover:
        result["discovered"] = personal.discover()
    return {"status": "ok", **result}


def action(op, session, **fields):
    if op == "tap":
        point = {key for key in ("x", "y") if key in fields}
        if not ((fields.get("ref") and not point) or ("ref" not in fields and point == {"x", "y"})):
            raise ValueError("tap 需要 ref，或同时提供 x 和 y")
    if op == "type_text" and not (
        (fields.get("text") and "backspace" not in fields)
        or (fields.get("backspace") is True and "text" not in fields)
    ):
        raise ValueError("请提供 text 或 backspace")
    if op == "swipe":
        fields.setdefault("duration_ms", 350)
    return interactive.local(session, {"op": op, **fields})

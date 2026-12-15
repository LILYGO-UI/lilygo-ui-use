"""Hold one transport across CLI invocations. Local IPC is private to the desktop user."""

import base64
import hashlib
import json
import os
import re
import secrets
import select
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .support.operator_io import RESPONSE_LIMIT, read_line
from .support.ui_images import png
from .protocol import ControlError
from .protocol import FILE_OPS, message, packet

from .personal import ALIAS, channel, load_peer, private_dir

ARCHIVE = getattr(__loader__, "archive", None)
ENTRY = Path(ARCHIVE).resolve() if ARCHIVE else Path(__file__).resolve().parents[3] / "lilygo-ui-use"
SESSION = re.compile("[a-f0-9]{32}")
READ_ONLY = {"connect", "list_apps", "observe", "disconnect"}


def sockets():
    # Keep sockaddr_un paths short on macOS, even when TMPDIR is long.
    return private_dir(Path("/tmp") / f"lilygo-use-{os.getuid()}")


def frames():
    state = os.environ.get("XDG_STATE_HOME")
    if state or ARCHIVE:
        root = (Path(state) if state else Path.home() / ".local/state") / "lilygo-use"
    else:
        root = ENTRY.parent / "evidence"
    return private_dir(root / "frames")


def valid_device(device):
    return bool(device.startswith("lan:") and ALIAS.fullmatch(device[4:]))


def save_observation(view):
    if (
        not isinstance(view, dict)
        or view.get("status") != "ok"
        or not SESSION.fullmatch(str(view.get("frame_id", "")))
    ):
        raise ValueError("invalid_observation")
    raw = base64.b64decode(view["png"], validate=True)
    digest = hashlib.sha256(raw).hexdigest()
    _, w, h = png(raw)
    if (
        digest != view["sha256"]
        or (w, h) != (view["width"], view["height"])
        or not isinstance(view["nodes"], list)
        or view["orientation"] != ("landscape" if w > h else "portrait")
    ):
        raise ValueError("observation_integrity_failed")
    path = frames() / (view["frame_id"] + ".png")
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.link(tmp.name, path)
    return {**{k: v for k, v in view.items() if k != "png"}, "screenshot": str(path)}


@contextmanager
def transport(device, expected_fingerprint=None):
    if not valid_device(device):
        raise ValueError("invalid_device")
    try:
        peer = load_peer(device[4:])
    except FileNotFoundError as exc:
        raise ControlError("device_not_paired") from exc
    if expected_fingerprint is not None and peer["fingerprint"] != expected_fingerprint:
        raise ControlError("device_identity_changed")
    with channel(peer["host"], peer["port"], peer["fingerprint"]) as (sock, inp, out, _):
        packet(out, dict(op="auth", computer_id=peer["computer_id"], credential=peer["credential"]))
        reply = message(inp)
        if reply.get("status") != "authenticated":
            raise ControlError(reply.get("status", "device_auth_failed"))
        sock.settimeout(32)
        yield inp, out


def exchange(inp, out, req):
    # Scanout and input ownership change independently during a display handoff. A read
    # can be retried on the same connection. An input request is sent exactly once.
    deadline = time.monotonic() + 5
    transient = {"foreground_transition", "foreground_unavailable", "foreground_attestation_unavailable",
                 "unverified_foreground", "stale_observation", "busy",
                 "endpoint_unavailable", "endpoint_not_installed", "capture_unsupported"}
    while True:
        reply = exchange_once(inp, out, req)
        if req["op"] != "observe" or reply.get("status") not in transient or time.monotonic() >= deadline:
            return reply
        time.sleep(0.15)


def exchange_once(inp, out, req):
    packet(out, req)
    reply = message(inp, RESPONSE_LIMIT)
    if not isinstance(reply, dict) or not isinstance(reply.get("status"), str):
        raise ValueError("invalid_device_reply")
    reply.pop("session", None)
    if req["op"] == "observe" and reply["status"] == "ok":
        return save_observation(reply)
    if "observation" in reply:
        reply["observation"] = save_observation(reply["observation"])
    return reply


def local(sid, req):
    if not SESSION.fullmatch(sid):
        raise ValueError("invalid_session")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(105)
        try:
            sock.connect(str(sockets() / sid))
        except (FileNotFoundError, ConnectionRefusedError):
            return {"status": "no_session", "action": "not_dispatched"}
        with sock.makefile("rb") as inp, sock.makefile("wb") as out:
            try:
                packet(out, req)
                return message(inp, 1024 * 1024)
            except (OSError, EOFError, ValueError):
                return lost(req.get("op"))


def lost(op):
    if op not in READ_ONLY:
        return {"status": "unknown", "action": "unknown", "verification": "observe_again"}
    return {"status": "transport_unavailable", "action": "not_dispatched"}


def serve_clients(listener, remote_in, remote_out):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        ready = select.select([listener, remote_in], [], [], max(0, deadline - time.monotonic()))[0]
        if listener not in ready or remote_in in ready:
            return  # Device EOF or idle lease.
        conn, _ = listener.accept()
        with conn, conn.makefile("rb") as inp, conn.makefile("wb") as out:
            conn.settimeout(5)
            try:
                req = message(inp)
            except (EOFError, OSError, ValueError, ControlError):
                continue
            if req.get("op") not in {
                "observe",
                "list_apps",
                "home",
                "open_app",
                "tap",
                "swipe",
                "type_text",
                "disconnect",
                *FILE_OPS,
            }:
                packet(out, {"status": "invalid_request"})
                continue
            try:
                reply = exchange(remote_in, remote_out, req)
            except (EOFError, OSError, KeyError, ValueError, ControlError):
                packet(out, lost(req["op"]))
                return
            packet(out, reply)
            if reply.get("disconnected") or reply["status"] in ("revoked", "no_session", "sensitive_screen"):
                return
            deadline = time.monotonic() + 120


def hold(device, sid, ready, expected_fingerprint):
    with os.fdopen(ready, "wb") as notice:
        path = sockets() / sid
        try:
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                path.chmod(0o600)
                listener.listen(4)
                with transport(device, expected_fingerprint) as (inp, out):
                    response = exchange(inp, out, {"op": "connect"})
                    if response["status"] != "ok":
                        packet(notice, response)
                        return
                    packet(notice, {**response, "session": sid, "device": device})
                    notice.close()
                    serve_clients(listener, inp, out)
        except (OSError, EOFError, ValueError, KeyError, ControlError) as exc:
            if not notice.closed:
                detail = (
                    str(exc)
                    if isinstance(exc, (ValueError, ControlError))
                    else "请检查设备网络、配对记录及板端控制服务"
                )
                packet(notice, {"status": "connection_failed", "reason": detail})
        finally:
            path.unlink(missing_ok=True)


def connect(device, expected_fingerprint=None):
    if not valid_device(device):
        raise ValueError("请选择已配对的 lan:设备别名")
    if expected_fingerprint is not None and not re.fullmatch('[a-f0-9]{64}', expected_fingerprint):
        raise ValueError("invalid_device_identity")
    sid = secrets.token_hex(16)
    read, write = os.pipe()
    with os.fdopen(read, "rb") as notice:
        try:
            child = subprocess.Popen(
                [sys.executable, str(ENTRY), "_hold", device, sid, str(write), expected_fingerprint or ""],
                pass_fds=(write,),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        finally:
            os.close(write)
        try:
            return json.loads(read_line(notice.fileno(), 1024 * 1024, 46))
        except (EOFError, OSError, ValueError):
            child.terminate()
            child.wait(timeout=3)
            return {"status": "connection_failed", "reason": "会话进程未能连接设备"}

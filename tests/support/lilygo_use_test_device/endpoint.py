"""One bounded request to the LVGL main thread of the verified foreground process."""

import json
import os
import re
import socket
import stat
import struct
import zlib
from pathlib import Path

STATE = Path("/run/lilygo-ui-launcher/control-state")
LAUNCHER = "cc.lilygo.ui.Launcher"
APP = re.compile(r"cc\.lilygo\.ui\.[A-Za-z0-9][A-Za-z0-9_-]{0,59}")
MAX_PIXELS = 2_000_000


class ControlError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read_state():
    try:
        with STATE.open() as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ControlError("unverified_launcher")
            epoch, parent, pid, app, orientation = source.read(256).split()
        epoch, parent, pid = int(epoch), int(parent), int(pid)
        if not (epoch > 0 and parent > 1 and orientation in ("portrait", "landscape")):
            raise ControlError("unverified_launcher")
        if app == "transition":
            raise ControlError("foreground_transition")
        if app == "private":
            raise ControlError("sensitive_screen")
        if not APP.fullmatch(app) or pid <= 1:
            raise ControlError("unverified_foreground")
        proc = Path("/proc") / str(pid)
        parent_exe = Path("/proc") / str(parent) / "cmdline"
        if parent_exe.read_bytes().split(b"\0")[0] != b"/usr/bin/lilygo-ui-launcher":
            raise ControlError("unverified_launcher")
        if app == LAUNCHER:
            if pid != parent:
                raise ControlError("unverified_launcher")
        else:
            args = (proc / "cmdline").read_bytes().split(b"\0")
            status = dict(
                line.split(":", 1) for line in (proc / "status").read_text().splitlines() if ":" in line
            )
            manifest = Path("/usr/share/launcher/apps") / (app + ".json")
            entry = json.loads(manifest.read_bytes())
            exe = Path(os.fsdecode(args[0])).resolve()
            if (
                args[1:3] != [b"--app-id", app.encode()]
                or int(status["PPid"]) != parent
                or int(status["Uid"].split()[1]) == 0
                or entry["id"] != app
                or (manifest.parent / entry["executable"]).resolve() != exe
                or exe.parent != Path("/usr/bin")
            ):
                raise ControlError("unverified_foreground")
        start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        return {
            "generation": f"{parent}.{epoch}.{pid}.{start}",
            "app_id": app,
            "pid": pid,
            "orientation": orientation,
        }
    except ControlError:
        raise
    except (OSError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ControlError("foreground_unavailable") from exc


def read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(min(65536, size - len(data)))
        if not chunk:
            raise EOFError("short foreground response")
        data.extend(chunk)
    return bytes(data)


def call(state, command, action=False):
    sent = False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            try:
                sock.connect("\0lilygo-ui.control.v1." + str(state["pid"]))
            except ConnectionRefusedError as exc:
                raise ControlError("endpoint_not_installed") from exc
            pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if pid != state["pid"] or (state["app_id"] == LAUNCHER and uid != 0):
                raise ControlError("unverified_foreground")
            sent = True
            sock.sendall(command.encode("ascii") + b"\n")
            meta_len, pixel_len = struct.unpack("!II", read_exact(sock, 8))
            if not 0 < meta_len <= 512 * 1024 or pixel_len > 3 * MAX_PIXELS:
                raise ValueError("invalid native response")
            meta = json.loads(read_exact(sock, meta_len))
            pixels = read_exact(sock, pixel_len)
            if not isinstance(meta, dict):
                raise ValueError("invalid native metadata")
            if meta.get("status") not in ("ok", "dispatched"):
                raise ControlError(str(meta.get("status", "protocol_error")))
            return meta, pixels
    except (EOFError, OSError, ValueError) as exc:
        raise ControlError("unknown" if sent and action else "endpoint_unavailable") from exc


def png_rgb(rgb, width, height, rotation):
    if not (
        0 < width <= 4096
        and 0 < height <= 4096
        and width * height <= MAX_PIXELS
        and len(rgb) == width * height * 3
    ):
        raise ControlError("capture_unsupported")
    if rotation in (90, 270, 180):
        # Transpose channels by columns with slice operations to avoid a Python loop per pixel on K230.
        if rotation == 180:
            transformed = bytearray(len(rgb))
            for channel in range(3):
                transformed[channel::3] = rgb[channel::3][::-1]
        else:
            transformed = bytearray(len(rgb))
            stride = width * 3
            for row in range(width):
                x = width - 1 - row if rotation == 90 else row
                base = row * height * 3
                for channel in range(3):
                    column = rgb[x * 3 + channel :: stride]
                    transformed[base + channel : base + height * 3 : 3] = (
                        column if rotation == 90 else column[::-1]
                    )
            width, height = height, width
        rgb = transformed
    elif rotation:
        raise ControlError("capture_unsupported")

    def chunk(kind, value):
        return struct.pack("!I", len(value)) + kind + value + struct.pack("!I", zlib.crc32(kind + value))

    stride = width * 3
    compressed = zlib.compress(b"".join(b"\0" + rgb[p : p + stride] for p in range(0, len(rgb), stride)), 2)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )

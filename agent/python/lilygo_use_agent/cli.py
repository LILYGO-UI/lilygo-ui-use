"""Desktop command line and shared JSON result contract."""

import argparse
import json
import socket
import sys

from . import interactive, operations, personal
from .file_transfer import download, upload
from .protocol import PORT
from .runtime import ensure_tls_runtime


def action(args):
    fields = {k: v for k, v in vars(args).items() if k not in ("cmd", "run", "session") and v is not None}
    op = {"apps": "list_apps", "open": "open_app", "text": "type_text", "backspace": "type_text"}.get(args.cmd, args.cmd)
    if args.cmd == "backspace":
        fields["backspace"] = True
    return operations.action(op, args.session, **fields)


def main():
    if (
        len(sys.argv) == 6
        and sys.argv[1] == "_hold"
        and interactive.valid_device(sys.argv[2])
        and interactive.SESSION.fullmatch(sys.argv[3])
    ):
        interactive.hold(sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5] or None)
        return 0
    parser = argparse.ArgumentParser(prog="lilygo-ui-use")
    commands = parser.add_subparsers(dest="cmd", required=True)
    ls = commands.add_parser("devices", help="列出已配对的设备")
    ls.add_argument("--discover", action="store_true", help="发现局域网中的设备")
    ls.set_defaults(run=lambda a: operations.devices(a.discover))
    pair = commands.add_parser("pair", help="用设备屏幕上的 ID 配对这台电脑")
    for name in ("alias", "host", "device_id"):
        pair.add_argument(name)
    pair.add_argument("--port", type=int, default=PORT)
    pair.add_argument("--name", default=socket.gethostname()[:48])
    pair.set_defaults(run=personal.pair)
    forget = commands.add_parser("forget", help="删除本机配对记录。板端授权可在 Device control 中撤销")
    forget.add_argument("alias")
    forget.set_defaults(run=lambda a: personal.forget(a.alias))
    conn = commands.add_parser("connect")
    conn.add_argument("device")
    conn.add_argument("--fingerprint", help="可选：额外核对预期的设备证书 SHA-256，不替代配对")
    conn.set_defaults(run=lambda a: interactive.connect(a.device, a.fingerprint))
    upload_parser = commands.add_parser("upload", aliases=["send", "push"], help="把本地文件传到开发板")
    upload_parser.add_argument("session")
    upload_parser.add_argument("local_path")
    upload_parser.add_argument("remote_path")
    upload_parser.add_argument("--overwrite", action="store_true", help="允许覆盖开发板上的目标文件")
    upload_parser.set_defaults(run=lambda a: upload(a.session, a.local_path, a.remote_path, a.overwrite))
    download_parser = commands.add_parser("download", aliases=["receive", "pull"], help="从开发板下载文件")
    download_parser.add_argument("session")
    download_parser.add_argument("remote_path")
    download_parser.add_argument("local_path")
    download_parser.add_argument("--overwrite", action="store_true", help="允许覆盖本地目标文件")
    download_parser.set_defaults(run=lambda a: download(a.session, a.remote_path, a.local_path, a.overwrite))
    for name in ("apps", "observe", "disconnect", "open", "home", "tap", "swipe", "text", "backspace"):
        p = commands.add_parser(name)
        p.add_argument("session")
        p.set_defaults(run=action)
        if name not in ("apps", "observe", "disconnect"):
            p.add_argument("frame_id")
        if name == "open":
            p.add_argument("app_id")
        if name == "tap":
            p.add_argument("--ref")
            p.add_argument("--x", type=int)
            p.add_argument("--y", type=int)
        if name == "swipe":
            for field in ("x", "y", "to_x", "to_y"):
                p.add_argument(field, type=int)
            p.add_argument("--duration-ms", type=int, default=350)
        if name in ("text", "backspace"):
            p.add_argument("ref")
        if name == "text":
            p.add_argument("text")
    args = parser.parse_args()
    try:
        # connect starts its session holder with sys.executable.
        if args.cmd == "pair" or (args.cmd == "connect" and args.device.startswith("lan:")):
            ensure_tls_runtime()
        result = args.run(args)
    except operations.OPERATION_ERRORS as exc:
        result = {"outcome": "BLOCKED", "reason": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("outcome", result.get("status")) not in operations.OK:
        raise SystemExit(1)
    return 0

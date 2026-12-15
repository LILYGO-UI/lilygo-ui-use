"""Discover a board and pair it to this computer using the identity on its display."""

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .protocol import message, packet, pairing_code
from .runtime import tls_error

ALIAS = re.compile("[a-z][a-z0-9_-]{0,31}")
DEVICE_ID = re.compile(r"[0-9]{4}")
LEGACY_PIN = re.compile(r"(?:[0-9a-f]{20}|[0-9a-f]{64})")
INSTANCE = r"LILYGO-[a-zA-Z0-9-]{1,63}"
SERVICE = "_lilygo-use._tcp"


def legacy_device_id(fingerprint):
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("invalid_device_identity")
    return f"{int(fingerprint[:8], 16) % 10000:04d}"


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"请为本用户提供权限为 0700 的私有目录 {path}")
    return path.resolve(strict=True)


def credentials_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lilygo-use" / "devices"


def device_file(alias):
    if not ALIAS.fullmatch(alias):
        raise ValueError("设备别名只支持小写字母、数字、下划线和连字符")
    return credentials_dir() / (alias + ".json")


def paired():
    root = credentials_dir()
    if not root.exists():
        return []
    return sorted("lan:" + p.stem for p in private_dir(root).glob("*.json") if ALIAS.fullmatch(p.stem))


def forget(alias):
    path = device_file(alias)
    private_dir(path.parent)
    path.unlink()
    return {"status": "ok", "forgotten": "lan:" + alias}


def load_peer(alias):
    path = device_file(alias)
    private_dir(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as inp:
        st = os.fstat(inp.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
            or st.st_size > 4096
        ):
            raise ValueError("配对文件权限或格式无效")
        return json.load(inp)


def dns_output(args, timeout):
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout).stdout.decode(errors="replace")
    except subprocess.TimeoutExpired as exc:
        return (exc.stdout or b"").decode(errors="replace")


def discover():
    entries = set()
    if shutil.which("avahi-browse"):
        for line in dns_output(["avahi-browse", "-ptr", SERVICE], 5).splitlines():
            parts = line.split(";")
            if (
                len(parts) >= 9
                and parts[0] == "="
                and re.fullmatch(INSTANCE, parts[3])
                and parts[4] == SERVICE
                and parts[8].isdigit()
            ):
                entries.add((parts[3], parts[6].rstrip("."), int(parts[8])))
    elif shutil.which("dns-sd"):
        # Apple's zone format emits PTR/SRV records, including the host and port, in one browse.
        text = dns_output(["dns-sd", "-Z", SERVICE, "local."], 4)
        for m in re.finditer(
            r"^\s*(" + INSTANCE + r")\.[^\s]+\s+(?:\d+\s+)?(?:IN\s+)?SRV\s+\d+\s+\d+\s+(\d+)\s+([\w.-]+)",
            text,
            re.M | re.I,
        ):
            entries.add((m[1], m[3].rstrip("."), int(m[2])))
    return [dict(instance=n, host=h, port=p) for n, h, p in sorted(entries) if 0 < p < 65536]


@contextmanager
def channel(host, port, pin):
    if (
        not isinstance(host, str)
        or not host
        or len(host) > 253
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise ValueError("无效的设备地址或端口")
    short_id = isinstance(pin, str) and DEVICE_ID.fullmatch(pin)
    if not short_id and (not isinstance(pin, str) or not LEGACY_PIN.fullmatch(pin)):
        raise ValueError("请输入板上显示的 4 位设备 ID")
    if not getattr(ssl, "HAS_TLSv1_3", False):
        raise tls_error()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    # The board has a self-signed cert. Its out-of-band pin is the trust anchor.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection((host, port), timeout=8) as raw,
        ctx.wrap_socket(raw, server_hostname=host) as sock,
    ):
        fingerprint = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
        if not short_id and not hmac.compare_digest(fingerprint[: len(pin)], pin):
            raise ValueError("device_identity_changed")
        with sock.makefile("rb") as inp, sock.makefile("wb") as out:
            yield sock, inp, out, fingerprint


def pair(args):
    path = device_file(args.alias)
    private_dir(path.parent)
    if path.exists():
        raise ValueError("设备别名已存在。请使用新的别名或先在本机解除配对")
    if not isinstance(args.name, str) or not 1 <= len(args.name) <= 48 or not args.name.isprintable():
        raise ValueError("电脑名称须为 1 到 48 个可显示的字符")
    device_id = args.device_id.lower()
    short_id = bool(isinstance(device_id, str) and DEVICE_ID.fullmatch(device_id))
    with channel(args.host, args.port, device_id) as (sock, inp, out, fingerprint):
        # Older brokers derive their ID from the certificate and don't know
        # identify. For random IDs, check before occupying the pairing window.
        if short_id and device_id != legacy_device_id(fingerprint):
            packet(out, {"op": "identify"})
            identity = message(inp)
            if identity.get("status") != "identified" or identity.get("device_id") != device_id:
                raise ValueError("device_identity_changed")
        nonce = secrets.token_hex(32)
        packet(out, dict(op="pair", name=args.name, nonce=nonce))
        challenge = message(inp)
        if challenge.get("status") != "compare":
            raise ValueError(challenge.get("status", "invalid_pairing"))
        board_id = challenge.get("device_id")
        if short_id and board_id is not None and board_id != device_id:
            raise ValueError("device_identity_changed")
        if board_id is not None and (not isinstance(board_id, str) or not DEVICE_ID.fullmatch(board_id)):
            raise ValueError("invalid_pairing")
        if short_id:
            expected_id = board_id if board_id is not None else legacy_device_id(fingerprint)
            if expected_id != device_id:
                raise ValueError("device_identity_changed")
        code = pairing_code(fingerprint, nonce, challenge.get("nonce"))
        print(
            f"请核对板上和电脑上的比对码 {code}，相同后在板上点击 Allow this computer。",
            file=sys.stderr,
            flush=True,
        )
        sock.settimeout(90)
        peer = message(inp)
        if peer.get("status") != "paired":
            raise ValueError(peer.get("status", "pairing_failed"))
        if (
            peer.get("device") != fingerprint
            or (board_id is not None and peer.get("device_id") != board_id)
            or not re.fullmatch("[0-9a-f]{32}", peer["computer_id"])
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", peer["credential"])
        ):
            raise ValueError("invalid_pairing_receipt")
        display_id = board_id if isinstance(board_id, str) else (device_id if short_id else fingerprint[:20])
        record = dict(
            host=args.host,
            port=args.port,
            device_id=display_id,
            fingerprint=fingerprint,
            computer_id=peer["computer_id"],
            credential=peer["credential"],
        )
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w") as tmp:
            json.dump(record, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)  # Atomically install without replacing another pairing.
    return dict(status="ok", device="lan:" + args.alias, device_id=display_id)

"""Test device with local management and paired TLS peers."""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import threading
import time
from pathlib import Path

from .endpoint import APP, ControlError
from .session import Sessions

STATE_DIR = Path("/var/lib/lilygo-use")
CONFIG = Path("/etc/lilygo-use/control.json")
PORT = 41784
LIMIT = 16 * 1024


def packet(out, obj):
    out.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
    out.flush()


def message(stream, limit=LIMIT):
    line = stream.readline(limit + 1)
    if not line:
        raise EOFError()
    if len(line) > limit or not line.endswith(b"\n"):
        raise ControlError("invalid_request")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ControlError("invalid_request")
    return obj


def pairing_code(fingerprint, client_nonce, server_nonce):
    # First pairing authenticates the displayed certificate pin before requesting approval.
    if not all(
        isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
        for v in (fingerprint, client_nonce, server_nonce)
    ):
        raise ControlError("invalid_pairing")
    raw = hashlib.sha256(
        b"lilygo-use-pair-v1\0" + bytes.fromhex(fingerprint + client_nonce + server_nonce)
    ).digest()
    return f"{int.from_bytes(raw[:8], 'big') % 100000000:08d}"


def atomic_json(path, value):
    tmp = path.with_name("." + path.name + "-" + secrets.token_hex(8))
    try:
        with tmp.open("x", encoding="utf8") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(value, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Device:
    def __init__(self, state=STATE_DIR, config=CONFIG):
        self.state = state
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        policy = json.loads(config.read_bytes())
        apps = policy.get("blocked_apps")
        if (
            set(policy) != {"blocked_apps"} or not isinstance(apps, list)
            or not all(isinstance(v, str) and APP.fullmatch(v) for v in apps)
        ):
            raise ValueError("invalid local app policy")
        self.sessions = Sessions(blocked=apps, file_root=state / "files")
        self.guard = threading.RLock()
        self.peers_file = state / "computers.json"
        self.peers = json.loads(self.peers_file.read_bytes()) if self.peers_file.exists() else {}
        self.device_id_file = state / "device-id"
        if self.device_id_file.exists():
            self.device_id = self.device_id_file.read_text().rstrip("\n")
            if not re.fullmatch(r"[0-9]{4}", self.device_id):
                raise RuntimeError("device id unavailable")
        else:
            self.device_id = f"{secrets.randbelow(10000):04d}"
            self.device_id_file.write_text(self.device_id + "\n")
            self.device_id_file.chmod(0o600)
        self.pair_until = 0
        self.connections = {}
        self.pending = None
        self.slots = threading.BoundedSemaphore(12)
        self.cert, self.key = state / "certificate.pem", state / "device.key"
        if not self.cert.exists() or not self.key.exists():
            if self.peers or self.cert.exists() or self.key.exists():
                raise RuntimeError("device identity incomplete")
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:P-256",
                    "-sha256",
                    "-nodes",
                    "-days",
                    "1825",
                    "-subj",
                    "/CN=LILYGO UI",
                    "-keyout",
                    str(self.key),
                    "-out",
                    str(self.cert),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            self.key.chmod(0o600)
        der = ssl.PEM_cert_to_DER_cert(self.cert.read_text())
        self.fingerprint = hashlib.sha256(der).hexdigest()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self.tls.load_cert_chain(str(self.cert), str(self.key))
        self.lan = None

    def stop_session(self, owner=None):
        self.sessions.release(owner)
        for token, (peer, conn) in list(self.connections.items()):
            if owner is None or owner == peer:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connections.pop(token, None)

    def manage(self, request):
        with self.guard:
            op = request.get("op")
            if self.pending and self.pending["until"] <= time.monotonic():
                self.pending["event"].set()
                self.pending = None
            if op == "enable":
                self.enable_lan()
                self.pair_until = time.monotonic() + 90
            elif op == "approve" or op == "deny":
                if not self.pending or not secrets.compare_digest(
                    str(request.get("id", "")), self.pending["id"]
                ):
                    raise ControlError("stale_pair_request")
                self.pending["accepted"] = op == "approve"
                self.pending["event"].set()
                self.pair_until = 0
            elif op == "stop":
                self.stop_session()
                self.pair_until = 0
                if self.pending:
                    self.pending["accepted"] = False
                    self.pending["event"].set()
            elif op == "revoke":
                identity = request.get("id")
                if identity not in self.peers:
                    raise ControlError("unknown_computer")
                updated = {k: v for k, v in self.peers.items() if k != identity}
                atomic_json(self.peers_file, updated)
                self.peers = updated
                self.stop_session(identity)
            elif op != "status":
                raise ControlError("invalid_management_action")
            self.sessions.expire()
            pending = self.pending or {}
            return dict(
                status="ok",
                device_id=self.device_id,
                window=max(0, int(self.pair_until - time.monotonic())),
                active=bool(self.sessions.active),
                computers=[{"id": k, "name": v["name"]} for k, v in self.peers.items()],
                pending={k: pending[k] for k in ("id", "name", "code") if k in pending},
            )

    def enable_lan(self):
        if self.lan:
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("", PORT))
            listener.listen(6)
        except OSError:
            listener.close()
            raise ControlError("lan_unavailable")
        self.lan = listener
        threading.Thread(target=self.serve, args=(listener, "lan"), daemon=True).start()

    def pair(self, tls, inp, out, req):
        with self.guard:
            now = time.monotonic()
            if self.pair_until <= now or self.pending or len(self.peers) >= 32:
                raise ControlError("pairing_closed")
            name = req.get("name")
            if (
                not isinstance(name, str)
                or not 1 <= len(name) <= 48
                or any(not c.isprintable() for c in name)
            ):
                raise ControlError("invalid_name")
            nonce = secrets.token_hex(32)
            code = pairing_code(self.fingerprint, req.get("nonce"), nonce)
            ask = dict(
                name=name,
                id=secrets.token_hex(16),
                code=code,
                until=min(self.pair_until, now + 75),
                accepted=False,
                event=threading.Event(),
            )
            self.pending = ask
        try:
            packet(out, dict(status="compare", nonce=nonce, device_id=self.device_id))
            ask["event"].wait(max(0, ask["until"] - time.monotonic()))
            with self.guard:
                if self.pending is not ask or not ask["accepted"] or time.monotonic() >= ask["until"]:
                    raise ControlError("pairing_not_approved")
                credential = secrets.token_urlsafe(32)
                updated = {
                    **self.peers,
                    ask["id"]: {"name": name, "digest": hashlib.sha256(credential.encode()).hexdigest()},
                }
                atomic_json(self.peers_file, updated)
                self.peers = updated
                packet(
                    out,
                    dict(
                        status="paired",
                        computer_id=ask["id"],
                        credential=credential,
                        device=self.fingerprint,
                        device_id=self.device_id,
                    ),
                )
        finally:
            with self.guard:
                if self.pending is ask:
                    self.pending = None
                self.pair_until = 0

    def authorized(self, owner, token):
        if not isinstance(owner, str) or not isinstance(token, str):
            return False
        peer = self.peers.get(owner)
        return bool(
            peer and secrets.compare_digest(peer["digest"], hashlib.sha256(token.encode()).hexdigest())
        )

    def connection(self, conn, kind):
        owner = None
        connected = False
        try:
            conn.settimeout(8)
            if kind == "lan":
                ip = ipaddress.ip_address(conn.getpeername()[0])
                if not (ip.is_private or ip.is_link_local):
                    return
                conn = self.tls.wrap_socket(conn, server_side=True)
            else:
                _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if kind != "management" or uid != 0:
                    return
            with conn.makefile("rb") as inp, conn.makefile("wb") as out:
                try:
                    if kind == "management":
                        line = inp.readline(4097)
                        if len(line) > 4096 or not line.endswith(b"\n"):
                            return
                        if line.startswith(b"MANAGE "):
                            parts = line.decode("ascii").split()
                            if len(parts) not in (2, 3):
                                return
                            answer = self.manage({"op": parts[1], "id": parts[-1] if len(parts) == 3 else ""})
                            lines = ["ok"]
                            if answer["window"]:
                                lines.append("window " + self.device_id)
                            if answer["active"]:
                                lines.append("active")
                            ask = answer["pending"]
                            if ask:
                                lines.append("pending " + ask["id"] + " " + ask["code"] + " " + ask["name"])
                            lines.extend("peer " + v["id"] + " " + v["name"] for v in answer["computers"])
                            out.write(("\n".join(lines) + "\n").encode())
                            out.flush()
                            return
                        packet(out, self.manage(json.loads(line)))
                        return
                    req = message(inp)
                    if kind == "lan":
                        if req.get("op") == "identify":
                            packet(out, {"status": "identified", "device_id": self.device_id})
                            req = message(inp)
                        if req.get("op") == "pair":
                            self.pair(conn, inp, out, req)
                            return
                        owner, token = req.get("computer_id"), req.get("credential")
                        if req.get("op") != "auth" or not self.authorized(owner, token):
                            raise ControlError("unauthorized")
                        packet(out, {"status": "authenticated"})
                        req = message(inp)
                    if req != {"op": "connect"}:
                        raise ControlError("connect_required")
                    with self.guard:
                        if kind == "lan" and not self.authorized(owner, token):
                            raise ControlError("revoked")
                        result = self.sessions.execute(owner, req)
                        session = result["session"]
                        self.connections[session] = (owner, conn)
                        connected = True
                    packet(out, result)
                    conn.settimeout(self.sessions.lifetime + 1)
                    while True:
                        req = message(inp)
                        # Revocation and actions serialize; no next operation after the local revoke returns.
                        with self.guard:
                            if kind == "lan" and not self.authorized(owner, token):
                                raise ControlError("revoked")
                            try:
                                result = self.sessions.execute(owner, {**req, "session": session})
                            except ControlError as exc:
                                result = {
                                    "status": exc.code,
                                    "action": "unknown" if exc.code == "unknown" else "not_dispatched",
                                }
                            if result.get("status") == "sensitive_screen":
                                self.sessions.release(owner)
                        packet(out, result)
                        if result.get("disconnected") or result.get("status") in (
                            "no_session",
                            "sensitive_screen",
                        ):
                            break
                except ControlError as exc:
                    packet(out, {"status": exc.code})
        except (ValueError, EOFError, OSError, KeyError):
            pass
        finally:
            if connected:
                # A revoked peer may already have opened a different connection.
                with self.guard, self.sessions.lock:
                    self.connections.pop(session, None)
                    if self.sessions.active and self.sessions.active["token"] == session:
                        self.sessions.release(owner)
            conn.close()
            self.slots.release()

    def serve(self, listener, kind):
        while True:
            conn, _ = listener.accept()
            if not self.slots.acquire(False):
                conn.close()
                continue
            threading.Thread(target=self.connection, args=(conn, kind), daemon=True).start()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["serve"])
    parser.parse_args()
    os.umask(0o077)
    if os.geteuid() == 0:
        raise SystemExit("run the service as its dedicated account")
    d = Device()
    threads = []
    if d.peers:
        d.enable_lan()
    if int(os.environ.get("LISTEN_PID", "0")) != os.getpid():
        raise SystemExit("socket activation required")
    names = os.environ["LISTEN_FDNAMES"].split(":")
    for i, name in enumerate(names):
        if name != "management":
            raise SystemExit("unexpected listening descriptor")
        t = threading.Thread(target=d.serve, args=(socket.socket(fileno=3 + i), name), daemon=True)
        t.start()
        threads.append(t)
    while all(t.is_alive() for t in threads):
        d.sessions.expire()
        time.sleep(1)


if __name__ == "__main__":
    main()

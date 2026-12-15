"""Regression coverage for receipt delivery and independent desktop tool calls."""

import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

# ruff: noqa: E402 -- test the workspace entry points without installing them
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent/python"), str(ROOT / "tests/support")]
from lilygo_use_test_device import endpoint, service
from lilygo_use_agent import personal


class CommandNames(unittest.TestCase):
    def test_desktop_cli_help(self):
        self.assertFalse((ROOT / "lilygo-use").exists())
        proc = subprocess.run(
            [str(ROOT / "lilygo-ui-use"), "--help"], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("usage: lilygo-ui-use", proc.stdout)


@unittest.skipUnless(ssl.HAS_TLSv1_3, "use a Python built with TLS 1.3")
class Desktop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.entry = ROOT / "lilygo-ui-use"
        self.env = {"XDG_CONFIG_HOME": str(root / "config"), "XDG_STATE_HOME": str(root / "state")}
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.device = service.Device(root / "board", ROOT / "data/control.json")
        self.device.sessions.installed.update({"cc.lilygo.ui.Maps", "cc.lilygo.ui.NewDemo"})
        self.tiles = []
        self.device.pair_until = time.monotonic() + 90
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.server.settimeout(0.1)
        self.port = self.server.getsockname()[1]
        self.stop = threading.Event()

        def serve():
            while not self.stop.is_set():
                try:
                    conn, _ = self.server.accept()
                except socket.timeout:
                    continue
                if self.device.slots.acquire(False):
                    threading.Thread(target=self.device.connection, args=(conn, "lan"), daemon=True).start()
                else:
                    conn.close()

        self.thread = threading.Thread(target=serve)
        self.thread.start()

        def close():
            self.stop.set()
            self.thread.join(timeout=3)
            self.server.close()

        self.addCleanup(close)
        self.app = "cc.lilygo.ui.Launcher"
        self.text = ""
        self.private = False
        self.sent = []

        def state():
            if self.private:
                raise endpoint.ControlError("sensitive_screen")
            return dict(app_id=self.app, pid=42, orientation="portrait", generation=self.app)

        def native(state, cmd, action=False):
            if action:
                self.sent.append(cmd)
                if cmd.startswith("OPEN "):
                    self.app = cmd.split()[-1]
                if cmd.startswith("HOME "):
                    self.app = endpoint.LAUNCHER
                if cmd.startswith("TEXT "):
                    arg = cmd.split()[-1]
                    self.text = (
                        self.text[:-1] if arg == "BACKSPACE" else self.text + bytes.fromhex(arg).decode()
                    )
                return {"status": "dispatched"}, b""
            return dict(
                **{k: state[k] for k in ("app_id", "pid")},
                width=3,
                height=5,
                pixel_width=3,
                pixel_height=5,
                pixel_rotation=0,
                source="test RGB",
                pixel_format="RGB",
                stamp="1",
                nodes=[dict(name="input", ref="n1", parent="", text=self.text), *self.tiles],
            ), bytes(3 * 5 * 3)

        for name, func in [("read_state", state), ("call", native)]:
            stub = patch.object(endpoint, name, func)
            stub.start()
            self.addCleanup(stub.stop)
        self.args = SimpleNamespace(
            host="127.0.0.1",
            port=self.port,
            alias="desk",
            name="Desk",
            device_id=self.device.device_id,
        )

    def pair(self):
        codes = []

        def approve():
            for _ in range(500):
                status = self.device.manage({"op": "status"})
                if status["pending"]:
                    codes.append(status["pending"]["code"])
                    self.device.manage({"op": "approve", "id": status["pending"]["id"]})
                    return
                time.sleep(0.01)

        # Use the installed entry point's shebang for both source and zipapp.
        worker = threading.Thread(target=approve)
        worker.start()
        try:
            proc = subprocess.run(
                [
                    str(self.entry), "pair", self.args.alias, self.args.host, self.args.device_id,
                    "--port", str(self.port), "--name", self.args.name,
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
        finally:
            worker.join(timeout=6)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(len(codes), 1)
        self.assertRegex(codes[0], r"^\d{8}$")
        self.assertIn(codes[0], proc.stderr)
        paired = json.loads(proc.stdout)
        self.assertRegex(paired["device_id"], r"\d{4}")
        self.assertEqual(paired["device_id"], self.device.device_id)
        self.assertNotIn("credential", paired)
        self.assertEqual(personal.device_file("desk").stat().st_mode & 0o777, 0o600)

    def cli(self, *args, ok=True):
        proc = subprocess.run([str(self.entry), *args], capture_output=True, timeout=15)
        self.assertEqual(proc.returncode == 0, ok, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def test_cli_pairs_holds_lease_across_processes_and_verifies_stale_frame(self):
        with self.assertRaisesRegex(ValueError, "identity_changed"):
            personal.pair(SimpleNamespace(**{**vars(self.args), "device_id": "0" * 20}))
        wrong_id = f"{(int(self.device.device_id) + 1) % 10000:04d}"
        if wrong_id == personal.legacy_device_id(self.device.fingerprint):
            wrong_id = f"{(int(wrong_id) + 1) % 10000:04d}"
        with self.assertRaisesRegex(ValueError, "identity_changed"):
            personal.pair(SimpleNamespace(**{**vars(self.args), "device_id": wrong_id}))
        self.assertFalse(self.device.manage({"op": "status"})["pending"])
        self.assertEqual(
            service.Device(Path(self.tmp.name) / "board", ROOT / "data/control.json").device_id,
            self.device.device_id,
        )
        self.pair()
        sid = self.cli("connect", "lan:desk")["session"]
        self.addCleanup(
            lambda: subprocess.run(
                [sys.executable, str(ROOT / "lilygo-ui-use"), "disconnect", sid], capture_output=True
            )
        )
        self.assertEqual(self.cli("connect", "lan:desk", ok=False)["status"], "board_busy")
        view = self.cli("observe", sid)
        self.assertTrue(Path(view["screenshot"]).is_file())
        self.cli("open", sid, view["frame_id"], "cc.lilygo.ui.Maps")
        retry = self.cli("tap", sid, view["frame_id"], "--ref", view["nodes"][0]["ref"], ok=False)
        self.assertEqual(retry["status"], "stale_observation")
        self.assertEqual(len(self.sent), 1)
        view = retry["observation"]
        self.assertEqual(view["foreground"], "cc.lilygo.ui.Maps")
        self.cli("text", sid, view["frame_id"], view["nodes"][0]["ref"], "A中")
        view = self.cli("observe", sid)
        self.assertEqual(view["nodes"][0]["text"], "A中")
        self.cli("backspace", sid, view["frame_id"], view["nodes"][0]["ref"])
        self.assertEqual(self.text, "A")
        self.device.manage({"op": "stop"})
        self.assertEqual(self.cli("observe", sid, ok=False)["status"], "no_session")
        other = self.cli("connect", "lan:desk")["session"]
        self.device.manage({"op": "revoke", "id": next(iter(self.device.peers))})
        self.assertIn(
            self.cli("observe", other, ok=False)["status"], ("no_session", "revoked", "transport_unavailable")
        )
        self.assertEqual(self.cli("connect", "lan:desk", ok=False)["reason"], "unauthorized")

    def test_denylist_blocks_open_tile_and_foreground_but_allows_new_installs(self):
        self.pair()
        pin = self.device.fingerprint
        wrong = ('0' if pin[0] != '0' else '1') + pin[1:]
        self.assertEqual(self.cli('connect', 'lan:desk', '--fingerprint', wrong, ok=False)['reason'], 'device_identity_changed')
        blocked, new = 'cc.lilygo.ui.NewDemo', 'cc.lilygo.ui.NotInPolicy'
        self.device.sessions.blocked = frozenset([blocked])
        conn = self.cli('connect', 'lan:desk', '--fingerprint', pin)
        sid = conn['session']
        try:
            self.assertNotIn(blocked, conn['apps'])
            self.assertNotIn(new, conn['apps'])
            self.device.sessions.installed.add(new)
            self.tiles = [dict(name='app_tile', app_id=blocked, ref='n2', parent='', tappable=True),
                          dict(name='app_tile', app_id=new, ref='n3', parent='', tappable=False)]
            view = self.cli('observe', sid)
            self.assertFalse(view['nodes'][1]['tappable'])
            self.assertTrue(view['nodes'][2]['tappable'])
            self.assertIn(new, self.cli('apps', sid)['apps'])
            self.assertEqual(self.cli('tap', sid, view['frame_id'], '--ref', view['nodes'][1]['ref'], ok=False)['status'],
                             'invalid_or_unauthorized_action')
            view = self.cli('observe', sid)
            self.assertEqual(self.cli('open', sid, view['frame_id'], blocked, ok=False)['status'], 'invalid_or_unauthorized_action')
            self.assertEqual(self.sent, [])
            view = self.cli('observe', sid)
            self.cli('tap', sid, view['frame_id'], '--ref', view['nodes'][2]['ref'])
            self.assertEqual(self.cli('observe', sid)['foreground'], new)
            self.app = blocked
            denied = self.cli('observe', sid, ok=False)
            self.assertEqual(denied['status'], 'app_not_authorized')
            self.assertNotIn('screenshot', denied)
        finally:
            self.cli('disconnect', sid)

    def test_stdio_mcp_serves_images_accepts_unicode_and_releases_lease_on_close(self):
        self.pair()
        proc = subprocess.run(
            ["node", str(ROOT / "tests/mcp/desktop-fixture.mjs"), str(ROOT / "mcp/server.mjs")],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(self.text, "-地图")
        for _ in range(100):
            if not self.device.sessions.active:
                break
            time.sleep(0.02)
        self.assertIsNone(self.device.sessions.active)

    def test_extracted_desktop_bundle_connects_without_the_workspace(self):
        root = Path(self.tmp.name)
        subprocess.run(
            [sys.executable, str(ROOT / "tools/desktop_bundle.py"), "--output", str(root), "--offline"],
            check=True,
            capture_output=True,
        )
        with ZipFile(root / "lilygo-ui-use-desktop.zip") as archive:
            archive.extractall(root)
        bundle = root / "lilygo-ui-use-desktop"
        self.assertFalse((bundle / "lilygo-use").exists())
        self.entry = bundle / "lilygo-ui-use"
        with ZipFile(self.entry) as cli:
            self.assertFalse(any('calculator' in path or 'agent_hil' in path or '__pycache__' in path
                                 for path in cli.namelist()))
            self.assertTrue(all(item.is_dir() or item.filename.endswith('.py') for item in cli.infolist()))
        self.entry.chmod(0o700)
        self.pair()
        devices = self.cli("devices")
        self.assertEqual(devices, {"status": "ok", "paired": ["lan:desk"]})
        sid = self.cli("connect", "lan:desk")["session"]
        try:
            self.assertIn("screenshot", self.cli("observe", sid))
        finally:
            self.cli("disconnect", sid)
        self.assertEqual(self.cli("observe", sid, ok=False)["status"], "no_session")
        # The extracted archive itself must supply the server's locked runtime dependencies.
        modules = root / "lilygo-ui-use-desktop/mcp/node_modules"
        self.assertTrue((modules / "@modelcontextprotocol/sdk/package.json").is_file())
        self.assertFalse(modules.is_symlink())
        proc = subprocess.run(
            [
                "node",
                str(ROOT / "tests/mcp/desktop-fixture.mjs"),
                str(root / "lilygo-ui-use-desktop/mcp/server.mjs"),
            ],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def test_sensitive_or_idle_session_releases_without_an_image(self):
        self.pair()
        self.device.sessions.lifetime = 1
        sid = self.cli("connect", "lan:desk")["session"]
        self.private = True
        result = self.cli("observe", sid, ok=False)
        self.assertEqual(result["status"], "sensitive_screen")
        self.assertNotIn("screenshot", result)
        self.private = False
        sid = self.cli("connect", "lan:desk")["session"]
        time.sleep(1.1)
        self.assertEqual(self.cli("observe", sid, ok=False)["status"], "no_session")


if __name__ == "__main__":
    unittest.main()

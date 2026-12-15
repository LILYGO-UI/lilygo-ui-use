"""Exercise the shipped ZIP with real Codex in an isolated, projectless user profile."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
NAME = "lilygo-ui-use"


class PluginInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "test user"
        self.profile = self.home / ".codex"
        self.profile.mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.profile),
                        XDG_CONFIG_HOME=str(self.home / "config"), XDG_STATE_HOME=str(self.home / "state"))
        self.cli = self.home / ".local/bin" / NAME

    def call(self, *args, ok=True):
        proc = subprocess.run(args, env=self.env, cwd=self.home, text=True, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode == 0, ok, (proc.stdout, proc.stderr))
        return proc.stdout

    def test_unmanaged_command_is_not_replaced(self):
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("existing")
        self.call(sys.executable, ROOT / "install.py", "--client-only", ok=False)
        self.assertEqual(self.cli.read_text(), "existing")
        self.assertFalse((self.profile / "config.toml").exists())

    @unittest.skipUnless(shutil.which("codex"), "requires Codex CLI with plugin support")
    def test_zip_install_reinstall_and_failed_upgrade(self):
        # Build using the developer's npm cache; never run Codex outside the temporary HOME.
        subprocess.run([sys.executable, ROOT / "tools/desktop_bundle.py", "--offline", "--output", self.home],
                       check=True, capture_output=True, timeout=60)
        with ZipFile(self.home / "lilygo-ui-use-desktop.zip") as archive:
            archive.extractall(self.home)  # Also simulate extractors that strip execute permissions.
        source = self.home / "lilygo-ui-use-desktop"
        installer = (sys.executable, source / "install.py")
        self.call(*installer, "--client-only")
        self.assertFalse((self.profile / "config.toml").exists())
        self.call(*installer)
        self.call(*installer)
        desktop = self.home / ".local/share" / NAME / "desktop"
        manifest = source / "plugins" / NAME / "plugin.json"
        original = json.loads(manifest.read_text())
        manifest.write_text(json.dumps({**original, "version": "9.9.9"}))
        (source / "mcp/server.mjs").write_text("process.exit(1);")
        self.call(*installer, ok=False)
        source.rename(self.home / "moved download")
        status = json.loads(self.call("codex", "plugin", "list", "--marketplace", "lilygo", "--json"))
        self.assertEqual(len(status["installed"]), 1)
        plugin = status["installed"][0]
        self.assertTrue(plugin["enabled"])
        self.assertEqual(plugin["pluginId"], NAME + "@lilygo")
        self.assertEqual(plugin["version"], original["version"])
        self.assertEqual(json.loads(self.call(self.cli, "devices")), {"status": "ok", "paired": []})
        transport = json.loads(self.call("codex", "mcp", "get", NAME, "--json"))["transport"]
        cache = Path(transport["env"]["PLUGIN_ROOT"])
        self.assertTrue((cache / "skills" / NAME / "SKILL.md").is_file())
        self.assertEqual(json.loads((cache / "plugin.json").read_text()), original)
        self.call("node", desktop / "mcp/check.mjs", transport["command"], *transport["args"])


if __name__ == "__main__":
    unittest.main()

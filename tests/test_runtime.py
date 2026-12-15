"""Check interpreter selection without requiring a second Python installation."""

import io
import json
import os
import ssl
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

# ruff: noqa: E402 -- test the workspace entry points without installing them
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent/python"))
from lilygo_use_agent import cli, personal, runtime


class Runtime(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"LILYGO_USE_PYTHON": "", runtime._REEXEC: ""})
        env.start()
        self.addCleanup(env.stop)

    def test_current_python_is_preferred(self):
        with patch.object(ssl, "HAS_TLSv1_3", True), patch.object(subprocess, "run") as probe:
            runtime.ensure_tls_runtime()
        probe.assert_not_called()

    def test_homebrew_fallback_preserves_entry_and_arguments(self):
        argv = ["/a folder/lilygo-ui-use", "pair", "desk", "board", "0123", "--name", "My Mac"]
        success = subprocess.CompletedProcess([], 0, stdout=b"TLSv1.3\n")
        with (
            patch.object(ssl, "HAS_TLSv1_3", False),
            patch.object(sys, "platform", "darwin"),
            patch.object(sys, "argv", argv),
            patch.object(subprocess, "run", side_effect=[FileNotFoundError(), success]) as probe,
            patch.object(os, "execve", side_effect=SystemExit) as execute,
            self.assertRaises(SystemExit),
        ):
            runtime.ensure_tls_runtime()
        self.assertEqual([call.args[0][0] for call in probe.call_args_list], list(runtime._HOMEBREW))
        python = "/usr/local/bin/python3"
        execute.assert_called_once_with(python, [python, "-I", *argv], {**os.environ, runtime._REEXEC: "1"})

    def test_failed_override_blocks_before_network_or_session(self):
        os.environ["LILYGO_USE_PYTHON"] = "/custom/python3"
        for args in (["pair", "desk", "board", "0123"], ["connect", "lan:desk"]):
            with (
                self.subTest(args=args),
                patch.object(ssl, "HAS_TLSv1_3", False),
                patch.object(sys, "argv", ["lilygo-ui-use", *args]),
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as probe,
                patch.object(os, "execve") as execute,
                patch.object(personal, "pair") as pair,
                patch.object(cli.interactive, "connect") as connect,
                redirect_stdout(io.StringIO()) as output,
                self.assertRaises(SystemExit) as error,
            ):
                cli.main()
            self.assertEqual(error.exception.code, 1)
            report = json.loads(output.getvalue())
            self.assertEqual(report["outcome"], "BLOCKED")
            for detail in ("TLS 1.3", sys.executable, ssl.OPENSSL_VERSION, "LILYGO_USE_PYTHON"):
                self.assertIn(detail, report["reason"])
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[0][0], "/custom/python3")
            execute.assert_not_called()
            pair.assert_not_called()
            connect.assert_not_called()

    def test_reexec_guard_prevents_a_loop(self):
        os.environ[runtime._REEXEC] = "1"
        with patch.object(ssl, "HAS_TLSv1_3", False), patch.object(subprocess, "run") as probe:
            with self.assertRaisesRegex(ValueError, "TLS 1.3"):
                runtime.ensure_tls_runtime()
        probe.assert_not_called()

    def test_bare_names_are_not_an_alternate_transport(self):
        with (
            patch.object(sys, "argv", ["lilygo-ui-use", "connect", "cm0"]),
            patch.object(cli, "ensure_tls_runtime") as select,
            redirect_stdout(io.StringIO()) as output,
            self.assertRaises(SystemExit),
        ):
            cli.main()
        self.assertIn("lan:", json.loads(output.getvalue())["reason"])
        select.assert_not_called()


if __name__ == "__main__":
    unittest.main()

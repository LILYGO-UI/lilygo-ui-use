"""Exercise Apple DNS-SD service publication with an ephemeral local record."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

# ruff: noqa: E402 -- test the workspace entry points without installing them
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent/python"))
from lilygo_use_agent.personal import discover


class Discovery(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("dns-sd"), "Apple DNS-SD tool required")
    def test_dns_sd_zone_resolves_name_host_and_port(self):
        name = "LILYGO-00000000abcd"
        # The loopback interface keeps this test service off the LAN.
        with subprocess.Popen(
            ["dns-sd", "-lo", "-R", name, "_lilygo-use._tcp", "local.", "41784"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                self.assertTrue(
                    any(
                        row["instance"].lower() == name.lower() and row["port"] == 41784 and row["host"]
                        for row in discover()
                    )
                )
            finally:
                proc.terminate()

    def test_avahi_resolved_entries_only(self):
        records = (
            "+;en0;IPv4;LILYGO-00000000abcd;_lilygo-use._tcp;local\n"
            '=;en0;IPv4;LILYGO-00000000abcd;_lilygo-use._tcp;local;board.local;127.0.0.1;41784;"version=1"'
        )
        with (
            patch("lilygo_use_agent.personal.shutil.which", return_value="avahi-browse"),
            patch("lilygo_use_agent.personal.dns_output", return_value=records),
        ):
            self.assertEqual(
                discover(), [dict(instance="LILYGO-00000000abcd", host="board.local", port=41784)]
            )

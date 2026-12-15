"""Verify release signing with an ephemeral identity and an independent public keyring."""

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


@unittest.skipUnless(
    importlib.util.find_spec("jsonschema") and all(shutil.which(s) for s in ("gpg", "gpgv", "dpkg-deb")),
    "install packages/requirements.txt and the APT release tools",
)
class Publication(unittest.TestCase):
    def test_verify_both_candidates_with_an_independent_keyring(self):
        from release import ARCHES, stage

        with (
            tempfile.TemporaryDirectory(dir="/tmp", prefix="lgu-") as tmp,
            patch.dict(os.environ, {"GNUPGHOME": tmp}),
        ):
            root = Path(tmp)

            def gpg(*args):
                return subprocess.check_output(["gpg", "--batch", *args], stderr=subprocess.DEVNULL)

            gpg(
                "--pinentry-mode",
                "loopback",
                "--passphrase",
                "",
                "--quick-gen-key",
                "LILYGO local release test",
                "ed25519",
                "sign",
                "1d",
            )
            info = gpg("--with-colons", "--list-keys").decode()
            fingerprint = next(line.split(":")[9] for line in info.splitlines() if line.startswith("fpr:"))
            pub = root / "trusted.gpg"
            pub.write_bytes(gpg("--export", fingerprint))
            dist = Path(os.environ.get('LILYGO_USE_TEST_DIST', ROOT / 'dist'))
            files = [next(dist.glob("lilygo-ui-use_*_" + arch + ".deb")) for arch in ARCHES]
            # Include the companion app candidates when they have been built.
            files.extend(sorted((dist / "board-apps").glob("*/*.deb")))
            verified = stage(files, root / "repo", fingerprint, pub)
            self.assertTrue(verified.is_file())
            for source in files:
                arch = source.stem.rsplit("_", 1)[1]
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                index = verified.parent / "main" / ("binary-" + arch) / "Packages"
                self.assertIn("SHA256: " + digest, index.read_text())
                self.assertIn(hashlib.sha256(index.read_bytes()).hexdigest(), verified.read_text())
            with self.assertRaisesRegex(ValueError, "one candidate"):
                stage([files[0], files[0]], root / "bad", fingerprint, pub)
            self.assertFalse((root / "bad").exists())
            with self.assertRaisesRegex(ValueError, 'both'):
                stage(files[:-1], root / 'missing', fingerprint, pub)

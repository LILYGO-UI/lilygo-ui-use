#!/usr/bin/env python3
"""Assemble a private, signed release candidate. Never installs or publishes anything."""

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from release import ARCHES, FILENAME, PACKAGE, stage

ROOT = Path(__file__).resolve().parents[1]


def build(dist, destination, fingerprint, keyring):
    dist = dist.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists() or not destination.parent.is_dir():
        raise ValueError("select a new ZIP path in an existing directory")
    keyring = keyring.resolve(strict=True)
    files = sorted(dist.glob("*.deb")) + sorted((dist / "board-apps").glob("*/*.deb"))
    names = {match[1] for path in files if (match := FILENAME.fullmatch(path.name))}
    if not {PACKAGE, 'lilygo-ui-launcher'}.issubset(names):
        raise ValueError("the offline kit requires the control service and Launcher")
    # stage validates both architectures, Debian metadata and the version of each selected app.
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        temp = Path(tmp)
        folder = temp / "lilygo-ui-use-offline"
        folder.mkdir()
        stage(files, folder / "apt", fingerprint, keyring)
        shutil.copyfile(dist / "lilygo-ui-use-desktop.zip", folder / "lilygo-ui-use-desktop.zip")
        shutil.copyfile(ROOT / "docs/offline-kit.md", folder / "README.md")
        shutil.copyfile(ROOT / "docs/personal-device.md", folder / "personal-device.md")
        # The expected public key is distributed independently. The ZIP contains no secret key.
        payload = sorted(p for p in folder.rglob("*") if p.is_file())
        manifest = folder / "SHA256SUMS"
        manifest.write_text(
            "".join(
                f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(folder).as_posix()}\n"
                for p in payload
            )
        )
        signature = folder / "SHA256SUMS.asc"
        subprocess.run(
            [
                "gpg",
                "--batch",
                "--local-user",
                fingerprint,
                "--digest-algo",
                "SHA256",
                "--armor",
                "--detach-sign",
                "--output",
                str(signature),
                str(manifest),
            ],
            check=True,
        )
        checked = subprocess.run(
            ["gpgv", "--keyring", str(keyring), "--status-fd", "1", str(signature), str(manifest)],
            capture_output=True,
            text=True,
            check=True,
        )
        if not any(
            line.startswith("[GNUPG:] VALIDSIG ")
            and fingerprint.upper() in (line.split()[2], line.split()[-1])
            for line in checked.stdout.splitlines()
        ):
            raise ValueError("unexpected offline manifest signer")
        bundle = temp / "offline.zip"
        with ZipFile(bundle, "w", ZIP_DEFLATED) as stream:
            for path in [*payload, manifest, signature]:
                stream.write(path, path.relative_to(temp))
        # Verify all bytes from the archive rather than trusting the staging directory.
        with ZipFile(bundle) as stream:
            for line in manifest.read_text().splitlines():
                expected, name = line.split("  ", 1)
                if hashlib.sha256(stream.read("lilygo-ui-use-offline/" + name)).hexdigest() != expected:
                    raise ValueError(f"corrupt archive entry: {name}")
        bundle.rename(destination)
    return {
        "outcome": "PASS",
        "archive": destination.name,
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "signing_fingerprint": fingerprint.upper(),
        "package_count": len(files),
        "architectures": list(ARCHES),
        "signed_payload_files": len(payload),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--signing-key", required=True)
    parser.add_argument("--trusted-keyring", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.dist, args.output, args.signing_key, args.trusted_keyring), indent=2))

#!/usr/bin/env python3
"""Stage a signed local APT repository for the broker and the selected UI packages."""

import argparse
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Use the workspace's existing Debian index, release format and signing implementation.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages" / "scripts"))
from build_apt import _package_entry, _release_timestamp, _sign_release, _write_release
from registry_common import RegistryError, ReleaseFile, sha256_file

PACKAGE = "lilygo-ui-use"
ARCHES = ("arm64", "riscv64")
FILENAME = re.compile(r"(lilygo-ui-[a-z0-9]+(?:-[a-z0-9]+)*)_([0-9][A-Za-z0-9.+~:-]*)_(arm64|riscv64)\.deb")


def stage(files, output, signer, keyring):
    signer = signer.upper()
    if not re.fullmatch(r"(?:[A-F0-9]{40}|[A-F0-9]{64})", signer):
        raise ValueError("supply the full release signing fingerprint")
    keyring = keyring.resolve(strict=True)
    if output.exists() or not output.parent.is_dir():
        raise ValueError("select a new output directory in an existing parent")
    versions = {}
    indexes = {arch: {} for arch in ARCHES}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "repo"
        for source in files:
            match = FILENAME.fullmatch(source.name)
            if source.is_symlink() or not source.is_file() or not match:
                raise ValueError("expected a LILYGO control or UI candidate package")
            package, version, arch = match.groups()
            if package in indexes[arch] or versions.setdefault(package, version) != version:
                raise ValueError("supply one candidate per package and architecture at the same version")
            pool = root / "pool" / "main" / "l" / package
            pool.mkdir(parents=True, exist_ok=True)
            path = pool / source.name
            shutil.copyfile(source, path)
            digest = sha256_file(path)
            item = ReleaseFile(
                path=source,
                app={},
                release={
                    "manifest": {"package": package, "version": version},
                    "artifact": {"size": path.stat().st_size, "sha256": digest, "architecture": arch},
                },
            )
            indexes[arch][package] = _package_entry(item, path.relative_to(root).as_posix(), path)
        if PACKAGE not in versions or any(set(entries) != set(versions) for entries in indexes.values()):
            raise ValueError(
                "both broker architectures and both variants of each selected UI package are required"
            )
        for arch, entries in indexes.items():
            index = root / "dists" / "stable" / "main" / ("binary-" + arch) / "Packages"
            index.parent.mkdir(parents=True)
            data = "\n".join(entries[name] for name in sorted(entries)).encode()
            index.write_bytes(data)
            index.with_suffix(".gz").write_bytes(gzip.compress(data, mtime=0))
        release = _write_release(
            root,
            suite="stable",
            component="main",
            architectures=list(ARCHES),
            timestamp=_release_timestamp(None),
        )
        _sign_release(release, signer)
        verified = subprocess.run(
            ["gpgv", "--keyring", str(keyring), "--status-fd", "1", str(release.with_name("InRelease"))],
            check=True,
            capture_output=True,
            text=True,
        )
        signers = [
            line.split() for line in verified.stdout.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")
        ]
        if not any(signer in (line[2], line[-1]) for line in signers):
            raise ValueError("the supplied trusted keyring did not confirm the requested release signer")
        os.rename(root, output)
    return output / "dists/stable/InRelease"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--signing-key", required=True)
    parser.add_argument("--trusted-keyring", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(stage(args.packages, args.output, args.signing_key, args.trusted_keyring))
    except (RegistryError, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()

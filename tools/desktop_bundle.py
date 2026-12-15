#!/usr/bin/env python3
"""Stage the standalone CLI, MCP server and Codex marketplace for installation or ZIP."""

import argparse
import shutil
import subprocess
import tempfile
import zipapp
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "agent"
SHARED_MCP = ROOT / "mcp"


def stage(work, offline=False):
    sources = work / "src"
    bundle = work / "lilygo-ui-use-desktop"
    bundle.mkdir()
    python = AGENT / "python"
    for module in (python / "lilygo_use_agent").rglob("*.py"):
        if module.is_symlink():
            raise ValueError(f"Unexpected link in desktop source: {module.name}")
        target = sources / module.relative_to(python)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(module, target)
    zipapp.create_archive(
        sources,
        target=bundle / "lilygo-ui-use",
        main="lilygo_use_agent.cli:main",
        interpreter="/usr/bin/env python3",
        compressed=True,
    )
    mcp = bundle / "mcp"
    mcp.mkdir()
    for name in ("server.mjs", "tools.mjs", "check.mjs", "package.json", "package-lock.json"):
        shutil.copyfile(SHARED_MCP / name, mcp / name)
    # Install from the lockfile once. The end user doesn't need npm or a network connection.
    subprocess.run(
        [
            "npm", "ci", "--offline" if offline else "--prefer-offline", "--omit=dev",
            "--ignore-scripts", "--no-bin-links", "--no-audit", "--no-fund",
            "--logs-dir", str(work / "npm-logs"),
        ],
        cwd=mcp,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    shutil.copyfile(ROOT / "docs/personal-device.md", bundle / "README.md")
    for relative in (
        "install.py", ".agents/plugins/marketplace.json", "plugins/lilygo-ui-use/plugin.json",
        "plugins/lilygo-ui-use/mcp.json", "plugins/lilygo-ui-use/start-mcp.sh",
        "plugins/lilygo-ui-use/assets/lilygo.png", "plugins/lilygo-ui-use/skills/lilygo-ui-use/SKILL.md",
        "plugins/lilygo-ui-use/skills/lilygo-ui-use/agents/openai.yaml",
    ):
        target = bundle / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target, follow_symlinks=False)
    return bundle


def build(destination, offline=False):
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as temp:
        work = Path(temp)
        bundle = stage(work, offline)
        archive = work / "lilygo-ui-use-desktop.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as out:
            for source in sorted(bundle.rglob("*")):
                if source.is_symlink():
                    raise ValueError(f"Unexpected link in portable bundle: {source.name}")
                if source.is_file():
                    out.write(source, source.relative_to(work))
        return archive.replace(destination / archive.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--offline", action="store_true", help="Build using cached npm tarballs only")
    args = parser.parse_args()
    print(build(args.output.resolve(), args.offline))

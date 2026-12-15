#!/usr/bin/env python3
"""Install LILYGO UI Use from a trusted desktop ZIP or source checkout, for this user."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
NAME = "lilygo-ui-use"
MARKET = "lilygo"
PLUGIN = f"{NAME}@{MARKET}"
DESKTOP = HOME / ".local/share" / NAME / "desktop"
COMMAND = HOME / ".local/bin" / NAME
MANAGED = ".installed-by-lilygo-ui-use"


def runtime(name, candidates, probe, requirement):
    for candidate in candidates:
        if not candidate or not Path(candidate).is_absolute():
            continue
        try:
            test = subprocess.run([candidate, *probe], capture_output=True, timeout=5)
            if test.returncode == 0:
                return Path(candidate)
        except (OSError, subprocess.TimeoutExpired):
            continue
    raise RuntimeError(f"没有找到兼容的 {name}，请安装 {requirement} 后重试。")


def codex(*args):
    binary = shutil.which("codex") or (
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    )
    if not Path(binary).is_file():
        raise RuntimeError("请先安装支持 plugin add 的 Codex，或指定 --client-only。")
    # Run outside the checkout: project marketplaces must not mask the user's installed plugin.
    result = subprocess.run([binary, *args, "--json"], cwd=HOME, stdout=subprocess.PIPE, check=True, timeout=60)
    return json.loads(result.stdout)


def installed():
    plugins = codex("plugin", "list", "--marketplace", MARKET)["installed"]
    return next((p for p in plugins if p["pluginId"] == PLUGIN), None)


def preflight():
    previous = None
    for market in codex("plugin", "marketplace", "list")["marketplaces"]:
        if market["name"] != MARKET:
            continue
        if Path(market["root"]).resolve() != DESKTOP.resolve():
            raise RuntimeError("已存在其他来源的 lilygo 插件市场。保留原市场，请使用 --client-only。")
        previous = installed()
        if previous and not previous["enabled"]:
            raise RuntimeError("插件已停用，请在 Codex 中启用后再更新，或使用 --client-only。")
    for server in codex("mcp", "list"):
        if server["name"] == NAME and not (previous and (server["transport"].get("env") or {}).get("PLUGIN_ROOT")):
            raise RuntimeError("已手动配置同名 MCP。请先在 Codex 中处理重名，或使用 --client-only。")
    return previous


def prepare(work, offline):
    if (ROOT / "tools/desktop_bundle.py").is_file():
        from tools.desktop_bundle import stage

        return stage(work, offline)
    # Never copy the user's whole download directory or require npm on a release install.
    bundle = work / "desktop"
    bundle.mkdir()
    for name in (NAME, "README.md", "install.py", ".agents/plugins/marketplace.json"):
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target, follow_symlinks=False)
    for name in ("mcp", f"plugins/{NAME}"):
        shutil.copytree(ROOT / name, bundle / name, symlinks=True)
    return bundle


def register(rollback, previous):
    market = codex("plugin", "marketplace", "add", str(DESKTOP))
    if market["marketplaceName"] != MARKET:
        raise RuntimeError("插件市场名称不匹配。")
    if not market["alreadyAdded"]:
        rollback.callback(codex, "plugin", "marketplace", "remove", MARKET)
    receipt = codex("plugin", "add", PLUGIN)
    if not previous:
        rollback.callback(codex, "plugin", "remove", PLUGIN)
    plugin = installed()
    manifest = json.loads((DESKTOP / "plugins" / NAME / "plugin.json").read_text(encoding="utf-8"))
    if not plugin or not plugin["enabled"] or plugin["version"] != manifest["version"]:
        raise RuntimeError("未能确认 Codex 已启用插件。")
    cached = Path(receipt["installedPath"])
    if not (cached / "skills" / NAME / "SKILL.md").is_file():
        raise RuntimeError("安装后的插件缺少 Skill。")
    server = codex("mcp", "get", NAME)
    transport = server["transport"]
    if (
        not server["enabled"] or transport["command"] != "sh"
        or transport["args"] != [str(cached / "start-mcp.sh")]
    ):
        raise RuntimeError("Codex 未加载该插件的 MCP，请检查同名服务、插件权限和 Codex 版本。")
    return [transport["command"], *transport["args"]]


def install(args):
    if DESKTOP.is_symlink() or (DESKTOP.exists() and not (DESKTOP / MANAGED).is_file()):
        raise RuntimeError(f"保留非本安装器管理的目录：{DESKTOP}")
    if os.path.lexists(COMMAND) and (not COMMAND.is_symlink() or COMMAND.readlink() != DESKTOP / NAME):
        raise RuntimeError(f"保留已有的同名命令：{COMMAND}")
    python = runtime(
        "Python", [os.getenv("LILYGO_USE_PYTHON"), sys.executable, shutil.which("python3"),
                   "/opt/homebrew/bin/python3", "/usr/local/bin/python3"],
        ["-I", "-c", "import ssl,sys; sys.exit(not(sys.version_info >= (3,9) and ssl.HAS_TLSv1_3))"],
        "支持 TLS 1.3 的 Python 3.9+",
    )
    node = runtime(
        "Node.js", [shutil.which("node"), "/opt/homebrew/bin/node", "/usr/local/bin/node"],
        ["-e", "process.exit(Number(process.versions.node.split('.')[0]) >= 20 ? 0 : 1)"], "Node.js 20+",
    )
    old_plugin = None if args.client_only else preflight()
    DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    COMMAND.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DESKTOP.parent) as temp, ExitStack() as rollback:
        work = Path(temp)
        bundle = prepare(work, args.offline)
        if any(path.is_symlink() for path in bundle.rglob("*")):
            raise RuntimeError("桌面包包含意外的符号链接。")
        (bundle / NAME).chmod(0o755)  # Some ZIP extractors discard executable bits.
        (bundle / "bin").mkdir()
        (bundle / "bin/python3").symlink_to(python)
        (bundle / "bin/node").symlink_to(node)
        (bundle / MANAGED).touch()
        if DESKTOP.exists():
            previous = DESKTOP.rename(work / "previous")
            # ExitStack restores the old marketplace directory before reinstalling its plugin.
            if old_plugin:
                rollback.callback(codex, "plugin", "add", PLUGIN)
            rollback.callback(previous.rename, DESKTOP)
        bundle.rename(DESKTOP)
        rollback.callback(DESKTOP.rename, bundle)
        if not COMMAND.is_symlink():
            COMMAND.symlink_to(DESKTOP / NAME)
            rollback.callback(COMMAND.unlink)
        launch = ["sh", str(DESKTOP / "plugins" / NAME / "start-mcp.sh")]
        if not args.client_only:
            launch = register(rollback, old_plugin)
        subprocess.run([node, DESKTOP / "mcp/check.mjs", *launch], cwd=HOME, timeout=30, check=True)
        rollback.pop_all()
    print(f"桌面客户端：{COMMAND}\nPython：{python}\nNode.js：{node}")
    if not args.client_only:
        print(f"已安装并启用 {PLUGIN}。在插件目录选择 LILYGO，打开新会话试用。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="源码构建只用 npm 缓存；桌面包始终离线安装依赖")
    parser.add_argument("--client-only", action="store_true", help="只安装 CLI 和 MCP，不更改 Codex 配置")
    try:
        install(parser.parse_args())
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"安装失败：{error}")

"""Select a TLS 1.3 runtime for personal-device CLI commands only."""

import os
import ssl
import subprocess
import sys

_HOMEBREW = ("/opt/homebrew/bin/python3", "/usr/local/bin/python3")
_REEXEC = "_LILYGO_USE_TLS_REEXEC"
_PROBE = """
import ssl, sys
if sys.version_info < (3, 9) or not ssl.HAS_TLSv1_3:
    sys.exit(1)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.minimum_version = ssl.TLSVersion.TLSv1_3
print('TLSv1.3')
"""


def tls_error():
    hint = "macOS 可运行 brew install python，或" if sys.platform == "darwin" else "请"
    if os.environ.get("LILYGO_USE_PYTHON"):
        hint = "指定的备用解释器不可用，请取消设置或"
    return ValueError(
        "配对和连接个人设备需要支持 TLS 1.3 的 Python 3.9+。"
        f"当前解释器：{sys.executable}（{ssl.OPENSSL_VERSION}）。"
        f"{hint}将 LILYGO_USE_PYTHON 设为兼容解释器的绝对路径。"
    )


def ensure_tls_runtime():
    if getattr(ssl, "HAS_TLSv1_3", False):
        return
    if os.environ.get(_REEXEC):
        raise tls_error()

    configured = os.environ.get("LILYGO_USE_PYTHON")
    candidates = _HOMEBREW if sys.platform == "darwin" else ()
    if configured:
        candidates = (configured,)
    for python in candidates:
        if not os.path.isabs(python):
            continue
        try:
            # Probe without the device arguments. Never retry a pairing request.
            probe = subprocess.run(
                [python, "-I", "-c", _PROBE], capture_output=True, timeout=3, stdin=subprocess.DEVNULL
            )
            if probe.returncode == 0 and probe.stdout.strip() == b"TLSv1.3":
                os.execve(python, [python, "-I", *sys.argv], {**os.environ, _REEXEC: "1"})
        except (OSError, subprocess.TimeoutExpired):
            continue
    raise tls_error()

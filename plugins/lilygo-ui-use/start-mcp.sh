#!/bin/sh
set -eu
desktop="$HOME/.local/share/lilygo-ui-use/desktop"
if [ ! -x "$desktop/bin/node" ] || [ ! -x "$desktop/bin/python3" ] || [ ! -f "$desktop/mcp/server.mjs" ]; then
    echo '请先在 LILYGO UI Use 桌面包或源码目录运行 python3 install.py，再新建会话。' >&2
    exit 1
fi
# Desktop applications need not inherit the interactive shell's PATH.
export PATH="$desktop/bin:$PATH"
exec "$desktop/bin/node" "$desktop/mcp/server.mjs"

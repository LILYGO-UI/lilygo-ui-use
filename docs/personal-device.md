# 连接个人 LILYGO UI 设备

第一次使用，在板上批准这台电脑。以后只要 `connect lan:desk` 就能连接，`desk` 是你给板子取的本地别名。**配对是长期授权，连接是一次独占操作**。日常断开用 `disconnect`，不用每次重新配对。

便携桌面包适用于 macOS 和 Linux，通过局域网直连个人设备。它不包含板端安装包。配对后，可以按下面的示例操作计算器。

## 安装 Codex 插件

将可信的 `lilygo-ui-use-desktop.zip` 交给 Codex，说「帮我安装 LILYGO UI Use，确认插件和工具可用，不连接设备」。也可完整解压（包括隐藏目录 `.agents/`），在 `lilygo-ui-use-desktop/` 中执行：

```sh
python3 install.py
```

需要 Python 3.9+（TLS 1.3）、Node.js 20+ 以及支持 `plugin add` 的 Codex。无需 sudo 或 npm。旧 ZIP 没有 `install.py` 时请换用含插件的新版桌面包。只用 CLI 可跳过安装，直接按下节操作。

安装器把客户端和本地插件市场放在 `~/.local/share/lilygo-ui-use/desktop/`，在 `~/.local/bin/` 创建 `lilygo-ui-use` 命令，向 Codex 注册 `lilygo-ui-use@lilygo`。它会启动插件的 MCP，调用 `ui_devices` 自检，不会扫描网络、连接或配对。安装完成后可以移走解压目录，下文中的 `./lilygo-ui-use` 相应改为 `~/.local/bin/lilygo-ui-use`。

1. 打开 Codex 插件目录，选择 **LILYGO** 来源，查看已启用的 **LILYGO UI Use**。列表未刷新时完全退出并重启桌面应用。
2. 在新会话说「用 LILYGO UI Use 列出已配对设备，不要连接」。显式调用可用 `$lilygo-ui-use:lilygo-ui-use`。列表为空不代表安装失败，首次配对见下文。
3. 配对后试试「查看 `lan:desk` 的屏幕，不操作界面，给我截图并断开」。把 `desk` 换成实际别名。

**更新和排查**：从新包重跑 `python3 install.py`，无需重新配对。用 `codex plugin list --marketplace lilygo --json` 确认 `installed` 和 `enabled`，用 `codex mcp get lilygo-ui-use --json` 确认服务来自插件。手动添加的同名 MCP 与插件不能同时注册。安装器不改写其他来源的市场或命令。不要把整个配置或含敏感信息的输出发给他人。

**卸载 Codex 插件**：在插件页卸载，或执行 `codex plugin remove lilygo-ui-use@lilygo`。若该市场不再需要，再执行 `codex plugin marketplace remove lilygo`。两者都保留独立客户端和配对；撤销设备授权见下文。

## 准备电脑和开发板

1. 板上需要 `lilygo-ui-use` 控制服务、支持控制接口的 Launcher 和目标应用。如果拿到的是离线开发包，先按外层 `README.md` 验签并安装对应架构的板端软件。
2. 将电脑和板子接入彼此可达的局域网。在电脑上解压 `lilygo-ui-use-desktop.zip`，进入 `lilygo-ui-use-desktop/`。保留整个目录，包括 `mcp/`。使用源码时，在仓库根目录执行同样的命令。
3. 电脑需要支持 TLS 1.3 的 Python 3.9+。只用命令行不需要 Node.js。检查下面第一条命令输出的 Python 版本和最后一项 `True`，再确认能看到命令列表：

```sh
python3 -c 'import sys, ssl; print(sys.version.split()[0], ssl.OPENSSL_VERSION, ssl.HAS_TLSv1_3)'
./lilygo-ui-use --help
```

解压后若提示 `Permission denied`，确认来源可信并在解压目录执行 `chmod u+x ./lilygo-ui-use`。

## 首次配对

**在板上**：解锁后从桌面顶部状态栏向下滑，打开 **Device control → Pair a computer**。看到 **Pairing is open** 后记下屏幕上的 **4 位设备 ID**，保留开头的零。配对窗口开放 90 秒，超时后重新开启。

**在电脑上**：执行 `./lilygo-ui-use devices --discover`。在 `discovered` 中找到目标设备的 `host` 和 `port`。下面是示例数据，不是你设备的实际地址：

```json
{"status":"ok","paired":[],"discovered":[{"instance":"LILYGO-demo","host":"demo.local","port":41784}]}
```

假设板上 ID 为 `0123`，示例命令如下。请换成实际主机名或局域网 IP、设备 ID 和端口：

```sh
./lilygo-ui-use pair desk demo.local 0123 --port 41784 --name 'Dev Mac'
```

| 参数 | 含义 |
| --- | --- |
| `desk` | 电脑上保存的设备别名，1 至 32 个字符，以小写英文字母开头，之后可用小写字母、数字、`_`、`-`。配对时不加 `lan:` |
| `demo.local` | 对应发现结果的 `host`，不是 `instance`。已知地址可跳过发现，不加协议或端口 |
| `0123` | 板上显示的 4 位设备 ID，用于确认选中的设备，不是稍后的比对码 |
| `--port` | 可选，默认 `41784`。发现结果显示其他端口时按实际值填写 |
| `--name` | 可选，板上显示的电脑名称，默认取电脑主机名。建议使用 1 至 48 个可打印的 ASCII 字符 |

**在两边核对**：终端在标准错误流显示 **8 位比对码** 并等待。确认板上的电脑名称和比对码都正确，再在板上点 **Allow this computer**。不一致或不是自己发起的请求，请点 **Decline**。不要把比对码当作下一条命令输入。

成功后终端输出类似 `{"status":"ok","device":"lan:desk","device_id":"0123"}`。点板上管理弹窗右上角的关闭按钮，收起快捷面板，再开始远程操作。以后执行 `./lilygo-ui-use devices` 可在 `paired` 中看到 `lan:desk`，这表示本机保存了配对记录，不代表设备在线。

## 查看全部应用

从 0.3.0 起，板端默认放行所有有效的系统应用。`connect` 会返回 `app_policy: "denylist"`、应用 ID 列表 `apps` 及带名称、ID 和 `launchable` 标记的 `app_catalog`。连接后可用 `./lilygo-ui-use apps S`（MCP：`ui_list_apps`）刷新，不用重新配对，也不用传 `frame_id`。`S` 换成连接返回的 `session`。

板端 `/etc/lilygo-use/control.json` 的默认内容为 `{"blocked_apps":[]}`。例如，改成 `{"blocked_apps":["cc.lilygo.ui.Terminal"]}` 并在板上执行 `sudo systemctl restart lilygo-use.service`，即可禁止远程打开和观察终端。升级时若保留了旧版自定义 `apps` / `legacy_apps`，先把它迁移为明确的 `blocked_apps` 配置；旧格式不会自动放宽权限。

`launchable` 只表示可以请求启动，不保证旧版应用已编入控制接口。`observe` 中 `control_mode: native` 支持控件操作，`coordinate` 时按原图坐标操作。若反复返回 `endpoint_not_installed`，需用带控制接口的 AppKit 重编并更新应用；`unverified_foreground` 持续出现时检查配套 Launcher 和系统应用清单。不能观察时在板上手动返回桌面。

## 第一次操作：截图、点击、回桌面

以下命令**逐条执行**。将 `S` 换成这次连接返回的 `session`。`F0`、`F1`、`F2` 分别取自对应的 `observe`，`R1` 是 `F1` 这帧内目标控件的完整 `ref`。不要原样输入这些占位符。

| 操作 | 命令 | 检查结果 |
| --- | --- | --- |
| 连接 | `./lilygo-ui-use connect lan:desk` | `status` 为 `ok`，记下 `session`。确认目录中有计算器 |
| 截图 | `./lilygo-ui-use observe S` | 记下 `frame_id` 为 `F0`，打开 `screenshot` 指向的 PNG。继续前确认 `foreground` 为 `cc.lilygo.ui.Launcher` 且在应用网格 |
| 打开计算器 | `./lilygo-ui-use open S F0 cc.lilygo.ui.Calculator` | `dispatched` 只表示请求已派发 |
| 找数字键 | `./lilygo-ui-use observe S` | 确认前台为计算器。在 `nodes` 中找到 `name` 为 `calculator_8` 且 `tappable` 为真的项，取本帧 `F1` 和该项的 `R1` |
| 点一次 8 | `./lilygo-ui-use tap S F1 --ref R1` | 不要复用 `F1` 或 `R1` 再点击 |
| 看结果 | `./lilygo-ui-use observe S` | 取 `F2`。如果初始为清零状态，`calculator_display` 的 `text` 应为 `8` |
| 回桌面 | `./lilygo-ui-use home S F2` | 返回桌面，不释放会话 |
| 确认 | `./lilygo-ui-use observe S` | 应回到 Launcher，看到 `app_grid`，没有 `quick_panel` |
| 断开 | `./lilygo-ui-use disconnect S` | `disconnected: true`，其他人可使用设备 |

只看画面时，执行前两步后直接断开即可。便携包默认将 PNG 保存在 `~/.local/state/lilygo-use/frames/`，设置 `XDG_STATE_HOME` 后改为 `$XDG_STATE_HOME/lilygo-use/frames/`。以回执的 `screenshot` 为准，断开不删除截图。

每次界面动作后都要重新 `observe`。画面还在切换时，仅重复观察。每次观察都会替换上一帧，不能把旧 `ref` 和新 `frame_id` 混用。也不要让命令行和 Agent 同时操作同一块板。中途停止时仍应断开，空闲 120 秒也会释放会话。

## 滑动与输入文字

下面的 `F` 和 `REF` 均指最新观察的值，示例相互独立。坐标相对原尺寸截图左上角，向右和向下为正，必须在 `width` 和 `height` 内。

| 目的 | 命令 |
| --- | --- |
| 按位置点击，不同时传 `--ref` | `./lilygo-ui-use tap S F --x 120 --y 260` |
| 从 `(280,480)` 向上滑到 `(280,160)`，时长可选，范围 40 至 1500 毫秒 | `./lilygo-ui-use swipe S F 280 480 280 160 --duration-ms 350` |
| 从桌面打开 Maps | `./lilygo-ui-use open S F cc.lilygo.ui.Maps` |
| 点击 `map_search_input`，再次观察并确认 `focused: true` | `./lilygo-ui-use tap S F --ref REF` |
| 使用已聚焦输入框的新引用输入文字，再观察 `text` | `./lilygo-ui-use text S F REF 'Map'` |
| 对仍聚焦的输入框退格一次 | `./lilygo-ui-use backspace S F REF` |

文本每次限 1 至 1024 个 UTF-8 字节，不含换行等控制字符。文本以 `-` 开头时，在内容前加 `--`，如 `./lilygo-ui-use text S F REF -- '-test'`。

## 传输文件

连接后确认 `capabilities` 包含 `file_upload` 和 `file_download`。只需要 `session`，不需要 `frame_id`。以下假设本地已有 `sample.txt`，`S` 替换为有效会话。先上传，成功后再下载并比较：

```sh
./lilygo-ui-use upload S ./sample.txt /var/lib/lilygo-use/files/sample.txt
./lilygo-ui-use download S /var/lib/lilygo-use/files/sample.txt ./received.txt
cmp ./sample.txt ./received.txt
./lilygo-ui-use disconnect S
```

两次返回的 `size` 和 `sha256` 应一致。每个会话一次传一个普通文件，按 8 KiB 分片校验。下载校验通过后才替换本地目标。应用层没有固定单文件大小上限，实际受磁盘空间、文件系统和协议长度限制。默认不覆盖；需要替换目标时在对应命令末尾加 `--overwrite`。

电脑路径可相对当前目录。板上必须用绝对路径，父目录须已存在，不允许 `..` 或符号链接文件。默认目录为 `/var/lib/lilygo-use/files`、`/tmp` 和 `/var/tmp`，还需服务账号有相应权限。优先使用示例中的服务专用目录。

### 在 Gallery 打开上传的图片

使用板端 `lilygo-ui-use` 0.3.1、Launcher 0.1.6 和带控制接口的 Gallery。在已解锁桌面运行 `./lilygo-ui-use apps S`，确认 `capabilities` 含 `pictures_upload`。`/Pictures/` 是当前登录用户的相册上传入口，并非根目录下的真实目录，不支持下载。普通服务目录的图片不会自动进入 Gallery。

```sh
./lilygo-ui-use upload S ./LilyGo_logo.png /Pictures/LilyGo_logo.png
./lilygo-ui-use observe S
./lilygo-ui-use open S F cc.lilygo.ui.Gallery
./lilygo-ui-use observe S
./lilygo-ui-use tap S F2 --ref REF
./lilygo-ui-use observe S
./lilygo-ui-use disconnect S
```

只传单层 PNG、JPEG 或 P6 PPM 文件名，单张最多 64 MiB。默认不覆盖。传输期间保持在桌面；系统在当前用户的 `Pictures` 中完成校验和写入。把 `F`、`F2` 和 `REF` 换为对应观察得到的帧 ID 和目标缩略图引用。最后核对大图和文件名。[官方用户指南](https://lilygo-ui.github.io/user-guide.html) 可查各应用的操作说明。

## 接入桌面 Agent

Codex 插件已经包含 Skill 和 MCP 配置，无需手动重复添加。Claude Code、Cursor、OpenCode 等支持 stdio 的客户端也可使用桌面包。执行 `python3 install.py --client-only` 可只安装客户端，不改 Codex 配置。此时可用 `sh` 和唯一参数 `~/.local/share/lilygo-ui-use/desktop/plugins/lilygo-ui-use/start-mcp.sh`（把 `~` 换成用户主目录绝对路径），操作指引在插件的 `skills/lilygo-ui-use/SKILL.md`。

以下是保留解压目录、手动添加 MCP 的方式：

先在 CLI 完成配对并断开测试会话。便携包已带 MCP 服务和 Node 依赖，电脑需有 Node.js 20+。在解压目录运行以下命令，分别得到客户端需要的启动程序和脚本路径：

```sh
command -v node
printf '%s\n' "$PWD/mcp/server.mjs"
```

在支持 MCP 的客户端中添加 `stdio` 服务。`command` 用第一条输出的绝对路径，`args` 是仅含第二条输出路径的数组。支持 `mcpServers` 格式的客户端可参考下例，替换两处路径：

```json
{
  "mcpServers": {
    "lilygo-ui-use": {
      "command": "/path/to/node",
      "args": ["/path/to/lilygo-ui-use-desktop/mcp/server.mjs"]
    }
  }
}
```

服务要以配对时的系统用户运行，能通过 `PATH` 找到 `python3`，并使用相同的 `XDG_CONFIG_HOME`。重新加载客户端后试一句：「列出已配对设备，连接 `lan:desk`，给我一张当前屏幕截图，不操作界面，最后断开。」应依次调用 `ui_devices`、`ui_connect`、`ui_observe`、`ui_disconnect`。

便携包只提供个人设备的 `ui_*` 工具。`ui_open_app`、`ui_tap`、`ui_swipe`、`ui_type_text`、`ui_home` 需要 `session` 和最新 `frame_id`。`ui_type_text` 对已聚焦的 `ref` 传 `text` 或 `backspace: true`，二选一。`ui_upload_file` 和 `ui_download_file` 需要 `session`，且 `local_path` 和 `remote_path` **都要用绝对路径**。

## 断开与撤销授权

| 目的 | 操作 | 下次还能连接吗？ |
| --- | --- | --- |
| 电脑结束本次操作 | `./lilygo-ui-use disconnect S` | 可以，配对保留 |
| 板上立即结束控制 | **Device control → End session** | 可以，配对保留 |
| 板上取消这台电脑的权限 | **Device control → Paired computers → Revoke access** | 不能用旧凭据重连 |
| 删除电脑上的别名和凭据 | `./lilygo-ui-use forget desk`，不带 `lan:` | 需要重新配对；此命令不会撤销板上授权 |

彻底解除配对时，先在板上撤销，再在电脑上执行 `forget`。客户端用完整证书指纹核验已配对设备；配对文件默认位于 `~/.config/lilygo-use/devices/`，可由 `XDG_CONFIG_HOME` 改变配置根目录。目录应归当前用户所有且权限为 `0700`，文件为 `0600`。不要将文件内容发给他人。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| `discovered` 为空 | 先确认板上已开启配对。发现依赖 `avahi-browse` 或 `dns-sd` 及局域网广播。知道主机名或 IP 时可直接 `pair` |
| `pairing_closed`、`pairing_not_approved` | 检查是否有待处理请求，重新打开配对窗口，及时比对和批准 |
| `device_identity_changed` | 停止连接，核对主机和板上 ID。只有确认换板或重置后才清理旧记录并重新配对 |
| `unauthorized`、`revoked` | 在板上确认授权状态；若已撤销，需要经持有人同意重新配对 |
| `board_busy`、`no_session` | 前者先结束自己的旧会话或等待占用者完成；后者重新 `connect` 并观察 |
| `sensitive_screen` | 持有人在板上解锁，关闭管理弹窗或离开受保护界面，然后重连 |
| `stale_observation`、`unknown` | 前者使用返回的 `observation` 或重新观察；后者可能已执行，先观察再决定，避免重复输入 |
| `file_exists`、`file_write_failed` | 检查目标是否重名、目录是否可写、空间是否足够；尝试服务专用目录 |
| `pictures_unavailable`、`invalid_picture` | 回到解锁的桌面后刷新 `apps`，核对配套版本、图片文件头和扩展名 |
| `foreground_attestation_unavailable` | 启动时可稍后再次观察。若持续出现，检查配套 Launcher 是否已更新；不要重复点击或放宽权限 |

### Python 不支持 TLS 1.3

如果默认 `python3` 不支持 TLS 1.3，`pair` 和 `connect lan:…` 会在 macOS 上依次尝试 `/opt/homebrew/bin/python3` 和 `/usr/local/bin/python3`。尚未安装时可执行 `brew install python` 后重试。其他安装路径可用 `LILYGO_USE_PYTHON` 指定唯一的备用解释器；使用 MCP 时请在启动服务的环境中设置。以下以 Apple 芯片 Mac 为例，检查结果的最后一项应为 `True`：

```sh
export LILYGO_USE_PYTHON=/opt/homebrew/bin/python3
"$LILYGO_USE_PYTHON" -I -c 'import sys, ssl; print(sys.executable, ssl.OPENSSL_VERSION, ssl.HAS_TLSv1_3)'
```

如果终端能连接而 Agent 不能，检查启动 MCP 服务的环境是否也能找到上述解释器；修改后重启该服务。

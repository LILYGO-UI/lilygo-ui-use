# lilygo-ui-use 使用指南

## 在 Codex 中安装 LILYGO UI Use

拿到带 `install.py` 的新版 `lilygo-ui-use-desktop.zip`，可以直接把可信的包或下载地址交给 Codex：

> 帮我安装这个包里的 LILYGO UI Use 插件。核对来源，完整解压后运行 `python3 install.py`，确认插件已启用且 `ui_devices` 可用，不连接设备。

也可在解压目录或本仓库根目录执行同一条命令。支持 macOS 和 Linux，需要 Python 3.9+（TLS 1.3）、Node.js 20+ 和支持 `codex plugin add` 的 Codex。**桌面 ZIP 已含依赖**；从源码安装另需 npm，可加 `--offline` 使用已有缓存。安装器只为当前用户安装，无需 sudo、Docker、SSH 或整个工作区。

在 Codex **插件目录 → LILYGO → LILYGO UI Use** 查看插件。打开新会话说「列出已配对的 LILYGO UI 设备，不要连接」，或显式使用 `$lilygo-ui-use:lilygo-ui-use`。列表未刷新时重启桌面应用。**安装插件和批准设备配对是两步**，详情见[桌面包安装、更新和配对](docs/personal-device.md)。

## 选择设备

用电脑上的命令行（CLI）或桌面 Agent 操作 LILYGO UI 真机：查看当前画面和控件、打开应用、点击、滑动、输入文字、传输文件，最后返回桌面并释放设备。**0.3.0 起默认放行所有有效的系统应用**，从 Launcher 的安装清单发现应用，无需逐个登记。授权范围与应用是否已编入控制接口是两件事，见[应用目录与黑名单](#应用目录与黑名单)。

| 手上的设备 | 从哪里开始 | 连接时用什么名字 |
| --- | --- | --- |
| 自己局域网里的板子 | [个人设备：安装、配对和首次操作](docs/personal-device.md) | 先用 CLI 配对，再用 `lan:别名`，如 `lan:desk` |
| 拿到双架构离线开发包，板上还没装服务 | [先验签，再按架构安装](docs/offline-kit.md) | 安装后按上面对应的方式连接 |

**只想看一眼屏幕？** 只需 `connect → observe → disconnect`。`observe` 已经把 PNG 存到电脑，路径在 `screenshot`。不需要打开应用，也不用把图片从板上下载。需要实际操作时，见[逐步操作](#逐步观察和操作)、[文件传输](#传输文件)、[MCP 配置](#接入桌面-agent)和[故障排查](#故障排查)。

## 检查设备

电脑需要支持 TLS 1.3 的 Python 3.9+。板上需要运行 `lilygo-use.service`、支持控制接口的 Launcher 和目标应用。先在板上解锁并关闭管理弹窗。普通 CLI 和独立 MCP 不需要 Docker、SSH 或网关。

在仓库根目录或解压后的 `lilygo-ui-use-desktop/` 目录运行以下命令。后续示例中的 `UI` 是命令路径。

```sh
UI=./lilygo-ui-use
"$UI" --help
"$UI" tap --help
"$UI" devices
```

- `paired`：这台电脑保存的个人设备别名，不代表它们当前在线。加 `--discover` 可在 `discovered` 中查看局域网广播的 `instance`、`host` 和 `port`。发现设备不等于获得授权。
- CLI 和 MCP 统一使用 `lan:别名`。`ui_devices` 只列配对和发现结果。

## 个人设备配对

首次连接需要支持 TLS 1.3 的 Python。让电脑和板子接入同一局域网，在板上从状态栏下滑，点 **Device control → Pair a computer**。在同一个终端执行以下命令，把 `BOARD_HOST` 换成发现结果中的 `host`，`DEVICE_ID` 换成屏幕上的 **4 位设备 ID**，保留开头的零。

```sh
"$UI" devices --discover
"$UI" pair desk BOARD_HOST DEVICE_ID --name 'Dev Mac'
```

核对电脑与板上的 **8 位比对码**，完全一致才在板上点 **Allow this computer**。成功后关闭管理弹窗并收起快捷面板。下次直接 `"$UI" connect lan:desk`，不必再配对。配对端口、授权撤销和连接故障见[个人设备说明](docs/personal-device.md)。

## 应用目录与黑名单

例如设备已经配对为 `my-board`，先运行第一条命令，然后把 `S` 换成本次 `session`。只读目录无须 `frame_id`，不会消耗观察帧。

```sh
"$UI" connect lan:my-board
"$UI" apps S
"$UI" disconnect S
```

`connect` 和 `apps`（MCP：`ui_list_apps`）都返回 `app_policy: "denylist"`、字符串数组 `apps` 和 `app_catalog`。目录项包含 `id`、`name`、`launchable`。从 `launchable: true` 的项取 `id` 传给 `open`。Launcher 本身用 `home` 返回。安装或移除应用后再请求一次目录即可，Launcher 网格可能稍后才刷新。

服务识别 `/usr/share/launcher/apps/<应用 ID>.json` 中的 v2 系统清单及其 `/usr/bin` 可执行文件。无效 ID、缺少程序的清单、个人目录的启动项不作为可信系统应用。目录为空或只有 Launcher 时，检查 `catalog_error` 和板上安装情况。如果仍只返回旧的四项且没有 `app_policy`，请先升级板端服务。

板端 [control.json](data/control.json) 安装到 `/etc/lilygo-use/control.json`。默认是 `{"blocked_apps":[]}`。例如只禁用终端：

```json
{"blocked_apps":["cc.lilygo.ui.Terminal"]}
```

使用完整 ID，区分大小写，无通配符。修改后在板上执行 `sudo systemctl restart lilygo-use.service` 并重新连接。被禁用的应用不出现在可用目录中，不能远程打开或读取其前台画面，桌面上仍可能看到图标。不要把 Launcher 列入黑名单，除非也要禁止操作桌面。锁屏、密码框、管理弹窗及受保护页面仍会阻断控制。

**从旧版升级**：先检查板上配置。未修改过的默认配置由 Debian 更新。若保留了自定义 `apps` / `legacy_apps`，需明确改写为 `blocked_apps`，不能把旧的允许项直接当作禁用项。旧格式或无效配置会拒绝启动，避免误放行。更新服务和 Launcher 后，已有的 TLS 配对可继续用，无需重新授权。

`observe` 返回 `control_mode`：`native` 有控件树，`coordinate` 仅提供截图和坐标操作。后者仍由 AppKit 检查前台与受保护控件。目录里的应用不一定支持观察；缺少控制接口的旧二进制需[统一重编](#统一重编应用)，不能靠修改黑名单解决。

## 逐步观察和操作

### 只截图，不改变前台

在[检查设备](#检查设备)时设置 `UI` 后，下面这段可以整段运行。把 `lan:desk` 换成已配对设备。只有这段脚本需要 `jq`。手动操作时依次运行 `"$UI" connect lan:desk`、`"$UI" observe S`、`"$UI" disconnect S`，将 `S` 换成第一步返回的 `session`。

```sh
(
  set -e
  command -v jq >/dev/null || { printf '%s\n' '需要 jq，也可按说明手动截图' >&2; exit 1; }
  conn=$("$UI" connect lan:desk) || { printf '%s\n' "$conn" >&2; exit 1; }
  session=$(printf '%s\n' "$conn" | jq -er '.session')
  trap '"$UI" disconnect "$session" >/dev/null' EXIT
  view=$("$UI" observe "$session") || { printf '%s\n' "$view" >&2; exit 1; }
  printf '%s\n' "$view" | jq '{foreground, orientation, width, height, screenshot}'
)
```

`screenshot` 是电脑上的 PNG 绝对路径，断开后仍可查看。源码版默认在仓库内自动创建 `evidence/frames/`，便携版存到 `~/.local/state/lilygo-use/frames/`。设置了 `XDG_STATE_HOME` 时，两者都用 `$XDG_STATE_HOME/lilygo-use/frames/`。Git 默认忽略整个 `evidence/` 目录。截图、控件文字和操作回执可能包含个人信息，分享前先检查。

### 读懂一次观察

`connect` 成功会返回 `status: ok`、`session`、`expires_in`、`capabilities` 和 `apps`。同一台电脑、同一用户可以跨命令复用 `session`。一块板同时只允许一个会话，空闲 120 秒后会话自动释放。

| `observe` 返回的字段 | 用途 |
| --- | --- |
| `foreground` | 当前应用 ID。桌面为 `cc.lilygo.ui.Launcher`；出现 `app_grid` 且没有 `quick_panel` 才是应用网格 |
| `frame_id` | 这次观察的标识。每次观察都会换新值，即使画面看起来没变 |
| `nodes` | 可见控件列表。按 `name`、`role` 或 `text` 找目标，读该项的完整 `ref`。`parent` 指向父控件，`bounds` 为 `[左, 上, 宽, 高]` |
| `enabled`、`tappable`、`focused` | 控件是否启用、允许点击、已获焦点。输入前检查目标文本框的 `focused` |
| `orientation`、`width`、`height` | 当前横竖屏和逻辑尺寸。坐标对应原尺寸 PNG，而不是电脑上缩放后的预览 |
| `source`、`pixel_format`、`sha256` | 采集来源（DRM 主显示平面或前台 LVGL 图层）、像素格式、PNG 摘要 |

**一帧只做一个界面动作。** `frame_id` 和 `ref` 必须来自同一份最新观察；不能把 `name`、列表下标或前一帧的 `ref` 当作本帧引用。收到 `dispatched` 表示请求已派发，下一次 `observe` 才能确认界面是否按预期改变。切换应用尚未完成时，只重复观察，不要重复点击。

### 实例：在 Maps 输入文字再退格

示例从桌面、空搜索框开始，不提交搜索。下表沿用前面的 `UI`。把 `S` 换成 `connect` 返回的 `session`。每次观察后，分别从顶层和目标控件取值。例如，打开 Maps 后的 `observe` 可能返回如下内容（示意，仅保留相关字段）：

```json
{
  "status": "ok",
  "foreground": "cc.lilygo.ui.Maps",
  "frame_id": "0123456789abcdef0123456789abcdef",
  "nodes": [
    {
      "name": "map_search_input",
      "role": "textbox",
      "ref": "0123456789abcdef0123456789abcdef.n7",
      "tappable": true,
      "focused": false
    }
  ]
}
```

这一步的 `F1` 就是顶层 `frame_id`，`R1` 是 `map_search_input` 那一项的完整 `ref`，包括 `.n7`。请使用实际返回值，不要照抄示例 ID 或自行拼接。后续 `F2`、`R2` 等同理。

| 依次执行 | 读回什么或做什么 |
| --- | --- |
| `"$UI" connect lan:desk` | 记下 `S`，确认 `apps` 含 `cc.lilygo.ui.Maps` |
| `"$UI" observe S` | 确认在桌面，取 `F0`。若在其他可控应用，先 `home S F0`，再观察并更新 `F0` |
| `"$UI" open S F0 cc.lilygo.ui.Maps` | 从桌面启动 Maps |
| `"$UI" observe S` | 确认 `foreground` 为 `cc.lilygo.ui.Maps`，搜索框为空且可点击，取 `F1`、`R1` |
| `"$UI" tap S F1 --ref R1` | 点击搜索框 |
| `"$UI" observe S` | 确认 `focused: true`，取 `F2`、`R2` |
| `"$UI" text S F2 R2 'Map'` | 在光标处输入 `Map` |
| `"$UI" observe S` | 确认 `text` 为 `Map` 且仍聚焦，取 `F3`、`R3` |
| `"$UI" backspace S F3 R3` | 退格一次 |
| `"$UI" observe S` | 确认 `text` 为 `Ma`，需要留图时记下 `screenshot`，取 `F4` |
| `"$UI" home S F4` | 返回桌面，不释放会话 |
| `"$UI" observe S` | 确认已回到 Launcher 应用网格 |
| `"$UI" disconnect S` | `disconnected: true` 表示已释放。即使中途停下，也应断开仍有效的会话 |

### 其他操作

- **打开应用**：`open S F APP_ID` 只能从桌面发起。使用 `apps S` 查到的 ID，如 `cc.lilygo.ui.Sensors`。返回 Launcher 用 `home`。
- **点坐标**：优先用 `tap S F --ref REF`；按位置点击用 `tap S F --x 120 --y 260`，两种写法不能混用。左上角为 `(0, 0)`，向右、向下为正，`0 ≤ x < width`、`0 ≤ y < height`。
- **滑动**：`swipe S F 280 480 280 160 --duration-ms 350` 表示向上滑。参数依次为起点和终点的 `x y`，两点均须在当前画面内。时长为 40 至 1500 毫秒，默认 350。示例坐标需按当前截图调整。
- **输入**：只对已聚焦的非密码文本框操作，每次文本为 1 至 1024 个 UTF-8 字节，不含换行等控制字符。以 `-` 开头的内容用 `text S F REF -- '-test'`。`backspace` 一次只退一格。

## 传输文件

文件传输只需要有效的 `session`，不需要 `frame_id`。如果刚执行过 `disconnect`，请重新连接。确认 `capabilities` 包含 `file_upload`、`file_download`。以下示例假设电脑当前目录已有 `sample.txt`，把 `S` 换成会话 ID。**两个方向都是源文件在前、目标文件在后**。

```sh
"$UI" upload S ./sample.txt /var/lib/lilygo-use/files/sample.txt
"$UI" download S /var/lib/lilygo-use/files/sample.txt ./received.txt
cmp ./sample.txt ./received.txt
"$UI" disconnect S
```

成功回执含 `status: ok`、`direction`、`local_path`、`remote_path`、`size`（字节）、`sha256` 和 `transfer_id`。两次回执的大小和摘要应一致，`cmp` 无输出且退出码为 0 表示两份本地文件内容相同。上传不会安装或运行文件。

- CLI 的电脑路径可以是相对路径，板上路径必须是绝对路径。两端父目录都要已存在。只传普通文件，板上路径不能含 `.` 或 `..` 路径段，目标文件不能是符号链接。
- 板上默认允许 `/var/lib/lilygo-use/files`、`/tmp` 和 `/var/tmp`，实际读写还受服务权限限制。测试服务若设置 `LILYGO_USE_FILE_ROOT`，只允许该目录。建议先用示例中的服务专用目录。
- 默认不覆盖同名文件。确认目标后在命令末尾添加 `--overwrite`，上传时覆盖板上文件，下载时覆盖电脑文件。`send`、`push` 等同于 `upload`，`receive`、`pull` 等同于 `download`。
- 每个会话一次只传一个文件。传输按 8 KiB 分片，两端校验 SHA-256，下载校验通过后才用临时文件原子替换目标。应用层没有固定单文件大小上限，仍受磁盘空间、文件系统和协议长度限制。断开或租约到期会清理板上未完成的传输；失败后先确认目标状态，再重新传输。

### 上传到 Gallery

在已登录、解锁的桌面上，控制服务 0.3.1 和配套 Launcher 0.1.6 会在 `connect` 或 `apps` 的 `capabilities` 返回 `pictures_upload`。如果连接时在应用内，先确认允许离开该应用，回桌面并观察，再用 `apps` 刷新。不要猜登录名，也不要让服务直接访问 `/home`。

```sh
"$UI" upload S ./LilyGo_logo.png /Pictures/LilyGo_logo.png
"$UI" observe S
"$UI" open S F cc.lilygo.ui.Gallery
"$UI" observe S
```

`/Pictures/` 是只写别名。文件名只能有一层，支持 PNG、JPEG 和 P6 PPM，检查扩展名及文件头。当前用户的 `$HOME/Pictures` 不存在时会创建；不接受符号链接、隐藏文件或子目录。默认不覆盖。锁屏、退出登录、切换应用或桌面代次变化会使未提交的传输失效。自定义 `LILYGO_USE_FILE_ROOT` 禁用此入口。图片导入单次上限 64 MiB，设备须有暂存和导入空间。普通上传目录不会自动进入相册。

成功后核对大小和摘要。`F` 取自最近一次 `observe`，再次观察 Gallery 后用当帧的缩略图 `ref` 点击，观察大图并确认文件名，最后断开。[Gallery 用户指南](https://lilygo-ui.github.io/guide/gallery.html) 说明了刷新方式和最近 24 项限制。

## 接入桌面 Agent

上面的安装器已经为 Codex 注册了独立 MCP，不要再手动添加同名服务。以下配置供其他客户端或手动调试使用。

使用 MCP 才需要 Node.js 20+。源码版在仓库根目录运行 `npm ci --prefix mcp --ignore-scripts`。用 `command -v node` 获取启动程序路径，将客户端的传输方式设为 `stdio`，唯一启动参数为 `server.mjs` 的**绝对路径**：

| 使用方式 | `server.mjs` 的位置 | 启动环境 |
| --- | --- | --- |
| 独立源码版 | 仓库内的 `mcp/server.mjs` | 只提供通用 `ui_*`，`PATH` 能找到 `python3` |
| 便携包 | `lilygo-ui-use-desktop/mcp/server.mjs` | 已含 Node 依赖；与配对时使用同一系统用户和配置目录，见[便携包配置](docs/personal-device.md#接入桌面-agent) |

重新加载后调用 `ui_devices` 检查设备。可以让 Agent 执行：「连接 `lan:desk`，列出已安装的应用，找到传感器应用后打开、截图，回到桌面后断开。」`ui_observe` 读取当前帧并附图。

### CLI 与 MCP 对照

CLI 列省略 `"$UI"`。`S` 表示 `session`，`F` 表示最新 `frame_id`，`REF` 是同一帧的控件引用。方括号表示可选项。个人配对和删除记录只在 CLI 执行。

| CLI 子命令 | MCP 工具 | MCP 参数 |
| --- | --- | --- |
| `devices [--discover]` | `ui_devices` | 可选 `discover: true` |
| `pair ALIAS HOST DEVICE_ID [--port PORT] [--name NAME]` | 仅 CLI | 见[个人设备配对](#个人设备配对) |
| `forget ALIAS` | 仅 CLI | 删除本机记录；板上撤销授权需点 **Revoke access** |
| `connect DEVICE [--fingerprint SHA256]` | `ui_connect` | `device`，如 `lan:desk`；可选 `expected_fingerprint` 额外核对 64 位小写证书摘要，不能代替配对 |
| `apps S` | `ui_list_apps` | `session`，不消耗当前帧 |
| `observe S` | `ui_observe` | `session` |
| `open S F APP_ID` | `ui_open_app` | `session`, `frame_id`, `app_id` |
| `tap S F --ref REF` 或 `tap S F --x X --y Y` | `ui_tap` | `session`, `frame_id`，再选 `ref` 或 `x` 和 `y` |
| `swipe S F X Y TO_X TO_Y [--duration-ms MS]` | `ui_swipe` | `session`, `frame_id`, `x`, `y`, `to_x`, `to_y`，可选 `duration_ms` |
| `text S F REF TEXT` 或 `backspace S F REF` | `ui_type_text` | `session`, `frame_id`, `ref`，再选 `text` 或 `backspace: true` |
| `home S F` | `ui_home` | `session`, `frame_id` |
| `upload S LOCAL REMOTE [--overwrite]` | `ui_upload_file` | `session`, `local_path`, `remote_path`，可选 `overwrite: true` |
| `download S REMOTE LOCAL [--overwrite]` | `ui_download_file` | `session`, `remote_path`, `local_path`，可选 `overwrite: true` |
| `disconnect S` | `ui_disconnect` | `session` |

MCP 传文件的两个路径都必须是绝对路径。MCP 服务正常退出时会尝试释放它创建的会话；平时仍应主动调用 `ui_disconnect`。

## 故障排查

CLI 正常执行时向标准输出写 JSON。脚本先看退出码：`0` 表示命令成功，`1` 表示操作未成功，`2` 通常表示命令行参数有误。非零时仍可能有 JSON，检查 `status`、`outcome`、`reason` 和 `action`。参数不确定时运行 `"$UI" 子命令 --help`。

| 现象或状态 | 下一步 |
| --- | --- |
| `device_not_paired`、`connection_failed` | 检查网络及[配对记录](docs/personal-device.md)。不要在聊天或日志中贴凭据 |
| `board_busy` | 设备已有会话。释放自己的旧会话或等待对方完成，不要并发连接 |
| `no_session`、`transport_unavailable` | 会话过期或连接中断。重新 `connect`，用新 `session` 观察当前界面 |
| `stale_observation` | 旧帧未派发。优先检查回执内的 `observation`，没有就重新观察。确认目标后使用新帧和新 `ref` |
| `unknown` | 操作可能已执行。先观察，必要时重连再观察；不要自动重发点击、文字或退格 |
| `foreground_transition`、`busy` | 切换尚未完成，稍后只重试 `observe`。持续出现 `endpoint_not_installed` 时检查目标应用是否接入 AppKit 控制接口 |
| `foreground_attestation_unavailable` | 缺少 Launcher 的前台程序凭据。持续出现时同步更新 Launcher 和控制服务，不放宽服务权限 |
| `unverified_foreground` | 前台身份不匹配，停止发送输入；检查系统应用清单、实际运行文件和配套版本 |
| `pictures_unavailable`、`invalid_picture` | 在已解锁桌面刷新 `apps` 确认能力；检查图片格式、扩展名及配套版本 |
| `home_required`、`app_not_authorized` | 从允许的前台应用先 `home` 并观察；无法观察时在板上手动回桌面。核对 `apps` 和应用 ID |
| `sensitive_screen` | 锁屏、管理弹窗、密码框等受保护界面禁止远程观察和输入。由持有人在板上处理后重新连接 |
| `not_focused`、`invalid_text` | 重新观察，确认文本框已聚焦，检查字节长度与控制字符。可先用短英文测试 |
| `invalid_point`、`invalid_duration` | 按最新 `width`、`height` 调整坐标，检查滑动时长是否在 40 至 1500 毫秒之间 |
| `file_exists`、`file_path_not_allowed`、`file_write_failed` | 分别检查重名、板上允许目录、写权限和剩余空间。只有确认覆盖时才用 `--overwrite` |
| `file_checksum_mismatch`、下载校验失败 | 确保源文件不再被写入，检查连接和磁盘后重新传输，不使用未验证的文件 |

## 维护者说明

### 统一重编应用

AppKit 和 LVGL 静态链接进各应用。只升级板上 `lilygo-ui-appkit-dev` 不会更新已安装的二进制。请使用带控制接口的 AppKit 重新构建并安装目标应用。配置应用的 CMake 项目时可传 `-DLilyGoUI_DIR:PATH=/绝对路径/cm0-appkit`。

使用 `cm0_app_run` 的应用通过 SDK 获取控制接口，自建事件循环的应用需实现相同接口。跨账号无法读取 `/proc/<pid>/exe` 的系统还需要同步更新 Launcher，由它在受保护的运行目录发布前台可执行文件身份；无法核验时拒绝操作。

### 代码分层

仓库按运行位置分层。

```text
device/cpp/                 板端 C++ 控制服务
agent/python/lilygo_use_agent/  Agent 端 Python 客户端
mcp/server.mjs              独立 stdio MCP，源码版和便携包共用
tests/support/              Python 测试替身，不参与板端安装包
```

板端只接受配对的 TLS 客户端。本地管理 socket 负责开启或批准配对、终止会话和撤销授权，不传输 UI 操作。测试用设备和离线图像校验不进入发行包。

### 板端服务实现

`lilygo-ui-use` 的板端 broker 使用 C++ 构建，安装包中的运行入口为
`/usr/lib/lilygo-ui-use/lilygo-use-service`。服务支持 TLS 1.3 配对、独占会话和 Launcher/AppKit 控制接口。

板端 Debian 包的两个架构共用 [lpm.toml](lpm.toml) 中的 `project.version`（`x.x.x`，每段一位数字）。CMake 通过 `lpm metadata --format cmake` 读取版本。桌面插件版本独立维护。

板端安装包是架构相关的 Debian 包，CM0 使用 arm64，K230 使用 riscv64。服务只依赖目标系统的 C++ 运行时、OpenSSL、json-c、zlib 和 systemd。

### 安装到开发板

个人板使用本地候选包时，先核对来源、架构和版本。以下以控制服务 0.3.1、Launcher 0.1.6 和使用带控制接口的 AppKit 重编的 Files、Gallery 为例，在板上的 `dist/0.3.1/` 目录中执行。更新 Launcher 会重启图形界面；若板上已有定制配置，先按[升级说明](#应用目录与黑名单)检查。

```sh
arch=$(dpkg --print-architecture)
sudo apt install --reinstall ./lilygo-ui-use_0.3.1_"$arch".deb \
  ./board-apps/"$arch"/lilygo-ui-launcher_*_"$arch".deb \
  ./board-apps/"$arch"/lilygo-ui-files_*_"$arch".deb \
  ./board-apps/"$arch"/lilygo-ui-gallery_*_"$arch".deb
systemctl is-active lilygo-use.service
```

### 构建便携桌面包

在本仓库中执行 `python3 tools/desktop_bundle.py`，需安装 Python、Node.js 和 npm，无需其他仓库。产物为 `dist/lilygo-ui-use-desktop.zip`，其中 `README.md` 来自[个人设备说明](docs/personal-device.md)。有完整 npm 缓存时可加 `--offline`。该 ZIP 不包含板端安装包。

### 通过自建 Git 插件市场分发

仓库根目录包含 `.agents/plugins/marketplace.json`，插件位于 `plugins/lilygo-ui-use/`。默认安装器注册的是持久化的本地 `lilygo` 市场。发布仓库后，也可选择由 Git 管理市场（与默认方式二选一）：先用桌面包的 `python3 install.py --client-only` 安装客户端，再用实际发布的仓库地址替换下例的 `OWNER/REPO`。

```sh
codex plugin marketplace add OWNER/REPO
codex plugin add lilygo-ui-use@lilygo
codex plugin list --marketplace lilygo --json
```

Git 市场用 `codex plugin marketplace upgrade lilygo` 刷新，再安装新版插件。插件引用用户目录下的客户端，单独添加市场不会安装运行时。修改插件内容时更新 `plugins/lilygo-ui-use/plugin.json` 的版本。自建市场不等于上架官方公共目录。

### 候选包与签名发行

签名发行需要在本仓库旁另行准备 `packages/` 仓库，提供 `scripts/` 下的 APT 工具和 `requirements.txt`。仅构建桌面 ZIP 不需要它。

在干净的 `dist/` 目录下放置 `arm64` 和 `riscv64` 的控制服务安装包及桌面 ZIP。在 `dist/board-apps/<架构>/` 中放置 Launcher 和选定的应用包。签名前核对目录内所有制品，避免混入不相关或旧版本的包。`tools/release.py` 核对包名、版本、架构和 SHA-256，签名后用独立提供的公钥环验证 `InRelease`。

```sh
python3 -m pip install -r ../packages/requirements.txt
python3 tools/release.py dist/*.deb dist/board-apps/*/*.deb \
  --signing-key SIGNER_FINGERPRINT --trusted-keyring TRUSTED_PUBLIC_KEYRING --output NEW_RELEASE_DIR
```

### 本地验证

在仓库根目录运行以下命令。桌面测试用 `openssl` 命令生成临时证书，在本机回环地址启动模拟设备，不需要开发板或已有配对记录。先安装 MCP 依赖，桌面包测试会离线复用 npm 缓存。

```sh
npm ci --prefix mcp --ignore-scripts
npm test --prefix mcp
python3 tests/test_desktop.py -v
python3 tests/test_file_transfer.py -v
```

在真机上验证时，先[配对设备](#个人设备配对)，再按[截图示例](#只截图不改变前台)检查前台应用和画面。断开后可重新连接，确认会话已释放。

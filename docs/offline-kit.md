# LILYGO UI 离线开发候选包

本包用于**已有 LILYGO UI 基础系统和系统依赖**的开发板，不是整机系统镜像。外层 ZIP 包含两套板端 Debian 包、签名清单、APT 索引，以及单独的 `lilygo-ui-use-desktop.zip`。只拿到桌面 ZIP 的用户不能用它安装板端服务。

| 在哪里 | 需要什么 | 做什么 |
| --- | --- | --- |
| 电脑 | `gpgv`、SHA-256 校验工具、独立取得的可信公钥环 | 解压外层包，先核对签名和文件摘要 |
| 个人板 | CM0 对应 `arm64`，K230 对应 `riscv64` | 安装控制服务、Launcher 和目标应用，验证服务 |
| 电脑 | macOS 或 Linux，支持 TLS 1.3 的 Python 3.9+；使用 MCP 才需要 Node.js 20+ | 解压桌面 ZIP，配对并获取第一张截图 |

## 校验文件

向提供本次开发包的维护者独立取得 `offline-dev-public.gpg` 和对应的完整签名指纹。核对公钥指纹后，把下例中的路径替换为该公钥环的绝对路径。使用新目录解压，进入 `lilygo-ui-use-offline/`，在运行任何包内程序前逐条执行：

```sh
TRUSTED_KEYRING=/path/to/offline-dev-public.gpg
gpgv --keyring "$TRUSTED_KEYRING" SHA256SUMS.asc SHA256SUMS
gpgv --keyring "$TRUSTED_KEYRING" apt/dists/stable/InRelease
sha256sum -c SHA256SUMS
```

macOS 可将最后一行换成 `shasum -a 256 -c SHA256SUMS`。两次验签都要成功，清单中的每个文件都应显示 `OK`。**签名不符、缺文件或摘要不一致时停止安装**，重新获取对应版本的包和可信公钥环。本包用开发签名，不代表正式 APT 渠道已发布。

## 开发板

以下步骤适用于个人开发板。把已验证的整个 `lilygo-ui-use-offline/` 目录复制到板上，进入该目录，再次核对清单和架构。确认校验成功，且输出是 `arm64` 或 `riscv64` 再继续：

```sh
sha256sum -c SHA256SUMS
dpkg --print-architecture
```

先保存工作并结束远程会话。离线包必须包含控制服务和 Launcher，其他应用以本次签名清单为准。先列出对应架构的包，确认没有清单外的文件，再按需安装。更新 Launcher 会重启图形界面。离线环境如缺少系统依赖，先补齐依赖，不要强制跳过检查。

```sh
arch=$(dpkg --print-architecture)
ls ./apt/pool/main/l/*/*_"$arch".deb
sudo apt install --reinstall \
  ./apt/pool/main/l/lilygo-ui-use/*_"$arch".deb \
  ./apt/pool/main/l/lilygo-ui-launcher/*_"$arch".deb
```

要验证相册导入，请使用控制服务 0.3.1、Launcher 0.1.6 和以带控制接口的 AppKit 重编的 Gallery、Files。应用静态链接 SDK，即使版本号相同也需要重新安装对应构建。确认两项都在已验签的清单内后，再执行 `sudo apt install --reinstall ./apt/pool/main/l/lilygo-ui-gallery/*_"$arch".deb ./apt/pool/main/l/lilygo-ui-files/*_"$arch".deb`。不要安装未通过校验的额外文件。

在板上运行 `systemctl is-active lilygo-use.service`，应输出 `active`。若未启动，用 `systemctl status lilygo-use.service --no-pager` 检查服务。确认桌面顶部下滑后能看到 **Device control**。包名是 `lilygo-ui-use`，服务名仍为 `lilygo-use.service`。

升级到 0.3.0 时请同步更新 Launcher。若保留了自定义的旧配置，需把 `/etc/lilygo-use/control.json` 迁移到 `blocked_apps` 格式后重启服务。`{"blocked_apps":[]}` 放行全部系统应用，原来的 `apps` 是允许项，不能直接复制为禁用项。配套应用只是示例，其他应用使用同一 AppKit 控制接口。

## 开发电脑

回到电脑上已校验的 `lilygo-ui-use-offline/` 目录。让板子和电脑接入同一局域网，在板上点 **Device control → Pair a computer**，然后在电脑执行：

```sh
unzip lilygo-ui-use-desktop.zip
cd lilygo-ui-use-desktop
./lilygo-ui-use devices --discover
```

按[个人设备说明](personal-device.md)完成配对、截图并断开。桌面 ZIP 内的 `README.md` 也包含操作步骤和 MCP 配置。桌面包已包含 Node 依赖，无需在线安装 npm 包。

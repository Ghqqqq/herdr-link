# Herdr Link 3.0 本机更新

先更新 Mac。原来的 iPhone 1.2 仍能连接 Mac 3.0，可以先用旧版试一次，再给手机更新。整个过程由你手动启动。没有登录项、后台续签、上传或公证。

## Mac

在 Mac 的「终端」打开项目。建议使用独立的终端窗口，便于首页异常时回滚。请先保存手机草稿、断开远控，保持 Herdr 和菜单栏的 Herdr Link 运行。

```zsh
cd ~/Documents/herdr-link
release/install-mac.zsh --check
```

检查只读取应用、签名、配置、授权与本机主机报告。它不会向正在使用的 Herdr 发请求。检查会显示选中的构建时间。若现有构建仍带旧首页，它会提示无法安装，并按当前源码预览配置改动。此时请先按下方「重新构建」操作。

确认版本和备份位置后执行以下命令。更新会让菜单栏服务短暂离线。

```zsh
release/install-mac.zsh --apply
```

- 备份目录是 `~/.config/herdr/backups/<时间>-v3/`。请留好终端打印的目录名。这里保存完整的原应用、原 `desk/`、原 `config.toml`、交换过来的原件、恢复记录与 `install.log`。日志只写步骤和检查结果。备份可能含个人设置，请留在本机。
- 安装器请求菜单正常退出，等待主机释放锁，再用 macOS 的原子交换替换 `~/Applications/Herdr Link.app`，启动新菜单。应用内的 `Contents/Resources/Phone/` 供原手机和 Safari 使用，`Bridge/` 供新版使用。
- 首页在 `~/.config/herdr/desk/`，包含 `bridge/` 和 `assets/scene.json`。保留原来的 `AccountBridge`、许可文件、`.zshenv` 和两个锁文件。新版首页的工作进程自行管理独立的 `~/.config/herdr/desk-state/`。
- 安装器只为缺少的首页操作追加快捷键，并检查主题颜色、状态标记、分屏边线和两组侧栏行。只有仍与之前某一版一致、能准确定位的值才会更新（各版的值在 `config-v2.toml` 和 `config-v3.toml`）。以前没有的项只补进没有改过配色的配置。每组侧栏行作为一项处理，如有自定义、无法逐行匹配或重新排版无法识别，整组保留。注释、原有顺序和换行符不变。只读检查会列出更新和保留的项数。
- 配置无需改动时不会交换配置文件。随后执行 `herdr server reload-config`。这会让同一台服务器重新读取当前配置，包括你之前保存的其他修改。回滚时原配置文件会完整换回。
- 只在安装时检查首页标志、前台进程和分屏。先在后台验证新首页的内容，等待桥接进程就绪和连接提示消失，再关闭已核对的旧首页。原来没有首页就新建。无法认定为独立首页时停止。不会重启 Herdr 或 Ghostty，也不会向普通窗格或 Claude 会话输入内容。
- 主机须报告 3.0、Running、原授权已生效、网页入口和 Herdr 可用。安装器还会检查应用内的桥接进程能返回欢迎消息、收件箱和心跳，复核首页画面及私网文件。出现故障时会尝试自动回滚并报告结果。

### 回到原版本

如果电脑断电、安装进程中断，或之后想恢复旧版，请找到本次备份目录。将下面命令的占位部分换成终端打印的实际目录名，也可把备份文件夹拖到 `--rollback` 后面。

```zsh
cd ~/Documents/herdr-link
release/install-mac.zsh --rollback "$HOME/.config/herdr/backups/<时间>-v3"
```

要一次回到 3.0 之前的版本，在 Finder 双击本目录的 **back-to-2.3.command**。它从新到旧依次回滚每次安装。加 `--list` 只显示会用到的备份。

每次安装都有单独备份。多次安装按时间从新到旧逐次回滚。交换记录能判断中断前已完成哪些步骤，重复回滚同一份已恢复的备份不会再次交换。请保留整个目录，包括 `swap/`。如果其他工具已替换目标文件，或原服务不能启动，请检查该目录中的日志和终端提示，避免覆盖后续安装。旧 Mac 2.3 只支持原手机协议，建议先将手机恢复到 1.2。

### 私网文件

安装器只读取 `~/.config/herdr/iphone-net/`，不会复制到备份，也不会回写任何内容。安装前后用 SHA-256 核对稳定文件，包括 `access.json`、`tailscaled.state`、SSH 密钥、`running.lock` 和已有的 `ledger.key`。只有以下运行时文件不计入哈希。

- 主机状态 `status.json` 和写入状态时的临时文件 `.tmp-<数字>`
- 滚动日志 `tailscaled.log1.txt`、`tailscaled.log2.txt` 及 `profile-data/*/netmap-cache/` 内的网络缓存
- 手机动作账本 `ledger.db` 和 SQLite 临时日志 `ledger.db-journal`

主机和 Tailscale 本身仍管理这些目录。若检测到授权或身份文件改变，安装器会回滚应用并提示核对，绝不会用旧文件覆盖新身份或恢复已撤销的权限。

## iPhone

1. 在原 Mac 上保持 Xcode 登录原来的免费个人团队。用数据线只连接上次使用的 iPhone，解锁、保持亮屏。保存草稿并从多任务界面完全退出 Herdr Link。
2. 在 Finder 双击本目录的 **install-iphone.command**。等待显示手机上的 **3.0.0（构建 5）正在运行**，再拔线。若提示信任，请只核对本人账户。开发者模式在「设置 → 隐私与安全性 → 开发者模式」中。
3. 打开 Tailscale 后连接原来的 Mac。安装使用原标识 `local.herdr.handheld` 覆盖更新，不做卸载。工具核对原配对记录、团队、描述文件、签名、已装版本和启动进程，源码变化或缓存过期时重新构建。

首次升级前会核对本机留存的 1.2.0（构建 3）签名包。构建或签名失败时不会开始覆盖。安装或启动异常会重新查询手机，若新版已装上，会尝试重新安装并启动原签名包。拔线、锁屏、签名失效或 iOS 拒绝安装都可能使回退无法确认。请按提示检查实际版本，切勿卸载。覆盖安装不会替你备份手机数据。

如需主动回到 1.2.0，请在原签名仍有效时连接同一台手机、退出应用后执行以下命令。

```zsh
cd ~/Documents/herdr-link
release/install-iphone.command --rollback
```

个人团队的开发描述文件通常有效 **7 天**，从签发时起算。Apple 可能复用已有文件，请以脚本显示的实际到期时间为准。需要续签 3.0 时，重复双击安装入口。如果 Apple 暂时沿用旧有效期，到期后再试。工具依赖原 Mac 的 `~/Documents/Codex/2026-12-26/he/work/ios-install/` 配对摘要、个人工程与旧版签名包。不会修改这些文件或自动选择新手机。

## 重新构建与验证

需要本机 Xcode、Homebrew Python 3.14 或以上、XcodeGen、Herdr，以及仓库的 `.toolchain/go/bin/go`。从项目根目录执行。

```zsh
release/build-mac.zsh
release/install-mac.zsh --check
```

构建自动运行 Go、桥接、首页、旧手机输入、账号切换模拟测试与本目录的回归测试。成功后才构建并临时签名，在项目隔离的 `.lab/x/herdr/herdr.sock` 上检查应用内桥接。该隔离服务必须已经运行。构建不会回退到日常 Herdr。成品在 `release/out/<时间>/`，仅通过检查且有 `ready.json` 的构建供安装。

单独验证首页时可运行 `release/build-mac.zsh --desk-only`。它在 `.lab/tmp/` 下打包首页、桥接与场景，检查五种窗口尺寸下的绘制结果，不生成或替换最终应用。

以下命令仅用已有的开发描述文件生成 iPhone 签名包。它不会查询设备、请求注册手机或安装。签名产物在 `release/out/iphone/`，包含私有描述文件，请勿分发。

```zsh
release/sign-iphone.py --generic
```

只验证发布脚本时可运行以下命令。测试在 `.lab/tmp/` 下生成独立目录并保留。Mac 测试通过 `HERDR_TEST_ROOT` 使用带有 `.herdr-release-test` 标志的假环境、假菜单及假服务，还会启动一个独立的临时 Herdr 验证首页切换。手机测试使用模拟响应，不访问真机。

```zsh
/opt/homebrew/bin/python3 -I -B -m unittest discover -s release/tests -v
```

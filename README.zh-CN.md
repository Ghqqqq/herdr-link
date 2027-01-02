<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/herdr-link-banner-dark.svg">
  <img src="docs/assets/herdr-link-banner-light.svg" alt="Herdr Link：小狗、绵羊和猫头鹰沿着牧场的栅栏，从终端走到手机" width="100%">
</picture>

**Claude Code、Codex 和 Antigravity 都在一个终端里，也都在你的 iPhone 上。**
Herdr Link 给 [Herdr](https://herdr.dev)（给 agent 用的终端复用器）加了一个首页，再通过你自己的 Tailscale 网络连到原生 iPhone App。手机上看到的是对话，不是缩小的终端：点一下就能批准或回答，随时开新任务，也看得到哪个助手派出了谁。它直接和 Codex、Claude Code、Antigravity 打交道，中间没有服务器。

<a href="#手机上">手机上</a> &nbsp;·&nbsp; <a href="#mac-上">Mac 上</a> &nbsp;·&nbsp; <a href="#一家人">一家人</a> &nbsp;·&nbsp; <a href="#怎么连起来的">怎么连起来的</a> &nbsp;·&nbsp; <a href="#试一试">试一试</a> &nbsp;·&nbsp; <a href="README.md">English</a>

### 从这里开始

界面是中文。免费 Apple 签名通常每 7 天要续一次。新任务默认「完全放行」，Codex 还会关闭沙盒。想沿用 Mac 的权限设置，选「每次询问」。

- **离线演示** · [运行模拟器](#试一试)，点「先看演示」，打开一段对话。不用连接 Mac。
- **第一台 Mac** · 在项目根目录运行 `release/check_mac.zsh`，再[构建并安装](#试一试)。在 Herdr 按 Ctrl+B 再按回车，打开首页的「手机」，允许这台手机。
- **第二台 Mac** · 在那台 Mac 上重复检查和安装，登录同一个 Tailscale 账号。手机上选「设置 → 添加一台 Mac」，粘贴那台 Mac 的地址，点「添加」，取个名字，点「好」。
- **更新** · 构建时手机照常用，[安装时只暂停这台 Mac](#试一试)。在原签名 Mac 上运行 `release/sign-iphone.py --when-near`，[等手机连上 Wi-Fi 再更新](release/README.md#iphone)。

## 手机上

<table>
<tr>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-inbox-dark.png">
  <img src="docs/assets/phone-inbox-light.png" alt="收件箱：天空变成黄昏表示有事等你，卡片上能看到命令、改动和拒绝、批准按钮" width="100%">
</picture>
</td>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-session-dark.png">
  <img src="docs/assets/phone-session-light.png" alt="一个助手会话，显示成消息，工具折叠成一行" width="100%">
</picture>
</td>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-crew-dark.png">
  <img src="docs/assets/phone-crew-light.png" alt="一个会话派出的 worker，每个都是对应助手的小动物" width="100%">
</picture>
</td>
</tr>
<tr>
<td valign="top"><b>等你的排在最前。</b>在卡片上直接批准、拒绝或回答。有人在等你时，天空会变成黄昏。</td>
<td valign="top"><b>是对话，不是屏幕。</b>消息、折叠的工具、改动和图片来自 Mac 上的记录，提问和实时状态来自助手本身。真正的终端点一下就到。</td>
<td valign="top"><b>谁在替谁干活。</b>三家派出的 worker 都看得到：被交代了什么，交回了什么。</td>
</tr>
</table>

还有：三家的新任务和旧对话、`/` 命令和插件技能、模型和思考深度、文件和照片、Mac 上运行的网页，以及完整的终端。有活在跑时，切到别的 App 也一直连着，有人等你会弹出通知，短问题长按通知就能回答，中间同样没有服务器。几台 Mac 可以同时连着，会话排在同一个首页，每条都写着来自哪台。配对后可以用 App 内置的 Tailscale 连接。离线演示用的是示例数据，打开 Mac 上的网页要先连上 Mac。

## Mac 上

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mac-home-dark.png">
  <img src="docs/assets/mac-home-light.png" alt="终端里的首页：两个会话需要你，三个在运行，下面是站在夕阳前的小动物" width="100%">
</picture>

首页是 Herdr 里的一页。它列出等你的、在跑的和做完的，在对的文件夹里打开助手，显示每周额度，也管手机连接。背后的牧场是 Ghostty 的壁纸，有夜、黄昏和清晨。手机的页面后面也是同一张：在哪边换都行，也可以用自己的图。

| 在任一助手窗格里 | 操作 |
| --- | --- |
| `Ctrl+B` 后按 `Shift+O` | 用 Mac 默认程序打开这里显示的文件，Codex 预览不了也能打开。 |
| `Ctrl+B` 后按 `Y` | 拷贝文件的完整路径。 |

## 一家人

每个助手是一只小动物，到哪都一样：小狗是 Claude，绵羊是 Codex，猫头鹰是 Gemini。干活时走路，要你回答时坐下来看着你，做完就趴下。三个插件让每一家都能派出另外两家，Herdr Link 把这些全部显示出来。

<table>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/claude.svg" width="48" alt="小狗"></td>
<td><b><a href="https://github.com/Ghqqqq/fugato">Fugato</a></b><br>Claude Code 牵头，派出 Codex 和 Gemini。</td>
</tr>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/agy.svg" width="48" alt="猫头鹰"></td>
<td><b><a href="https://github.com/Ghqqqq/anti-fugato">Anti-Fugato</a></b><br>Antigravity 牵头，派出 Codex 和 Claude。</td>
</tr>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/codex.svg" width="48" alt="绵羊"></td>
<td><b><a href="https://github.com/Ghqqqq/codex-fugato">Codex Fugato</a></b><br>Codex 牵头，派出 Claude 和 Gemini。</td>
</tr>
</table>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mac-live-dark.png">
  <img src="docs/assets/mac-live-light.png" alt="Codex 对话旁边的 Fugato Live：三个 worker 和它们的小动物，其中一个在提问，下面是选中的那个的对话" width="100%">
</picture>

**Fugato Live** 就开在终端里的对话旁边，三家助手都有：谁在做什么、谁在等、选中的那个说了什么跑了什么。
按 `Ctrl+B F` 打开和关闭。在 Codex 和 Antigravity 旁边，第一个 worker 开工时它会自己打开。

所有的小动物都画在一个文件里：[`assets/scene.json`](assets/scene.json)。

## 怎么连起来的

```mermaid
flowchart LR
  phone["iPhone App<br/>SwiftUI"] -- "Tailscale，单人单机" --> host["主机<br/>Go, tsnet"]
  home["终端首页<br/>Python"] --> bridge
  host --> bridge["桥接<br/>Python"]
  bridge -- "模块 socket" --> claude["Claude Code"]
  bridge -- "app-server" --> codex["Codex"]
  bridge -- "本机服务" --> agy["Antigravity"]
  bridge -. "终端兜底" .-> herdr["Herdr"]
  herdr -.-> claude & codex & agy
  claude -- "Fugato" --> workers(("workers"))
  codex -- "Codex Fugato" --> workers
  agy -- "Anti-Fugato" --> workers
```

| 文件夹 | 是什么 |
| --- | --- |
| [`ios/`](ios/README.md) | iPhone、iPhone Duo 和 iPad 的 App，SwiftUI，iOS 17 起 |
| `mac/phone/` | 主机：菜单栏小程序，自带 Tailscale 节点 |
| `mac/bridge/` | 桥接：直连三家助手、读取记录，并以 Herdr 兜底 |
| `mac/desktop/` | 首页、壁纸和图标 |
| `mac/desk/` | 给旧版手机 App 和 Safari 用的页面 |
| [`docs/protocol-v2.md`](docs/protocol-v2.md) | 手机、主机和桥接之间的协议 |
| [`docs/ui-map.md`](docs/ui-map.md) | App 怎么分工，测试教会了我们什么 |
| [`release/`](release/README.md) | 构建、安装和回滚 |

**数据留在你自己手里。** 主机只接受一个主人的一部手机（它的 Tailscale App，或 Herdr Link 自己的节点），每次连接都用 Tailscale 核对身份，不在局域网或公网开端口。对话直接读助手本来就存在 Mac 上的文件，其余都走本机的 socket 和 `127.0.0.1`。拿到已配对手机的人就能在 Mac 上执行命令，手机丢了请马上在首页撤销授权。

### 怎么连到助手

发消息、回答、批准和停止都直接交给助手本身，通常不到十分之一秒。Mac 上的弹窗照样开着，输入框里没发的草稿也原样留着。助手没有提供接口的部分，就读终端画面，核对一遍再输入。

| | 通过什么 | 仍走终端 | 自己手动开的会话 |
|---|---|---|---|
| Codex | 每个窗口自带一个 app-server | 第一条消息、计划批准、`/` 命令 | Codex 用共享服务时可以接上 |
| Claude Code | 一个小模块，2.1.354 起 | 文件、计划批准、`/` 命令 | 把 `mac/bridge/claude-link` 拷到 `~/.claude/skills/herdr-link`，一次就好 |
| Antigravity | 它自己的本机服务 | 第一条消息、模型和强度、`/` 命令 | 什么都不用做 |

## 试一试

离线演示需要 Xcode 和 iOS 17 或更新的模拟器运行时。

```sh
git clone https://github.com/Ghqqqq/herdr-link.git
cd herdr-link
open ios/HerdrLink.xcodeproj
```

选 HerdrLink 和模拟器，运行后点「先看演示」。

在项目根目录运行 `release/check_mac.zsh`，只读检查会列出缺少的工具和安装命令。Mac 端用 Apple 芯片、macOS 14 或以上。先打开一次 Xcode，选好命令行工具。在 `/opt/homebrew/bin` 装好 Herdr 0.9.5 和 Python 3.14 或以上（`brew install python`）。把 Go 1.27.5 的 darwin-arm64 压缩包解到 `.toolchain/`，用 `.toolchain/go/bin/go version` 核对。Ghostty 1.2 以上可选。

在 Herdr 打开一个工作区，用 zsh 登录 shell，登录要用的助手。更新时，除非已关闭接入，请保持菜单栏应用运行。构建期间手机可以一直连着。在独立的终端窗口里，从项目根目录运行

```sh
release/build-mac.zsh
```

构建会先跑 Mac 端测试。更新另一台 Mac 时，构建可以加 `--quick` 跳过测试。构建成功后，若已开启接入，只在**要更新的 Mac** 菜单栏选「暂停接入」。其他 Mac 照常连接。「忘记这台 Mac」会删除手机上这台 Mac 的草稿和未送出的消息。

安装和回滚都会重开 Mac 首页。先另存没发出的回复、清空草稿，完成前别再在首页输入。旧版首页无法检查草稿，会请你确认。可先用 `release/install-mac.zsh --check` 预览，再安装。

```sh
release/install-mac.zsh --apply
```

若刚才为更新暂停了接入，装好后选「继续接入」。选过「关闭接入」或「退出」后，登录不会重开接入。需要时手动打开 Herdr Link，或在 Herdr 首页「手机」选「打开接入」。更新时会话不会中断，重新打开后才用上新功能。请留好[回滚用的备份](release/README.md)。

装到 iPhone 时，在 Xcode 里选自己的个人团队。免费描述文件通常从签发起有效 7 天。在 Mac 菜单栏和手机的 Tailscale App 里登录同一个账号。打开 Herdr 首页的「手机」，允许这台手机，再把 Mac 的 Tailscale IP 地址填进 Herdr Link。内置连接的做法见 [iPhone 说明](ios/README.md)。

### Mac 上的文件夹权限

从 Ghostty 启动 Herdr 后，如果重开 Ghostty，macOS 可能会为每个助手反复询问文件夹访问权限。Herdr Link 启动时会检查 Herdr 服务。如果服务还没运行，会尝试启动它，让 macOS 把这些访问请求归到 `herdr`。已有的服务和窗口会保持原样。

这项设置可选。**开启「完全磁盘访问权限」后，Herdr 里的每个助手都能读取磁盘上的所有文件，包括邮件和信息。** 如果你愿意，在 Mac 菜单栏点 Herdr Link →「文件夹权限…」，把访达中选中的 `Herdr Link` 和 `herdr` 都拖到系统设置里的列表，打开开关。手机要打开某个文件夹或以前的对话时，先去读它的是 Herdr Link。手机上提示「Mac 的屏幕上可能在等人点「允许」」，说的就是这一步。

Herdr Link 的权限在退出并重新打开它后生效，正在跑的会话不受影响。如果这台 Mac 上没有固定的签名证书，每次更新后都要重新打开一次。运行 `release/build-mac.zsh --certificate` 可以建一张，不需要 Xcode 或 Apple 账号，见[发布说明](release/README.md#重新构建与验证)。`herdr` 的权限在下次启动 Herdr 服务时生效。「登录时打开」不能保证 Herdr Link 比终端先启动。想让它启动服务，先打开 Herdr Link，等菜单显示「Herdr 已由 Herdr Link 启动」再打开终端。若显示「Herdr 原本就在运行」，这次会沿用原服务。只重开终端不会重启服务。Homebrew 更新 Herdr 后，程序路径会变，需要重新添加新版 `herdr`。

### 接下来

- 英文界面。
- 不用 Xcode 就能装的 iPhone 版本。

## 许可

Apache-2.0，见 [LICENSE](LICENSE)，用到的第三方内容见 [NOTICE](NOTICE)。Herdr、Ghostty、Tailscale、Claude、Codex 和 Antigravity 属于各自的作者。

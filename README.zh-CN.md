<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/herdr-link-banner-dark.svg">
  <img src="docs/assets/herdr-link-banner-light.svg" alt="Herdr Link：小狗、绵羊和猫头鹰沿着牧场的栅栏，从终端走到手机" width="100%">
</picture>

**Claude Code、Codex 和 Antigravity 都在一个终端里，也都在你的 iPhone 上。**
Herdr Link 给 [Herdr](https://herdr.dev)（给 agent 用的终端复用器）加了一个首页，再通过你自己的 Tailscale 网络连到原生 iPhone App。手机上看到的是对话，不是缩小的终端：点一下就能批准或回答，随时开新任务，也看得到哪个助手派出了谁。中间没有服务器。

<a href="#手机上">手机上</a> &nbsp;·&nbsp; <a href="#mac-上">Mac 上</a> &nbsp;·&nbsp; <a href="#一家人">一家人</a> &nbsp;·&nbsp; <a href="#怎么连起来的">怎么连起来的</a> &nbsp;·&nbsp; <a href="#试一试">试一试</a> &nbsp;·&nbsp; <a href="README.md">English</a>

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
<td valign="top"><b>是对话，不是屏幕。</b>消息、折叠的工具、改动和图片都来自 Mac 上的记录。真正的终端点一下就到。</td>
<td valign="top"><b>谁在替谁干活。</b>三家派出的 worker 都看得到：被交代了什么，交回了什么。</td>
</tr>
</table>

还有：三家的新任务和旧对话、`/` 命令和插件技能、模型和思考深度、文件和照片、Mac 上运行的网页，以及完整的终端。有活在跑时，切到别的 App 也一直连着，有人等你会弹出通知，中间同样没有服务器。几台 Mac 可以同时连着，会话排在同一个首页，每条都写着来自哪台。App 自己就能接入 Tailscale 网络，不用另开 VPN。没有 Mac 也能用离线演示体验全部界面。

## Mac 上

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mac-home-dark.png">
  <img src="docs/assets/mac-home-light.png" alt="终端里的首页：两个会话需要你，三个在运行，下面是站在夕阳前的小动物" width="100%">
</picture>

首页是 Herdr 里的一页。它列出等你的、在跑的和做完的，在对的文件夹里打开助手，显示每周额度，也管手机连接。背后的牧场是 Ghostty 的壁纸，有夜、黄昏和清晨。手机的页面后面也是同一张：在哪边换都行，也可以用自己的图。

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
  phone["iPhone app<br/>SwiftUI"] -- "Tailscale, one owner, one device" --> host["Host<br/>Go, tsnet"]
  home["Home in the terminal<br/>Python"] --> bridge
  host --> bridge["Bridge<br/>Python"]
  bridge -- "socket" --> herdr["Herdr"]
  herdr --> claude["Claude Code"]
  herdr --> codex["Codex"]
  herdr --> agy["Antigravity"]
  bridge -. "reads transcripts and worker records" .-> claude & codex & agy
  claude -- "Fugato" --> workers(("workers"))
  codex -- "Codex Fugato" --> workers
  agy -- "Anti-Fugato" --> workers
```

| 文件夹 | 是什么 |
| --- | --- |
| [`ios/`](ios/README.md) | iPhone、iPhone Duo 和 iPad 的 App，SwiftUI，iOS 17 起 |
| `mac/phone/` | 主机：菜单栏小程序，自带 Tailscale 节点 |
| `mac/bridge/` | 桥接：把 Herdr、对话记录和 worker 记录变成同一套协议 |
| `mac/desktop/` | 首页、壁纸和图标 |
| `mac/desk/` | 给旧版手机 App 和 Safari 用的页面 |
| [`docs/protocol-v2.md`](docs/protocol-v2.md) | 手机、主机和桥接之间的协议 |
| [`docs/ui-map.md`](docs/ui-map.md) | App 怎么分工，测试教会了我们什么 |
| [`release/`](release/README.md) | 构建、安装和回滚 |

**数据留在你自己手里。** 主机只接受一个主人的一部手机（它的 Tailscale App，或 Herdr Link 自己的节点），每次连接都用 Tailscale 核对身份，不在局域网或公网开端口。对话直接读助手本来就存在 Mac 上的文件。拿到已配对手机的人就能在 Mac 上执行命令，手机丢了请马上在首页撤销授权。

## 试一试

离线演示只需要 Xcode（用 27.3 测试过）：

```sh
git clone https://github.com/Ghqqqq/herdr-link.git
open herdr-link/ios/HerdrLink.xcodeproj      # 选 HerdrLink 和任意模拟器，打开后点“体验离线演示”
```

构建 Mac 端需要 Apple 芯片的 Mac、Herdr 0.9.5、Homebrew 的 Python 3.14、Xcode、XcodeGen，以及放在 `.toolchain/go` 的 Go 1.27.5，推荐 Ghostty 1.2 以上。构建前会先跑完主机、桥接和首页的全部测试：

```sh
release/build-mac.zsh
release/install-mac.zsh --check
release/install-mac.zsh --apply
```

更新另一台 Mac 时，构建可以加 `--quick`，跳过测试，只要一两分钟。

装到 iPhone 时，想要内置连接就先运行一次 `ios/NodeBridge/build.sh`，再在 Xcode 里选自己的开发团队。免费的 Apple 账号每次只能用 7 天，到期要重装。

### 接下来

- 从零安装的向导。目前 `install-mac.zsh` 更新的是已经配对过的 Herdr Link，构建时会用到 `.lab/` 里单独的 Herdr。
- 英文界面。
- 不用 Xcode 就能装的 iPhone 版本。

## 许可

Apache-2.0，见 [LICENSE](LICENSE)，用到的第三方内容见 [NOTICE](NOTICE)。Herdr、Ghostty、Tailscale、Claude、Codex 和 Antigravity 属于各自的作者。

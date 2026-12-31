<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/herdr-link-banner-dark.svg">
  <img src="docs/assets/herdr-link-banner-light.svg" alt="Herdr Link: a dog, a sheep and an owl walk along the rails of a pasture fence from a terminal to a phone" width="100%">
</picture>

**Claude Code, Codex and Antigravity in one terminal, and all of them on your iPhone.**
Herdr Link puts a home page into [Herdr](https://herdr.dev), the terminal
multiplexer for agents, and connects it to a native iPhone app over your own
Tailscale network. You read conversations instead of a tiny terminal, answer
questions and approvals with a tap, start new work, and see which assistant sent
out which worker. It talks to Codex, Claude Code and Antigravity themselves, and
there is no server in between.

<a href="#on-the-phone">On the phone</a> &nbsp;·&nbsp; <a href="#on-the-mac">On the Mac</a> &nbsp;·&nbsp; <a href="#the-family">The family</a> &nbsp;·&nbsp; <a href="#how-it-fits-together">How it fits together</a> &nbsp;·&nbsp; <a href="#try-it">Try it</a> &nbsp;·&nbsp; <a href="README.zh-CN.md">中文</a>

### Start here

The interface is in Chinese. A free Apple signature usually needs renewing every seven days.
New tasks default to 完全放行 (full access, including disabling the Codex sandbox). Choose 每次询问 to use the Mac’s approval settings.

- **Offline demo** · [Run the simulator](#try-it), tap 先看演示 and open a conversation. No Mac connection is needed.
- **First Mac** · Run `release/check_mac.zsh` from the repository root, then [build and install](#try-it). In Herdr press Ctrl+B, then Enter for Home. Open 手机 and allow your phone.
- **Second Mac** · Repeat the check and setup there with the same Tailscale account. On the phone choose 设置 → 添加一台 Mac, paste that Mac’s address, tap 添加, give it a name and tap 好.
- **Update** · Keep using the phone during the Mac build. [Pause only the Mac being installed](#try-it). On the original signing Mac, [wait for the iPhone over Wi-Fi](release/README.md#iphone) with `release/sign-iphone.py --when-near`.

## On the phone

<table>
<tr>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-inbox-dark.png">
  <img src="docs/assets/phone-inbox-light.png" alt="The inbox: the sky says that something waits, and a card shows a command, its change and the buttons to refuse or approve" width="100%">
</picture>
</td>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-session-dark.png">
  <img src="docs/assets/phone-session-light.png" alt="A conversation with an assistant as messages, tools folded into single lines" width="100%">
</picture>
</td>
<td width="33%">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/phone-crew-dark.png">
  <img src="docs/assets/phone-crew-light.png" alt="The workers of a session, each as the animal of its assistant" width="100%">
</picture>
</td>
</tr>
<tr>
<td valign="top"><b>What needs you comes first.</b> Approve, refuse or answer on the card. The sky turns to sunset when somebody waits.</td>
<td valign="top"><b>Conversations, not a screen.</b> Messages, folded tools, diffs and pictures come from the record on the Mac, questions and live state from the assistant itself. The real terminal is one tap away.</td>
<td valign="top"><b>Who works for whom.</b> Workers of all three assistants, what they were asked and what they brought back.</td>
</tr>
</table>

Also: new tasks and old conversations of all three, `/` commands and plugin
skills, model and effort, files and photos, pages that run on the Mac, and a full
terminal. While something runs the app stays connected behind other apps and says
when somebody waits for you, again without a server in the middle. Several Macs can
be connected at once: their sessions stand in one list, and each says where it runs.
After pairing, the app can use its own Tailscale node. The offline demo uses
sample data. Opening pages hosted on a Mac needs a connection to it.

## On the Mac

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mac-home-dark.png">
  <img src="docs/assets/mac-home-light.png" alt="The home in the terminal: two sessions need you, three are running, and below them the animals stand before a sunset" width="100%">
</picture>

The home is a page in Herdr. It lists what needs you, what is running and what is
done, starts assistants in the right folder, shows the weekly limits and looks
after the phone. The pasture behind it is a wallpaper for Ghostty at night, dusk
or dawn. It lies behind the pages of the phone as well: choose it on either side,
or take a picture of your own.

| In any assistant pane | Action |
| --- | --- |
| `Ctrl+B` then `Shift+O` | Open the file on screen in its default Mac app, even if Codex can’t preview it. |
| `Ctrl+B` then `Y` | Copy the file’s full path. |

## The family

Every assistant is an animal, everywhere: the dog is Claude, the sheep Codex, the
owl Gemini. It walks while it works, sits and looks at you when it needs an
answer, and lies down when it is done. Three plugins let each of them send out
the other two, and Herdr Link shows all of it.

<table>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/claude.svg" width="48" alt="A dog"></td>
<td><b><a href="https://github.com/Ghqqqq/fugato">Fugato</a></b><br>Claude Code leads. It sends out Codex and Gemini workers.</td>
</tr>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/agy.svg" width="48" alt="An owl"></td>
<td><b><a href="https://github.com/Ghqqqq/anti-fugato">Anti-Fugato</a></b><br>Antigravity leads. It sends out Codex and Claude workers.</td>
</tr>
<tr>
<td width="76" align="center"><img src="docs/assets/pasture/codex.svg" width="48" alt="A sheep"></td>
<td><b><a href="https://github.com/Ghqqqq/codex-fugato">Codex Fugato</a></b><br>Codex leads. It sends out Claude and Gemini workers.</td>
</tr>
</table>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mac-live-dark.png">
  <img src="docs/assets/mac-live-light.png" alt="Fugato Live beside a Codex conversation: three workers with their animals, one of them asks, and below them the conversation of the chosen one" width="100%">
</picture>

**Fugato Live** stands beside the conversation in the terminal, for all three
assistants: who works on what, who waits, and what the chosen one says and runs.
`Ctrl+B F` opens and closes it. Beside Codex and Antigravity it opens by itself when
the first worker starts.

All drawings come from one file, [`assets/scene.json`](assets/scene.json).

## How it fits together

```mermaid
flowchart LR
  phone["iPhone app<br/>SwiftUI"] -- "Tailscale, one owner, one device" --> host["Host<br/>Go, tsnet"]
  home["Home in the terminal<br/>Python"] --> bridge
  host --> bridge["Bridge<br/>Python"]
  bridge -- "module socket" --> claude["Claude Code"]
  bridge -- "app-server" --> codex["Codex"]
  bridge -- "local server" --> agy["Antigravity"]
  bridge -. "screen fallback" .-> herdr["Herdr"]
  herdr -.-> claude & codex & agy
  claude -- "Fugato" --> workers(("workers"))
  codex -- "Codex Fugato" --> workers
  agy -- "Anti-Fugato" --> workers
```

| Folder | What it is |
| --- | --- |
| [`ios/`](ios/README.md) | The app for iPhone, iPhone Duo and iPad. SwiftUI, iOS 17 or later |
| `mac/phone/` | The host: a small menu bar app with its own Tailscale node |
| `mac/bridge/` | Talks to each assistant, reads records and falls back to Herdr |
| `mac/desktop/` | The home, the wallpapers and the icons |
| `mac/desk/` | The page for the older phone version and for Safari |
| [`docs/protocol-v2.md`](docs/protocol-v2.md) | The contract between phone, host and bridge |
| [`docs/ui-map.md`](docs/ui-map.md) | How the app is divided and what its tests have taught |
| [`release/`](release/README.md) | Build, install and roll back |

**Your data stays with you.** The host accepts one phone of one owner, by its
Tailscale app and by the node in Herdr Link itself, and checks it with Tailscale
on every connection. It opens no port in your local network or on the internet.
Conversations are read from the files that the assistants keep on the Mac anyway,
everything else goes over local sockets and `127.0.0.1`. Whoever can use the paired
phone can run commands on the Mac, so take its permission back in the home when
you lose it.

### How it reaches the assistants

Messages, answers, approvals and stop go to the assistant itself, usually within
a tenth of a second. The dialog on the Mac stays open too, and a draft in its input
field stays where it is. Whatever an assistant offers no way for is read from its
terminal and typed there, after another look at the screen.

| | Through | Still in the terminal | Sessions you start by hand |
|---|---|---|---|
| Codex | An app-server of its own for every window | The first message, plan approval, `/` commands | Join when Codex uses its shared server |
| Claude Code | A small module, from 2.1.354 | Files, plan approval, `/` commands | Copy `mac/bridge/claude-link` to `~/.claude/skills/herdr-link` once |
| Antigravity | Its own local server | The first message, model and effort, `/` commands | Nothing to do |

## Try it

For the demo, install Xcode and an iOS 17 or newer simulator runtime.

```sh
git clone https://github.com/Ghqqqq/herdr-link.git
cd herdr-link
open ios/HerdrLink.xcodeproj
```

Run HerdrLink on the simulator and tap “先看演示”.

For a read-only list of missing tools and setup commands, run `release/check_mac.zsh`.
On an Apple silicon Mac with macOS 14 or later, open Xcode once and select its
command line tools. Use Herdr 0.9.5 and Python 3.14 or later in
`/opt/homebrew/bin` (`brew install python`). Extract the Go 1.27.5 darwin-arm64
archive into `.toolchain/` so `.toolchain/go/bin/go version` works.
Ghostty 1.2 or later is optional.

Open a Herdr workspace with a zsh login shell. Sign in to the assistants you use.
For an update, leave the menu app running and the phone connected.
Build from the repository root in a separate Terminal window.

```sh
release/build-mac.zsh
```

The build runs the Mac tests. On another Mac, `--quick` skips them.
After the build, if access is enabled, choose 暂停接入 (Pause Access) in the
menu bar **only on this Mac**. Other Macs stay connected. 忘记这台 Mac (Forget)
deletes this Mac’s drafts and unsent messages on the phone.
Use `release/install-mac.zsh --check` for a preview, then install.

```sh
release/install-mac.zsh --apply
```

Choose 继续接入 (Resume Access) only if you paused it for this update.
Sessions keep running through an update. Open them again to use what is new.
Keep the [backup for rollback](release/README.md).

For an iPhone, choose your Personal Team in Xcode. A free profile usually lasts
seven days. Sign in to the same Tailscale account in the Mac menu and the
Tailscale app on the phone. In the Herdr home, open 手机, allow the phone and
enter the Mac’s Tailscale IP address shown there in Herdr Link. See the [iPhone notes](ios/README.md)
for the optional built-in connection.

### Next

- An interface in English beside the Chinese one.
- The iPhone app without Xcode.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for what comes from others.
Herdr, Ghostty, Tailscale, Claude, Codex and Antigravity belong to their makers.

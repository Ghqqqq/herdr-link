<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/herdr-link-banner-dark.svg">
  <img src="docs/assets/herdr-link-banner-light.svg" alt="Herdr Link: a dog, a sheep and an owl walk along the rails of a pasture fence from a terminal to a phone" width="100%">
</picture>

**Claude Code, Codex and Antigravity in one terminal, and all of them on your iPhone.**
Herdr Link puts a home page into [Herdr](https://herdr.dev), the terminal
multiplexer for agents, and connects it to a native iPhone app over your own
Tailscale network. You read conversations instead of a tiny terminal, answer
questions and approvals with a tap, start new work, and see which assistant sent
out which worker. There is no server in between.

<a href="#on-the-phone">On the phone</a> &nbsp;·&nbsp; <a href="#on-the-mac">On the Mac</a> &nbsp;·&nbsp; <a href="#the-family">The family</a> &nbsp;·&nbsp; <a href="#how-it-fits-together">How it fits together</a> &nbsp;·&nbsp; <a href="#try-it">Try it</a> &nbsp;·&nbsp; <a href="README.zh-CN.md">中文</a>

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
<td valign="top"><b>Conversations, not a screen.</b> Messages, folded tools, diffs and pictures come from the record on the Mac. The real terminal is one tap away.</td>
<td valign="top"><b>Who works for whom.</b> Workers of all three assistants, what they were asked and what they brought back.</td>
</tr>
</table>

Also: new tasks and old conversations of all three, `/` commands and plugin
skills, model and effort, files and photos, pages that run on the Mac, and a full
terminal. While something runs the app stays connected behind other apps and says
when somebody waits for you, again without a server in the middle. Several Macs can
be connected at once: their sessions stand in one list, and each says where it runs.
The app can carry its own Tailscale node, so it needs no VPN app beside it.
Everything works in an offline demo without a Mac.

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
  bridge -- "socket" --> herdr["Herdr"]
  herdr --> claude["Claude Code"]
  herdr --> codex["Codex"]
  herdr --> agy["Antigravity"]
  bridge -. "reads transcripts and worker records" .-> claude & codex & agy
  claude -- "Fugato" --> workers(("workers"))
  codex -- "Codex Fugato" --> workers
  agy -- "Anti-Fugato" --> workers
```

| Folder | What it is |
| --- | --- |
| [`ios/`](ios/README.md) | The app for iPhone, iPhone Duo and iPad. SwiftUI, iOS 17 or later |
| `mac/phone/` | The host: a small menu bar app with its own Tailscale node |
| `mac/bridge/` | Turns Herdr, transcripts and worker records into one protocol |
| `mac/desktop/` | The home, the wallpapers and the icons |
| `mac/desk/` | The page for the older phone version and for Safari |
| [`docs/protocol-v2.md`](docs/protocol-v2.md) | The contract between phone, host and bridge |
| [`docs/ui-map.md`](docs/ui-map.md) | How the app is divided and what its tests have taught |
| [`release/`](release/README.md) | Build, install and roll back |

**Your data stays with you.** The host accepts one phone of one owner, by its
Tailscale app and by the node in Herdr Link itself, and checks it with Tailscale
on every connection. It opens no port in your local network or
on the internet. Conversations are read from the files that the assistants keep
on the Mac anyway. Whoever can use the paired phone can run commands on the Mac,
so take its permission back in the home when you lose it.

## Try it

The demo needs Xcode and nothing else (tested with 27.3):

```sh
git clone https://github.com/Ghqqqq/herdr-link.git
open herdr-link/ios/HerdrLink.xcodeproj      # scheme HerdrLink, any simulator, then “体验离线演示”
```

To build the Mac side you need an Apple silicon Mac with Herdr 0.9.5, Python 3.14
from Homebrew, Xcode, XcodeGen and Go 1.27.5 in `.toolchain/go`. Ghostty 1.2 or
later is recommended. The build runs all tests of host, bridge and home first:

```sh
release/build-mac.zsh
release/install-mac.zsh --check
release/install-mac.zsh --apply
```

For an iPhone, run `ios/NodeBridge/build.sh` once if you want the built-in
connection, then choose your own team in Xcode. With a free Apple account the app
runs for seven days, then it has to be installed again.

### Next

- A guided first installation. Today `install-mac.zsh` updates a Herdr Link that is
  already paired, and the build checks itself against a separate Herdr in `.lab/`.
- An interface in English beside the Chinese one.
- The iPhone app without Xcode.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for what comes from others.
Herdr, Ghostty, Tailscale, Claude, Codex and Antigravity belong to their makers.

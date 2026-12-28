# Settings

Asked by the user on 2026-12-27: model and effort need a direct way, not only a command after `/`. And a page for the basic settings, the style of the wallpaper for example.

## Model and effort

- On the phone the name of the model and the effort stand at the editor of a session: `Opus 5.6 · high`. A tap opens a small panel: models as rows, effort as steps in one line. A choice takes effect at once and the panel says when it does ("这一轮结束后生效" while it works). No command, no terminal.
- The panel for a new task has the same line. It remembers the last choice for each assistant; `跟随 Mac` is the first choice and the default.
- On the Mac the assistants have their own way. The home sets what new sessions start with.

## The page 设置 on the home of Herdr (key `,`)

| Group | Setting | Choices |
|---|---|---|
| 外观 | 壁纸 | 牧场 夜, 牧场 黄昏, 牧场 清晨, 纯色, and the pictures that lie in the user's own folder `~/.config/ghostty/backgrounds` |
| | 浓淡 | 淡, 中, 浓 |
| | 首页天空 | 显示, 不显示 |
| | Ghostty 图标 | 牧场, 官方, and the variants Ghostty has |
| 新会话 | Claude, Codex, Antigravity | model, effort, 完全放行 or 每次询问. `跟随助手` is the first choice and the default |
| 手机 | | leads to the page 手机 |

- A choice is seen at once, in the real window. Leaving with Esc keeps it; `Z` takes the last change back.
- Ghostty: the user's own config stays theirs. One line `config-file = ?herdr-look.conf` is added once, with a backup; everything the page changes is in that one file. Ghostty is told to load it with its own AppleScript command `perform action "reload_config"`, no keys are sent. When this isn't allowed, the page says: 按 ⌘⇧, 生效.
- New sessions of the home and of the phone read the same defaults. What is chosen on the phone for one start wins.

## The page 设置 on the phone

外观 (跟随系统, 深色, 浅色), 天空 (时间, 夜, 黄昏, 清晨), the start defaults, 常用语, 触感, and `Mac 的壁纸` with the same choices as on the home. Connection, usage and 忘记这台 Mac stay where they are and are reached from here as well.

## The file

`~/.config/herdr/desk-state/settings.json`, written by `mac/desktop/desk/look.py`, whole or not at all, mode 0600. One flat object; every value is a string:

```json
{"sky": "off", "claude.model": "opus", "claude.effort": "xhigh", "codex.access": "ask", "undo": [{"sky": null}]}
```

| Key | Value | Missing means |
|---|---|---|
| `sky` | `on`, `off` | `on` |
| `fugato` | `on`, `off`: whether Fugato Live opens by itself beside a Codex or Antigravity session | `on` |
| `claude.model`, `codex.model`, `agy.model` | as `model` in section 13 of `protocol-v2.md`; for agy the name without its level | 跟随助手: no switch |
| `claude.effort`, `codex.effort`, `agy.effort` | as `effort` there | 跟随助手: no switch |
| `claude.access`, `codex.access`, `agy.access` | `full`, `ask` | `full`, as before; or what the older `access.json` says |
| `undo` | for each of the last 30 changes the values before it, `null` for a missing one | nothing to take back |

- A reader takes a value that it does not know, a damaged file and a missing one as missing, and leaves keys that it does not know where they are. Changes go through `look.py`, so that they can be taken back.
- Wallpaper, strength and icon are not in it. Their truth is Ghostty's: the user's config, and over it `~/.config/ghostty/herdr-look.conf`, which holds only the lines that differ from the user's own. Ghostty reads a `config-file` after everything else, so these win wherever the line stands, and nothing of the user has to be removed (checked with 1.4.0).
- Strengths are 22, 34 and 39 percent. 34 is what the pictures were made for. At 39 the quiet words are at 4.5:1 on the brightest parts, so there is nothing above it. For the user's own pictures nobody can promise this.
- For other programs: `python3 look.py list | get [key] | set <key> <value> | undo`, answers in JSON. `set` and `undo` answer `{"changed": {…}}`, with `"reloaded": false` when Ghostty did not take it by itself (then: 按 ⌘⇧, 生效), or `{"error": "unknown" | "unsaved" | "nothing"}` and exit code 1.

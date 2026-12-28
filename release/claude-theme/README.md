# Claude Code 主题「Herdr Afterglow」

和 Herdr、首页同一套颜色：一种强调色（淡紫），暖色只给等你决定的事。规则见 `docs/design/mac-look.md`。它只改颜色，不改任何功能。安装器不会装它。

**打开**：把 `herdr-afterglow.json` 复制到 `~/.claude/themes/`，在 Claude Code 里输入 `/theme`，选 `Herdr Afterglow`。第一次没有出现时，重开一次 Claude Code。

**关闭**：输入 `/theme`，选回原来的主题。文件可以留着，也可以删掉。

- 已打开的会话也会跟着换。改动文件后不用重开。
- Fugato 面板不靠它也能融进背景：新版面板本身透明。主题给面板带来的是同一种强调色和灰色。旧版面板的底色由主题里的 `composerSidebarBackground` 决定，它只能是实色。
- 面板左边的细线改不了：没有焦点时，Claude Code 用正文颜色的一半亮度画它，没有对应的主题项。
- 需要支持自定义主题的 Claude Code，已在 2.1.354 上试过。

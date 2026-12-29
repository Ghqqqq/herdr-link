# Fugato Live in the terminal

Codex and Antigravity show their workers on a web page that only opens in their desktop apps. In a terminal they have nothing. So Herdr Link brings one page for all three assistants: a pane beside the conversation, in the same material as the home (`mac-look.md`).

## What it is for

1. Who is at work, on what, and is somebody stuck? The list above, waiting ones first.
2. What is this one doing? Its conversation below: messages as text, commands and edits as single lines.
3. Does it lead anywhere? The goal and its criteria on top, the reports and verdicts where they were given.

It only reads. A question of a worker is answered by the main conversation, so the page says who has to answer and has no button for it.

## Opening and closing

- `Ctrl+B F` opens the page beside the conversation that has the focus, for every assistant. Pressed again, or inside the page, it asks the page to exit. If an older page cannot take the request or there is no answer within two seconds, use `Q` or `Esc` in the page.
- It opens by itself beside a Codex or Antigravity session, once for each conversation, when workers start there while the session is in view and there is room at its right: the conversation keeps at least 80 columns. The focus stays where it was. Closed once, it stays closed for that conversation. The page 设置 of the home switches this off. Claude Code has a pane of its own, there only the key opens this one.
- It ends with its conversation. When another conversation begins in the pane, it shows that one.
- The home, the phone, the control panel and the sidebar leave the page out while its mark is fresh. The page checks that it runs alone in the foreground and renews `hd_live` and `hd_live_at` every minute for the terminal in `hd_live_own`. The mark expires after 75 seconds. Older marks without a timestamp also need the terminal title `Fugato Live` and expire when Herdr restarts or a day after the update, whichever comes first. `hd_live_for` and `hd_live_tid` name the conversation's pane and terminal.

## The page

- Three lines for each one at work, with its animal; one line for everything that has ended. In a low window everybody gets one line, and the open one stays in view.
- The one that waits is shown first, unless the user is reading further up or has chosen another one with `↑` `↓` or a click.
- Three or more commands in a row that worked become one line, `5 条命令：rg ×2、sed ×2、git`. One that failed keeps its line, with the last lines it wrote. `E` or a click unfolds.
- Whoever scrolls up is not pulled down by news: what is read stays where it is. The bottom line says how much has come and `G` goes there.
- `g`, or a click on the goal, shows the goal and all criteria in the place of the conversation.
- While somebody works, only the four newest of those that have ended are listed, with the number of the others. `C` puts them away.
- Nothing is drawn while nothing changes. The animals walk only while somebody works and the pane has the focus.

## Where it lies

`live_page.py` draws from data alone, `live_app.py` has the keys and the reading thread, `live.py` finds the conversation of a pane, `live_window.py` opens and closes. The data come from `mac/bridge/crew_live.py`, which adds the conversations of workers to what `crew.py` and `crew_agy.py` know for the phone (`protocol-v2.md`, section 11). It is local: none of it goes to the phone.

# The Mac terminal: one material

Holds for the Herdr frame, the home (`mac/desktop/desk`) and the Fugato pane in Claude Code. `final.md` stays the rule for content and words. This page says how the three look together. Judge changes by pictures over the wallpaper, not by hex values.

## Direction

The window has one ground: the terminal's own, with the landscape behind it. Nothing lies on it that does not have to. Groups are made by space, order by ink and weight. One surface exists, for the row where you are. It is soft, and round where we draw it. One accent, lavender, means "alive or chosen". Warm means "waits for you" and nothing else. Claude Code's own lists are the model for form, so the parts around it look like it.

## Palette

| Role | Value | Use |
|---|---|---|
| ground | none (transparent) | sidebar, tabs, home, pane. Never a colour of our own |
| ink | `#f1f1f7` | names, what you read first |
| second | `#b0b3c8` | what it does |
| quiet | `#989cb6` | where, how long, counts, hints. The faintest tone for words |
| here | `#2d3154` | the one surface. It differs from the ground by hue, so it shows at every height |
| chosen | `#3f4369` | the chosen option in a request |
| hairline | `#3b3e5c` | the empty part of a meter, never a frame |
| accent | `#b1baff` | running mark, pointer |
| accent, as a ground | `#8b91c9` | active tab, which Herdr can only fill |
| warm | `#ffc673`, button `#ffbe5c` | waits for you |
| wrong, added | `#ff9a92`, `#86d6a6` | failures, diffs |

Words keep 4.5:1 on the ground, on the surface and over the picture. The ground lies between `#15172c` and `#242539`, because 6% of what is behind the window shines through.

## Marks

`◆` waits for you · `◇` asks too, but the work goes on · `●` running · `○` waiting or idle · `✓` done · `■` stopped · `✗` failed · `❯` you are here. All are in the user's font. `◐` is not: it came from another font, smaller and higher than its neighbours. A mark has a word near it, colour alone says nothing. Running marks breathe between two tones of the accent, they do not turn. Herdr draws its own marks: `●` in the colour of the state, `○` for idle.

## Space

- Pointer, mark and name stand in columns, with the same distance in every row of a list.
- Order in a row: mark, name, what it does, where or which model, how long. Time stands at the right edge.
- A free row separates groups. No rule, no frame. The pane keeps one free cell beside Claude Code's line.

## Edges

- The surface is one row high and has half circles at its ends, U+E0B6 and U+E0B4. Nothing higher can be round in a terminal. What belongs to a row stands below it, on the ground, also a whole request.
- The phone layout keeps plain grounds, its fonts are unknown.
- The QR code on the page 手机 is the one white thing: black on white with its margin, whole or not at all.
- The strip of sky with its stars, the sun and the outlined animals stays as it was. The user likes it (2026-12-27). It is the one picture on the page, not a box: nothing else may have a ground like it.

## The page of an answer

Space on the home, or a click on what a session has said, opens its latest answer in full (`talk_page.py`). It is one column on the ground: the small animal and three rows about whose answer it is, the text, one row for what happens now, one hairline, the line to write in. No surface and no frame.

- The text is at most 100 cells wide. From 132 columns on the other sessions stand at the left, in the places they have on the home.
- It begins where the latest answer begins. A new answer moves the view only when the reader has not moved it. What was read stays above it.
- Headings are bold ink, code and links lavender, an address behind a link quiet. A block of code has a hairline at its left, a table one below its head.
- The row for what happens now is always there, so nothing shifts when the work ends. A refusal stands there in the tone for wrong, in words, until something is written.
- Steps between two messages are one quiet row, `· 12 步，改了 3 个文件`.

## The animals

A sheep is Codex, an owl Antigravity, a dog Claude, a tent a shell, everywhere. The pose is the state: it walks while something runs, sits and faces you while it waits, lies when it has ended. A warm `!` beside its head waits for you, a red `✗` failed. All drawings are in `assets/scene.json`: the large ones, 12 by 10, and `small`, 6 by 5, for a place beside words. Fugato has a copy that its `scripts/sync-animals.mjs` writes.

- The small form needs three lines. In a single line nothing is left of an animal but two pixels, so lists of one line keep their marks.
- **Pane**: a small one for each worker, with two lines of words. The whole one stands where the page of a worker begins, still. A pane below 36 columns or 28 rows has marks.
- **Home**: beside the open request, in the free margin below its number: who asks. Not on the board: the strip below shows the same animals already.
- They stand on the ground without an outline. Only the strip has a sky, and only there they need one.
- A step takes 0.7 seconds. Nothing moves when nothing runs, when the window has no focus or when the Mac asks for less motion.

## The wallpaper

`mac/desktop/wallpaper/make.py` draws `herdr-pasture.png`: the pasture at night, in the same flat pixels and blues as the strip of sky, with the accent's lavender at the horizon. No animals in it, they mean sessions. No large bright shape and few stars, words stand on it: at 34 percent the quiet ink keeps 4.6:1 on every broad tone. The edges of the strip run out into it (`BEHIND` in `sky.py`), so a new picture needs new values there.

## What each part takes

- **Herdr** (`mac/desktop/config.toml`; earlier values in `release/config-v2.toml`, `config-v3.toml`): transparent sidebar and tabs, title before assistant and state, one divider between split panes. Its line at the sidebar has the tone of the ground. Its surface stays a rectangle.
- **Home**: the round row, no ground for requests, the sky as before.
- **Fugato Live** (`live.md`): transparent, the round row for the chosen worker, one hairline between the list and the conversation.
- **Pane**: transparent, in the form of Claude Code's agent list and transcript. It names only theme keys: `suggestion` for alive and chosen, `inactive` for quiet words, `subtle` only for hairlines, `warning` and `error` for what waits for someone or failed.
- **Claude Code theme** (`release/claude-theme`): the same palette for the conversation around the pane.

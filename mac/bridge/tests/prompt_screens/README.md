# Prompt recognition fixtures

The 38 JSON files in `real/` are saved frames from the coordinator's isolated
Herdr lab. Their content was invented and identifying details replaced. The tests
read the original ANSI, derive plain text from those same rows, and use the
viewport height and scroll flags. The agent's reported status does not
determine whether a dialog is open. The CLI is never started by this suite.

## Scrolled Claude plans

`plans/` contains three 119×40 lab frames of the same Claude Code 2.1.354
dialog and the corresponding Markdown. The generated filename was replaced
with `colours.md` in each footer. Page Down scrolls the heading and both
dashed rules out of sight. The overline, solid rule, approval choices and
footer stay fixed. The middle frame contains the rendered table and code
block. All three frames need the verified file to offer buttons, and all
three give the same fingerprint. The lab bridge exercised manual approval
at the end and rejected a second long plan through the feedback editor.

## Composer and write-in checks

`composers/` contains cleaned excerpts from the isolated lab. The three CLI
files preserve the original input rows, ANSI, right padding and status. The
width comes from the rules, since a resize can leave a stale pane rectangle.
`paste` is the text sent, sometimes encoded as a repeated unit, count and
remaining suffix. `field` records a different visible value, for example a
collapsed paste. `unsafe` marks overlays, scrollback or clipped fields.

`commands.json` preserves 23 post-paste views. At 45 columns Claude put
matches above the input rules. At 200 columns Claude put them below.
Codex showed them above the field and Antigravity showed them below.
An exact selected command can pass the second check. A partial command
that would select a different entry cannot. The Claude lab bridge opened
`/help`, received an unknown-command diagnostic for `/foo bar`, and got
the requested reply for a message starting with `/Users/demo/example.txt`.
All other examples in this file were observed without pressing Enter.
The Codex mention menu advertises insertion, so a matching field alone
does not establish that a message reached the model.

Herdr omits unpainted trailing spaces. Claude draws a cursor after its final
spaces. Codex and Antigravity can leave only a change in the footer for an
all-space draft. A single space represents a known nonempty blank draft.
While Antigravity streams, pasting four spaces produced the same field and
status as an empty composer. Adding a word revealed them in `busyword`.
Only in this state do blanks count as empty and extra leading spaces pass
the check before Enter. The live-bottom cases
come from reading the detection source while the lab pane was scrolled up.

Codex counts characters. Antigravity counts characters or lines including
the first, consuming one final newline. Claude shows the number of extra
lines. Its single-line placeholder has only a serial and a separate expand
hint. Lab probes established a threshold above 800 UTF-16 units. A collapsed
display cannot distinguish different contents with the same visible counts.
Antigravity paints a literal placeholder exactly like a collapsed paste,
so the literal in the `ambiguous` case cannot authorize Enter.

`writein.json` records two Claude multi-selects. Pasting automatically ticked
Other. Enter in that editor moved focus to Submit. Down moved focus to Next
on the two-question form. The tests check the draft and ticks before Down
and require the highlighted Next or Submit row before the final Enter.

## Live layout checks

The three files in `lab/` group 101 additional frame excerpts by CLI. Each
entry keeps the reported rectangle and the physical rows of the dialog.
The excerpts omit unrelated history, right padding and most styling.
They retain the ANSI needed to distinguish tabs, wrapped labels and
permission headings. Paths and the temporary folder name are anonymized.
The named edit and plain question come from the two reported misses.

Ten excerpts from a follow-up run cover Claude's append-only edit at 45
and 120 columns, long multi-select questions at two widths on each CLI
that supports them, and both steps of Antigravity's multi-select sequence
before and after a tick. The tests compare the full parse across widths.

The original run covered 64 distinct requests. A second tab, checkbox repaint,
review, focus move or resize of the same request counts only once. The two
parallel Bash calls and the edit after plan approval are separate requests.
The final parser recognized 63 initial layouts. The remaining 45-column
Antigravity command clipped the controls footer. It held input and only
became actionable after a resize. The tests retain both frames.

- Claude showed a session-name rule after the footer, an inset plan with
  a full-width overline, compact Ask footers and extra padding on the
  highlighted tab. An edit can be waiting alongside a second Bash tool.
  A Bash warning sits below the command preview. Fetch has a distinct
  confirmation footer and refusal label. An overwrite has numbered edits,
  while notebook edits show the cell contents and location in detail.
- Antigravity can omit every description, display a badge without a model,
  or wrap a description to column zero. The multi-select picker uses Space
  and Submit. Multi-question navigation changes with the question index.
  A running response can show a cancel status below an empty composer.
- Codex can leave a question queued while its ordinary composer has focus.
  The expanded question repeats its title and choices above the numbered
  menu. Arrows and Enter selected the requested answer. The Other editor
  remains unavailable on the phone. Adjacent file previews distinguish two
  proposals for the same destination even when the dialog text is identical.

The lab bridge exercised manual plan approval, plan feedback, single and
multiple selections, review submission and cancellation, and typed answers.
The Claude preview request produced ASCII in the descriptions. A separate
preview pane, MultiEdit and a subagent-specific layout were not observed.

## What the lab captures establish

- Claude Code 2.1.354 shows a top rule, summary, dashed rules, action body,
  decision list and footer. Commands have either a three-cell ` │ ` gutter
  or one space of padding, as seen in `claude-hook-bash`.
  The rule width follows the actual layout, including when the pane rectangle
  still says 120 after a resize. The two long-command captures reconstruct
  the same command. A word-space carried onto the next guttered row belongs
  to the command. An ambiguous boundary retains its newline.
  The command or plan stays in `detail`. Descriptions and tool summaries
  go in `note`. The fixed plan introduction is omitted, but a feedback
  draft stays visible. The warning paragraph outside the command rails
  goes in `warning`.
- Edit has a sign column after the line number. Create has no sign column.
  In particular the leading hyphens of the new Markdown bullets are file
  content. The parser emits unified hunks only for consistent numbered rows.
  It preserves an ambiguous preview in detail.
- Ask uses an inverse-video tab for the active question, or a single subject
  after a middle dot. Other is an editor. It is never a numbered phone
  action. A single multi-select ends in Submit. A multi-question dialog has
  Next followed by a separate review. A digit toggles an option. Typing in
  Other checks that row, which is included in the required state before Enter.
- In the captured plans digit 3 opens feedback. The row has a separate hint. The phone
  presents it as a text answer. Approval with feedback via Shift+Tab is
  deliberately unavailable. The captures confirm the focused editor and
  draft. The inset plan run also exercised bracketed paste and Enter.
- Codex 0.180.0 shows the environment, reason and command or the description
  and destination. Only the command or path goes in `detail`. In `note`,
  the environment line keeps its label, while reasons and descriptions
  omit theirs. Its permission prefix
  can wrap inside a path. The ready
  frame contains a dismissible recap above the composer. Its “type to
  continue” hint means typing passes through to the composer.
- Antigravity CLI 1.6.4 has a trust prompt at startup and a normal composer
  below the notice in the ready frame. Command, Pending edit, Create file
  and Question panels have a heading, rail, menu, controls footer and a
  separate cancel line. The model, auto mode and agents badge can vary.
  The parser requires the controls footer even when the cancel line remains.
  A separate outside-workspace reason goes in `note` whether or not the
  visible edit rows establish a complete diff.
- Fixed field labels remain in both digests. Only the recognized labels
  are omitted from public fields. The same strings in commands, paths
  or file contents are literal. Compact Antigravity creations show the
  path in `detail` and the complete additions in `diff`. An ambiguous
  preview stays in `detail` without a synthesized hunk.
- In `agy-after-reject` the transcript retains old tool headings above
  result rows. The feedback survey leaves typing available, as confirmed
  by `agy-survey-typed`. A panel heading needs an immediately following
  rail. A later result or composer ends the old dialog's claim on input.
- A command permission wraps to column zero when the next word cannot fit.
  In `agy-command-deny`, conversation and persistent denials follow the
  ordinary cancel option. Both are secondary actions. A detached filename
  or an unfinished persistence annotation makes the menu unsafe.
  The edit and creation previews have two spaces on each side of a sign
  column. Both file captures support exact unified diffs. The displayed
  absolute paths are preserved, as are code indentation and Markdown bullets.
- The coordinator verified that digit 2 alone rejected an Antigravity
  creation. Command, edit and creation use one digit with no trailing Enter.
  The question shows arrow navigation and Enter selection. Each subsequent
  arrow and the final Enter require the expected focus and unchanged question.
  The repeated title and final Write-in row must be visible. The phone omits
  Write-in because its editor and submission behavior have not been captured.

## Other evidence and assumptions

The text files are supplementary synthetic cases. Each heading gives a case
name and terminal width. The driver supplies SGR resets, the selected Ask tab,
and an inverse-video action in Antigravity plan examples.

The driver appends result and composer rows to each captured dialog,
including trust prompts, and checks that newer controls still hold input.
The Claude feedback survey is synthetic. Both surveys require the known
title and numbered rating shortcuts to identify them without a composer.

The driver also generates unfamiliar permission labels, including wrapped
ones, for each captured approval. Claude and Antigravity require consecutive
ordinals up to nine, a known first approval and one plain refusal. Rows
between them are wider grants. Rows after the refusal must begin with the
word `No` and have role `neutral`. Codex uses the final binding on each row.
The generated Claude tool, network and MCP headings, variable plan
menus and wraps without a gutter are inferred. Claude plans require
exactly one manual approval. The final feedback row determines its own digit.

- Captured Claude headings include `Bash command`, `Read file`, `Edit file`,
  `Overwrite file`, `Create file`, `Edit notebook`, `Fetch`, and `Ready to code?`.
  Fetch and plans have separate fixed questions and controls. The installed
  CLI also contains `Use skill "`, `Load skill "`, `mcp__<server>__<tool>`,
  and MCP display suffixes such as ` - authenticate (MCP)`. Tests exercise
  quoted skill names and `server - tool (MCP)` with a neutral question.
  The full frame still has to match. Authentication, payments, folder grants
  and other sensitive headings always stay in the terminal. Codex and
  Antigravity retain their own fixed questions and decision bindings.
- [Codex release source](https://github.com/openai/codex/tree/rust-v0.180.0/codex-rs/tui/src)
  includes command, edit and plan snapshots in `chatwidget/snapshots` and
  choice, notes, freeform and multi-question snapshots in
  `bottom_pane/request_user_input/snapshots`. The decision labels and bindings
  follow `bottom_pane/approval_overlay.rs`, `keymap.rs`,
  `bottom_pane/request_user_input/mod.rs` and
  `chatwidget/plan_implementation.rs`. Exact narrow wraps and the optional
  preceding labelled plan are inferred. A picker whose fixed decision label
  is abbreviated does not match.
- The Codex network examples follow the
  [network snapshot](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/bottom_pane/snapshots/codex_tui__bottom_pane__approval_overlay__tests__network_exec_prompt.snap)
  and `exec_options`. Only a complete quoted host and a one-time approval
  qualify. The shortcut `d` can decline a command or persist a host block.
  A persistent block is secondary. An unknown or repeated shortcut, a
  missing ordinary cancellation, or an approval key after it fails closed.
  Standalone turn permission requests, terminal input and MCP forms have
  distinct controls or scope and remain terminal-only.
- Static strings in the installed Claude Code and Antigravity programs
  include session grants, directory and tool permissions, auto mode, and
  conversation or persistent denials. These fit by position when the rest
  of the approval frame is verified. Strings alone do not establish the
  layout or keys for separate access, tool-call or permission panels.
- [Claude permissions](https://code.claude.com/docs/en/permissions),
  [permission modes](https://code.claude.com/docs/en/permission-modes),
  [interactive mode](https://code.claude.com/docs/en/interactive-mode) and
  [keybindings](https://code.claude.com/docs/en/keybindings) supplement
  the lab captures. The synthetic examples use the lab's control layout.
- [Antigravity modes](https://antigravity.google/docs/cli/modes/) shows
  Pending edit, Create file, outside-workspace access and the plan artifact
  panel. Its [reference](https://antigravity.google/docs/cli/reference/)
  confirms y/n. The examples assume a complete short preview, the ANSI
  highlight and narrow wraps. Compact file, command, question and text
  layouts remain inferred.

A request's base keeps the full option text in order, combining each label
and hint and normalizing whitespace across the request. The action fingerprint
also covers exact unredacted text and the current presentation. Losing colour
can move the boundary between a label and hint. Losing the only indicator
of an active tab or artifact action still prevents a parse.

A subsequent action requires the same base and exactly the expected focus,
checks, mode and draft. Existing drafts are visible and are never overwritten
or appended to. A shortened, wrapped or differently spaced draft cannot
authorize Enter. A visual read alone cannot distinguish a perfect imitation,
or prove that an unmarked final row of a variable-length list ever existed.
Deleting just the continuation of a permission label can leave a valid shorter
label. The mutation tests require the same roles, focus and actions, removal
of exactly that suffix, and a changed fingerprint.
For a single toggle, a changed check with the same base confirms delivery.
For a complete selection, the worker checks each intermediate focus and
tick set and claims only the final Enter. The next question, review, or
dismissal confirms that Enter took effect. Antigravity accepted an empty
set in the lab. Claude took an empty set to an unanswered review, so the
worker rejects it. Codex 0.180.0 tracks one selected index per question.

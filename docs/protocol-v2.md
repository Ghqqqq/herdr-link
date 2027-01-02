# Protocol v2 contract

Status: frozen for the first implementation round. Change it only through the coordinator.
Product behaviour is in `interaction.md`. This file fixes names, shapes and ownership.

## 1. Pieces

```
iPhone app ──ws /v2/live──▶ Go host (mac/phone/source) ──stdio JSON lines──▶ bridge worker (mac/bridge)
                                                                              ├─ feed readers   mac/bridge/feed/
                                                                              ├─ prompts        mac/bridge/prompts.py
                                                                              └─ Herdr socket, ledger, terminal control
```

- `/v1/live`, `mac/desk/` and the Safari page stay as they are. The installed 1.2 app keeps working.
- The worker is **one long-lived process per authorized device**. It outlives the socket by 15 minutes. The Go host kills it at once on revoke, pause, device change or app exit.
- Python: `/opt/homebrew/bin/python3 -I -B`, 3.14 or later, standard library only (`compression.zstd` is available). The bridge must not import from `mac/desk`; copy the few helpers it needs.
- In the installed app the bridge lives in `Contents/Resources/Bridge/`.

## 2. Rules for every message

- UTF-8 JSON, one object per WebSocket text message and per stdio line. Maximum 2 MiB from the Mac, 100 KiB from the phone. The phone limit applies to the WebSocket message and is enforced by the Go host. The worker accepts stdio lines up to 128 KiB, which leaves room for the fields the host adds. The host must not grow a message by escaping characters again.
- Unknown `type` values and unknown fields are ignored. Missing required fields: the message is rejected with `result` or `error`.
- Times are integer milliseconds since 1970 in fields that end in `At`.
- `id` is the Herdr `terminal_id` (`term_…`). It is resolved again on every action.
- `nonce` matches `[A-Za-z0-9_-]{8,64}`.
- Never put raw session records, hidden reasoning, system instructions or the content of credential files into a message.
- **Text is shown as it was recorded.** Commands, code, Markdown, output, diffs, terminal lines and prompt details reach the phone character for character, apart from removed control sequences and length limits. No path or assignment inside text is shortened or masked. The only exceptions are private key blocks and values in well-known secret formats (`sk-…`, `ghp_…`, `github_pat_…`, `AKIA…`, `xox?-…`), which become `[已隐藏]`.
- Only fields that name a file or folder (`folder`, `files[].path`, `sub` of a read) shorten the home directory to `~/`. `label` carries only the last path component.

## 3. Connection

The Go host sends to the worker, on stdin, before any phone traffic of a connection:

```json
{"type":"conn.open","conn":7,"resumed":true,"route":"direct","rtt":38}
{"type":"conn.route","conn":7,"route":"relay","rtt":520}
{"type":"conn.close","conn":7}
```

Phone messages are forwarded unchanged with `"conn"` added. Worker lines carry `"conn"`; the host drops lines for a connection that is no longer current, and removes the field.

On `conn.open` the worker sends `welcome` and `inbox` **without waiting for the phone**. The phone sends `hello` as soon as the socket opens.

```json
→ {"type":"hello","client":"ios-2","open":{"id":"term_a","gen":"g1","cursor":"c42"}}
← {"type":"welcome","epoch":"e1","features":["feed","prompt","live","term","preview"],"serverAt":1790000000000}
← {"type":"inbox","rev":12,"sessions":[SessionCard],"usage":[Usage],"route":"direct","rtt":38}
```

`epoch` changes when the worker process changes. `open` in `hello` is optional and equals sending `feed.open`.

The packaged Mac host adds one optional object to `welcome`, for example `"build":{"version":"3.6.0","number":21,"source":"0123456789ab","tested":true}`. The displayed release and increasing build number come from the same project settings as the phone. `source` is a 12-digit hexadecimal digest of the Mac build inputs. `tested` is false for a quick build. Older hosts omit the object and older phones ignore it. The phone remembers the last welcome per Mac for Settings. It compares build numbers with the phone and the other known Macs. It never orders source digests. A welcome without a build counts as older and clears a previous number. Only `features` decides which actions are available. This metadata adds no request or update action.

Heartbeat: the phone sends `{"type":"ping","t":123}` and the **worker** answers `{"type":"pong","t":123}`, so a hung worker is noticed. The host also keeps its WebSocket ping and its periodic authorization check.

Priority in the Go host: messages of type `term.frame`, `term.history`, `feed.page`, `feed.peek`, `feed.detail`, `feed.picture`, `look.picture` and `crew.detail` are bulk. Everything else is sent before queued bulk messages. Order is kept inside each class, except that a queued page moves immediately before the next `feed.delta` for the same conversation. If more than 4 MiB is queued in either class, the host closes the connection.

## 4. Inbox

```ts
SessionCard {
  id: string            // terminal_id
  agent: "codex"|"claude"|"agy"|"shell"
  title: string         // ≤ 96: a name the user gave the pane or tab; else the title from the session record; else its first user message; else the agent name
  folder: string        // ≤ 58, display name
  path?: string         // ≤ 200, the whole folder with the home folder as ~; tells folders of the same name apart
  folderKey?: string    // opaque identity of the full folder, only when path is clipped
  state: "needs_you"|"working"|"done"|"idle"|"stopped"|"shell"
  stateAt: int          // when this state began
  outcome?: "failed"|"limit"|"stopped" // assistant or service error, request or usage limit, or interrupted turn
  end?: string          // short opaque identity of the latest completed main turn
  background?: int      // confirmed shells or tasks still running after the main turn, excluding crew
  activity?: string     // one line, ≤ 120: running tool, place in the assistant's own list (“2/4 Generate batches”) or crew activity
  preview?: string      // ≤ 160: first line of the latest assistant message in this turn, plain text; for a draft (`:::writing{…}`) its title
  lastItem?: string     // id of the newest feed item, for unread marks
  lastAt?: int
  feed: "ready"|"none"  // none: open the terminal instead
  key: string           // opaque, names the agent and its conversation; changes when either changes
  was?: string          // the provisional key of this same conversation before the agent had reported it; text written for it is meant for this one
  turn?: "working"|"idle"   // the main turn itself; "idle" while only its workers are running. Only a working turn can be stopped. Left out for shells
  prompt?: Prompt       // only when state is needs_you and it was parsed safely
  inlineLimit?: int     // encoded request bytes on a direct file route, under files (section 12)
  inlineLimitAfterTurn?: int  // encoded request bytes after a running turn, when the route changes (section 12)
  crew?: {running: int, waiting: int, done: int, failed: int}   // section 11, left out on the phone when all are 0
}
Usage {
  label: string
  active: bool
  week?: number         // percent left, 0 through 100
  fiveHour?: number     // percent left, 0 through 100
  stale: bool           // older than 15 minutes, or time unknown
  kind?: "codex"|"agy"
  at?: int              // time of the reading, milliseconds since 1970
  weekAt?: int          // weekly reset, milliseconds since 1970
  fiveHourAt?: int      // five-hour reset, milliseconds since 1970
}
```

`needs_you` without `prompt` means that something waits but could not be described safely. The phone then offers “在终端里查看”.
For `needs_you`, `stateAt` dates the current question. The next question gets its own time even when the state stays the same. Moving the selection or toggling a checkbox keeps the time. The bridge uses the request time when available, otherwise the first observation.

`outcome` is absent after success and as soon as another turn starts. An unsuccessful end still has the usual `done` or `idle` state. A result from an earlier turn cannot supply its preview. A tool's label ends with that tool. Background work alone leaves `turn` idle and does not enable Stop. Crew activity still follows section 11.

**Waiting for a command.** Antigravity ends its run while a command goes on and begins the next one by itself when that is over. In between the card has `state: "working"`, `turn: "idle"`, `background` and an `activity` such as “在等：Run the tests”. `stateAt` stays that of the whole work, there is no `end`, and Stop is not offered. A command that was meant for the background from the start, such as a server, leaves the card `done` unless the assistant's own list still has open steps and its last words are no question.

When a completion is identifiable, `end` stays the same across bridge restarts and changes with the next completion, even if the client missed all intermediate states. Use the conversation `key` and `end` together to recognize a result already announced. Neither the bridge epoch nor `stateAt` identifies a result. A late tool update does not create a new end. For unread marks, compare `lastItem` within one `key` and treat an unavailable tail separately from an empty ready feed.

`inbox` is always complete and replaces the previous one. Ordinary updates are sent only when it changed, at most every 250 ms.
With `inbox.refresh` in `welcome.features`, the phone can send `{"type":"inbox.refresh","nonce":"refresh_1"}` without opening another connection.
The next successful snapshot begun after the request returns an `inbox` with the matching `nonce`, even if unchanged. Pulls trigger at most one read per second and only the latest needs an answer.
If a complete inbox exceeds the frame limit, the worker sends a small `stale` inbox without cards, usage rows or a refresh nonce.

**An empty list means that there is no session, never that the worker does not know.** The first `inbox` after `conn.open` waits for the first successful snapshot of Herdr. When Herdr cannot be reached (no snapshot within 1 s after `conn.open`, or a lost subscription that is not back within 1 s), the worker sends one `inbox` with `"stale":true`: the sessions are the last known ones without any `prompt`, or an empty list when it has never seen any. As soon as Herdr answers again a normal `inbox` without the field follows.

A client that receives `stale` keeps the sessions it already shows, offers no prompt for answering, treats stop, launch and answer as offline, and says that Herdr on the Mac does not answer. It never leaves an open session and never says that all work is done because of it. A short loss under 1 s is not visible at all; answers are refused with `prompt_changed` during that time.

### Usage

The Mac reads the current login through each assistant's own CLI. The newest reading wins for the active profile. Other saved Codex profiles keep their cached readings and times. Labels are anonymous, with `Codex` for a login without a saved profile. A weekly limit can be the only window. Each percentage disappears when its own reset time passes. An absent reset time means the service did not give one.

`week` and `fiveHour` are numbers and may be fractional. A positive value below 1 means less than 1% remains. Only zero means spent. An absent value is unknown. A session's `outcome: "limit"` also covers short refusals such as HTTP 429 and gives no evidence of the balance. There is no Claude Code reading here. Its own `/usage` command shows it.

Antigravity reports two active rows, `Antigravity · Gemini` and `Antigravity · Claude 和 GPT`. Older phones can display these like other rows. An older CLI without the usage command supplies no rows.

When `welcome.features` includes `usage.refresh`, the phone can ask for both services at once.

```json
→ {"type":"usage.refresh","nonce":"refresh_1"}
← {"type":"usage","nonce":"refresh_1","usage":[{"label":"Codex","active":true,"kind":"codex","week":72,"at":1790000000000,"weekAt":1790604800000,"stale":false}]}
```

The worker replies within 16 seconds, even when the values have stayed the same. If neither service could be read, the reply also carries `"code":"failed"` and any readings still available. The next changed `inbox` includes the complete list as usual. Only the requesting connection gets the nonce reply. Concurrent reads share a result, with at least 10 seconds between manual reads of the same service.

On opening the home or connecting a phone the Mac refreshes readings older than five minutes. While the home is visible or a phone is connected, Codex refreshes every five minutes and Antigravity every ten. About 20 seconds after a turn ends, the Mac checks that service again if its reading is over two minutes old. With neither viewer present no reads start. On the Mac, clicking 本周额度 or pressing F refreshes both services. F on the accounts page refreshes the selected service.

## 5. Feed

```ts
Item {
  id: string            // stable across reconnects inside one gen
  kind: "user"|"assistant"|"tool"|"edit"|"question"|"plan"|"notice"|"worker"
  at?: int
  turn?: string
  state?: "running"|"ok"|"failed"|"cancelled"
  text?: string         // user and assistant: Markdown, ≤ 64 KiB; notice: plain text
  clipped?: true        // only when the bridge shortened user or assistant text at the 64 KiB UTF-8 limit
  label?: string        // tool: “运行 pytest”, “读取 app.py”, or the purpose the agent gave for a command, ≤ 80; edit: file name
  sub?: string          // tool: one-line command preview or argument, ≤ 200
  command?: string      // run: empty asks for a command detail, otherwise the ready copy (≤ 200)
  tool?: "run"|"read"|"search"|"edit"|"web"|"agent"|"other"
  files?: [{path: string, add: int, del: int, op: "create"|"update"|"delete"|"move"}]
  questions?: [{title: string, options: string[], multi: bool, answer?: string}]
  notice?: "error"|"interrupted"|"compacted"
  reason?: "limit"|"temporary"  // error notice only, for this one recorded failure
  more?: bool           // feed.detail has a body (output or diff)
  nonce?: string        // user item that came from this phone
  worker?: {id: string, name: string, event: "started"|"message"|"finished"}   // kind worker, section 11
  pictures?: [{w: int, h: int}]   // user and tool: what the person has shown, what a tool gave back. In order, ≤ 12
  steps?: [{title: string, state: "pending"|"running"|"done"|"skipped"|"failed"}]   // plan: a list that is ticked off, ≤ 64, titles ≤ 200
}
```

```json
→ {"type":"feed.open","id":"term_a","gen":"g1","cursor":"c42","limit":60}
← {"type":"feed.snapshot","id":"term_a","gen":"g2","cursor":"c50","items":[…],"hasMore":true,"turn":"working"}
← {"type":"feed.delta","id":"term_a","gen":"g2","cursor":"c51","items":[…],"turn":"idle"}
→ {"type":"feed.before","id":"term_a","gen":"g2","before":"<item id>","limit":60,"nonce":"…"}
← {"type":"feed.page","id":"term_a","gen":"g2","nonce":"…","cursor":"…","items":[…],"hasMore":false}
→ {"type":"feed.detail","id":"term_a","gen":"g2","item":"<item id>","nonce":"…"}
← {"type":"feed.detail","id":"term_a","gen":"g2","item":"…","nonce":"…","body":"…","diff":true,"truncated":false}
→ {"type":"feed.picture","id":"term_a","gen":"g2","item":"<item id>","n":0,"size":"small"|"full","nonce":"…"}
← {"type":"feed.picture","id":"term_a","nonce":"…","jpeg":"<base64>","w":640,"h":400}
→ {"type":"feed.picture","id":"term_a","path":"~/Desktop/report/fig.png","size":"small","nonce":"…"}
← {"type":"feed.picture","id":"term_a","nonce":"…","reason":"missing"|"kind"|"outside"|"access"|"failed"}
→ {"type":"feed.close","id":"term_a"}
← {"type":"feed.none","id":"term_a","reason":"no_record"|"ambiguous"|"unsupported"}
```

- An error notice keeps its generic Chinese `text` for older phones. The optional `reason` identifies a service limit or temporary unavailability. The bridge omits it for an unknown error and never sends the provider's message. It stays with the item across pages and subsequent turns. It requires no new request or feature. A phone can show the usage of the session's Mac and refresh it under the existing `usage.refresh` feature.
- If `gen` and `cursor` are still valid, the worker answers with `feed.delta` from that cursor, even when it is empty. Otherwise it sends `feed.snapshot` with a new `gen`.
- `items` in a delta are upserts by `id`, in order. New items go to the end; an existing item keeps its place.
- Only when applying a page for the pending nonce, current subscription and generation, save its optional `cursor` with the expanded view. Keep the current cursor if absent. For an item already received in a delta, keep its latest value at its position in the page.
- **Peek.** So that a session opens with content on the very first tap, the phone may ask for the latest items of sessions that are not open. The answer never opens a feed, and it is bulk traffic. The returned `gen` and `cursor` are valid in a later `feed.open`.

```json
→ {"type":"feed.peek","ids":["term_b","term_c"],"limit":30,"nonce":"…"}
← {"type":"feed.peek","id":"term_b","nonce":"…","gen":"g7","cursor":"c9","items":[…],"hasMore":true,"turn":"idle"}
```

  At most 8 ids and 40 items each. One answer per id with a usable record; sessions without one are left out.
- One feed is open per connection. Opening another closes the first.
- `turn` is `working` or `idle`.
- **Old conversations that go on.** Codex and Antigravity tell Herdr their conversation only with the next message. Until then the worker reads it from the assistant's own arguments (`codex resume <id>`, `agy --conversation <id>`), so its content, its workers and its key are there from the start and stay the same afterwards.
- When neither Herdr nor the arguments identify a Codex conversation, the worker matches the exact name and folder in the window title against Codex's index, excluding archived sessions, subagents and conversations already open in another pane. If the path or recent messages on that pane's screen cannot break a tie, `feed.none` reports `ambiguous`.
- **An assistant that has just started** and has no conversation yet stays `idle`, also after it was asked about a folder or a hook and had a moment of work for its own start.
- **New sessions.** An agent writes its record only with the first message. When Herdr gives a valid session reference, no record exists yet and the agent has not finished a turn since the worker first saw it, the feed is not missing but empty: the card has `feed: "ready"`, `feed.open` returns a `feed.snapshot` with no items, and the worker keeps looking for the record at least once a second and then sends a new `feed.snapshot`. Once a turn has ended and 10 seconds later there is still no record, it becomes `feed.none`, `no_record`.
- **What Claude reads in the middle of a turn** has no user row in its record, only an attachment `queued_command`: a message of the person (`commandMode` `prompt`, origin `human`) becomes a `user` item with the time at which it was sent, a `task-notification` becomes the same `worker` item or command state as after a turn. Everything else in attachments stays out.
- **Calls of one message.** Claude records all of them first and then starts one after the other. A start record behind its full call is no item of its own.
- **Messages the record never names.** The phone keeps a delivered message below everything while it may still be waiting to be read. Once the turn is over, or a later message has been read, and the conversation has gone on for a minute, it stands at the time when it was sent. An older page can still settle it.
- **Pictures.** `welcome.features` has `feed.picture`. `pictures` of an item says how many there are and their size in pixels as they are shown, so that the phone can keep the room before they come. They are only those that stand in the assistant's own record: what the person has pasted or attached on the Mac, and what a tool gave back (a screenshot, a picture that was read, one that was made). The path of a file alone is no picture of the record. For one that a reply names the phone may ask with `path` in place of `gen`, `item` and `n`: PNG, JPEG, GIF, WebP and HEIC, with the rules and reasons of `web.file` (a relative path belongs to the folder of the session and does not leave it). `access` also means that macOS is asking the person at the Mac right now. The bytes never come with the item. `feed.picture` asks for one: `n` counts from 0, `small` is at most 720 pixels on the longer side and 90 kB, `full` at most 2400 pixels and 1100 kB, before base64. The answer is always a JPEG without any metadata, upright, on white where the original is transparent, and it is bulk traffic. An unknown item, number or generation is `error`, `gone`; one that cannot be read is `error`, `unavailable`. Three are worked on at once, the rest wait in order; those of a feed that was closed are dropped.
- Bodies in `feed.detail` are at most 256 KiB. A diff body is unified diff text.
- **Copy command.** Under the existing `feed` feature, a run with `command: ""` offers the original on demand. Send `feed.detail` with `item` equal to `@command/` followed by the run id, even when `more` is absent. The reply echoes that key and has `diff: false`. A missing, empty or truncated reply leaves the clipboard alone. The ordinary item id still fetches only the output.
- A nonempty `command` supplies a short copy when a preview would be ambiguous (exactly 200 characters) or a plain shell word can safely use `~` for the home folder. Quoted paths and here-document contents keep their recorded form. The copy preserves line breaks and applies the usual control and secret filters. The phone reports `[已隐藏]` in a short notice. With no `command`, copy `sub` locally and warn if it reaches the 200-character limit or has a truncation mark. Older bridges did not mark flattened line breaks.

Live strip, sent only while a feed is open and `turn` is `working`, at most every 700 ms and only when it changed:

```json
← {"type":"live","id":"term_a","lines":["…","…"],"at":1790000000000}
```

`lines` holds 0 to 3 lines of plain text from the visible screen, with borders, spinners and the input box removed. It is read passively. For Antigravity the first line says what its own progress line says, and the last one is what the running command has just written.

Two optional fields come with the line. `steps` is the list that the assistant is working on, in the form of the item field. It stands here as well because a long turn leaves the row of the list far outside the loaded part. `waits: true` keeps the line coming while the card waits for a command and the feed's `turn` is idle. An empty `lines` ends both.

- **A list that is ticked off.** Antigravity sends its whole list with every mark. All of them are one `plan` item at the place of the first, with `steps` and the same as Markdown in `text` for an older phone. A new message of the person begins a new item. A call that failed changes nothing.
- **Output while it runs.** A command that goes on beside the answer has `more: true` while its `state` is `running`. `feed.detail` then returns what it has written by now. The phone asks again every two seconds as long as the output is open, without pages.

## 6. Prompt

```ts
Prompt {
  id: string            // new for every appearance on screen
  optional?: true       // the assistant goes on meanwhile: messages and stop stay possible
  fp: string            // fingerprint, opaque
  kind: "approval"|"choice"|"plan"|"text"|"menu"
  title: string         // ≤ 160
  action?: {kind: "overwrite"|"notebook"|"read"|"fetch", subject: string}
  detail?: string       // command, path with optional preview, or other request details, ≤ 4 KiB. Plans allow 24 KiB
  note?: string         // what the agent says about it, for example its description of a command or a reason, ≤ 1 KiB
  warning?: string      // a warning of the agent about this request, ≤ 1 KiB. Always shown, never folded
  diff?: string         // unified diff, ≤ 32 KiB, when it is known
  preview?: "overwrite"|"append"|"replace"  // Antigravity fragments without file offsets
  step?: string         // “2/3”
  batch?: string        // opaque id shared by questions submitted together
  more?: true           // part of the question or list is outside the window
  options: [{id: string, label: string, hint?: string, endsBatch?: true, role: "accept"|"accept_more"|"reject"|"neutral"}]
  freeText: bool
  assurance: "bound"|"checked"
}
```

`accept_more` marks an option that grants more than this one request, such as “always allow”. The phone never shows it as the main button.

`action` is an optional display hint on a bound Claude approval. The subject is the file path for an overwrite, notebook edit or read, and the URL for a fetch. The bridge takes both fields from the tool and its inputs. It omits the hint if the action is unknown or the full subject is unavailable in the displayed detail. The title, detail, notes, warning, diff and choices stay intact. A phone or Home that recognizes a kind can use it for a localized heading while keeping the original request visible. Missing and unfamiliar kinds use the original wording. The hint has no effect on the fingerprint or the answer.
For a bound form with `batch`, `delivered` before the last step means the bridge has kept this answer in memory. The last step submits the whole set. A Codex form option marked `endsBatch` declines or cancels the request immediately, discarding the entries. Step numbers alone say nothing about delivery. Asynchronous Codex follow-ups never have `batch`, even when numbered.

On a Claude Code or Antigravity permission request, an answer in words refuses the request and gives the reason. A plan takes feedback. Before publishing an Antigravity question the bridge may borrow option `hint` from a complete visible panel when the entire question list, step, selection mode and all ordered labels match the bound request. The hints enter the displayed prompt's fingerprint. The screen contributes no controls or selections. Late hints are ignored so the choices stay in place.

With `preview`, each hunk of `diff` starts its own numbering. An overwrite contains the new contents and an append contains just the suffix. Neither supplies the previous file. A replacement pairs the supplied target with its replacement for each fragment, without surrounding lines. All these fields are optional display information. They add no new action.

A question with `more` waits until the whole question fits. There are no answer options or text field while it is cropped. A missing command, file target or edit preview allows only refusal. A long diff may still show whole changed lines with a truncation notice. A replacement patch gets a new prompt id.

A Codex plan uses the verified conversation’s completed turn and the visible implementation dialog. A conflicting preview prevents approval. When the text is missing the user can still stay in plan mode.

For Claude Code plans the Mac uses the Markdown file named in the dialog footer when it can verify the visible passage against that file. The fingerprint covers the full file, which the Mac reads again before answering. If verification fails, a complete preview uses its screen text. A partial preview stays in `needs_you` and can offer Esc to keep planning when the dialog is verified.

`checked` means: the Mac reads the screen again and compares the fingerprint immediately before it presses a key. This leaves a window of a few milliseconds. `bound` means that the answer travels on the request's own reply channel, see 6b.

```json
→ {"type":"answer","id":"term_a","nonce":"…","prompt":"p9","fp":"…","option":"yes"}
→ {"type":"answer","id":"term_a","nonce":"…","prompt":"p9","fp":"…","text":"…"}
→ {"type":"answer","id":"term_a","nonce":"…","prompt":"p9","fp":"…","options":["1","3"]}
```

**Several choices.** A question that allows several answers has `"multi":true`, and each of its options that can be ticked has `checked`. With `options` in an answer the worker ticks exactly these, unticks the others, adds the write-in if `text` is also present and `freeText` is true, then submits or goes on to the next question. The worker does it as one action under one nonce, and looks at the screen again after every key; if the screen is not what it must be at some point, it stops there and says so. Every id must belong to an option with `checked`. An empty list without a write-in is only valid when the agent accepts an empty answer. A single `option` still toggles or submits one step, for clients that work step by step.

## 6a. Lists

A prompt of kind `menu` shows the rows of a list on the Mac. For example, in Antigravity's `/resume` the note names the open tab (CLI or Other) and any search. A row has the conversation title as `label`, its folder or kind, steps and age in `note`, and `current: true` only where the assistant marks it `[CURRENT]`. A matching passage under a title belongs to that row. Choosing a row moves the cursor there and presses Return. `"option":"esc"` goes back or clears the search.

Two conversations with the same title can still be chosen when their notes differ. If both title and note are the same, the worker leaves those rows out of `options` and counts their places when moving to another row. The list can still be paged and closed.

When there are page keys, `flip` lists only the directions available now. Where the screen gives the position and total, `range` says which part is in view. Both fields are optional. No row has the id `prev` or `next`. A list that only scrolls by row, such as a Codex model list, keeps `more` and opens in the terminal for further scrolling.

```json
← {"kind":"menu","title":"Conversations","note":"CLI","more":true,"flip":["prev","next"],"range":"11-20 / 1658",…}
→ {"type":"answer","id":"term_a","nonce":"…","prompt":"p9","fp":"…","option":"next"}
```

An answer with `next` or `prev` has the same checks as choosing a row. The worker presses one page key, Right or Left in either Antigravity tab and Page Down or Page Up in Claude Code. It reports `delivered` when new rows appear in that direction. A list that changed before the key gives `prompt_changed`. The next answer uses the new prompt.

## 6b. Backends

The bridge talks to an assistant itself wherever it can, and to its screen where it cannot. The choice is made per session and per ability, so the messages above are the same for both.

| | How | Stays on the screen |
|---|---|---|
| Codex | a server of its own for every window started here (`bridge/codex_host.py`), or the shared one of a window started by hand (`bridge/CODEX_SERVER.md`) | the first message of a new window, its plan dialog, slash commands |
| Claude Code | a module that a session started here loads (`bridge/claude-link/README.md`) | plan approval, files, slash commands, sessions started without the module |
| Antigravity | the local server of its own process (`bridge/AGY_LINK.md`) | the first message of a new window, model and effort, slash commands |

- **Never into a conversation the window does not show.** Codex names it in its title, Claude's module is part of the process, Antigravity holds a lock for it. This is checked again before every write. While it changes, messages wait; if it is not certain, the text is typed into the window, where the user sees it.
- One action has one driver. What may have been written is `unknown` and is never tried again in the other way.
- Blocking questions come first. A request that Codex leaves to the terminal does not disable another request’s reply channel. A terminal-only request can appear as `needs_you` without a prompt or screen excerpt.
- Codex submits each asynchronous answer immediately. Skip dismisses one question locally. A timed question keeps its identity as the countdown changes. Notes, confirmed empty answers and optional form fields use ordinary options and text. The note can name the worker when the assistant identifies it.
- For a bound Codex answer, `delivered` can mean that the request was resolved while the reply was in flight. The phone reports resolution without claiming which client answered.
- A draft in the input field of the Mac does not stop a message through a backend. It stays where it is.
- Somebody who scrolls up, searches or opens a page at the Mac is not asked anything. While a backend carries the requests, something unrecognised over the editor leaves the state of the card alone, unless Herdr reports a request or the assistant left one to the terminal. Keys still wait for that page.
- `delivered` for a message into a running turn means that the assistant has it in its queue.

After ten continuous seconds in which an ordinary text message would go through the terminal, a session card may carry `fallback`. `reconnecting` means this bridge lost a backend it had for this window. `reopen` means Claude Code has run for over 30 seconds, its version supports the module and no relay has ever appeared for this process. Other terminal routes use `terminal`. The field is absent for shells, starting or stopped windows, stale lists, open questions and messages the backend would take or wait for. It describes the route only and gives no permission to write.

## 7. Actions and results

```json
→ {"type":"send","id":"term_a","nonce":"…","agent":"claude","key":"…","text":"…","mode":"submit","madeAt":1790000000000}
→ {"type":"stop","id":"term_a","nonce":"…","turnAt":1790000000000}
→ {"type":"launch","kind":"codex","ref":"term_a","path":"~/work/api","access":"full","text":"…","nonce":"…"}
→ {"type":"rename","id":"term_a","title":"…","nonce":"…","agent":"claude","key":"…"}
→ {"type":"close","id":"term_a","nonce":"…","agent":"claude","key":"…","working":true}
← {"type":"result","nonce":"…","status":"delivered","code":"","message":"","id":"term_a"}
```

| status | Meaning |
|---|---|
| `delivered` | Written to the terminal, or for `answer`, `stop` and `close`, also seen to take effect |
| `rejected` | Nothing was written. `code` says why |
| `unknown` | It may have been written. Never retried automatically |
| `pending` | Accepted and still being carried out. Not final: the phone keeps the entry and asks again with `outcome` |

Codes: `gone`, `changed`, `draft`, `busy`, `prompt_pending`, `prompt_changed`, `expired`, `invalid`, `too_long`, `offline`, `mismatch`, `not_running`, `unavailable`. `message` is a short Chinese sentence for the user.

**At most once.** Before any effect the worker reserves the nonce in a ledger that survives restarts:

- SQLite at `~/.config/herdr/iphone-net/ledger.db`, mode 0600, WAL off, `synchronous=FULL`.
- Row: nonce, terminal id, action type, HMAC-SHA256 of the normalized action with a random key stored in the same 0600 directory, status, times. No text is stored.
- A repeated nonce with the same HMAC returns the recorded result and has no effect. With another HMAC: `rejected`, `mismatch`.
- A row that is still reserved when a new worker starts becomes `unknown`.
- Rows are kept for at least 48 hours, and the newest 5000 rows are kept regardless of the clock. A `send` whose `madeAt` is older than 12 hours, or more than 5 minutes in the future, is `rejected`, `expired`.

The phone may resend `send` with the same nonce after a reconnect. It never resends `answer`, `stop`, `close`, `launch` or terminal keys by itself; it may ask for their outcome with `{"type":"outcome","nonces":["…"]}`, which returns one `result` for each known nonce and `rejected`/`gone` for an unknown one.

**The right recipient.** `send` names the agent the user was writing to, and the `key` of the card. When the terminal now runs something else (above all a plain shell after the agent has ended), the worker rejects with `changed` and writes nothing. A different `key` is accepted in one case only: the message was written while this same agent had not reported a conversation yet, and it has one now. After `/clear` or a new conversation the result is `changed`, and the user decides whether to send it again. A message for a shell is accepted only with `"agent":"shell"`. A `send` without `agent` is `rejected`, `invalid`.

**Rename.** With `history.recall` the phone sends the `agent` and `key` of the card shown when editing began. The worker compares both immediately before changing the pane label and again before saving a conversation name. A different recipient gives `rejected`, `changed` before the pane write or `unknown`, `changed` after it. Neither saves a name. An older phone that omits both fields changes only the pane label. Supplying just one field is `invalid`.

**Closing several.** `close` may carry `"clean": true`. It is then refused with `draft` while the editor of the assistant holds text that nobody has sent. An older bridge ignores the flag, so the phone closes several only with `close.clean` in `welcome.features`.

**A message that was thrown away.** When the assistant had only queued a delivered message and dropped it, the phone gets a second `result`, `rejected`, `dropped`, with `late: true`. Only this unasked one is `late`. The answer to an `outcome` or to the same `send` again is the plain result, because that phone may never have heard that it was delivered.

**Starting over from this phone.** When the phone submits `/clear` or `/new` alone to one of the three assistants, it queues later messages in that window without a key. Once the command is delivered and a fresh card shows the same assistant in a new conversation, the phone binds those messages and the new draft to that conversation in order. An empty new page can have only a provisional key. Its later `was` binding still names the same conversation. If no successor appears within 10 seconds of delivery, the phone uses the original recipient and the worker checks it as usual. An unsuccessful or uncertain command stops the waiting messages for review, as does a different assistant, a missing window or a return to a key the phone already knew. The phone saves the wait across restarts. Earlier messages and commands entered on the Mac keep the usual recipient checks.

**Not final.** An `error` with code `busy` and a nonce is not a result: the phone keeps the entry and sends it again later with the same nonce. A nonce that the ledger knows is always answered from the ledger, before any limit is checked.

**Paste, look, then Enter.** Before the paste the agent's input field must be on the screen and empty; suggestions in grey do not count as text. When the editor still shows exactly what this worker just submitted to the same recipient and foreground process group, the worker waits for it to clear for up to 2 seconds from Enter. Seeing the editor empty once ends that wait, even if the same text is typed again. If the text stays or a different draft is there, the worker returns `rejected`, `draft` without writing anything. An input field that cannot be recognised for 2 seconds: `rejected`, `unavailable`. After the paste the worker reads the screen again and presses Enter only when it is still the same agent, no dialog is open and the field holds this text (or the agent's placeholder for a long paste). For a short, plain message it may press Enter before the usual 300 ms only if two identical views at least 40 ms apart show the exact, complete text in the editor. Other pastes keep the usual wait and a fresh check. Otherwise the result is `unknown` with a message that the text may be in the input field; the next `send` then finds the field not empty and is refused with `draft`, so two texts are never joined.

**Waiting for the editor.** This extension replaces the two 2-second waits above. Before the first key, paste or dispatch, a temporary refusal keeps the same reservation for at most 8 seconds from the first refusal. The worker checks on screen events and after 60, 120, 250 and then 500 ms between checks. It releases the terminal between checks and keeps sends to that window in order. A known question, a local draft, a changed recipient or expiry ends the wait. An exact echo of the previous submission can be recognised for 8 seconds from Enter, until a different or empty field is seen.

After 1.5 seconds of waiting the worker sends one interim result with a short explanation, for example

```json
← {"type":"result","id":"term_a","nonce":"…","status":"pending","code":"waiting","message":"正在等输入框就绪。"}
```

The final result follows under the same nonce. After pasting, the worker can spend up to 8 seconds within that action checking an incomplete repaint. Another draft, disappearance of the verified text, a dialog, a list that takes the keys, another process or conversation, or expiry ends verification with `unknown`. A readable editor requires the complete match even with `sure`. A delayed check cannot rely on a cursor change or a partial match. No paste is repeated and no Enter is scheduled after the action or a restart.

For Claude Code and Antigravity the worker appends one space after an odd number of trailing backslashes so Return submits the message. For Codex a multiline paste too tall for the window can be padded to 1,001 characters to obtain a counted fold. Codex trims those spaces on submission. Clipped text alone never proves a match.

**One arbiter for all clients.** The phone and the Mac home run separate workers. Every write to a terminal happens under a lock file shared by all workers of one Herdr, and answered prompts are noted there, so that an answer to a prompt that another client has just handled is `rejected`, `prompt_changed`, even when an identical prompt follows. Screens are read one after the other under this lock. For an answer the last look at the screen, the check of the foreground program, the note and the key press happen under one lock without a pause; when more than 250 ms lie between the look and the key press (measured with a clock that goes on during sleep), nothing is pressed.

**An answered prompt stays answered.** It can only be answered again after the worker has clearly seen something else: the agent's input field, the agent at work, or a different prompt. An unreadable, cut or unknown screen is no evidence. When a prompt stays on the screen after its answer, the card has `needs_you` without `prompt`, and the phone offers the terminal.

**Only known questions become buttons.** A prompt is offered when its question is one of the agent's known ones, or the neutral “Do you want to proceed?” under a heading that is shown to the user. The question whether a folder is trusted is one of them. Everything else (sign-in, payment, unknown wording) is `needs_you` without `prompt`.

**A closed connection does not cancel a `send`.** People tap send and lock the phone. Once a `send` or `rename` has reached the worker it is carried out, whether or not the phone is still connected, and the recorded result is returned when the phone asks again. `answer`, `stop` and `launch` are dropped with `offline` (for `answer`: `prompt_changed`) when the connection ended before their first effect.

**launch with a first message.** `launch` may carry `text`, with the rules of `send`. The worker creates the session, starts the agent, waits until it is ready, and submits the text once, all under the one nonce. When the session was created but the text could not be submitted (a dialog that the launch does not answer, or not ready within 20 seconds), the result is `delivered` with code `not_sent`: the phone then puts the text into the new session's draft. As soon as the session exists, a `result` with status `pending`, `"created":true` and `id` is sent, so that the phone can open it; the final `delivered` follows when the text was submitted, or `delivered` with `not_sent`. Without `text` there is only the final result. Other writes to this session wait or are `busy` until then. A session created this way marks its first user item with the nonce.

**launch.** While Herdr says that the new shell is not at its prompt yet, the agent start is retried for up to 10 seconds; no other error is retried. When only the shell could be created, the result is `delivered` with code `busy` and a message that says so. `ref` is optional. Without it the new session opens in the focused workspace, in the home directory. With an unknown `ref`: `rejected`, `gone`. `path` is optional and is the `path` of the card the user chose: when the folder of `ref` is another one now, the result is `rejected`, `changed`, and nothing is created.

**Reopen.** With `reopen` in `welcome.features`, one confirmed launch can upgrade a running Claude Code conversation whose card says `fallback: "reopen"`.

```json
→ {"type":"launch","kind":"claude","reopen":"term_a","key":"<card key>","agent":"claude","turnAt":1790000000000,"nonce":"…"}
← {"type":"result","nonce":"…","status":"delivered","code":"","message":"","id":"term_b","key":"<resumed card key>"}
```

The phone echoes the card’s `stateAt` as `turnAt`. The fields `ref`, `path`, `folderKey`, `resume`, `text`, `access`, `model` and `effort` are invalid on this form. The bridge checks the original process and argument vector, Claude’s active session record, an empty editor, the turn, questions, menus, background activity, workers, folder and resumable history. Another open copy or an ambiguous check gives a rejection before exit. The replacement uses `--resume <id>` and adds the relay module. The bridge preserves the original permission switches, model, effort, permission mode, settings, extra directories and plugin directories. It also preserves `--setting-sources`, `--append-system-prompt`, `--agent`, `--fallback-model`, `--mcp-config`, `--verbose`, `--chrome`, `--no-chrome` and `--ide` as literal arguments. Files and directories must exist. Settings and MCP configuration can also be inline JSON objects. The explicit conversation id replaces `--continue` / `-c`, a bare `--resume` / `-r`, or a resume of this same id. A different id or an unrecognized argument prevents reopening.

The bridge creates an ordinary tab with its shell in the same workspace and folder. Once that shell shows its prompt, the bridge checks the original Claude again and submits its own `/exit`. If preparation or the last check fails, the bridge discards the new tab when it can still identify its unused shell. Only after the exact original PID has gone does the bridge call the usual `agent.start` in the new shell. The normal full-access folder-trust guard applies. The terminal locks and the conversation’s resume claim cover the handoff. Loss of the phone connection after exit was issued leaves it running.

After the matching relay connects, the bridge tries to close the old terminal. It must still contain its original foreground shell, with no child process, terminal echo enabled and an empty prompt matching the one observed in the new shell. If any check is inconclusive, the old terminal stays open. The cleanup result does not affect delivery.

A delivered result identifies the resumed terminal. This bridge also includes its recipient key after the live relay confirms the conversation. Clients also accept the original terminal id when a bridge preserves it. The phone journals the launch before sending and asks for its outcome after a reconnect or restart. A known failure to restart after exit reports “对话已关闭，但没能重新打开，可以在历史里找到它”. The original history record remains available through section 12.

When the chosen card has `folderKey`, the phone echoes it with `ref` and `path` in `launch`. The Mac compares it with the full folder at creation. An unknown or mismatched key returns `rejected`, `folder_gone` without creating a window. With older peers the display path check still applies.

Before launching with a first message, the phone asks for confirmation of careful built-in commands such as `/logout` and `/exit`. If a sign-in or update needs manual input, the worker releases the terminal and returns `not_sent` while the draft is still untouched.

**access.** `launch` may carry `access`. It has no meaning for a shell.

| access | Meaning |
|---|---|
| `full` | The default, also when the field is missing. The assistant never asks before it acts: `claude --dangerously-skip-permissions`, `codex --dangerously-bypass-approvals-and-sandbox`, `agy --dangerously-skip-permissions`. The choice of this mode for this folder also answers the assistant's one question at its start, whether the folder is trusted: the worker answers it with yes, once, and only when the question is the known one, names the folder of this launch or the repository around it, and appears in the terminal that this launch has just created, before anything else happened there |
| `ask` | The assistant starts without these switches, as the user has set it up on the Mac. The question about the folder is shown to the user like any other known question |

The user makes this choice in the panel that starts the session, on the phone and on the Mac. The panel says what `full` means, and it remembers the last choice on that device.

History uses the default for the assistant of the selected conversation unless the person chose an override. Private Codex launches pass the chosen directory to the remote server and terminal, including on resume. A folder with no trust decision can therefore ask for consent under `ask`. Under `full` the same startup guard applies as for other launches.

**The question about the folder.** “Trust this folder?” of the three assistants is a known question, `kind` `approval`, with the folder in `detail` and the answers yes (role `accept`) and no (role `reject`). Its buttons follow the rules of every other prompt. A sign-in, a payment or any other question at the start is still `needs_you` without `prompt`.

**send.** `mode` is `submit` or `fill`. Maximum 16 KiB, no control characters except line feed. For agents: `agent.prompt` when no prompt is pending; `rejected`/`prompt_pending` otherwise. For shells: bracketed paste, then Enter. The delay before Enter must not block other work. The phone asks the user to confirm shell commands as it does today.

**stop.** The optional `turnAt` is the `stateAt` of the card the user saw. If the running turn began later, the worker returns `rejected` with `not_running` without pressing a key. Only when the main turn is running and no prompt is on screen: one Esc. `delivered` only when the turn has really ended (Herdr's state, or the agent's own line about the interruption), `unknown` after 5 seconds. A turn that ended by itself before the key press: `rejected`, `not_running`.

**close.** Ends the program in the terminal and takes the terminal away; Herdr takes an emptied tab and an emptied workspace away with it. The agent's own record of the conversation stays on the Mac and can be resumed there. `agent` and `key` name the recipient, as for `send`; when they differ nothing is closed: `rejected`, `changed`. `working` is `true` when the user was told that running work ends with it. A session that is at work or waits for an answer is closed only then, otherwise `rejected`, `busy`, so that a confirmation given for a resting session never ends a turn that began meanwhile. For a shell the phone always says so and sends `true`. `delivered` means that the terminal has really gone from Herdr's list. A terminal that is already gone: `rejected`, `gone`. The home pane of Herdr Link is never in the list and cannot be closed. Like `stop`, it is dropped with `offline` when the connection ended before its effect, and the phone never resends it by itself.

Running and waiting workers count as work. An inconclusive screen inspection returns `rejected`, `unavailable` with a message explaining that nothing closed. A further confirmation for the same recipient warns that unfinished work will stop before sending `working: true`.

**nonce in the feed** is a hint for the display only. It joins the local bubble with the recorded message; it never changes the outcome of an action.

## 8. Terminal

Used only while the terminal view is visible.

```json
→ {"type":"term.open","id":"term_a","cols":48,"rows":30}
← {"type":"term.ready","id":"term_a"}
← {"type":"term.frame","id":"term_a","cols":48,"rows":30,"full":true,"bytes":"<base64>"}
→ {"type":"term.size","id":"term_a","cols":48,"rows":40}
→ {"type":"term.key","id":"term_a","n":5,"key":"up"}
→ {"type":"term.text","id":"term_a","n":6,"text":"l"}
→ {"type":"term.scroll","id":"term_a","direction":"up","lines":6}
→ {"type":"term.history","id":"term_a","lines":384}
← {"type":"term.history","id":"term_a","lines":["…"],"hasMore":true}
← {"type":"term.echo","id":"term_a","n":6,"echo":true}
→ {"type":"term.close","id":"term_a"}
← {"type":"term.closed","id":"term_a","code":"closed"}
```

Keys: `enter`, `esc`, `tab`, `shift-tab`, `space`, `backspace`, `delete`, `up`, `down`, `left`, `right`, `shift-left`, `shift-right`, `home`, `end`, `pageup`, `pagedown`, `f2`, `f4`, `ctrl-]`, and `ctrl-a` to `ctrl-z`. The worker also accepts the queue shortcuts as `shift+left`, `shift+right` and `ctrl+]`. Anything else is refused.

- The terminal controller is released as soon as the phone closes the view or the connection ends, so the Mac window returns to its own size.
- `view` is a number the phone chooses for each `term.open` and adds to every `term.*` message; the worker returns it in every `term.*` message, and both sides ignore messages of another view.
- `term.closed` can arrive before `term.ready`, for example with `code` set to `busy`. It ends the matching opening immediately, even while the phone is showing a cached picture.
- The phone requests up to 2,048 lines of `term.history`. The bridge also limits a reply to 262,144 bytes of UTF-8 text including three bytes per line. `hasMore` can remain true at either limit.
- `n` counts up inside one `term.open`. Keys are never resent. While an action such as `send` or `answer` is being carried out on the same terminal, keys are dropped, not queued, and `term.echo` for them carries `"dropped":true`.
- `term.text` and `term.key` may carry `agent` and `to`, the recipient `key` of the card: a paste says for whom it is. The worker compares both with who is in the terminal immediately before the write. When they differ nothing is written, and `term.echo` carries `"dropped":true`.
- Text that a program hides (SGR 8) never leaves the Mac as readable text: in `term.history` it comes as blanks.
- The terminal view is manual control: what the user presses there goes to whatever is on the screen.
- `term.echo.echo` is `true` only when the foreground program is a plain shell prompt with echo on. The phone shows predicted characters only while it is `true`, or in a shell after the first typed character of the current line has really appeared at the cursor in a frame (zsh switches echo off while it edits a line, so the flag alone is never `true` there). A password never appears, so it is never shown.

## 9. Preview

`preview.open`, `preview.close`, `preview.ready` and `preview.error` keep their v1 shape and stay in the Go host.
Detected local links arrive as `{"type":"links","id":"term_a","urls":["http://localhost:5173"]}`.

With `web` in `welcome.features`, the phone can open a mounted file through `web.file` and the HTTP tunnel in [web.md](web.md). Plain text, PDFs and raster images need only the file connection. Local web apps, HTML and SVG can also use `web.watch` for discovery of other ports.

For plain text over 1 MiB, the Mac returns at most the first 1 MiB with `X-Herdr-Truncated: 1`. A large `.log` also advertises `X-Herdr-Tail: available` on that response. Only then may the phone repeat the GET with `X-Herdr-Tail: 1` to read at most the last 1 MiB. The Mac marks that part with both `X-Herdr-Truncated: 1` and `X-Herdr-Tail: 1`. The cut preserves whole UTF-8 characters. A file that has become small is returned whole without either header. No header is required from older clients or hosts. The phone labels the part and size while it is visible and never exports a part as a complete file.

## 10. Python interfaces inside the bridge

```python
# mac/bridge/feed/__init__.py
class FeedUnavailable(Exception): reason: str      # no_record | ambiguous | unsupported

def open_feed(agent: str, ref: dict | None, cwd: str, roots: Roots) -> Feed
#   ref is Herdr's agent_session object or None

class Feed:                                        # used from one thread, never blocks on the network
    gen: str
    def snapshot(self, limit: int) -> Batch
    def poll(self) -> Batch | None                 # None: nothing new. Batch.reset: gen changed
    def since(self, gen: str, cursor: str) -> Batch | None   # None: cursor is not valid any more
    def before(self, item_id: str, limit: int) -> Batch
    def detail(self, item_id: str) -> Detail
    def title(self) -> str | None                  # from the record, one line, ≤ 96; cheap to call after poll()
    def close(self) -> None

@dataclass
class Batch:  gen: str; cursor: str; items: list[dict]; has_more: bool; turn: str; reset: bool = False
@dataclass
class Detail: body: str; diff: bool; truncated: bool
@dataclass
class Roots:  claude: list[Path]; codex: list[Path]; agy: list[Path]; home: Path
```

`Roots` lists agent home directories, not the folders inside them: Claude config directories that contain `projects/` (default `~/.claude`), CODEX_HOME directories that contain `sessions/` (default `~/.codex`), Antigravity directories that contain `conversations/` (default `~/.gemini/antigravity-cli` and `~/.gemini/antigravity`).

```python
# mac/bridge/prompts.py
@dataclass
class Screen: text: str; ansi: str; cols: int; rows: int; scrolled: bool
@dataclass(frozen=True)
class State:  focus: str | None = None; checked: tuple[str, ...] = (); draft: str = ""; mode: str = ""
@dataclass
class Parsed: prompt: dict; actions: dict[str, list[Step]]; base: str; state: State
#   prompt without id; option id → steps; base: fingerprint without focus, checked marks and draft
@dataclass
class Step:   keys: list[str] | None = None; text: str | None = None; recheck: bool = False
              before: State | None = None                      # exact state required before this step
              commits: bool = True                             # False only for keys that cannot decide anything

def parse(agent: str, screen: Screen) -> Parsed | None         # None: no prompt that is safe to show
def ready(first: Parsed, now: Parsed | None, step: Step, text: str | None) -> bool      # pure
def live_lines(agent: str, screen: Screen) -> list[str]
def looks_open(agent: str, screen: Screen) -> bool             # some dialog or picker seems to hold the input
```

The worker owns `prompt.id`, the comparison before each step, and all input. `parse` is a pure function.

Free text: `Parsed.actions` has the reserved key `"text"` when `freeText` is true, and no option may use that id. Its steps contain exactly one `Step(text="$text")`. The worker replaces the whole value `$text` with the validated user text and inserts it as a paste, never as single keys. Any other literal in `Step.text` is typed as it is. Without the key `"text"`, a text answer is `rejected`, `invalid`.

**Multi-step answers.** `prompt.fp` covers everything, including focus, checked marks and draft. `base` covers the same content without those three, so it stays equal while the worker moves the focus or types.

- Before the first step the worker reads the screen again and requires the full `fp` to be equal.
- Before every later step it reads again, for at most 800 ms while the screen repaints, until `ready(first, now, step, text)` is true. `ready` requires `now.base == first.base`, and `now.state == step.before` when `before` is set, with `$text` in `before.draft` replaced by the user text. A later step with `commits=True` must have `before` set; otherwise `ready` is false.
- When it does not become ready: if no step with `commits=True` was sent, the result is `rejected`, `prompt_changed`; otherwise `unknown`. The worker sends no clean-up keys.

**A dialog that was not recognized.** Herdr reports `idle` or `done` for some open dialogs, for example a multi-select question or a field that is being typed into. `looks_open` is broad where `parse` is strict: it is true when the bottom of the screen has the marks of any dialog, picker or menu, such as a cancel or select footer or a caret in a numbered list. When it is true and `parse` gives nothing, the card is `needs_you` without `prompt`, and `send`, `fill` and `stop` are `rejected`, `prompt_pending`. Text must never be pasted into an open dialog.

## 11. Crew: workers behind a session

A session of any of the three assistants can direct many workers. The main conversation then looks idle while the work goes on. The phone shows the crew as part of the session.

| Host | Workers | Read from | Reader |
|---|---|---|---|
| Claude Code | Codex and Gemini through Fugato, Claude's own subagents | below | `crew.py` |
| Antigravity | Codex and Claude through Anti-Fugato, its own subagents | `<agy root>/plugin_data/anti-fugato` (`index.json`, `jobs/`, `instances/`, `journal.json`), the conversation database | `crew_agy.AgyCrew` |
| Codex | Claude and Gemini through Codex Fugato, its own sub-agents | `<CODEX_HOME>/plugin_data/codex-fugato`, the same format; the rollouts of the host and its children | `crew_agy.CodexCrew`, `crew_codex.Native` |

`crews.Reader` picks one by the assistant and the id of its conversation, never by a folder. A job counts only when its own `host`, conversation root and backend fit. The conversations of Codex and Antigravity show the same `worker` items as Claude's (`feed/_fugato.py`, `feed/_rollout.py`), also from the records alone. The rest of this section describes Claude Code.

**Fugato Live on the Mac.** `crew_live.Live` uses the same session, worker, lease and verdict decisions locally. It can show a parent’s assignment, recorded rounds, command results on demand and posts in rooms chaired by the session. It filters terminal controls, secrets and private instructions. The phone receives only the existing `crew` and `crew.detail` messages. Panes marked `hd_live=1` have no card, feed or input target. In the local log, merge updates by entry id and room posts by number. Replace the displayed window when `reset` is true, including when an earlier question arrives after later activity or the reader has dropped an old window.

In Live, a question has `text`, `options` (a list of strings), `state` (`running`, `answered`, `expired` or `stopped`) and, when known, `expiresAt` in milliseconds. Only a running question has time left. Reports carry their round’s `state` and any `verdict`. An unfinished command in a finished round becomes `stopped` without an exit code. Entries with `more: true` have an opaque string `revision`. Drop cached output when that changes or the output disappears. Truncated output keeps its last lines, including standard error.

The bridge reads Claude's `<session>/subagents/agent-*.{meta.json,jsonl}` and Fugato's files for the same Claude session. All sources are read-only.

- With a v1 `<fugato data>/crew/<sessionId>/session.json` marked `complete: true`, only `jobs/<jobId>.json` entries in that index identify workers. The bridge reads the journals named by those entries and the active run pointer in `state/run-sessions/<sessionId>.json`. Removing an entry removes that job from the session.
- If the manifest is missing, unreadable, incomplete or unsupported, the bridge also scans `state/*/jobs/` and `state/*/runs/` for this session. A marker in `sessions/<sessionId>/` for an existing job without an index entry also enables this fallback after a downgrade. Valid v1 entries take precedence over scanned jobs.
- An entry supplies identity, state, times and round even when the private job record is unavailable. Private records and result files add activity, question text, tools, tokens and report details. The bridge checks ownership and only follows references to the matching job or run under `state/<workspace>/`, without following symlinks.
- A dead process or an expired lease stops an active indexed worker. After wake, Fugato has five seconds to renew leases. Older Fugato versions can finish or renew a job without updating the index. In that case the bridge uses the private record if it shows a finished turn or a live process with a valid lease. Without a process or a current lease, two hours of silence stop a worker. Fresh activity brings it back. An expired pending question returns the worker to running. A turn that ended needing input stays waiting.

```ts
Worker {
  id: string            // the Claude agentId; “job-<first job id>” for a Fugato job without one. Same value as Item.worker.id
  name: string          // “Goudsmit”; for an unnamed subagent its description
  backend: "codex"|"gemini"|"claude"
  task: string          // ≤ 120, the short description given at dispatch
  model?: string        // display name, for example “gpt-6.3-astra”
  effort?: string
  speed?: "fast"|"normal"|"ultrafast"
  state: "running"|"waiting"|"done"|"failed"|"stopped"
  startedAt: int        // first dispatch
  roundAt: int          // start of the current or last round
  endedAt?: int
  round: int            // 1 for the first assignment, +1 for each follow-up job
  activity?: string     // one line, ≤ 160: what it is doing now
  activityAt?: int
  movedAt?: int         // Unix seconds on the Mac, unlike the other timestamps
  question?: string     // ≤ 500, only while waiting
  asking?: {at?: int, expiresAt?: int, options?: string[]} // question times in Unix milliseconds
  summary?: string      // ≤ 300, first lines of its latest report
  verdict?: "accepted"|"rework"|"reassigned"   // latest journal verdict for its latest finished round
  tools?: int; tokens?: int
}
Run { goal: string, startedAt: int, criteria: int, closed?: "passed"|"blocked"|"abandoned", mode?: "ultra"|"pair"|"duel"|"roundtable" }
```

```json
← {"type":"crew","id":"term_a","run":Run|null,"workers":[Worker]}
→ {"type":"crew.detail","id":"term_a","worker":"<id>","nonce":"…","logRev"?:"…"}
← {"type":"crew.detail","id":"term_a","worker":"<id>","nonce":"…","logRev":"…","unchanged":true}
← {"type":"crew.detail","id":"term_a","worker":"<id>","nonce":"…","logRev"?:"…","log":[{"at":int,"kind":"message"|"command"|"edit"|"tool"|"report"|"question"|"answer","text":"…","round"?:int,"resolution"?:"answered"|"expired"}],"report":{"summary":"…","files":["…"],"checks":int,"failedChecks":int,"commands"?:int,"failedCommands"?:int,"unresolvedCommands"?:int,"cumulative"?:true,"verification"?:["…"]}|null}
```

- `crew` is sent after `feed.open` and then whenever it changed, at most every 500 ms, while that feed is open. It is always complete: at most 60 workers, running and waiting ones first, then the latest. `crew.detail` is bulk: at most 120 log entries of 600 characters each.
- `movedAt` gives the last recorded activity of an active worker in whole seconds since 1970 on the Mac. Omit it when unknown and for queued work. A queued job retains the compatible `running` state and says “排队中” in `activity`. A lease renewal alone does not advance `movedAt`.
- With `crew.detail.rev` in `welcome.features`, a phone holding the last full window may echo its opaque `logRev` (up to 64 printable characters). Only a matching revision of the same worker, run and round with the same log and report can return `unchanged: true`. That reply echoes the revision and omits both bodies. Keep the displayed window. A missing or different revision gives a full reply. Older phones omit the request field and older bridges always send full replies. Discard the window on a changed feed generation, worker, run or round. Mark a retained window stale on refresh failure.
- **Report evidence.** Under the existing `crew` feature, `report` describes the latest round only. Earlier reports can remain in `log` with their own optional `round`. `commands` counts recorded commands, including searches. `failedCommands` counts explicit failures and nonzero exits. `unresolvedCommands` counts the disjoint subset without an outcome, including interrupted and still running calls. An absent count gives no evidence. Use the current round when identified. A retained total that cannot be split by round carries `cumulative: true` (“累计”). A transferred job never supplies evidence from the old owner.
- `verification` contains the worker’s own statements (up to 32 strings of 600 characters), shown separately as “它说验证过”. A successful command alone proves no check passed. Older phones compute passes by subtraction, so `checks` and `failedChecks` both carry the number of recorded failures or zero. Older bridges mixed commands and claims in these fields. Show them as older records without inferring passes. An empty file list means no changes were recorded.
- A new `feed.snapshot` on the same subscription is followed by the current `crew` even when the roster has not changed. A replacement generation can therefore discard the previous roster.
- Stopped workers retain their own state in the roster. On the local Home connection a roster of only stopped workers has four zero counters, so Home can still open it.
- **State of the card.** While at least one worker is running or waiting and the main conversation is idle, the card's `state` is `working` and `activity` is, for example, “5 个 worker 在跑”. A dialog of the main session still wins: `needs_you`.
- A waiting worker asks the main session, not the user. The phone shows the question and never answers it. Optional `asking` gives the recorded question time, deadline and up to eight short option labels. The oldest known open question comes first. Within a round, duplicate activity and history records are merged by question id. A log question’s optional `resolution` distinguishes an answer from a timeout.
- **Feed items.** Dispatching an agent, sending it a message and its completion are `kind: "worker"` items, not tools with raw arguments: `label` is the name, `sub` the task or the first line of the message, `text` the readable summary of a report, never its raw JSON. Automatic notifications never appear as messages from a person.
- A finished item may carry a one-based `worker.round` from the receipt. Open the selected item by its generation and item id through `feed.detail` when `more` is true. Keep its own `text` if detail is unavailable, even if the job has disappeared. `worker.id` links separately to the current worker and can be shared by several reports.
- The reader ignores unknown index versions and unsupported private records. It never writes, never runs `fugato`, and never shows full prompts, developer instructions or environment values.

```python
# mac/bridge/crew.py
class Crew:                                        # one per Claude session, used from one thread
    def __init__(self, session_id: str, roots: Roots, fugato: list[Path])
    def poll(self) -> dict | None                  # the crew message without type and id; None: unchanged
    def counts(self) -> dict                       # for the card
    def detail(self, worker_id: str) -> dict       # log and report
    def close(self) -> None
```

## 12. Daily use: old conversations, commands, files, sending in every case

`welcome.features` names what the Mac can do: `history`, `commands`, `files`, `send2`, `menu`. Without a name the phone does not show the part. Everything below follows the rules of sections 2, 3 and 7 (nonces, ledger, recipient, one arbiter).

### Old conversations

```json
→ {"type":"history.list","nonce":"…","query":"","agent":null,"folder":null,"after":null,"limit":40}
← {"type":"history","nonce":"…","items":[{"ref":"h_…","agent":"claude","title":"…","at":1790000000000,"folder":"herdr-link","path":"~/Documents/herdr-link","turns":12,"last":"…","open":"term_a"|null}],"after":"…"|null}
→ {"type":"launch","kind":"claude","resume":"h_…","access":"full","nonce":"…","text":"…"}
```

- Sources: the conversations that the three assistants keep on this Mac themselves. Sub-agents, workers of Fugato, runs without a person (print, exec and SDK mode, where the record says so) and empty ones are left out. Newest first. `query` looks in title, folder and the first and last message, without case; several words all have to occur.
- By default only what can be continued: conversations whose folder is missing, temporary or hidden (a part that begins with a dot) appear only while searching, with `gone: true` when the folder is missing. Continuations and equal forks of one conversation are one entry. `turns` is left out when it isn't known for certain.
- `title` as in the inbox. `last` is the first line of the last message, at most 200 characters. `at` is the last change.
- With `history.recall` in `welcome.features`, a successful `rename` with the recipient fields of section 7 can supply `title` even after closing the pane. The Mac keeps the chosen name under an opaque key for the verified assistant, store and conversation. No window id, transcript or preview is saved for this. An unresolved or ambiguous session gets only the pane rename. A linked Claude continuation uses the most recent rename along its chain. Independent forks keep their own names. Search includes the chosen name and the original title.
- With that feature, `history.list` accepts optional `before`, a decimal string of milliseconds since 1970. Results have `at < before`. Keep it unchanged with each cursor. For 上周 the phone chooses the preceding local Monday through the start of this Monday, excluding the latter. It stops when results cross the lower bound. Older bridges receive the usual request and the phone checks both bounds.
- A search result may also carry `match: {"field":"first","text":"…"}`. The field is `first`, `last`, `title` (the original title) or `name` (the chosen name). The single line around a hit is at most 120 characters. It replaces only the displayed preview. It leaves `last` and the unfiltered page kept on the phone unchanged.
- `ref` is made by the worker, opaque and only valid for this worker's life; an unknown one is `rejected`, `gone`. The phone never sends a path or an id of its own.
- `open` names the session when the conversation is open in Herdr now. A `launch` with such a `ref` starts nothing: `delivered`, `id` of that session, code `open`.
- Optional `openKey` is the recipient key sampled together with `open`. The phone checks it against the current card before opening a session directly. With older bridges it compares the card from before the list request. When the owner changes it asks the Mac via `launch.resume`.
- While another worker is starting the same conversation and its terminal has no confirmed session yet, a second resume returns `rejected`, `busy`. The reservation lasts at most 20 seconds after creation.
- `launch` with `resume` starts in the folder of the conversation (`folder_gone` when it no longer exists), with `claude --resume <id>`, `codex resume <id>`, `agy --conversation <id>` and the switches of `access`. `ref`/`path` of a normal launch are not allowed together with it. A warning of the assistant that the conversation is open elsewhere is shown to the user like any other text; the worker does not answer it.
- The list is an index in memory, built in the background at the first `history.list` and kept current. A name given by `rename` is in the very next answer. The first page comes within 300 ms when the index is there, and within 2 s the first time, with what is known until then and `after` set. It never delays a message of a session.

### Commands

```json
→ {"type":"commands.list","nonce":"…","id":"term_a"}
← {"type":"commands","nonce":"…","id":"term_a","rev":"…","items":[{"name":"/compact","hint":"[要点]","about":"把前面的对话压缩成摘要","source":"builtin"|"project"|"user"|"plugin"|"skill","asks":false,"careful":false}]}
```

- Built-in commands come from a table in the bridge, checked against the installed versions, with a short Chinese line. The user's own commands, skills and prompts are read from the places where the assistant itself looks, with their own description. Skills of a plugin that is switched on carry its name: `/fugato:pair`, `$codex-fugato:fugato-pair`, `/anti-fugato:codex-pair`. Only names that the assistant would offer. `name` is exactly what has to be sent: skills of Codex begin with `$`, everything else with `/`. The phone lists all of them after `/` (for Codex also after `$`) and searches without the first character.
- `hint` describes arguments when known. A custom command or skill (`source` other than `builtin`) can take words even without a hint. The phone puts its name and a space in the editor. `asks` opens a list or a page on the Mac's screen. For a `careful` command such as `/clear`, `/exit` or `/logout` the phone asks once.
- Order: the usual ones first, then the user's own, then the rest by name.
- A command is sent with `send`. The completion list of the assistant may be open while Return is pressed only when its chosen line is exactly this command.

### Lists on the Mac's screen

A `prompt` may have `kind` `menu`: a list with a cursor that the assistant shows after a command or by itself (models, permissions, sessions, themes). `options` are its rows, at most 40, with `label`, `note` and `current`, which is true only for the row that the screen itself marks as the value in force; `keys` is a list of what else the screen offers (`←/→`, `s`, `tab`). The card of a list or page that the user's own command opened has `menu: true` and keeps its state; one that came by itself, or where this is uncertain, is `needs_you`. When it cannot be shown as a list the card may carry `screen`, the last 14 cleaned lines. For a partial list `more` is `true`. The phone offers the directions in `flip` (section 6a) and keeps the drawer available.
A page without rows (`/status`, `/usage`) that Esc closes carries `page`, an id for exactly this page, beside `screen`. `{"type":"answer",…,"prompt":"<page>","fp":"<page>","option":"esc"}` closes it by the same guarded steps: Esc only while this page is still there, `delivered` when the empty editor or the text that was in it is seen again. Without `page` the phone offers only the terminal.

Some pages only tell or set something: Settings and Help of Claude, the pages with tabs, Usage and Configuration of Codex, what can only be scrolled and the help in Antigravity. They are recognised by what stands on the screen (`prompts.own_page`), whoever has opened them and whatever the bridge has forgotten since. They never make a card `needs_you`, always carry `menu` and `page`, and their `screen` holds the first lines of the page instead of the last ones of the window. For Claude's usage the limits come first, one line each.
The page stays the phone's own while its command runs as a short turn below it (Claude's `/usage`), while Claude's module reports that it waits, during a running turn, and while figures and countdowns in it change. A page with tabs may take Esc twice.
It is recognised by its form (one cursor, rows of one shape, a last line that names Return and Esc), not by a list of known titles, and never when the same screen could be a question for permission, a sign-in, a payment or a trust question.

### Sending in every case

```json
→ {"type":"send",…,"sure":true}
→ {"type":"send",…,"mac":{"text":"…","do":"join"|"aside"}}
← {"type":"result",…,"status":"rejected","code":"unavailable","screen":["…","…"]}
← {"type":"result",…,"status":"rejected","code":"draft","draft":"…"}
```

- A refusal because the editor was not recognised carries `screen`: the last 14 lines of what is there, cleaned like `live`. A refusal because something is written there carries `draft`, the text as far as it can be read. `draftReadOnly: true` with it means that attachments or a folded paste stand there, of which only a summary can be read: neither `join` nor `aside` is offered.
- `sure`: the user has seen that screen and wants to send. The worker still checks recipient, foreground program and that no known request, trust question or password line is open. It does not demand to recognise the editor. For an Antigravity text message it still checks for local attachments before and after the paste. It pastes, waits, and presses Return when the paste can be seen anywhere in the lower half of the screen or the screen has changed at the cursor; otherwise it presses nothing and says `unknown`.
- `close`: a page or list that the user's command has opened is still there. The worker presses Esc at most four times and sends only after seeing the empty editor. Each further Esc requires the same page or a recognised parent in the same model picker. A refusal with `prompt_pending` carries `screen`, and `canClose: true` where this helps. A question that the assistant asked by itself is never closed this way. A page that only tells or sets something (section “A page without rows”) needs no `close`: every message closes it first, by the same steps, and a text that was in the editor below it is still a refusal with `draft`.
- `mac`: only valid when `text` is what is still in the editor. `join`: the message is put behind it with a line break and all is sent. `aside`: the editor is emptied first, seen to be empty, then the message is sent; the phone keeps the old text as a draft of this session, so it is not lost.
- A long or wrapped text is compared by its characters. The place of a line break is only a hint.

### Files

```json
→ {"type":"file.put","nonce":"…","name":"IMG_1.jpg","size":834211,"kind":"image/jpeg"}
← {"type":"file.ready","nonce":"…","token":"f_…"}        then the bytes over the tunnel of web.md: HL1 <ticket> put:<token>\n<bytes>
← {"type":"file.done","token":"f_…"}   |   {"type":"file.error","nonce":"…","code":"too_large"|"full"|"failed"}
→ {"type":"send",…,"files":["f_…"]}
```

- At most 25 MiB each, 10 for a message, 200 MiB together. Kept in `~/.config/herdr/link-files/<day>/`, mode 0600, names made safe and unique, removed after 14 days by the worker.
- Under the existing `files` feature a live session card may give `inlineLimit` in bytes for the entire encoded request with files. The direct Antigravity route gives 67,108,864 (64 MiB). Before uploading a selection the phone counts each file as `4 × ceil(bytes / 3)`, adds the UTF-8 caption with JSON escaping and reserves 1,024 bytes for the request plus 256 per media entry. The bridge checks the actual encoded size. The field is absent for a terminal, stale or unknown route and on older bridges. Without it only the ordinary file limits apply.
- Under the same `files` feature, a polling Antigravity server can take files through the terminal during a turn and directly once idle. While that turn runs, `inlineLimitAfterTurn` gives the direct limit (67,108,864 bytes) for 打断并发送 and 等这轮结束再发. Immediate sends keep the terminal limits. When the field is absent, including on older bridges, both actions use the current limit. The phone checks unsent items again when the route changes, up to their first write. An attempted request keeps its original payload.
- On the terminal route `send` with `files` pastes each path on its own, then the text, then one Return. `text` may be empty when there are files. Shells cannot take files.
- A token belongs to this phone, is good for 24 hours and for one message.


## 13. Model and effort

`welcome.features` has `engine` when the Mac can do this. The phone shows model and effort at the session and changes them there, without a command and without the screen of the Mac.

```json
session row and head:  "engine":{"model":"opus","label":"Opus 5.6","effort":"high"}
→ {"type":"engine.list","nonce":"…","id":"term_a"}            or  "kind":"claude" for a new session
← {"type":"engine","nonce":"…","rev":"…","current":{"model":"opus","effort":"high"},"models":[{"model":"opus","label":"Opus 5.6","note":"…","efforts":["low","medium","high"],"effort":"high"}]}
→ {"type":"engine.set","nonce":"…","id":"term_a","agent":"claude","key":"…","model":"opus","effort":"xhigh"}
← {"type":"result","nonce":"…","status":"delivered"|"queued"|"rejected"|"unknown","code":"…","engine":{…}}
→ {"type":"launch",…,"model":"opus","effort":"high"}
← {"type":"result","nonce":"…","id":"term_b","status":"delivered","engine":{"model":"opus","label":"Opus 5.6","effort":"high"}}
```

- `engine` of a session is what the assistant itself says is in force: its own record or the line on its screen, never what was asked for last. Unknown parts are left out. It follows a change made on the Mac.
- `models` is what this assistant offers on this Mac to this account now, in its order, with its names. `efforts` are the levels of that model in rising order, empty when it has none; `effort` is its default. Nothing is offered that the assistant would refuse, as far as this can be known.
- `engine.set` needs the recipient, `agent` and `key`, as every write of section 7. `kind` is only for `engine.list`: a choice for a new session goes with its `launch` and changes nothing on the Mac.
- `engine.set` may name one of the two or both. It is `delivered` only after the assistant shows or records the new value; the answer carries `engine` as it is then. The same guarded steps, recipient checks and arbiter as for `send` and `answer`. A text in the editor stays there.
- Claude Code takes the change as soon as its main editor is readable, empty and free of requests, even during a turn. Messages can pass a waiting Claude change and wait only while the bridge applies it or clears its own `/model` draft. Codex and Antigravity apply the change after the turn, before the next queued message. The row shows one `queued` change as `engine.next` until it is applied, replaced or the session ends.
- A change is for this session. When the assistant can only store it as the default for new ones too, `engine.list` says so with `shared: true`, and the phone shows it.
- The home checks and saves defaults against the same catalogue. A saved value missing from the latest list stays visible. With “跟随 Mac” the phone offers the levels of the Mac’s saved model. When the assistant chooses the model, only levels common to every model are offered.
- `launch` takes optional `model` and `effort` switches. An unknown explicit value or incompatible explicit pair is `rejected`, `engine`. A compatible Mac default fills a missing part. An explicit model takes its own default if the saved level does not fit. An explicit level that does not fit the Mac’s model becomes the next lower one that this model has: the model is never changed for the sake of a level. With neither switch nor a usable default the assistant decides.
- After the assistant starts, a delivered launch result can carry `engine` with the switches actually passed and the model’s label when known. Parts left to the assistant are omitted. A replay preserves that result. The session’s own `engine` still comes only from its screen or record.

## 14. Settings of the Mac

`welcome.features` has `look` when the phone can see and change the settings of the page 设置 on the home (`docs/design/settings.md`).

```json
→ {"type":"look.get","nonce":"…"}
← {"type":"look","nonce":"…","items":[{"key":"wallpaper","label":"壁纸","value":"dusk","choices":[{"id":"night","label":"牧场 夜"}]}],"defaults":{"claude":{"model":"opus","effort":"high","access":"full"},"codex":{},"agy":{}}}
→ {"type":"look.set","nonce":"…","key":"wallpaper","value":"dawn"}
← {"type":"result","nonce":"…","status":"delivered"|"rejected"|"unknown","code":"…","look":{"items":[…],"defaults":{…}},"reload":true}
```

- `items` are exactly wallpaper, strength, sky and icon, in this order, with the choices that `look.py list` gives at that moment. Paths of the user's own pictures are never sent: a choice that `look.py` knows only by its path gets a stable opaque `id`, also as `value`; its `label` is the name of the file without its ending.
- `key` is one of these four or `<kind>.model`, `<kind>.effort`, `<kind>.access`; an empty value means 跟随助手. Everything else is `rejected`, `invalid`. A repeated nonce changes nothing twice.
- Everything goes through `look.py` of the installed home, so that `Z` on the home takes it back. Ghostty 1.2 or later is told with SIGUSR2, which needs no permission; an older one with a script, which macOS may refuse. `reload` is true when it is saved but Ghostty has not taken it by itself: 按 ⌘⇧, 生效. The phone’s own sky can follow `wallpaper`: `night`, `dusk` and `dawn` are its three lights.
- A `launch` without `model`, `effort` or `access` uses `defaults`. What the phone names wins.
- **Changed on the Mac.** Once the phone has asked with `look.get`, the worker looks every two seconds whether one of the files behind the look has changed, and then sends the same `look` without a `nonce`. So a wallpaper that is chosen on the home, or by hand in Ghostty's config, is also the one of the phone.

`look.picture` in `welcome.features`: the wallpaper itself, for the pages of the phone.

```json
→ {"type":"look.picture","nonce":"…","id":"lake.png","stamp":"23f8…"}
← {"type":"look.picture","nonce":"…","id":"lake.png","stamp":"a9c1…","jpeg":"<base64>"}
```

- `id` is a choice of `wallpaper` in the list that the worker would give now, otherwise `error`, `gone`. `plain` has no picture.
- `stamp` belongs to one state of one file. When it is still the same the answer has no `jpeg`. The phone keeps the last picture with its stamp, so it comes over the network once.
- At most 1200 rows and 700 kB before base64. The answer is bulk traffic.
- The three pastures (`night`, `dusk`, `dawn`) are in the app, each drawn for its dark and its light look (`mac/desktop/wallpaper/make.py --phone`). It does not ask for them.

## 15. A second identity of the same phone

The Mac can retain the phone selected on the Mac (the primary) and one other Tailscale StableID of the same user (the secondary). Both use the existing `/v2/live` path. They share one current connection, one worker, the primary's file identity and the §7 ledger. SSH remains available to the primary only.

Only the current authenticated primary receives `node.allow` in `welcome.features`. The Go host adds or removes that feature for each socket and handles all `node.*` messages locally. It discards worker-supplied `node.*` messages. The feature expires on disconnect.

```json
→ {"type":"node.allow","nonce":"grant_01","stableID":"nSecond"}
← {"type":"node.allowed","nonce":"grant_01","stableID":"nSecond"}
← {"type":"node.error","nonce":"grant_01","stableID":"nSecond","code":"notVisible"}
```

The request contains exactly those three members. Use a fresh §2 nonce. `stableID` is the case-sensitive StableNodeID from the running embedded node's LocalAPI self record, matching `[A-Za-z0-9_-]{1,128}`. Duplicate members, extra fields and malformed values receive the usual `error` with `invalid`, without echoing input. A well-formed request receives one priority reply on the same current socket. A refusal gives only `notVisible`, `ineligible`, `forbidden`, `busy`, `changed` or `storage`. A disconnected socket gets no later reply.

Keep the primary connected. Ask the user to confirm access for this candidate, including replacement of any previous secondary. Recheck the candidate, connection and feature before sending. Match the reply by connection, pending nonce and exact ID for up to 12 seconds. Ignore late or unsolicited replies. Keep the original path on refusal, disconnect or timeout when possible. Each new attempt needs confirmation. Never queue, automatically retry or ask the worker for an outcome. After success, or a manual check for an existing grant, close the primary and dial the embedded path. Require a valid §3 welcome or inbox before treating it as ready. A saved preference alone grants no access.

The host limits attempts and permits one outstanding lookup. It snapshots the session and grant under the hub lock. Within five seconds, outside that lock, it checks fresh Status and WhoIs records for the actual source address and a Tailscale address of the unique matching candidate. Each address must belong directly to that node as a host prefix. The Mac, primary and requester cannot be candidates. Both peers must be eligible iOS or iPhoneOS devices, with matching IDs, the same nonzero owner across Self, peer, node and user profile, no sharing or tags and no expiry. Upgrades and periodic checks apply the same rules to the connected identity. The primary can be offline when the secondary connects.

Before committing, the host rechecks the current primary connection, grant generation, owner, enabled state and peer evidence under the lock. It saves the secondary with the primary by private atomic replacement before acknowledging. A failed save keeps the old grant. A lost acknowledgement leaves a successful save in force. A fresh request for the same ID still requires all checks. Used nonces cannot restore an older grant. A grant change fences pending upgrades. Switching drains the old connection, tickets, uploads and spare tunnels before the new lease. Each tunnel must authenticate as the issuing socket's peer. Connection numbering and reconnect behaviour follow §3.

The Mac can review and remove the secondary independently. Pause disables both identities. Revoking or replacing the primary or changing owner clears both. This trusts the primary to choose a device of the same account. The StableID and reported OS cannot establish that both identities are on one physical phone or that the app is genuine. Without an authorised primary connection, a new phone needs approval on the Mac.

## 16. Local notes from the phone

Either authorised identity of the same phone (§15) receives `trouble.put` in `welcome.features` when it holds the current connection. As with `send`, the host forwards requests only from that connection. A desktop home worker never offers it. Without this welcome the phone sends nothing, even if an earlier connection offered it.

```json
→ {"type":"trouble.put","nonce":"batch_01","app":"3.4.0 (17)","items":[{"at":1790000000000,"kind":"open","stage":"cached","ms":630,"n":1,"size":"s"}]}
← {"type":"result","nonce":"batch_01","status":"delivered"}
← {"type":"result","nonce":"batch_01","status":"rejected","code":"invalid"}
← {"type":"error","nonce":"batch_01","code":"busy"}
```

One batch of 1–50 notes can be in flight. The first Mac offering it receives the batch after three idle seconds in front or as the phone leaves with the link still open. The phone translates each outgoing `at` to the Mac's clock using `welcome.serverAt` when available. It keeps local times on disk. Retries keep the same timestamps and nonce, including after a lost reply on reconnect. The Mac skips exact rows already on disk. No action, ledger entry or `outcome` query is involved.

The phone matches the reply by Mac and nonce. A well-formed batch receives `delivered` after the valid rows are saved, including when all rows were discarded and there is nothing to write. A malformed batch receives `rejected` with `invalid`. Either reply removes the batch immediately. The worker counts up to 200 submitted items per rolling minute across connections. Exceeding the limit or failing to write returns `busy`. The phone retries after 60 seconds, up to three retries on that connection, then waits for a new connection.

Each item has an integer `at` in Unix milliseconds (last seven days, allowing five minutes of clock skew ahead), integer `ms` from 0 to 86,400,000, and these fixed words.

| kind | stage | What counts |
|---|---|---|
| hang | main | a foreground pass of at least 250 ms after the first pass |
| scroll | tracking | at least five passes over 34 ms in one gesture |
| start | drawn, fresh | inbox at 1,500 ms cold or 400 ms on return, fresh link at 5,000 ms |
| open | cached, fresh | visible rows at 500 ms, rows from the Mac at 2,000 ms |
| reconnect | address, disconnected, outdated, unavailable, timeout, storage | usable again after 5,000 ms |
| send | delivered, failed, unknown | delivery at 10,000 ms, any failure or uncertainty |
| act | answer, stop, launch, close, engine, history | result at 5,000 ms or uncertain |
| tap | checking, answered, renewed, moving, repeated | an answer without effect or three touches of one known control in two seconds |

Optional fields are integer `n` (1–999,999,999, default 1), `agent` (the four card agents), `size` (`s` for up to 40 rows, `m` through 200, otherwise `l`), `code` (a fixed bridge result code from `wire.MESSAGES`), and `link` (`backend` or `terminal`). The app version is a numeric release and build. Both ends discard extra fields. The Mac replaces unrecognized words with `unknown` and drops items with wrong types or out-of-range numbers. No text, identifiers, nonce or routing fields are stored.

On the phone, equal kind, stage, agent and code within one minute share a note. Counts add and the longest duration stays. For scrolling, the count is slow passes. The phone keeps up to 400 notes for seven days. Turning off 记录卡顿 clears them. The Mac keeps `phone.jsonl` and two earlier files beside its action records, each at most 300 lines of 2,048 bytes, for seven days. Use `python3 -B mac/bridge/trouble.py <trouble folder>` for a read-only daily summary. Counts include joined events. Median and longest use the recorded durations.

## 17. Finding, results and what still works

Everything here is additive. An older phone ignores it, an older bridge does not name it in `welcome.features`, and the phone then behaves as before.

With `term.program`, a `term.frame` may carry an opaque `program` string for a recognized full-screen program, which the phone returns on a `term.key` for Enter outside a private field so the bridge can drop the key unless the same program and foreground group still own the pane immediately before writing.
For a mounted file (`web.file`), the host may send an opaque `X-Herdr-File-Version` HTTP response header, and when both the preview and export carry it the phone refuses to share or save a different version until it has been shown and selected again.
On a `needs_you` card, optional `blocking` (boolean) says whether a terminal-only question stops the work, and optional `prompt.waitID` (opaque string) identifies one wait across focus and action changes for timing and notices only, with answers still requiring the exact `id` and `fp`.

### Find in a conversation (`feed.find`)

```json
→ {"type":"feed.find","id":"term_a","gen":"g2","nonce":"…","query":"…","after":"<next>"}
← {"type":"feed.found","id":"term_a","gen":"g2","nonce":"…","hits":[{"item":"<item id>","role":"user"|"assistant","at":1790000000000,"text":"…","marks":[[12,4]]}],"next":"…"}
→ {"type":"feed.around","id":"term_a","gen":"g2","nonce":"…","item":"<item id>"}
← {"type":"feed.around","id":"term_a","gen":"g2","nonce":"…","item":"<item id>","items":[Item]}
```

- Searched is the displayed text of the person and of the assistant in the open conversation, newest first. No tools, no output, no workers. Without case and width; several words all have to occur in one message.
- At most 20 hits per answer. `text` is at most 160 characters around the first match, on one line. `marks` are start and length in UTF-16 units of `text`. `next` is opaque and present only while older text is still unsearched, also when an answer has no hit: one answer reads for at most about 300 ms.
- A new `feed.find` for the same terminal ends the one before it. `feed.close` and an empty `query` end it too. It never delays a delta, a page or an action.
- `feed.around` returns the message and at most two items on each side, in order, in the form of `feed.page`. It changes neither the cursor nor what is open.
- An unknown generation or item is `error`, `gone`. `feed.found` and `feed.around` are bulk traffic.

### Long bodies in pages (`feed.detail.pages`)

```json
→ {"type":"feed.detail","id":"term_a","gen":"g2","item":"<item id>","nonce":"…","page":true,"after":"<next>"}
← {"type":"feed.detail","id":"term_a","gen":"g2","item":"…","nonce":"…","body":"…","diff":true,"truncated":false,"next":"…","from":{"file":"src/a.py","old":120,"new":131,"line":4001},"tail":"…"}
```

- With `page`, `body` holds at most 64 KiB of complete lines. A single longer line is cut and marked with `cut: true`. `next` is absent on the last page. It is bound to generation, item and the state of the body; a stale one is `error`, `gone`, and the phone starts at the first page.
- `from` tells where the page begins: `line` counts the lines of the whole body from 1; for a diff also the file and the numbers of the old and new side, so that every page can be drawn alone.
- `tail` comes only with the first page of an output that has more: its true last lines, at most 4 KiB, so that the end is visible without paging. Absent when the source itself holds only a beginning; then `truncated` is true on the last page.
- Without `page` everything stays as in section 5.

### Where a message went (`send.next`)

- A `result` of a `send` with `delivered` may carry `into`: `turn` (the running turn takes it at its next step), `queue` (it waits for the end of the turn), `new` (it began a turn). Absent when only the delivery to the terminal is known. The feed's user item of this nonce, when it appears, remains the proof that it was read.
- `send` may carry `"when":"next"`: not before the running turn has ended. Codex keeps it in its own queue where its server has one. Otherwise the worker holds it like any waiting message (`pending`, `waiting`) until the turn is over and then sends it with every usual check. The phone keeps the entry and asks again with the same nonce after a reconnect. It can be taken back while it is only held: `{"type":"send.cancel","nonce":"…","target":"<nonce of the send>"}` answers `delivered` when nothing was written and nothing will be, otherwise `rejected`, `busy`.
- A held message belongs to the conversation that was open when it came. Before it is written the provider has to say that the window still shows that one; the id of Herdr is not enough, because it can be old after `/clear` or `/resume` at the Mac. Another conversation: `rejected`, `changed`. While the provider is away it stays `waiting`, after the end of the turn for at most a minute, then `changed`. The conversation is kept with the nonce, so the same holds for a replay after a restart of the bridge.
- With `send.recall` in `welcome.features`, `send.cancel` also takes back a message delivered with `into: "queue"` while Codex still lists it in that conversation's queue, answering `delivered` once removal is confirmed, `rejected`, `busy` when it is no longer listed or cannot be deleted, or `unknown` if the connection breaks during deletion. The original `send` keeps its `delivered`, `into: "queue"` result in the ledger.
- `when` with a resting session is an ordinary `send`. With `mode: "fill"` it is `invalid`.
- If Antigravity returns a discarded nonce to its queue, the correction is `unknown`, `restored` (`late: true` only when unsolicited), and the phone asks before retrying until the record confirms it.

### Folders for a new task (`launch.folders`)

```json
→ {"type":"folders","nonce":"…"}
← {"type":"folders","nonce":"…","items":[{"ref":"f_…","name":"api","path":"~/work/api","at":1790000000000,"open":true}]}
→ {"type":"launch","kind":"codex","folder":"f_…","text":"…","nonce":"…"}
```

- The folders of the conversations in section 12, newest first, each once, at most 40; those that are missing, temporary or hidden are left out. `open` when a session is there now. `ref` is opaque and valid for this worker's life. A folder that has gone meanwhile is `rejected`, `folder_gone`, an unknown `ref` `rejected`, `gone`, and nothing is created.
- The check of these recent folders has one second for the whole list. A folder that refuses access or is still waiting is left out of that answer.
- `folder` excludes `ref`, `path`, `folderKey`, `resume` and `reopen`. The session opens in the workspace of an open session of the same folder, otherwise in the focused one.

With `folders.browse` in `welcome.features`:

```json
→ {"type":"folders.list","nonce":"…"}                      the places to begin
→ {"type":"folders.list","nonce":"…","ref":"f_…"}          one folder that this worker has named
→ {"type":"folders.list","nonce":"…","path":"~/work/api"}  one that the Mac has named with this path before, also in an earlier life of the worker
← {"type":"folders.list","nonce":"…","here":{"ref":"f_…","name":"work","path":"~/work"},"up":{"ref":"f_…","name":"~","path":"~"},"items":[{"ref":"f_…","name":"api","path":"~/work/api","repo":true}],"more":true}
```

- Without `ref` and `path` there is no `here`: the items are the places, each with `place`: "home", "desktop", "documents", "downloads", "volume" (external disks), in this order, only those that exist. Looking whether they exist must not open them.
- Items are folders only: no files, no packages (.app, .photoslibrary and what the Finder shows as one file), nothing hidden. A link to a folder counts as that folder and keeps the path as it is written. Order as in the Finder (numbers by value, without case, Chinese after Latin). At most 500, `more` when there are others. `repo` when it has a .git. `up` is absent at a place without a parent that may be shown ("/" is the end).
- `path` may be a folder named by this Mac on a card, in history, in a folder list or in the result of making a folder, or any ancestor in the same spelling. For `~/work/atlas` the ancestors are `~/work` and `~`. Outside the home folder the chain ends at `/`. A hidden component on that route is allowed. Hidden siblings stay out of the list. An unnamed path, a label containing `[已隐藏]` or a folder that is gone gives `rejected`, `folder_gone`. An unknown ref gives `rejected`, `gone`.
- A remembered `path` opens the directory there now, even after a disk is mounted again or the directory is replaced. A live `ref` still names only the original directory.
- macOS can refuse (Desktop, Documents, Downloads, external disks): `rejected`, `denied`. It can also ask on the screen of the Mac and let the call hang for as long as nobody answers there, and a disk can sleep: after 4 seconds `rejected`, `waiting`, while the call may go on in the background. One hanging folder never blocks another request, the inbox, a tap or the end of the worker, and the same folder is not opened a second time while it hangs.

```json
→ {"type":"folders.make","nonce":"…","ref":"f_…","name":"new-project"}
← {"type":"result","nonce":"…","status":"delivered","folder":{"ref":"f_…","name":"new-project","path":"~/work/new-project"}}
```

- A plain name: trimmed, 1 to 255 bytes, no "/", no ":", no control characters, not beginning with a dot; otherwise `invalid`. When it exists already: `rejected`, `exists`, with `folder` of the one that is there. Nothing is ever overwritten or deleted. The same nonce never makes two (ledger like the other actions). Refusals as above.
- `launch` takes such a `ref` in `folder` in the same way as one from `folders`, for the assistants and for the shell, with the same checks at the moment of the start.
- Refs are opaque, valid for this worker's life, bound to the folder itself (device and file number), and there are not more than a few thousand of them at once (the oldest unused ones go).

### What still works (`health`)

- A card may carry `health: {"version":"0.181.0","lost":["send"|"ask"|"model"|"queue"|"history"]}` when a running assistant does not offer an ability that this bridge knows from its other versions: messages, questions and model changes go through the terminal, messages cannot wait in its own queue, or new replies may be missing in the conversation. `inbox` may carry `health: {"herdr":"sessions"|"events"|"screen"}` for Herdr itself.
- It is sent only for something lasting that the ordinary work of the bridge has already shown: never for a short loss, a window that has just started, a window without a module, or something that has not been tried. It goes away as soon as the ability has been seen again. No request is made only to find out.
- The same facts with the failing stage, the version and the names of changed methods or fields go into the local report (section 16). No text, title, path or id.

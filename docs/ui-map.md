# Interface map

`ios/Source/UI2` is the whole 2.0 interface. Each folder has one owner at a time. The look comes from `docs/design/final.md`, then `docs/design/a/spec.md`. `Core2` is read-only for the interface.

## Who owns what

| Folder | Screen | Files |
|---|---|---|
| `Inbox/` | First screen | `InboxScreen` list, sky and title, `NewTaskBar`. `InboxRow` one session, `RenamePanel`. `InboxDigest` groups, order, title sentence, `SkyMetrics` (pure) |
| `Conversation/` | One session | `ConversationScreen` header, crew position, feed, menus. `FeedRows` items to rows, `DiffRows` (pure). `FeedViews` one view per kind of row. `MarkdownView`, `DiffView`. `FeedKeeper` scroll position. `FeedMemory` what is open, fetched details. `WorkRow` a long run of commands and changes, with `StepWindow` (pure). `TurnChanges` (pure) with `ChangesPanel` the files of a turn. `ChatFind` with `FindText` (pure), `FindPanel`, `AroundPanel`. `Pages` long bodies page by page |
| `Composer/` | Bottom bar of a session | `Composer` with `ComposerRules` (pure), `BarKey`. `MessageEditor` the text view, `EditorFocus`. `CommandPanel` the commands above the editor, with `CommandSearch` (pure). `DeliveryWords` the line under a message (pure). `HealthLine` with `HealthNote` (pure) what an update has taken away. The place to the left of the `/` key is kept for model and effort |
| `Prompt/` | Requests, in inbox and session | `PromptCard`, `PromptBody` (text, change, fold), `PromptAnswers` (buttons). `Ask` words, options, ticks, row of questions (pure). `AnswerGate` with `Seen` (pure). `CardWatch` where a card really is. `Decisions` state of every answer. `PageCard` a list or page that a command has opened on the Mac, `PageBody` the same inside of a request, `PageWords` (pure) |
| `Crew/` | Workers | `CrewBar` and `CrewWords` show the oldest waiting question first, time since movement, goal, criteria and token coverage. `CrewRows` links feed items. `WorkerPanel` keeps the previous log on a failed refresh and marks it stale. Questions are read-only. “隐藏已结束” names any failures it hides. A long press hides one row. `CrewUndo` restores hidden rows even after the last one. The strip and list use `store.listed(chat.crew, in:)`, worker pages and messages use `chat.crew`. `ClearedCrew` remembers hidden rows by conversation and releases a worker that starts again |
| `Terminal/` | The Mac's screen | `TerminalScreen` header, menu, layout. `TerminalSession` size, frames, typing, paste of several lines, and `TerminalRack` (last pictures). `TerminalEcho` and `TerminalGuess` what may be shown before the Mac shows it, `PasteRun` steps of a paste, `TerminalPrompt` what is known about the line at the cursor, `FirstRun` (all pure). `TerminalGrid` with `CellWidth` turns frames into cells (pure). `TerminalCanvas` scrolls, selects, reads aloud. `TerminalInk` and `TerminalFrames` draw one line. `TerminalLinks`, `TerminalSelection` (pure). `KeyBar`, `KeyCatcher` keyboard input |
| `NewTask/` | New task | `NewTaskPanel` with `AccessRow`, how the assistant starts: 完全放行 or 按需询问, one choice for all three, kept on the phone and part of the lasting order. The text is optional: without one the session is only opened, and `Launches.write` brings up its keyboard as soon as the inbox lists it. `Launches` tasks without a session yet, problems, folders |
| `Settings/` | Usage, connection, demo, forget | `UsagePanel`, `ConnectionPanel` |
| `Pairing/` | First start | `PairingScreen`, `MacAddressField` the address of a Mac, also for one more |
| `Macs/` | Several Macs | `MacViews`: `MacTag` on which one, `MacPills` one of several, `MacStrip` one that cannot be reached, `MacNameField`, `AddMacPanel`. `MacWords` (pure) |
| `Preview/` | Web pages, see `web.md` | Every link opens here: `.opensPages(from: session, over: column)` on the view that holds the text, or `router.openPage(url, from:, over:)`. The page is the fourth column of the shell, above the one of its link or beside it. `PageScreen` page, buttons, address, `PageCopy` named temporary copies for 分享文件 / 存到“文件” / 分享网页 PDF, formatted Markdown + 源码 switch and lasting partial-file bar (`pagePart`, `pageEnd`). `WebPage` one web view, where it goes, line marking, local downloads (`WKDownloadDelegate`) and what went wrong. `WebPages` the page in front, the last ones in memory, a web view that is ready, and the way to the Mac. One connection stands ready for a local web app or a visible link at rest (`watchesLinks`). Text, PDFs and raster images use just the file connection, without waiting for port discovery. HTML, SVG and local web apps keep discovery. The page shows a lasting warning (`pageNote`) while the server is stopped or a local socket remains disconnected. Returning to an edited form leaves refresh to the person. `PageProblem` one sentence and one button (pure). `PageLinks` the modifier and links in plain words. Below it in `Core/`: `PageAddress` with `MacFile` what a link leads to including `:line`, `:line:col`, `#Lline` and sibling paths (pure), `LocalTunnel` ports of the phone that stand in for the Mac |

Shared, change only after asking the coordinator:

| Folder | Content |
|---|---|
| `Theme/` | Colours, text roles, metrics, motion, haptics, buttons, surfaces, panel, state marks, words |
| `Scene/` | Sky and animals. `SceneModel` and `HerdLayout` are pure. `ScenePainter` draws, `Sky` moves the sun, `SkyView`, `AnimalView`, `FlockView`. `SceneGallery` for a look by eye. `Wallpaper` says what lies behind the pages and keeps a picture of the user, `PageGround` draws it |
| `Shell/` | `RootView`, `Return` (where the app starts), `ShellHost` (the four columns in UIKit), `Arrangement` (pure), `Pane`, `Rail`, `Router`, `AppModel`, `Actions` (stop, rename, close), `ClosePanel` with `CloseNote` (what closing does, pure), `CloseSeveral` with `Finished` (which sessions can go together, pure), `Sweep` and `SweepPanel`, `LinkStrip` with `LinkCaption`, `Toaster`, `LaunchOptions`, `TapMeter` and `ReadingOrder` for tests |

## Parts to reuse

| Part | Use |
|---|---|
| `Tone.ink` … | Every colour. Never write a colour value in a screen. `lit`, `litFill`, `lamp`, `lampInk` only for requests |
| `.role(.body)`, `.lines(1)` | Every text. Sets size, weight and line height together. `.lines` gives very large text two more lines |
| `Space`, `Margin`, `Radius`, `Size` | Every distance. `RoundedRectangle.soft(_:)` for corners |
| `.buttonStyle(.pill(.lamp))`, `.pill(.lit)`, `.pill(.raised)`, `.pill(.ink)`, `.pill(.danger)`, `.fade`, `RowStyle` | Buttons. `.lamp` only for approve, `.danger` only for closing a session |
| `.floating(in:)` | Glass, only for things that float |
| `Motion.expand.run { }`, `.motion(.move, value:)` | Every animation. Reduce Motion is handled inside |
| `.transition(.answer)` | What a tap opens. It can be seen in the first picture, only the rest fades. `.panel` shows its dimming first and builds the panel one picture later, so a large panel does not hold up the answer |
| `Haptic.decide.play()` | Every touch feedback |
| `MarkView(mark:)`, `Mark(card, unread:)` | State sign. Always write the state in words next to it |
| `Words` | Names, states, durations, dates, commands that break only at spaces |
| `ElapsedText(start:frozen:prefix:)` | Running time. Pass `app.frozenAt`, so that it stops while offline |
| `AnimalView(kind:pose:cell:beat:)` | Avatar. `cell` 3 in lists, 2 next to titles. `beat` makes it take a few steps |
| `.panelLead(view)` | A key beside the title of a panel, set from inside of it. The place is free, so nothing below moves for it |
| `.panel("Title", isPresented:, fills:)` | Everything that would be a sheet. It stays in its column, off the hinge, and survives a fold. Attach it to the outermost view of a screen |
| `BarSet` with `BarItem`, `.rail(set)`, `BarCapsule(items:)` | The buttons of a screen, declared once. On the Duo outer screen and in the rightmost column they stand in the side strip, elsewhere in the header |
| `LinkCaption(active: pane.leads) { Text(...) }` | The line under every title. While the connection comes back it says so in the same place, so nothing below moves. `LinkStrip` is only for what the user has to settle |
| `.buttonStyle(.link)` | Words that act. They get a line below when “Button Shapes” is on. `.fade` is for rows and symbols |
| `.largeSymbol(_:_:)` | Symbols that keep their size. A long press shows them big with very large text |
| `PixelImage` | A small bitmap without smoothing and outside of the accessibility tree |
| `EdgeFade(edge:)`, `.hairline()`, `.readingWidth()`, `FactRow` | Small helpers |
| `app.toaster.show(_:symbol:in:)` | Last resort for a message. Prefer the place where the user tapped |
| `Pending.outcome()` | Waits for the Mac after the screen has changed |

## Rules

1. **Nothing waits for the network.** Change the screen in the button action, then send. `await` only follows afterwards, inside a `Task`. A text such as “正在取内容” appears after 400 milliseconds, not before.
2. **Identity is stable.** Rows use the session id, `FeedRow.id`, the worker id. Never an index, never `UUID()` in a body, never text. A local message and its echo have the same row id. Give rows plain values and make them `Equatable`.
3. **Four columns, created once.** Inbox, conversation, terminal, web page. `ShellHost` only changes frames. Do not put `.id()` that depends on size, pose or keyboard on a screen, and do not write `if pane.isSingle { A } else { B }` around an editor, a scroll view or the terminal. Change values, not structure.
4. **One editor per session, one terminal.** Text views are created in `makeUIView` only. Never write into one while `markedTextRange` is set.
5. **Safe area is already applied.** Clock, hinge, side strip, home indicator and keyboard are safe area inside of a column. Read `Pane` only for drawing behind them. Never ask for the device model.
6. **Navigation** goes through `app.router`: `open`, `openTerminal`, `back`. It opens and closes feeds and terminals. Screens never call `conversation.open()` or `close()`.
7. **Answers and stop** go through `app.decisions` and `app.actions`. While offline they are disabled and say so. They are never queued. An answer only goes out through `decisions.answer(_:on:with:asking:at:)`, which asks `AnswerGate`: this request, all of it read, at this place, for 0.35 seconds before the finger came down, at most once. The last seven points of a page that runs out after a push count as standing (`AnswerGate.glided`): that is less than two answers are apart. A key whose tap did not count says so in its own place for two seconds (`Nudge`), without a line of its own, because a card that moves closes the gate again. Nothing is sent later by itself. The version without `at:` exists in Debug builds for tests only, `-stand 4` makes the gate slow enough for a screen test to tap too early.
   During the one-second hold the card, conversation header and editor use `Decisions.Phase.heading` and the waiting clock disappears. In a `batch`, “下一题” keeps the answer on the bridge and “全部提交” submits the form. The recap includes the choices and the write-in. Claude Code and Antigravity permission feedback says “拒绝并说明理由”. Wider grants show the original scope and ask again. Antigravity file fragments omit file line numbers and distinguish overwrite, append and replacement.
7c. **A check of the link is no outage.** Coming to the front or changing networks asks each Mac for one round trip. After 400 ms `LinkCaption` names the Mac and the wait in the existing subtitle. One delay covers the check, reconnection and the wait for a fresh inbox after welcome. Only `AppStore.isSilent` disables keys, changes their words or adds a line. A tap in that moment is answered (`Nudge.checking`).
7b. **Closing a session** goes through `ClosePanel` and `app.actions.close(_:stopsWork:from:)`, never directly. The Mac is told exactly what `CloseNote` said when the finger came down, and refuses when work began meanwhile. Until the list without the session arrives, its row is dimmed and its queued messages wait: then they are leftovers, or they go on when the Mac refused. It is sent once. `wasClosedHere` keeps the message about a session that ended on the Mac for those that really did.
   `ClosePanel` checks the warning and location again at the tap, including the number of background tasks. The confirmation names the Mac even when it is the only one.
7d. **Closing several** goes through `SweepPanel` and `app.actions.closeTogether(_:from:)`. Only sessions at rest with nothing to lose (`Finished.obstacle`: no terminal, draft, message on its way, worker or background task). A row stays in its place while the panel is open and says why it cannot go any more. Each one is looked at again and closed with `working: false`, one after the other on each Mac. What stayed open is listed with its reason; when the panel has gone meanwhile a toast says so and “关闭几个会话” shows the list. An unanswered close is `unsure`, counted by itself, and the next list that the Mac confirms settles it. It sends `clean: true`: only the Mac sees unsent text in the editor there. A Mac without `close.clean` does not look, and its sessions are closed one by one. The card that was chosen names the conversation up to the order (`SessionCard.goesOn(with:)`, also in `ClosePanel`): a lasting key (`was`) is the same one, another conversation in that terminal is not closed and has to be chosen anew. `CloseNote` names background tasks without `stopsWork`: the Mac does not count them as work, so the guard against a turn that begins now stays.
7c. **A Claude window without a direct link** (`fallback: "reopen"`) offers “换成直接连接” in its menu: `ReopenPanel`, then `app.actions.reopen(_:from:)`. The Mac checks everything again and answers with the window that has the conversation now; the open conversation follows by itself.
7a. **One change of height.** A row of the inbox may change its height once in a pass. Two steps in one pass make the list forget all heights, and it jumps. And it changes without animation, because a list slides the text of a growing row in from its middle.
   For lists longer than eight rows (a request counts as two), `nextResult` appears above the new task bar while results are unread. It cycles through them in list order and leaves the bar in place. It scrolls without opening or marking a session read. A draft keeps its own line below the new preview. Worker failures come first.
8. **Haptics** are fired from actions, never from `body`, `onAppear` or a changed value. Table below.
9. **Warm means “waits for you”.** A worker never waits for the user, so nothing about workers is warm and nothing can be answered. A question with `optional` does not wait either: its card is calm (`isCalmRequest`), says “可稍后答” and carries the mark of work that goes on while `card.worksMeanwhile`.
10. **Reading and remembering.** A session that opened by itself is neither read nor remembered until the user touches it. Only `Router` marks sessions as read. `FeedView` reports its end with `shows(end:of:)`, which is false while somebody reads further up or a page or panel lies over the conversation. `Router.markVisible` checks that the terminal is visible and following live output without a selection, including when the app returns to the front. The conversation beside it can still show the answer. The app comes back to the same session within four hours, later to the inbox.
11. **Decoration has no accessibility.** Rows without content are silent stops for VoiceOver: give them a label or leave them out. Hiding with opacity is not enough, take the view away.
12. **Identifiers for tests** belong on the control itself, before `.background`. On a container they are inherited by everything inside.
13. **Names.** Files need unique names in the whole target. What is left of 1.x is `Core/` (addresses, rules for input).
15. **Text in the terminal** goes through `ControlKey` and `TerminalSession.type`. They return false when nothing was written, and then nothing on the screen may pretend otherwise. Nothing is resent. The first Return in a shell goes through `FirstRun`, which every other key ends. After a key that is not plain typing no picture of the same opening counts, because answers overtake pictures. The session then opens the terminal again by itself (`proveLine`), and only the first whole picture of the new opening counts. Several pasted lines need the same, and they only run when the review can show all of them. A paste belongs to the `PasteTarget` of the tap. In doubt nothing is run and nothing is guessed. When the router leaves a terminal, it calls `TerminalRack.rest` before closing the link. Text that a program hides is never kept in a cell.
14. **The terminal keeps its size on the Mac** while the keyboard comes and goes. The canvas lies below the keyboard and moves to the cursor. A fold, a rotation or another font size can change how many cells fit. “看宽一点” asks for 100 columns at the same font size. Swipe sideways to read them. The thin mark above the keys shows where you are and typing brings the cursor back into view. “恢复宽度” fits the current screen again. Leaving the terminal or changing sessions ends the wide view and releases the Mac's window. The drawer temporarily makes room for the active key rows and up to eight lines. Both taps that hide the keyboard wait for unfinished Pinyin. “上一页”, VoiceOver and dragging ask for older lines in the same way. “拷贝画面文字” joins wraps as a selection does, “按原行拷贝” keeps the visible rows and a long press on an address offers “拷贝链接”.
15. **Text in the terminal** goes through `ControlKey` and `TerminalSession.type`. They return false when nothing was written, and then nothing on the screen may pretend otherwise. Nothing is resent. The first Return in a shell goes through `FirstRun`, which every other key ends. After a key that is not plain typing no picture of the same opening counts, because answers overtake pictures. The session then opens the terminal again by itself (`proveLine`), and only the first whole picture of the new opening counts. Several pasted lines need the same, and they only run when the review can show all of them. A paste belongs to the `PasteTarget` of the tap. In doubt nothing is run and nothing is guessed. The router tells the session itself when it leaves a terminal (`terminalLeft`). Text that a program hides is never kept in a cell.

| Haptic | Fired by |
|---|---|
| `decide` | `Decisions.answer`, confirmation of a command in the terminal |
| `send` | `Composer`, retry of a message, `Launches.start` |
| `stop` | `Actions.stop`, `Actions.close` |
| `success` | `Decisions` when delivered, `Actions` when stopped or closed, `RootView` when a task is done or the link is back |
| `failure` | `Decisions` when refused, `Launches` when a task failed |
| `tick` | Joystick step, copy, quote, choice of an assistant and of how it starts |

## Not shown yet

- `SessionCard` does not say whether the main turn or only the workers are running. The inbox therefore offers “停止” only for sessions without active workers.
- `SessionCard` has no error state, so “出错了” appears only inside a session.

## Layout facts

| Pose | Window | Columns | Buttons |
|---|---|---|---|
| iPhone | 402 × 874 and others | one | capsule at the top, bar at the bottom |
| Duo outer | 466 × 678, 84 at the right | one | rail |
| Duo open, wide | 951 × 669, 84 at the right | two | left capsule, right rail |
| Duo open, tall | 669 × 951, 82 at the top | one | capsule |
| 1180 and wider | iPad | up to three | capsule |

On an iPad the top of every column starts below the three buttons of the window. The clock stands at the left there, so the window only turns dark for the terminal when the terminal is alone or, on a Duo, at the right.

iOS reports the division region as inactive while the Duo is flat. The shell then uses the middle and 24 points. The rail asks `UIView.edgeInsets(for: .bar(onEdge:extent:))` and appears only when its circles fit into the side strip, so never on a normal iPhone, not even in landscape. In two columns the sky is painted once for the whole window. Both columns show their part of it, and it shrinks to the titles while the keyboard is up.

## For whoever goes on

**Sending.** Three places decide, and each says why in words of its own:
- `ComposerRules` (pure) whether there is a send key at all: not when the session is gone, for a shell, while a request without free text is open (“先处理上面的请求”), for marked text, or with an `InputRule.issue` (control characters, more than 16 KB).
- `AppStore.draftTarget` whether the text still belongs to who is there now. A text that is begun before the inbox lists the session is bound to nobody and then counts as written for another conversation. So nothing may offer the keyboard earlier.
- `AppStore.canStartSend` whether the queue moves: one message in flight for each session, none while a first message of a launch is on its way, none while the session is being closed.
- What has to survive a restart goes through the outbox (`enqueue`, `pump`), with a nonce that stays the same. What may happen only once (`stop`, `close`, `rename` through `perform`, requests through `answer`) is sent once, afterwards only its outcome is asked for. A new kind of message belongs to one of the two.
- One message to the Mac is at most 100 KB encoded (`PhoneMessage.encoded`), so a photo needs a way of its own. The Go host ends the connection for a `web.*` message in the wrong form, so check before sending.

**Commands.** `store.commands(in:)` is nil when there is nothing to choose from: an older Mac, another assistant than the kept list is for, or nothing kept while offline. The list is asked for once in each opening of a session and kept with the inbox. Pinyin that is not chosen yet is in the draft already, with narrow gaps, so the search works while it is open. The list hangs above the editor as an overlay and gets its height from the visible part of the feed: nothing below or behind it moves. A sent command has no record on the Mac, `FeedItem.follows` keeps its place among the messages.

The command rows show which send at once. Skills and other custom entries leave a space for more words even without a hint. An old cached row missing its origin does the same until the list is refreshed. A waiting model change shows 空闲后换 or 本轮后换 when the Mac has given that condition, otherwise 待切换. The model panel has the full explanation.

**Lists and pages.** `card.isPage` is one that the user's own command opened: calm, below the last message. The same list on a card that is `needs_you` stands in the warm card. `card.list` is what can be answered, also for a page without rows, which only takes `esc`. They do not go through `AnswerGate`: a row counts when the list has stood for 0.35 seconds, and `Decisions.choose` keeps the last choice by the id of the list. Whoever sends a message while such a page is open sends `close` with it.

**Refused messages.** What the Mac showed is kept with the message in the outbox (`Refusal`), so the card is there again after a new start. `Refusal.ways` is the only place that says how it may go on. With “先放一边” the text of the Mac is in the draft, on disk, before the message leaves.

**Messages that did not arrive.** `AppStore.stuck` names the open sessions with a refused or uncertain message, beside `leftovers`, which are those without a session. The row says it in place of its state and stands in front of “最近”, the title never says “都忙完了” above it, and `router.wantsMessage` lets the feed open at that message. It goes when the message is recorded, sent again or taken back.

**/resume.** Alone it never reaches the assistant: `History.opens(for:from:in:)` shows our own list, only that assistant. With a name behind it it goes to the Mac. A list of the Mac that comes in pages has `prompt.flip` and `prompt.range`, and `PageBody` turns them through `Decisions.choose` like a row.

**Stop first, then send.** Holding the send key while the main turn runs offers “打断并发送”. Once any selected files have been read, the message goes into the outbox with them. It waits there with `afterStop` until the stop result arrives, holding back later messages. `Actions.interrupt` stops the turn on the screen, once, and tells `store.stopped` how it ended: the turn has ended, also by itself, and the message goes, or it stays with a reason and its usual buttons. After a new start nobody waits for that stop any more, so it stays as well. Claude can put an interrupted prompt back into its editor. After the Mac confirms the stop, the next message in that conversation goes past the complete prompt once by itself (`goPast`, `SaidText`). Partial or changed text still brings up the card.

**After this turn.** “等这轮结束再发” stands beside it, in the menu of the send key and of the session, while the main turn runs and `welcome.features` has `send.next` (`Actions.canSendLater`). The message goes to the Mac at once with `when: "next"`, and the Mac waits, not the phone (`OutgoingItem.later`, `isHeld`).
- A held message does not take the slot of its session (`inFlight`). What is written meanwhile goes past it, so the outbox keeps it behind everything that does not wait (`place`), and the feed does the same. `FeedRow` counts the last message that does not wait as the last one.
- After a reconnect or a new start the same `send` goes out again under the same nonce (`askHeld`). While the turn runs nobody asks. When the inbox says that it is over and no result has come, the phone asks. “再发一次” still waits for the end of the turn. Only “现在发” changes that.
- `OutgoingItem.wait` says how far it is: `held` by the Mac, `queued` at the assistant, or `begun`. Until its record is there only its own nonce settles or hides it (`needsName`). The same words can come from the Mac at the same time.
- “撤回” and “现在发” first need the Mac to let go (`send.cancel`). `OutgoingItem.recall` is a state of its own beside `wait`: on the disk before the Mac is asked, asked again until it is answered, not ended by the receipt of the message, and not subject to the 24 hours. Only the answer brings the text into the draft, or sends a new ordinary message, which still waits for a `/clear` before it. A message wanted back can also end as `rejected`: it was taken back, and nothing says that something went wrong. Without that wish `gone` is a failure like any other. The keys come only when the Mac has said that it keeps the message (`OutgoingItem.kept`). Codex puts it into its own queue at once (`delivered`, `queue`).
- With `send.recall` that one can be taken back as well, with the same keys, question and place (`OutgoingItem.isQueued`, `store.recallsQueued`). The Mac goes on calling the message itself delivered, so only the question is asked again, never the message. `busy` proves nothing about the queue: the message keeps its key and its protection against closing. Both go with its record, or with the next turn for the first message of the queue. The outbox has the queue in the order in which it was confirmed (`joinQueue`). The card at rest, the record of the first message and the card of the next turn are one step, in any order (`QueueStep`, `followQueue`). `offline` waits for another tap. `unknown` makes it an uncertain message with its usual ways on. It never goes out by itself.

**Where a message went.** `OutgoingItem.into` keeps what the result said: 已补充到本轮, 已排队，等这轮结束, 已送达, or 已交给 Mac when only the terminal is known. An older Mac says nothing, and the line is 已送达 as before. Once the record shows the message it was read: only 已补充到本轮 stays, the others become 已送达. `PhoneRecord.landed` keeps the newest one of each session, with its row, because the outbox has let go of it by then and a restarted Mac sends the row without a nonce. “只填入” says 已填入 Mac，未提交, and every retry of it says 填.

**Lost abilities.** `card.health` gives one line under the title, `inbox.health` one above the list. An old (`stale`) list can say what Herdr has lost, but not that it is back. The words come from the codes, unknown codes say nothing. Read once, exactly this program, version and set is not said again (`PhoneSettings.healthRead`). It goes by itself when the ability is back. While the keyboard is up nothing new comes in. The header grows without animation, and `FeedKeeper` knows the height that the page gets in the same pass, so the newest message stays where it is.

**常用语.** `PhraseRow` hangs above the editor in `FeedView`, not in `Composer`. Whether there is a free place for it at the end of the feed depends on the session and the keyboard alone (`Phrases.fit`), so the first letter takes the row away and nothing moves. The sentences belong to the phone (`PhoneSettings.phrases`). `PhrasesEditor` is the same in the session and in the settings. A test sets them with `-phrases '("继续")'`.

**Reading a turn.** Tap `LiveRow` to switch between its last line and three lines of progress. A quiet command uses the activity on the card. `FoldLine` keeps its own 44 points even inside an open group. A failure takes its reason from the notice itself. 查看额度 opens the accounts of the Mac that owns this conversation.

**Texts for somebody else.** ChatGPT's desktop app has its assistants put `:::writing{variant="chat_message" title="…"}` above a text that is meant to be sent, and `:::` below. A conversation that began there keeps doing so in Codex. `Markdown.parse` makes a `Draft` of it, `DraftCard` shows its title and the text. “复制正文” takes only the text, as it was written, and is there once the line below has come. Copying the whole message has the title in place of the line (`Markdown.unwrapped`). The same signs in code stay code. Lists show the title: `RowText.flat` on the phone, `opening` in `readers.py`, and `undraft` in `prose.py` for the home.

**Formulas.** `Formula.found` takes `$…$`, `$$…$$`, `\(…\)` and `\[…\]` for a formula, `Markdown.parse` also lines between `\begin{align}` and its end. Prices and names of a shell have the same sign, so in doubt the text stays as it was. In an `AttributedString` the formula stands as readable letters (`rₜ(θ)`) with `FormulaAttribute` on them: lists, notices, search and VoiceOver need nothing else. `FormulaPicture` draws it with `MathLayout` (`ios/Vendor/SwiftMath`), without a colour, in pieces between which a line can end, and ahead of time in `MarkdownPages.prepared`. `ProseText` puts the pieces into the text. `FormulaBlock` is for lines of its own: a little smaller first, then broken before a sign, and only what has no place to break moves sideways. Hold it for 复制公式; copying the message has the source. `Formula.prepared` turns commands that the library does not have into ones that it has, an unknown command shows its name, and what can not be read stays as it was written. A plan that waits for approval has no formulas, every sign of it stays (`formulas: false`).

**Reading and copying.** `TableText` shows eight rows. The full reader has the original cells and links, with headings beside each value when lines wrap. Hold a code block or a diff for 选择文字. `TextReader` keeps tabs and the raw diff of the current page. `PictureStrip` numbers thumbnails and identifies the named pictures or the steps that produced them.
Hold a phrase for 放进输入框 to keep writing with the chosen photos. Hold a complete message of your own for 放进另一会话 to open its text as a draft. The picker asks before adding to existing text and checks the recipient and draft again. Attachments need choosing again.

**Messages under questions.** Send still answers a free-text question and leaves the files in the editor. Under an optional one, hold it for 当普通消息发送 to include them. If only a message fits, as with two paragraphs or just a photo, that action stands above the editor while Send stays disabled. Under a button-only optional question Send includes the files.

**Files before sending.** Both menus check for refused uploads before offering 打断并发送 and the draft checks again on the tap. Retry or remove a refused file on its tile. On a route with `inlineLimit` the whole selection is measured before upload. If it is too large, 分两次发 appears above the files and the text and files stay editable.

If only the route after this turn has a limit, the shelf explains when to split the message. Immediate terminal sends remain available. A change of route can bring a message back before its first write. A newer draft stays separate and the unsent message keeps its files for recovery.

**Older messages.** `FeedView` lays out the last eight rows and adds six at a time, 160 at most. `feed.before` brings older ones from the Mac. When they do not come the line above the first message says so, and a tap asks once more. The cache keeps twelve sessions with 80 items each.

**Where somebody was reading.** `FeedKeeper` knows the frame of every row in the current window. When another conversation takes the place of this one, `Router.places` keeps the row at the upper edge (`ReadingPlace`), and the way back opens there: sixteen rows for the first picture, more below them once the column has arrived. The window moves in either direction with the reader. A new record, a request and the way to the newest message end it. A fold uses the same, so the words at the top stay there.

**Long turns.** Neighbouring commands and changes keep their own lines up to four. The fifth makes one row of them, `FeedRow.work`: steps, changed files, what went wrong. While nothing was said after it (`isLast`) the last three steps stand below that line, so it is exactly as high as the four lines before it and no step moves the page. The next words fold it to one line.
- `FeedDeck.replaceTail` and `FeedDeck.init` must give the same rows for the same items. `OutcomeTests` compares them after six thousand random changes. A new kind of row goes into both.
- What somebody has opened does not fold away: `dealer.keep` leaves that run as lines. Each run counts its kept steps (`Head.kept`), so nothing goes through a long one again for every step, and one that is about to come in the same go counts as well. What was open while it stood alone is a step that is open once others join it (`FeedMemory.toggle(_:steps:)`).
- An open group begins at a step that `FeedMemory.start(of:)` remembers, not at “the last three”. More steps come below it, and nothing moves. What failed before that stands above, a key fetches sixty more at a time in their order.
- A failed step that was done again just the same and then worked counts as “重试后都成功”. A command of 200 characters may be cut and is never the same as another one, and a change never is: only its file is known.
- The count is “至少” when the row is the first one and the Mac has more.

**What a turn has changed.** Only edits that succeeded, from the last message of the user to the end of the turn (`FeedDeck.turns`, `openTurn`), each file once by its whole path. The key stands in `FeedFooter`, and with the next message the same line belongs to the last row of that turn: same place, same height. Where a turn begins has one meaning everywhere, `FeedItem.beginsTurn`: a message of the record, or one without a record that was written while the assistant was at rest (`opens`, from `Conversation.markOpenings`). One that came in the middle of the turn and has no record parts nothing. When only one file of a change is asked for, `DiffRows(only:)` never has another one: the pages without it are left out, and when it is on none of them the panel says that it did not come. `ChangesPanel` opens a diff through `Reading.Kind.pages` and the file through `MacFile`, so only where the app has a page for its kind. Files that commands have changed are not known, and it says so.

**Finding something that was said.** `ChatFind` lives in `FeedMemory`, so the way back leads to the same list. It asks again by itself while the Mac has older text and fewer than twenty new hits came, afterwards only when the reader gets to the end. Its phases are the states of the page: resting, searching, enough, stopped, done, away, failed. With other words the hits are gone at once. What is on the phone is looked through to its beginning, so “all” is all. The jump goes to the words themselves: for that moment the row has `foundWords`, each of its texts that has them carries a mark at their place (`marksWords`), and `FeedKeeper.depth(ofWordsIn:)` takes the first one. Words in code or tables that are not all here open in the reader (`FoundWords.hidden`).
- “停下” only stops asking. The answer on its way still counts, and the Mac keeps its place. Closing the panel sends an empty question, which ends it there. Then, and after a new connection, the Mac answers `gone`: it begins again from the newest, and the list stays in sight and in order meanwhile.
- Without a Mac, and with one that does not offer `feed.find`, only what is on the phone is looked through (`FindText`, the same rules), and the page says that.
- A hit on the phone goes through `memory.found` to `FeedView.toFound`, in a long message down to the words. Any other opens in `AroundPanel` and leaves the conversation alone.

**Long outputs and diffs.** With `feed.detail.pages` a row fetches only the first page. One without `next` is what it was before. `PageTurner` holds the page on the screen and one more, the first one of the row or the one before the last turn, and for the others only the place where they begin. A diff page starts in the middle of a hunk: `Diff.parse(_:from:)` goes on with the numbers of `from`. A line that is longer than a page keeps its first character (`ShownPage.opens`) for its rest on the next one. `gone` begins again at page one and says so.

**Camera.** Both purpose texts are in the plists already, because pages may ask for them. They speak of pages only. Another use needs other words.

**A session that has just been started** is a plain terminal in the inbox for a moment, on a real Mac longer than in any demo. Whoever starts it says what it is (`router.open(id, isShell:)`), and that counts more than the card. `TalkHost.birth` makes the test Mac do the same. The first sentence of a launch that had to wait (`not_sent`) belongs to the session as it is when the refusal arrives, not to the row without a key from before.

**Tests.**
- With no names, `release/uitests.py` selects every screen test on each requested kind of simulator. XCTest reports a skip when a test needs another device or a lab script. A missing result, a lost lane or an unexplained exit from Xcode fails the run. A test that passes only on its second run still fails it.
- `appears`, `disappears` and `eventually` look at once, then poll. Use `disappears` for something that was there. To check that something never comes up, keep the whole observation time.
- Nothing that a test opens may lie in `~/Documents`: not the build, not the source (`#filePath`), not a folder for pictures. The runner is a process of the simulator. macOS asks on the screen whether it may read there and holds it inside `open` until somebody answers, at night for good. It looks like a deadlock of a queue or like a test that hangs after a failure. `release/uitests.py --build` therefore copies the source to `~/Library/Caches/herdr-link/tree-…` and builds there.
- `RealDayUITests` with `.lab/realday.zsh <claude|codex|agy> <simulator> <port> [test]` is a day against a real assistant in the lab. `testADay`: messages, effort, long questions, a page, 打断并发送, the terminal. `testACrew`: workers of the two others. `testANewTask`: a new Codex that first asks about a hook. `testAnOldChat`: resume, go on, close. `FileUITests/testARealAssistant`: a picture. `.lab/daybuild.zsh` builds for it. Every one of them found something that the test Mac had not shown. `HERDR_QA_FUGATO` gives the test host Fugato's real files.
- `PolishUITests` with `.lab/polish.zsh <worktree> <simulator> <port>` takes a Claude Code that runs without the module to its direct link, writes right after `/clear`, and answers a question in its notice.
- `TalkHost` is a Mac inside of a screen test, `WebLab` its pages, files and tunnel. Both can take a round trip (`roundTrip`). Extend them, the demo cannot refuse or lose anything.
- Type with `enter(_:)`, not `typeText`. The simulator can take the keyboard away after typed text and bring it back, and a tap in between misses. Seven of twelve runs of three older tests failed for that alone. In a panel use `reach(_:)`.
- `isHittable` follows the order of accessibility, which follows the position on the screen. What lies in front needs a place at its end, as `PanelHost` has.
- `WalkUITests` has to be green on every device, the opened Duo included. A picture of the meter costs 25 ms on the main thread, on an open Duo 50, so `TapMeter` takes none between the lifted finger and the moment the app hands over its work: before, half of what it measured was itself. `.lab/compare.zsh` runs an older checkout and the current one in turns.
- When a test on the Duo waits after a tap for no visible reason, look for glass: that of the system follows a finger by its place alone, also in a hidden column below. `ShellHost` therefore moves the content of hidden columns far away.
- The home key does nothing on the Duo simulator under XCTest. Open another app to get into the background.
- `ShellController` must never become first responder: menus then do not open on the Duo before something else was touched. Key commands work without it.
- XCTest delivers no hardware keys at all on the Duo simulator, and no Escape on any.
- `TEST_RUNNER_HL_LOOK=light|dark` is read by `WebUITests` and `CloseUITests`. `TalkLook` reads the same name as a list of steps, so do not set it for a whole run.
- `.lab/webui.zsh build`, then `HL_CLASS=<class> .lab/webui.zsh duo|17|pad <log> <test>…`. `.lab/realhost.zsh <rtt> 17` runs the pages against the real Go host in the lab. `.lab/final.zsh` runs everything, about an hour and a half.
- `DailyUITests` has commands, lists and refusals against `TalkHost` (`commands`, `pages`, `refuse(…showing:)`). `.lab/daily.zsh <17|duo> <dark|light|large>` takes its pictures, `.lab/realdaily.zsh <claude|codex>` runs it with a real assistant in the lab.
- `ViewThatFits` around a `ScrollView` above the editor left an animation behind with the largest text: the app never came to rest again and every step of a test waited for a minute. One scroll view with a measured height does not.
- `WebUITests/testHowLongItTakes` runs on a quiet Mac after the parallel lanes. It measures the delay at the same place and time as each tap.

## Try it

```
xcrun simctl launch <id> local.herdr.handheld --demo --latency 600 --screen inbox|session|crew|terminal|newtask|settings|pairing|gallery --session <id> --appearance dark|light
```

- Demo sessions: `term_p1` approval, `term_p2` choice, `term_p3` plan, `term_p4` question in words (refused once), `term_work` running, `term_crew` workers, `term_done`, `term_slow`, `term_shell`.
- `--fixture-port <n>` talks to the real bridge through `mac/qa/simhost.zsh`. It has its own data folder.
- `--state normal|calm|empty|full` chooses the demo. `--silent` lets Herdr on the Mac stop answering.
- `--material` shows the material of iOS 17 and 18 instead of glass.
- `--meter` measures from the lifted finger to the first visible change. `WalkUITests` uses it for every screen in every pose.
- `--reading-order` writes what VoiceOver reads into the log, together with `ShellUITests.testReadingOrder` and `HL_ORDER=1`.
- The Duo folds only from a UI test. `testHoldPose` with `TEST_RUNNER_HL_HOLD=wide|tall|outer` leaves it in that pose. Then use `simctl io <id> screenshot --display=1` for the outer and `--display=3` for the inner screen.
- Tests: `ios/Tests/UI2Tests.swift` for rules, `ios/UITests/Shell2UITests.swift` for behaviour. `ios/Tests/Frames` holds recorded frames of Herdr with what `pane.read` said at the same moment, checked by `TermTests`.

<!-- For docs/ui-map.md. Each block says where it goes. -->

<!-- "Who owns what": new row -->
| `History/` | 接着以前的, quick start | `History` pages, search, opening one, with `Refusal` (why not, and the way on, pure). `HistoryPanel` list, search bar, filter, refusal. `PastChat` one conversation, how a page is read, the rule of the search (pure). `QuickStart` holding the key of a new task, `QuickNote` what would start. The first page is kept in `InboxCache.history` and goes with the Mac. Nil there means: this Mac cannot do it, and nothing is shown |

| `Engine/` | Model and effort | `EnginePicker` models as rows, effort as steps: knows neither the Mac nor a session, everything comes in (`models`, `current`, `waiting`, `isShared`, `issue`), a tap goes out. `Engine` the rules (`EngineChoice`, pure) and `Engines`, what the Mac offers and what was chosen on this phone. `StartRow` one line of how a start goes, `AccessRow` one of them |
| `Settings/` | add: 设置 | `SettingsPanel` the page and the defaults of one assistant. `MacLook` the settings of the Mac as they arrive, `MacSettings` changes them: seen at once, back when refused. `PhoneSettings` appearance, sky, touch. 常用语 has its place marked in `SettingsPanel.phone` |

<!-- "Who owns what": the end of the row of NewTask/ -->
`Launches.resume` goes on with an old conversation, `Launches.quick` is what holding the key would start. `TaskDrafts` what a text is meant for (`TaskPlan`), the texts that wait (`TaskDraft`), a folder from before (`RecentFolder`), all pure. `HandOn` the words for another assistant (pure).

<!-- "For whoever goes on": new paragraphs -->
**Old conversations.** They live one tap away beside “新任务”: a round key right of the bar, on the outer screen of the Duo a third circle above the other two, because both start work and the thumb is there already. In the panel of a new task they stand in the free corner of the empty field, so the panel does not grow, and they leave when a text is begun.
- `app.history.show(in: column)` opens the list in that column. The panel is attached by `.showsHistory()` in `InboxScreen`, around the conversation in `SessionColumn` and in `TerminalBody`.
- A list that is there never gets shorter while the Mac is still looking: the kept one stays until the new one is as long or complete.
- 上周 combines with words and assistant. `History.lastWeek` fixes the two local Mondays for all pages. `PastChat` shows the parent folder and a short hit from the opening, ending or other title. The Mac searches both the chosen and original names after closing.
- A `ref` dies with the worker on the Mac. An order with an old one comes back as `gone` with nothing done. The phone tries once more under a new name only if the refreshed list is complete and exactly one conversation matches the assistant, title, path, time and preview. Only a pane confirmed by a live list can be opened directly.
- The reason of a refusal stands above the search bar, not in the row: the row may be gone from the newer list. With the list closed the inbox says it, as for a task (`LaunchIssue.title`).

**额度.** The gauge and the first line of `UsagePanel` use the same lowest active reading. Opening the gauge names the Mac, account or model group, window and known reset time. Only `UsagePanel` points Claude Code users to `/usage`. `NewTaskPanel` shows a reading only for the chosen Mac and assistant, and the model group when known. A positive fraction below 1% reads “还剩不到 1%”. A limited request reads “额度用完了” only when a fresh active window for that assistant on that Mac is at zero. For Antigravity it must be the group of the current model in `card.engine`. If the group is unknown or the evidence is missing, the words stay “请求受限”. Delivered notices keep their original words.

**Drafts of new tasks.** A text keeps its Mac, folder, assistant, model and effort (`AppStore.taskPlan`, written by `Launches.mean`). The panel opens with them, wherever it is opened. `Launches.now` finds the folder again: by its session, by another one there, by a conversation from before. When it cannot, the panel says so, keeps the text and waits for a choice.
- A draft is itself and not its words: `TaskDraft.id` stays through panel, waiting list, order (`LaunchIntent.draft`), failure and return. Two may say the same for two folders. Compare ids, never texts.
- A text that comes back is never joined to a newer one. `PhoneRecord.giveBackTask` puts what came back from a failed start beside a newer text, `takeUpTask` is for a tap that asks for it. The others lie in `otherTasks`, newest first. The key beside the title (`draftsKey`) offers them, and the next panel opens with the first one once the current one has started.
- A text stays on its Mac, also one from an older build without a plan. Only the Mac selector and “改到 …” move it. The Mac that is chosen shows its own waiting draft with its own assistant (`Launches.turn`).
- From the first letter on the folder on the screen is meant (`NewTaskPanel.hold`). When the Mac cannot confirm it the panel asks, and never puts another one in its place.
- When folder names alone are ambiguous, “同目录 · ” and the session title share the space left by Start. The narrow panel keeps the Mac name on the folder line in this case.
- “在这里开新任务” in the inbox or a shell opens the task panel for the current folder. A text for another folder keeps that folder. The same key moves the text here or begins a second one. The shell stays open.
- “交给另一个助手” (`Launches.handOn`) puts the text for it into the panel, and the own draft waits. Closed without a change it leaves nothing behind, on whichever Mac the words lie by then (`Launches.end`). It takes only messages that the record of this conversation shows, never one that waits or was refused.
- `draftFiles` counts files of drafts for the inbox and changes only with the number. Do not read `chosen` there: it changes with every upload.

**Folders where nobody is.** With `launch.folders` the panel asks for them once when it opens (`AppStore.loadFolders`) and always uses `FolderFinder`, so the key does not change its nature when the answer comes. Order: open ones, home, “最近用过”; late ones only join at the end, and no line moves while it is open (`FolderRows`, pure). A `ref` counts for one connection (`knowsFolders`) and is never kept. `Launches.recent` finds it again by the path, but only when that is whole and only one folder has it. The first answer of a Mac that has just started can be short: a text whose folder is missing in it is looked for once more after a second, and until then the panel says “正在核对” and not that it has gone. `gone` as the direct answer to an order asks for the list and tries once more. As the answer to a question about the order, or after a break of the connection (`AppStore.line`), it ends as “没有开始” with the text, and nothing is ordered again by itself. Return takes a path only when it is that path (`Launches.certain`), as it was written first; “/Users/anna” stands for “~” only when nothing is called like that, and “/Users/Shared” never; a folder that is just called the same has to be tapped.

**Walking through the folders of a Mac.** With `folders.browse` the finder ends with 浏览 Mac 上的文件夹 (`FolderBrowser`, `NewTask/FolderWalk.swift`): one folder at a time over the panel, for assistants and the shell. It opens where the task would start now, or at the places (主目录, 桌面, 文稿, 下载, disks). `FolderWalk` asks one thing at a time, and the last tap counts. A `ref` that has gone is asked for once more by its path. The crumbs send paths, the rows send refs. What stands there stays until the next page is here; it fades after 250 ms. From 13 folders on there is a field to find one, and while it is used the crumbs and the foot give way to the rows. 就在「…」 takes the folder on the screen (`AppStore.found`), which is then one of the recent ones. A new folder is made and entered; one of that name that exists is entered as well. `waiting` means that macOS asks on its own screen, `denied` that it has refused: both keep the page and offer another try.

**Several Macs.** `app.store` is `Macs` (`Core2/Macs`), all of them as one list. Each Mac is an `AppStore` with its own connection and its own folder, and knows nothing of the others.

- In Settings → a Mac → 连接, `ConnectionPanel` shows its last known Herdr Link version beside the phone’s own version. `Words.macBuild` adds a quiet suggestion to update on that Mac if its build trails the newest known number or its welcome had no stamp. A Mac that has never answered has no line. The version stays in its own inbox cache and affects no controls.
- What is about a session goes by its id: `store.conversation(id)`, `store.of(id)`, `app.canAct(id)`, `app.isOffline(id)`, `app.frozenAt(id)`. Without an id it is the Mac of the open session (`app.current`), or the one in front (`store.front`). In the inbox and in anything that waits for an answer always use the id, or keep the `AppStore` in a constant before the first `await`.
- Every session of a second Mac carries a prefix on the phone (`AppStore.scope`), so that two Macs can call two sessions the same. `ScopedSocket` puts it on and takes it off. A new message with a session id in another field has to be added there.
- The first Mac keeps the folder `HerdrLink2` and has no prefix, so nothing had to be moved. The others lie in `HerdrLink2-mac-<time>`. Which ones there are is what lies there; there is no list beside it that could be wrong.
- With one Mac the inbox omits its name. `card.mac` is nil and `store.several` false.
- When only some Macs answer, `Macs.partialInbox` tells `InboxDigest` which rows are remembered. They keep their place and show the time of the last check, with the day after midnight. Only confirmed cards count in the headline and sky. The missing count stays when the title collapses.
- Pulling asks every Mac. `InboxRefresh` waits for the ones that were live when the pull began. A Mac already away keeps trying while the confirmation names those that answered. With none live the first answer counts.
- On a wide start the saved session can open as soon as its Mac is ready. The automatic choice waits for the other caches. It uses `InboxDigest.waitOrder` and prefers confirmed requests. An untouched preview can yield to a request while the inbox fills. The preview stays put once every Mac has sent its first fresh list or ten seconds have passed since the column filled, whichever comes first.
- A new task goes to `app.launches.mac`, old conversations are those of `app.history.store`, the wallpaper comes from the first one.

**Pictures of a conversation.** `FeedItem.pictures` says how many there are and how large, the bytes are asked for (`feed.picture`). `PictureStrip` stands below a message or a line of steps: one shows its own shape, more stand in a row that begins at the newest. The place is there before the picture, so nothing moves. `ShotLine` fetches only pictures near the screen, three at a time, when the Mac offers `feed.picture`. Decoded thumbnails leave with the visible area and their cache holds at most 24 MiB. Up to 12 MiB of small JPEGs stay for the way back. Both caches empty when the Mac is forgotten. `PictureViewer` shows the small one at once and then loads the full picture once per viewer page, retaining its bytes (`PictureExport`) for the life of that viewer opening so sharing and paging back work offline and always match what is on screen; closing and reopening fetches fresh. It is the same viewer as for files that the phone has sent.

**Files and reports in Preview.** Explicit Markdown links and unambiguous inline-code paths to supported text, Markdown, PDF, HTML and image files open through `MacFile` (keeping `:line`, `:line:col` and `#Lline` separate from the path; `requestPath` prepends `./` for relative text files so the Mac resolves them inside the session folder and still refuses `..` escapes). Text views mark the named line and scroll to it; `.md` files open formatted via `MarkdownView` with a 源码/排版 switch (`pageSource`, opening in source mode when a line is given). Truncated text files keep a lasting top bar (`pagePart`); `.log` files over 1 MiB whose Mac advertises `X-Herdr-Tail: available` offer 看末尾 / 看开头 (`pageEnd`, requesting `X-Herdr-Tail: 1`). Editing a file's address checks equality first and resolves a bare sibling name in the same folder while preserving explicit URLs and hosts. Exporting a mounted file (分享文件, 存到“文件”), downloading from a local page, or exporting a local page as PDF (`分享网页 PDF`) writes to a private subfolder under `tmp/HerdrLink-exports/<uuid>/<name>` (`PageCopy`), rejects partial, truncated, shifted or failed transfers before presenting the system sheet, and removes the subfolder on release and at startup.

**Behind other apps.** `Core2/Awake` keeps the app running while a session works or waits, and ten minutes longer. It plays silence, which is the only thing that iOS lets go on for hours without a push service. It lets go when nothing runs, when no Mac can be reached, in low power mode and below 15 percent, and when the user has switched it off (`phone.staysAwake`).
- The connection stays (`Connection.lingers` is nil then), knocks every 30 seconds instead of every 10, and comes back by itself with longer and longer pauses. After two hours without any news it lets go.
- After three seconds away `AppStore` closes the open feed on the Mac. The phone keeps the conversation, earlier pages and the reading position. A background reconnect or a notice reply leaves the feed closed. The return pong (or a new connection on the way back) opens the conversation still on screen with its generation and cursor. A changed owner gets a fresh snapshot. Questions, end previews and notice replies use inbox cards throughout.
- Only two things happen there (`Connection.delivers`): what the Mac says is followed, and what the user has sent goes out, with its files. No answer, no key, no start, whoever has begun it. A terminal is closed on the Mac after 25 seconds, because it has the size of the phone there, and is opened again in front. Nothing counts as read (`Router.isBehind`), pages and panels that ask again and again rest (`app.isBehind`).
- Coming back always asks the Mac first, and until exactly that answer nothing is taken. The question leaves with `.inactive`, while the app still flies in, so the answer is mostly there before a finger is.
- No view is drawn there. What has to happen follows the store itself, see `AppModel.watch`, never `onChange`.
- `Shell/Herald` posts a notice when somebody waits: from the app itself, so only as long as it runs. The same request is said once, what is settled within two seconds not at all, and what is no longer true is taken back. A tap opens the session once the app stands in front, also from behind a page or a terminal, and only within half a minute.
- What rings is a choice (`Herald.Choice`, 设置 → 通知). By default: a question that blocks, a turn that failed or hit a limit, a message of the user that newly did not arrive (`AppStore.lost`). A question that can wait and a good end only stand in the list (`Notice.Voice.quiet`). Workers post nothing. Within eight seconds of a sound the next ones only appear. An end counts when this process has seen the session on a confirmed list, or when it is younger than the start of the app.
- A notice about a message has the name `send.<session>` and stands beside the one of the session. It goes when none of its messages is stuck any more, or when the conversation was read. When two sessions have the same name, a notice says assistant and folder as well. Neither that nor the urgency is part of the ticket (`NoticeTarget.digest`).
- Opening the inbox leaves other notices and their buttons in place. A tap, a conversation read by `Router` or an explicit mark as read withdraws that session’s notice. `AppModel.watch` checks delivered notices against confirmed cards even in front. After a restart `SystemBoard` restores each notice’s event identity and category. An end notice names background tasks and workers still running or waiting.
- A tap on a waiting session sets `Router.wantsPrompt` once. `FeedView` closes the worker panel and shows the request even in the same conversation. A later choice cancels a tap still waiting for its Mac. When the question arrives late, `SystemBoard` checks that the same placeholder is still in Notification Center before updating it silently. Plans and changes name what to review and where.
- In one column the conversation back key counts other confirmed waits. Tapping it returns to the inbox and reveals the oldest of those requests in the existing list order. New requests alone never scroll the list.
- `Shell/NoticeActions` carries out what was tapped or written below a notice. Buttons exist only when the whole question stands in the notice, and everything is compared again before the one write. What did not work is said in a second notice, and written words are never lost.
- `Core2/Snags` notes hangs, slow openings, slow reconnects and taps without effect, in fixed words only, and hands them to the Mac (docs/protocol-v2.md §16). Its hooks must never change what they measure.
- To test it switch to another app (`AwakeUITests.leave`). The home key of the Duo simulator can end in the list of apps, where the app is still running.

**Questions to the Mac.** `store.ask(_:)` sends one with a nonce and waits for its answer, 12 seconds, nil when none came. `store.abilities` is what `welcome` said, kept while the Mac is away.

**What a start goes by.** The screen always says what is sent. `access` is one choice for all three on this phone. Without one, or after tapping back to it, the default of the Mac counts (`MacLook.start`), and it is sent as it was shown. Model and effort are kept for each assistant and only sent when chosen here. One that the Mac does not offer any more counts as not chosen. An old conversation goes on with its own model: the list has no room to say another one.
- On a screen lower than 720 points the panel of a new task is packed closer, so that the start key stays above the keyboard with the line for the model.

**The wallpaper.** `ColumnRoot` gives every page except the terminal the same ground: `PageGround`, the wallpaper of the Mac or one for this phone alone. It is one picture for the whole window, so two columns fit together. `Wallpaper.opacity` lowers it until quiet words have 4.5:1 where the picture comes closest to them, whatever picture it is. With increased contrast or reduced transparency there is none. A new page needs no background of its own; one that covers another page takes `Tone.surface`.

**The built-in connection.** `Core2/Node` has the Tailscale node of the app, `NodeSignIn` its setup in three steps. The library is made by `NodeBridge/build.sh` into `_build/Node`; without it the app builds as before and hides the choice. `store.phone.connectionWay` is what the user wants, `store.usingWay` what is in use.
- In the connection panel, 这台手机的连接设置 names the Macs sharing login and route. The current route and permission belong to each Mac. `AddMacPanel` also offers that Mac’s approval after the external welcome. Keep Tailscale App on until all Macs have answered over the built-in connection.
- On launch a valid saved grant lets the node start while `ProtectedDisk` reads and trims the inbox. The socket and its hello wait for the restored rows, drafts and cursor.

**The sky.** `SceneModel.Choice`: the sessions decide by default. With another choice the exclamation marks still say who waits, the sun does not.

**Holding a key.** `FadeStyle(touched:)` tells when a finger comes and leaves, `QuickStart` counts 0.35 seconds. The button itself decides about sliding off, so a tap, a hold and a cancelled hold cannot contradict each other. The unsent text of the panel is not used and stays. VoiceOver has “马上开始” as an action.

<!-- "Haptics" table: changed rows -->
| `decide` | also `QuickStart`, when the finger has stayed long enough |
| `send` | also `Launches.resume` |
| `failure` | also `History`, when an old conversation did not open, `MacSettings`, when the Mac refused, and `PromptAnswers`, when a tap did not count |
| `tick` | also the filter of the old conversations, `EnginePicker`, choices in 设置, turning a page of a list, an output or a diff |

All of them are silent when 触感 is off (`Haptic.isOn`).

<!-- "Tests" -->
- `AccessUITests/testTheQuestionAboutTheFolder` looks at once for “批准已送达”, which stays for one second. It also takes “正在处理你的回答”. When it fails it leaves “按需询问” on the simulator, and the tests of a new task after it fail with it.
- `TalkHost.models` and `TalkHost.look` turn on `engine` and `look`, `changes` are the settings that the phone changed, `reload` says that Ghostty has to be told by hand.
- `TalkHost.past` are the old conversations of the invented Mac, `asked` and `launches` what the phone wanted. `mac/qa/simhost.zsh` reads the real records of the user: never open the list with it.

- `TaskUITests` has drafts, folders, walking through them, closing several and handing on against `TalkHost` (`folders`, `tree`, `closed`, `keeps`, `closeTakes`). HL_POSE, HL_LOOK, HL_TYPE and HL_SHOTS take its pictures.
- `AfterTurnUITests` has messages for after the turn, delivery lines, lost abilities and a question that can wait, against `TalkHost` with `keepsForLater`, `into`, `endTurn`, `letsGo`, `loss`. `TEST_RUNNER_HL_TALK=dark|light|large` with `TEST_RUNNER_HL_SHOTS` takes their pictures, folded and open.
- `ReadUITests` has long turns, changed files, finding and pages, against `TalkHost` with `finds`, `findRests`, `pageSize` and the answers of `ReadAnswers`. With `TEST_RUNNER_HL_SHOTS` its `testLook` takes every state folded and open, light and dark. The first page of a Mac has sixty items, so the first step of a longer turn is not there.
- Two Macs: `--rehearse few,second` (or `second-asleep`), and `100.88.12.36` can be added there and allows the phone at the third try. With test hosts `--fixture-port <a> --second-port <b>`, see `MacsUITests`.

<!-- "Try it" -->
`--screen history` opens the list, `--screen settings` now the page 设置 instead of the connection. A screenshot while a finger is down: `HistoryUITests.captureLater`.

# Lines for docs/ui-map.md

## Who owns what

| Folder | Screen | Files |
|---|---|---|
| `Files/` | Photos and files at the editor | `FilesKey` the `＋` key: library, camera, files, a copied picture, with `Clipboard`. `FileShelf` the chosen files above the words, `SentShelf` and `SentNames` in the conversation, `PictureViewer` one picture large. `FileDesk` makes files ready and brings them to the Mac, `FilePipe` one upload. `Attachment`, `FileRules` limits and names, `FileMarks` files in the record of an assistant, `PictureRules` size, format and place of a picture (all pure) |

## For whoever goes on

**Files.** They belong to the draft (`PhoneRecord.attached`), then to the message (`OutgoingItem.files`), and by nonce to the conversation (`PhoneRecord.sent`). The bytes lie in `HerdrLink2/files/<id>/<name>`. `AppStore.cleanFiles` runs at every start and takes away what nobody knows and what is older than 14 days. Files alone make a draft too: ask `PhoneRecord.hasFiles`, not only whether there is text.
- A message with files keeps its place in the queue until the Mac has all of them (`pump`) or an upload fails for good. `FileDesk.advance` may be called at any time. A lost connection ends every upload, and the next one begins them again. Three failures on a standing connection, including missing replies to `web.open`, are said.
- The Mac's word for a file (`token`) is good for one message. `OutgoingItem.filesAgain` says when it can be used again, otherwise the file is brought once more.
- The record of the Mac does not mark a message with files with its nonce. `AppStore.echo` finds it by its words (`FileMarks.words`), and `sentNonce` keeps that for later.
- With files a “/” is ordinary text. An answer to a request takes no files, they wait for the next message.
- While something is on its way `Connection.carries` is true: an answer of the Mac may take 15 seconds, and a phone that is locked stays connected for up to 25.
- `NWConnection` did not send its end together with the last bytes. `FilePipe` sends the end on its own.
- A `Menu` inside of interactive glass takes no finger once that glass is higher than one line. The bar is therefore still when it has the `＋` key.
- Quick Look opens a picture without any button in the simulator, so there is a viewer of our own.
- `--choose picture,wide,heavy,document,large` (Debug, simulator): the key brings drawn files instead of asking the system. `TalkHost.takesFiles` with a `WebLab` takes them, `putPace` and `putBreaks` make that slow or break it off.
- A picture that is cut to its place (`scaledToFill`, `clipped`) still takes the finger where it was cut off. In the shelf it lay over the remove key of its neighbour.

### Corrections of the last round

- The shell asks the router for the route and never takes the one that SwiftUI hands over. SwiftUI is told of a change just before it is made. When it draws at that very moment it reads the old route, and gives it to the shell again with every later update. That closed the terminal in the moment it opened, about once in 40 openings. `followRoute` hears of the change itself, and `ShellHost.update` reads the router.
- XCTest takes the reading order for the order of layers: what is read later lies in front. A key that is completely covered by the frame of a later element is not `isHittable`, also when that element cannot be seen. So a feed ends at its header instead of reaching below it. A key that sticks out at one side stays free, which makes such a fault come and go with the place of the text.
- `FeedKeeper.top` keeps what is being read in its place when the header grows, for example when workers come.

# Codex app-server handoff

For a new or resumed Codex window, Link checks CLI support and tries a dedicated
app-server on a private Unix socket. The terminal joins with `--remote`. A helper
watches for clients once a second during startup and restart, then sleeps until
they or the server exit. Full access goes to the server when selected. A remote
resume omits the terminal's full-access flag. Failed setup keeps the local launch
arguments, including `--no-daemon` where supported.

The login shell inherits the same user's Herdr socket peer environment, excluding
loader, Link and stale pane settings. If unavailable it gets a minimal environment
including any inherited `CODEX_HOME`. Link sets the pane and socket, restores the
requested directory after shell startup and substitutes 022 for an inherited 077
on the server only.

## Which conversation the window shows

`CodexLink` keeps one connection per socket. Hand-started windows can use the
shared local server. Unknown remotes and `--no-daemon` stay on the screen.

The title must name one loaded user thread by `<name> | <folder>`. The first
message stands in until named. A clipped name needs at least 16 characters.
Selectable children and forks without a rollout count against uniqueness. Only
a user root with a rollout can attach. The folder can be the nearest Git root
or Codex's 24-grapheme label. A project or clipped label needs independent ID
or path evidence. In the screen resolver this means the full status path.
On the shared server a first match also needs the resume ID or a local
conversation created from one second before to ten seconds after process start.
An unnamed private window requires one conversation and one verified client.
The bridge checks that client again before writing. Multiple windows at a
private address each need an explicit ID and a unique matching title.

The first message of a fresh window uses the screen. While a title change is
checked, the subscription stays bound with writes disabled. Sends, files,
stops and settings can wait up to 2.5 seconds for the same conversation.
A lost connection retains the last display identity for 20 seconds while the
title agrees. After an in-terminal switch the shared server can reattach by
checking the live process group, start time and arguments, then matching the
current title and directory against a fresh inventory. Reconnection reads the
latest turn, replayed requests and queue. An active thread can precede its turn
history. The bridge checks again until it sees a turn or an idle thread.

## Actions and prompts

The backend starts and steers turns and changes model and effort. After an
explicit steer refusal for a missing or replaced turn, an ordinary send can
start or steer the current turn once. A structured compaction or review refusal
uses `thread/queue/add`. Codex 0.180's terminal holds its own rejected steers
locally. The server's queue persists across reconnects and drains on idle.
Link shows it via `thread/queue/list`. A queued phone send can be recalled by
matching its client message ID in `thread/queue/list` and calling
`thread/queue/delete`, without blocking ordinary sends. The terminal may only
show the message when it runs. An interrupt can leave a queued message waiting.

Only confirmed refusals allow resubmission. Before retrying a phone send,
Link checks the live foreground group, title and conversation again. Every
attempt uses the original client message ID and checks permission immediately
before writing. Overload,
shutdown admission and workspace pauses return `busy` and allow bounded retries.
The entire send has a six-second budget. A lost or inconsistent receipt is
uncertain and never retried. Answers and stops stay with their original turn.
Stop waits up to five seconds for that turn to finish or the thread to go idle.
Acknowledging the interrupt alone leaves the outcome uncertain. No write
failure triggers a terminal retry.

A `bound` prompt uses a server request or a turn-scoped follow-up. Codex reports
settlement of a server request without naming the winning client. A cut patch
is marked and a change anywhere in it invalidates the prior approval. Missing
blocking requests yield to the screen even with follow-ups open. The screen
also handles unsupported requests, plan approval, slash commands and drafts.
An unreadable optional question leaves other abilities intact. After a plan,
the bridge checks for an ordinary idle editor before restoring direct input.
A `checked` prompt is verified on screen before sending keys.

Ordinary sends use `herdr-link:<nonce>` as the client message ID. Both bridges
recognize these echoes and preserve follow-ups. A terminal submission can clear
them. Reconnection restores only questions from the running turn demonstrably
after terminal startup. Replies use tagged `turn/steer` messages. Partial replies
give the remaining questions the same ID across bridges for the shared claim.
Codex itself has no first-writer claim for these messages.

## Server compatibility

Codex 0.180.x is recognized directly. For other versions the bridge verifies the
CLI version before and after generating its experimental schema in a temporary
home, within eight seconds. It caches successes per version for the worker's
lifetime and failures for one minute. The digest covers selected calls,
responses, events and referenced types, ignoring descriptions and key order.
Failed checks use the screen.

The local report distinguishes CLI help, server startup, a missing private
socket, initialization, a CLI/server version mismatch, schema generation,
changed RPCs, title matching and missing thread columns. A missing shared
socket alone says nothing about a manually started window. Help is read once
per executable identity, and the existing launch checks whether the server
actually listens.

When updating the baseline, use the same experimental bundle for
`SCHEMA_DIGEST` and `METHOD_DIGESTS` in `codex_server.py`. The first comes from
`_schema_digest` and decides compatibility. The second comes from
`_method_digests` and identifies changes for the report. Keep the method names
in the report's allowlist in `trouble.py`.

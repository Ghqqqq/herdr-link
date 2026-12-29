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
Even a fork without a rollout counts against uniqueness, though attachment needs
a rollout. The folder must agree with the thread even on resume. On the shared
server a first match also needs the resume ID or a local conversation created
from one second before to ten seconds after process start. A private server
with one user thread needs no title.

The first message of a fresh window uses the screen. Writes wait while a title
or thread change is checked. A reserved send waits up to 2.5 seconds, then fails
with `changed` if still unconfirmed. A lost connection retains the last identity
for 20 seconds while the title agrees. A missing or clipped initial title alone
keeps the resume argument valid. Once a switch is known, expiry falls back to
title lookup. Reconnection reads the latest turn, replayed requests and queue.
Incomplete scans retry. Fully attached windows wait for events.

## Actions and prompts

The backend starts and steers turns, changes model and effort, and exposes a
read-only queue where available. Stop waits up to five seconds for the named
turn to finish or the thread to go idle. Acknowledging the interrupt alone leaves
the outcome uncertain. Refused or uncertain writes never trigger a terminal retry.

A `bound` prompt uses a server request or a turn-scoped follow-up. Codex reports
settlement of a server request without naming the winning client. A cut patch
is marked and a change anywhere in it invalidates the prior approval. Missing
blocking requests yield to the screen even with follow-ups open. The screen
also handles unsupported requests, plan approval, slash commands and drafts.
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
home, within eight seconds. It caches the result per version for the worker's
lifetime. The digest covers selected calls, responses, events and referenced
types, ignoring descriptions and key order. Failed checks use the screen.

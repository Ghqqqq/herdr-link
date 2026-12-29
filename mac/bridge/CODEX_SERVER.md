# Codex app-server handoff

For a new or resumed Codex window started here, the bridge checks CLI support
and tries to launch a dedicated app-server on a private Unix socket. The terminal
uses `--remote` to join it. A separate helper owns the server until its terminal
exits. Full access is passed to the server when selected, and a remote resume
omits the terminal's full-access flag. If the dedicated server cannot start,
the launch keeps the available local arguments, including `--no-daemon` where
supported.

`CodexLink` maintains a `CodexServer` connection per socket used by the foreground
windows. A hand-started window can attach to the shared local app-server when it
matches a thread. `--no-daemon` and unrecognized remote addresses use the screen.

## Which conversation the window shows

The window title names it: `<name> | <folder>`, the first message until there is
a name, and only the folder for a new or unnamed one. The backend is bound while
the title names one loaded user thread of the window's folder. A clipped title
can match by a prefix of at least 16 characters. Two threads the title could mean
are never told apart, not even by what was bound before. On the shared server a
first match also needs a resume ID, or a conversation created within one second
before to ten seconds after the terminal process started. A dedicated server
with a single user thread needs no title at all.

The first message of a fresh window goes through the screen, there is nothing to
subscribe to before it. When the title changes, or a dedicated server starts
another thread, all writes wait until the server has said what it means. A
message that was already accepted waits with them, up to 2.5 seconds. It is then
sent, or refused with `changed`.

The server's word is the identity of the window for the feed and the phone.
After a lost connection it holds for 20 seconds as long as the title stays. Once
the window has left a conversation, its resume argument no longer counts.
Reconnection reads the latest turn, replayed requests and queue before
publishing the subscription.

## Actions and prompts

The session selects one driver for the operation. The server can start or steer
turns, interrupt a named turn, change model and effort, and answer supported
requests. It exposes the server queue read-only when available. A plain send
carries the phone nonce as the client message ID and a recorded echo can match it
to the feed row. The screen handles standalone slash commands, fill and draft editing, the
TUI's plan approval, and requests without a supported backend answer.

On the phone, `assurance: "bound"` identifies a prompt tracked by the backend.
For server requests, Codex reports that the request settled without identifying
which client answered. `assurance: "checked"` means the bridge verifies the dialog
on screen before sending keys. Neither a refusal nor an uncertain backend
write triggers another attempt through the terminal.

Async follow-ups are turn-scoped. Reconnection restores only prompts from the
running turn with timestamps demonstrably after this terminal process started.
Answers go through `turn/steer` using tagged question replies. Partial replies
replace the prior group with the remaining questions. An unattributed ordinary
user message may mean the terminal queue was cleared. The bridge recognizes its
own recent steers by nonce. Async replies are ordinary messages without an atomic
first-writer claim at the server.

## Server compatibility

Codex 0.180.x is recognized directly. For a different reported version, the
bridge probes the matching CLI before and after generating its experimental
JSON schema in a temporary home, within eight seconds. The result is cached by
version for the worker's lifetime. Incompatible versions and failed checks leave
the window on the screen. The schema digest covers the selected methods,
responses, notifications and referenced types. It ignores description
annotations and key order.

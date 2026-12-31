# Claude Code and Herdr Link

The bridge ships the Herdr Link module in `mac/bridge/claude-link`. For new and resumed
Claude sessions, `ScreenAction.start_agent` adds `--plugin-dir <path>` when
`claude_link.switches()` can prepare a copy. The CLI must report version 2.1.354 or
later. The bridge copies four files into `~/.config/herdr/claude-link/mod-<digest>`.
Set `HERDR_LINK_CLAUDE_DIR` to an absolute path to use another root. The root must
be user-owned with mode 0700. The bridge reuses a matching digest-named copy.
If the probe or copy fails, the session starts without the flag.

The module starts its Python relay for an interactive terminal with `HERDR_PANE_ID`
and an accessible Link directory. It uses the directory override, the parent of
the digest-named module copy, or the default directory, in that order. The relay
watches the directory with macOS kqueue and waits for a listener without a startup
deadline. It can join a bridge that starts later and ends when the module closes
its stdin. A relay that ends or cannot start is opened again for as long as the
session lives, and the relay asks a listener that did not answer again. Both wait
longer each time, up to 30 seconds, and start anew after a healthy minute. For sessions started by hand, copy this folder to
`~/.claude/skills/herdr-link`. Claude loads it from there in every session, outside
Herdr it ends at once, and the bridge keeps that copy at its own version. Remove
the folder to undo it. Claude loads only one when a launch brings its own copy.

## Conversation and actions

The relay checks the bridge's Herdr server path in the version 2 handshake. Each
connection requests its own full snapshot. The relay echoes the version on state
frames. Older relays can omit it. The provider requires exactly one
matching peer for the pane, with the same Claude session ID and process ID or
group where those fields are available on both sides. A window that moved to another
workspace has a new pane ID and is known by its process and group. The module supplies the
conversation ID and working directory. An ambiguous match or a lost connection
leaves the pane on the screen path until a matching snapshot is available.

The session uses the backend per ability. Plain text can use the module. Slash
commands, fill and draft editing, forced sends and attachments use guarded
terminal input. A draft in the Mac editor stays where it is during a plain send.
It stops a change of model or effort, which are commands.
The selected driver owns the action through confirmation. If it loses a reply,
the bridge reports uncertainty and sends nothing again.

A send calls `prompt.submit` with `asUser` and `wait: false`. If a running-turn
submission is still pending at 400 ms, the module acknowledges it as admitted.
Several submissions can wait at once, each with its own nonce. A matching
plugin-origin `session.append` can associate that nonce with a transcript UUID.
A submission may have no such echo. The snapshot covers module submissions only,
so the backend does not advertise a complete queue to the phone. `dropped` names the
submissions that Claude gave up after they were acknowledged.

After Esc at the Mac Claude refuses every prompt and command of a module until
somebody submits something at the terminal. The snapshot says so with `held`, and
the backend offers neither sends nor model changes, so that the terminal carries
them. A module that was loaded after that Esc learns it from the first refusal. The
result has `untaken`, and the backend raises `Reject("terminal")`: Claude has none of
the text, and typing it cannot send it twice. An older module says `unavailable`.

After 30 seconds without any relay, `ClaudeLink.unavailable` has `no module` for a
window whose session would load the module if it were opened again.

## Prompts and controls

A phone prompt with `assurance: "bound"` answers the module's specific open
request. A prompt with `assurance: "checked"` uses keys after verifying the
terminal dialog. The person at the Mac can still answer the native dialog.
The bridge binds a permission only when the rendered ask matches a unique
pending hook call and respects any decision from the remaining hooks.

- An approval can allow once, decline with optional feedback, or use an original
  suggestion whose scope the bridge can show. The only offered mode-setting
  suggestion is `acceptEdits` for the session. File previews read up to 1 MiB
  from the named regular file without following links. A unified diff ends on a
  complete line within 32 KiB.
- Matched `AskUserQuestion` choice and text dialogs keep the native question open.
  The bridge stages answers to every question before sending the whole reply.
- `ExitPlanMode` approval always uses the guarded screen dialog. The bridge can
  include the plan file after matching the visible passage to the file. Without
  enough verified plan text it withholds approval buttons.
- Native stop requires the exact main turn ID. The module can miss it if loaded
  during a turn. Native model and effort changes are available when idle and
  both built-ins are present. The module verifies the model or effort response.

The relay opens before command discovery. A missing, failed or pending list
leaves ordinary input connected and model changes on the terminal. Only a
bounded list of built-ins filters the command menu. The local report separates
the launch probe, listener, handshake, first state and command list.

The bridge checks the relay's local user on the private Unix socket. The socket
permissions and in-memory connection token protect the bridge at the local
user boundary.

Run `python3 -B mac/bridge/tests/run_claude_link.py` for module copy, late listener,
binding, prompt, queue and relay tests. The suite uses temporary directories and
invented conversations.

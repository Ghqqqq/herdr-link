# Antigravity local backend

The bridge matches the foreground Antigravity process to the conversation whose lock it holds in `~/.gemini/antigravity-cli/presence`. It inspects open descriptors without reading the lock file. A known lock can identify the displayed conversation and feed even without a server. The backend attaches only when one local server reports the matching trajectory. It checks the process's lock again immediately before each write.

| Ability | Source and confirmation |
| --- | --- |
| Turn, requests, queue | `StreamAgentStateUpdates` supplies step, turn and queue state. Without streams the bridge polls trajectories and withholds queue capability. |
| Send and steer | `SendUserCascadeMessage` carries the nonce. An active turn uses next-invocation delivery. Confirm text by its queued entry or user step, and inline uploads by the recorded media hashes. |
| Approvals and choices | The backend re-reads the waiting step and checks the completed interaction's decision, scope and text or selected options and write-ins. The native dialog stays in the terminal for the person at the Mac. |
| Stop | Check the running execution, call `CancelCascadeInvocation` and wait for idle. Cancellation names the conversation, so the turn can still change after the final execution check. |
| Model and effort | Changes use the guarded terminal picker. The engine catalog tells the phone that changes can affect the shared default. |

The phone sees `assurance: "bound"` for a backend prompt tied to a trajectory and step. A screen prompt has `assurance: "checked"` and is rechecked before keys. Unsupported abilities and dialogs use the guarded screen path, as do standalone slash commands and draft editing. A different confirmed outcome is `prompt_changed`. A lost reply after dispatch is uncertain and triggers no second write.

The backend offers approvals for supported generic permissions and choices for `askQuestion`. Conversation and global command grants require a matching suggested prefix and the expected review trigger. File previews use only the supplied fragments. Other interaction shapes, including plan review, stay on the screen.

Requests go directly to `127.0.0.1`. The bridge checks that the CLI owns the listener and the accepted TCP peer. It reads the private daemon record's CSRF value only for the request, after verifying the file identity, PID and port. If the stream disconnects or the response is incompatible, the bridge detaches and needs a fresh snapshot.

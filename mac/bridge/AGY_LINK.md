# Antigravity local backend

The bridge matches the foreground Antigravity process to the conversation whose lock it holds in `~/.gemini/antigravity-cli/presence`. It inspects open descriptors without reading the lock files. Exactly one open conversation identifies the display and feed even without a server. Two open conversations, as in the agents view, leave the display unknown. The backend attaches only when one local server reports the matching trajectory. It checks all the process's locks again immediately before each write.

| Ability | Source and confirmation |
| --- | --- |
| Turn, requests, queue | `StreamAgentStateUpdates` supplies step, turn and queue state. Without streams the bridge polls trajectories and leaves messages during active turns to the screen because it cannot confirm the queue. |
| Send and steer | `SendUserCascadeMessage` carries the nonce. An active turn uses next-invocation delivery. Confirm by the queued nonce and text or the recorded user step. For uploads also match the ordered SHA-256 hashes of the queued bytes or recorded media. Reject an encoded request over 64 MiB before sending. |
| Approvals and choices | The backend re-reads the waiting step and checks the completed interaction's decision, scope and text or selected options and write-ins. The native dialog stays in the terminal for the person at the Mac. |
| Stop | Check the executor metadata or the newest step with an execution ID, call `CancelCascadeInvocation` and wait for idle or a different execution. Cancellation names the conversation, so the turn can still change after the final execution check. |
| Model and effort | Changes use the guarded terminal picker. The engine catalog tells the phone that changes can affect the shared default. |

The phone sees `assurance: "bound"` for a backend prompt tied to a trajectory and step. A screen prompt has `assurance: "checked"` and is rechecked before keys. Unsupported abilities and dialogs use the guarded screen path, as do standalone slash commands and draft editing. A different confirmed outcome is `prompt_changed`. A lost reply after dispatch is uncertain and triggers no second write.

The backend offers approvals for supported generic permissions and choices for `askQuestion`. Conversation and global command grants require a matching suggested prefix and the expected review trigger. File creation, overwrite, append and single or multiple replacements show only the supplied fragments. A completed interaction stays closed even if the step still says `WAITING`. Other interaction shapes, including plan review, stay on the screen. The backend keeps the turn and queue live and signals `needs_you` without buttons for an unsupported question.

Requests go directly to `127.0.0.1`. The bridge checks that the CLI owns the listener and the accepted TCP peer. It reads the private daemon record's CSRF value only for the request, after verifying the file identity, PID and port. If the stream disconnects or the response is incompatible, the bridge detaches and retries with a fresh snapshot. Retry delays stop growing at eight seconds. Two consecutive catalogue checks that disagree with the stream about idle status, waiting steps or step count also trigger a fresh snapshot.

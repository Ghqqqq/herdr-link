# Simulator host

Run from the checkout root with the isolated Herdr already running.

```sh
mac/qa/simhost.zsh --rtt 40
mac/qa/simhost.zsh --port 19421 --rtt 600 --jitter 30 --bandwidth 2000
```

The first line gives the port and the URL of a local test page. Connect to
`ws://127.0.0.1:<port>/v2/live` with `X-Herdr-Client: ios-v2` and no Origin.
The printed page is the only origin approved for a preview. Preview requests
use the normal ticket, lease and proxy. The host uses a fixed test identity.
Anyone with a local native client can control the isolated Herdr while it
runs. Use it only on a trusted machine, and keep stdin open.

The script builds the Go **test binary** in a new private directory in
`.lab/tmp`. Its loopback transport sends messages through the real Go v2
gateway and Python worker. It never starts a tailnet node. All TCP listeners
bind only to IPv4 loopback. The helper never starts or stops the Herdr server.

| Option | Default and meaning |
| --- | --- |
| `--port` | 0 chooses an available port. Explicit ports must be 1024–65535. |
| `--bridge` | `mac/bridge`, containing worker.py |
| `--herdr` | `.lab/x/herdr/herdr.sock`. Requires an isolated Unix socket. Refuses `~/.config/herdr` and aliases. |
| `--state` | Fresh private directory for worker HOME, ledger and crew records. An explicit directory must be owned by the caller with mode 0700. |
| `--rtt` | 40 ms, split evenly between phone and bridge |
| `--jitter` | 0 ms. Each direction independently samples a uniform offset up to half this value either way. Delivery stays in order. |
| `--bandwidth` | 0 for unlimited. Otherwise kilobits per second in each direction, measured on message payloads. |

The delay model applies to WebSocket application messages. HTTP upgrades,
preview HTTP transfers, stdin commands and protocol control frames are local.
The route reflects the selected RTT. Application queues have both message
and byte limits. The worker can read Claude records for the isolated
sessions from the Mac's Claude record root so Herdr's normal CLI hooks work.

Type one command per line. The host acknowledges controls with `OK`.

| Command | Effect |
| --- | --- |
| `drop` | Cut the current socket. Normal worker retention still applies. |
| `refuse` | Cut the socket and return HTTP 403 on new connections until resumed. |
| `pause` | Hold application messages in both directions. Keep the socket open and handle WebSocket control frames. |
| `resume` | Release paused traffic and clear refusal. |
| `rtt 600` | Change delay for subsequent packets and report the new route. |
| `restart-worker` | Cut the socket and wait for the worker to exit. The next connection starts a fresh worker. |
| `quit`, EOF, Ctrl-C | Stop this host and its worker. |

## End-to-end check

```sh
mac/qa/simhost.zsh --exercise --rtt 40
mac/qa/simhost.zsh --exercise --rtt 600
mac/qa/simhost.zsh --check-build
```

The client requires this checkout's isolated socket at
`~/Documents/herdr-link/.lab/x/herdr/herdr.sock` (or in the folder that
`HERDR_LINK_LAB` names) and a trusted
`.lab/proj` with the Claude CLI ready to use. It creates its own tabs and
starts `claude --model haiku --permission-mode default`. Launch with text
uses Herdr's agent.start default model and one short prompt. The crew cases
use a completed local job record for the new session, with no job dispatch.
Cleanup targets only processes in tabs created by this run, by PID after
checking both terminal and pane IDs. The private run directory remains.

Each exercise has private proxies for the lab's `herdr.sock` and
`herdr-client.sock`. The outage case drops the proxies' connections and
refuses new ones for three seconds. It checks for one stale inbox without
prompts, the current inbox after recovery, and a resumed open feed without
another open request. Other runs keep their own sockets and state.

For the answer race, a second host uses the same private socket and HOME
with a separate ledger. Both devices submit the same choice from their
own prompt cards. Exactly one must succeed. Two terminal keys sent with the
answer must produce dropped echoes in the correct view. The script also
checks a 61-second-old message with a former shell key, a pending outcome
during agent paste, and one shell effect across 30 reconnects with the same
queued send. Every connection must receive a welcome and an inbox.

Each row reports elapsed wall time. The RTT test checks the median of five
worker pongs within 15% of the setting. Run that assertion without jitter or
bandwidth throttling. The 40-second pause checks the socket stays open,
application pongs stall, then traffic resumes. A failure sets a nonzero exit
status. Add `--only network` for pings, preview, restart, refusal and pause
without launching an agent, `--only shell` for recipient changes, rapid sends,
reconnects and terminal typing, or `--only launch` for both launch cases
and feed readiness traces.
After a launch result, wait for a Claude card with a ready feed before opening
it. The new tab can appear as a shell first.

The regular Go test suite checks the shipped source selection, path protections
and timing. The separate build check builds HerdrPeer with the production
flags and verifies the test-only switch, listener and fixture markers are
absent. It does not run, package or sign the binary. Run the client tests
from `mac/phone/source` with
`go test -race -mod=readonly -trimpath ../../qa/simhost/*.go`.

## Core2 integration

In a Debug simulator build, `Core2/Wire.swift` already provides
`PrivateSocket(fixturePort:)` for the native v2 route. The 1.x
`Core/Workspace.swift` argument parser and `Network/Socket.swift` fixture
connect to v1. For Core2, under `#if DEBUG && targetEnvironment(simulator)`,
parse `--fixture-port` as a UInt16 above 1023 before normal restoration.
Use an isolated disk, set `isRestoring = false`, set the paired, record and
cache addresses to `127.0.0.1`, and start the connection with
`connection.start(monitor: false) { PrivateSocket(fixturePort: port)! }`
so reconnects use the same fixture. The Debug simulator preview guard already
accepts that address. Leave normal pairing and PrivateMac validation unchanged.

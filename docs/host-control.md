# The phone connection inside Herdr

The window of the Mac app "Herdr Link" goes away. The home in Herdr gets a page 手机 with everything the window could do. The app stays as a small menu bar item that keeps the host (`HerdrPeer`) alive. The host is unchanged for the phone.

    home (python) ──unix socket──▶ HerdrPeer ◀──stdin/stdout── Herdr Link.app (menu bar)

## The control socket

`~/.config/herdr/iphone-net/control.sock`, stream, made by the host after it holds `running.lock`. Directory 0700 (checked today), socket 0600. The host reads the peer's uid (getpeereid) and closes on any other user. A leftover socket is only removed when it is a socket of this user and the lock is held. Removed at the end. At most 8 clients; a client that does not read for 2 s is dropped and never slows the host.

Lines of JSON, UTF-8, at most 4 KiB from a client.

- On connect, and on every change, the host sends its state: the same object as on stdout (`update` in `main.go`), plus `"type":"state"`, `"version"` and `"build"`. Unchanged states are not repeated; every 15 s one is sent anyway.
- A client sends `{"action":"…","id":"…"}`.

| action | Effect |
|---|---|
| `login` | starts the login; the state then carries `url`, which only ever is `https://login.tailscale.com/…` |
| `allow` | authorises the phone `id` from `phones`. Choosing the current primary resumes access for both identities. Choosing a different primary clears the previous grant, including its secondary |
| `second.remove` | removes the secondary and ends its session, leaving the primary available. Omit `id`, or supply the displayed secondary ID to avoid removing a later replacement |
| `pause`, `revoke`, `check`, `logout` | as today from the window |
| `network.system` | save and apply the default policy, with system UDP, ordinary proxy lookup and Tailscale home selection |
| `network.mixed` | save and enable physical UDP trials, proxy-first control and relay connections, and relay-based home selection |
| `close` | the user turns the connection off: the host writes the empty file `iphone-net/closed` and ends with exit code 10. The app then ends too |

The socket also accepts the two install actions below. Everything else, `quit` included, is ignored on the socket. Every action goes through the same queue and the same checks as those from stdin. No action has an answer of its own: the next state is the answer. The state holds the names and private addresses of the user's own devices: it goes to this socket and stdout only, never to `status.json` (that file stays as it is), a log or an error text.

Only the menu app's private stdin pipe accepts `{"action":"network.proxyChanged"}`. The app sends this hint when macOS reports a proxy change or wakes from sleep. The host waits for one second of quiet before queuing a single refresh. The hint carries no addresses or settings and never changes the saved policy.

## One phone with two identities

`chosen` remains the primary StableID selected on the Mac. The phone can also authorise its built-in Tailscale node from the primary connection as described in [protocol §15](protocol-v2.md#15-a-second-identity-of-the-same-phone). The private state adds `second`, either `null` or an object such as `{"id":"nSecond","name":"Example phone","online":true}`. When the saved node is missing from the current eligible peers its name is empty and `online` is false. Show the ID as well as the name for review. To remove that entry, send `{"action":"second.remove","id":"nSecond"}`. A failed save leaves the current grant in place and sets `info`.

`phoneOnline` is true when either identity is online. Live probes follow the attached identity. With no session, `check` prefers the online primary and otherwise uses the online secondary. Both identities share one session slot. SSH requires the primary. Pause disables both identities. Revocation, logout and a change of owner clear both.

## Reading the network state

| Field | Meaning |
|---|---|
| `policy` | The selected policy, `system` by default or `mixed` by explicit choice. A temporary fallback leaves this field unchanged. |
| `via` | `proxy` or `direct`, the current TCP selection for control and DERP. Existing connections may still use their previous paths until the next dial. |
| `udp` | `bound` for magicsock UDP on the physical default interface, `system` for ordinary routing through whatever macOS selects. Starts at `system` during setup. The nested `network.udp` is a separate STUN result from the last phone check. |
| `home` | The Mac's current DERP region code, empty when unknown. |
| `route` | `direct` for peer UDP to the phone, `relay` for DERP or a peer relay, empty when unknown. A TUN can carry peer UDP even when `route` says `direct`. |
| `rtt` | Phone round trip in milliseconds, zero when unknown. An attached session shows live discovery pings. Otherwise an online phone shows the last explicit check's median for its final path and region. |
| `region` | DERP code from that phone ping. Empty on direct, peer relay or unknown paths. This can differ from `home`. |

### Choosing a policy

**System is the default.** The host uses ordinary macOS routing for UDP, local proxy settings for TCP and Tailscale's own home selection. It runs no extra mixed-policy checks in this mode. Both network actions work while the phone is offline. Neither requires restarting the host, signing in again or editing macOS or Clash settings.

The menu app supplies the initial HTTP and HTTPS settings. In both policies the host rereads macOS settings in the background on a proxy hint. Only explicitly enabled proxies on `localhost`, `127.0.0.1` or `::1` with a valid port qualify. Disabling a proxy clears that lookup. Exclusions and bootstrap DNS stay direct. The change applies to new dials and leaves working connections and UDP sockets alone.

If a read fails or times out, the host keeps the last good settings and retries after pauses of 1, 3, 10 and 30 seconds, then 60 seconds between attempts. A newer hint cancels the pending retry and starts a fresh read. A successful read or host shutdown stops the retry timer.

The host saves the choice in `iphone-net/network.json` by replacing the whole file atomically with a private file (0600). Only a valid, owner-only `{"policy":"mixed"}` opts in at launch. Missing, damaged, unknown or unsafe files select system. `network.system` stores `{"policy":"system"}`. If a write fails, `info` reports the failure. A new mixed choice requires a successful save. Returning to system takes effect even if the save fails, in which case the previous file may still apply at the next launch.

The last action in the control queue wins. Repeating the current choice leaves the sockets alone. Switching to system cancels mixed checks, releases the home preference and reopens UDP only if it was bound. An existing relay or control connection can stay open. The host does not automatically change the saved policy after 60 seconds of silence. The phone's control connection can still appear online while it sleeps, and a session attempt that never reaches the Mac leaves no signal there.

### Mixed policy

With a working local proxy and physical UDP the usual combination is `policy=mixed`, `via=proxy`, `udp=bound`. The host also rereads proxy settings on a live opt-in, a major link change or a return to system routing. A proxy hint cancels stale trials and rechecks TCP immediately after the refresh. The existing one-minute retry uses the latest settings without polling macOS.

On activation, on startup with a saved mixed choice and on major network changes two checks run in parallel with a three-second budget. During a live switch the choice may already say `mixed` while `udp` still says `system`.

- UDP needs the kernel's interface binding on an active physical default interface and a STUN reply. Peer traffic and STUN use the same magicsock sockets. A failed binding or no STUN reply, including on a later live netcheck, restores system UDP. The host retries physical UDP after a minute or a link change. Switching reopens UDP and refreshes endpoints. This can change the local port. It leaves working relay sockets open.
- TCP tries the configured proxy first with a verified public control map fetch and an anonymous DERP upgrade in any eligible region. If either fails or there is no proxy, new dials use direct routing. Direct control rejects synthetic DNS answers so Tailscale can retry with authenticated bootstrap DNS. Public DERP nodes have literal destinations. HTTP CONNECT carries TCP only.

A public check cannot prove that the actual control handshake or a specific relay works. A repeated key fetch or a repeat destination after the three-second group of staggered attempts can try the other path. Neither a failed preflight nor a failed direct dial permanently excludes the proxy. While on fallback the host rechecks the proxy once a minute. Recovery applies to future dials and leaves working streams alone. The three-second limit applies to the probes. Tailscale owns its live handshake timeouts and reconnect backoff.

Tailscale normally chooses home from STUN when UDP works. In mixed mode the host measures HTTPS round trips through the DERP dialer on the live map, including CONNECT when used. It checks after control connects, on a link or relay path change, and every five minutes when stable. Moving a reachable preference requires two scans with at least 20 ms and 20% improvement. A pending challenger is checked again in a minute. An unmeasured or excluded region cannot win. For a new home the host checks the upgrade and waits for relay traffic before requesting a preference through magicsock. A silent relay loses its preference. Tailscale still requires a latency sample or a recent relay frame and normally publishes changes through its own netcheck. No forced move is requested while control is offline.

### Compare paths without using a tailnet identity

Run `HerdrPeer --netcheck` on the Mac, including while the host is running, or use the source tree with the project's Go toolchain on PATH.

```sh
cd mac/phone/source
go run -mod=readonly -tags ts_omit_peerapiserver . --netcheck
```

The command uses one public DERP map for all rows, falling back to the smaller embedded map if control is unreachable. It opens no host state, creates no identity and requests no port mappings. Each line is address-free JSON. Without an enabled loopback HTTPS proxy the last two rows report `no-local-proxy` and the command exits nonzero.

| Diagnostic row | TCP | UDP | Fresh `home` estimate |
|---|---|---|---|
| `direct` | physical | physical | Tailscale STUN choice, then HTTPS if needed |
| `proxy` | proxy | system | Tailscale STUN choice, then HTTPS if needed |
| `mixed` | proxy | physical | HTTPS on the proxy path |

`control` and `upgrade` report the shared three-second test. `boundUDP` verifies the kernel option. Diagnostic `udp` is a boolean indicating a STUN reply. `stunMs` and `httpsMs` give independent region timings, omitting failures. HTTPS excludes connection setup. The mixed policy on the live host also checks reachability, applies hysteresis and respects its own region map.

### Compare with the phone and return to system

Keep independent access to the Mac. Use the same phone network and no attached session so that `rtt` shows the completed check's median. Send each line separately on the private control socket.

```jsonl
{"action":"network.system"}
{"action":"check"}
{"action":"network.mixed"}
{"action":"check"}
{"action":"network.system"}
```

1. Confirm `policy=system` and `udp=system`, then run the first check with the phone awake and online. Wait for a new completed result before switching.
2. After selecting mixed, wait for `policy=mixed` and `udp=bound`, or for the next 15-second heartbeat if UDP stays on `system`. The latter means the host is using the UDP fallback. Run the second check and wait for a fresh result. Changing policy alone does not update the previous phone measurement.
3. Compare `via`, `udp`, `route`, `rtt`, `region` and `home` alongside `policy`. On a direct phone route compare the five-ping median with the new system baseline. If relayed, compare like regions separately. Repeat `check` as needed and keep the full private snapshot out of logs.
4. The final line restores and saves system. It can also be sent at any time during a mixed trial. Confirm `policy=system` and `udp=system`. To keep mixed after a successful comparison, send `{"action":"network.mixed"}` again.

For a quick return from a separate Mac terminal, this command discards the private state.

```sh
printf '%s\n' '{"action":"network.system"}' | /usr/bin/nc -w 1 -U "$HOME/.config/herdr/iphone-net/control.sock" >/dev/null
```

If the control socket is unavailable after an installation, use the installer rollback from the repository root with the actual backup directory printed by that installation.

```sh
/bin/zsh release/install-mac.zsh --rollback "$HOME/.config/herdr/backups/<timestamp>-v3"
```

## Temporary iPhone installation

1. From the repository root, run `python3 release/stage_ota.py`. It verifies the latest completed signed build under `release/out/iphone`. Use `--app PATH` to select a signed app yourself. The script writes `HerdrLink.ipa` and `install.json` in the private `~/.config/herdr/iphone-net/install/` directory. Tests use `--dir PATH` to stage elsewhere. Staging never opens a port.
2. With the intended iPhone authorised, send `{"action":"install.open","minutes":30}` followed by a newline on `control.sock`. Read past the initial snapshot. The listener stays `closed` during verification and certificate issuance. When `install` becomes `open`, use `installLink` from that state. Both fields are exclusive to the control socket. Keep the link private and avoid logging the state.
3. On that iPhone, keep Tailscale connected, open the link in Safari and tap **安装**. The host uses its own tsnet node and Tailscale certificate on port 443 (8443 if 443 is occupied). Only the authorised phone can fetch the page, manifest and IPA. iOS still checks signing, provisioning and device eligibility. Personal Team builds may be refused for over-the-air installation.
4. Send `{"action":"install.close"}` to stop immediately, including any download. Otherwise the window expires after the requested time (default 30 minutes, maximum 120). Restarting the host always leaves it closed. Changing either authorised identity or replacing or clearing the staged files invalidates the window. `python3 release/stage_ota.py --clear` moves just the pair to a private sibling directory named `.install-saved-…`.

`no_build` means the pair is missing, unsafe, changed or failed its SHA-256 check. `no_https` means MagicDNS or HTTPS certificates are disabled, or the certificate could not be obtained. Check the tailnet DNS settings before retrying. Public certificate issuance records the node's DNS name in certificate transparency logs. `failed` indicates an invalid request, unavailable phone authorisation or listener failure. No failure enables public access, switches to HTTP or disconnects existing phone sessions.

## Starting and ending

- The app starts without a window, without a Dock icon and without taking the focus, however it is opened. It removes `closed` when it starts the host.
- The home starts the app with `/usr/bin/open -g -j <app>` when nobody answers on the socket, the app is installed and `closed` does not exist: once when the home starts, and when the page asks for it. Never in a loop: at most once in 60 s.
- `closed` exists: the page says that the connection is off and offers to turn it on (removes nothing itself, only opens the app).
- 退出 in the menu bar is `close`. The end of the Mac session, an update by the installer or a crash is not: then nothing is written, and the home starts it again.

## The menu bar item

Icon and tooltip as today. A click opens a menu, not a window: one line with the state in words; 在 Herdr 里打开; 暂停接入 or 继续接入 (only when a phone is chosen); 登录 Tailscale… (only when it is needed, opens the browser); 退出. 在 Herdr 里打开 brings Ghostty to the front and runs `/opt/homebrew/bin/python3 -I ~/.config/herdr/desk/desk.py phone`, which shows the home with this page.

The menu and the home’s 手机 page can read `~/.config/herdr/desk-state/iphone-signature.json`. It contains only `{"expiry":1893456000}`, in Unix seconds, from the last confirmed iPhone installation or rollback on this Mac. A Mac install also picks up an existing dated receipt from the checkout. Ignore missing or unreadable data. Show one quiet line when 48 hours or less remain, including after expiry. Above 24 hours the menu says “iPhone 签名还剩 1 天”. At 24 hours it switches to hours. No notification or polling is needed. From the original checkout, `release/sign-iphone.py --status --json` returns the same field, or `{"expiry":null}` if no receipt is readable.

Only choosing 续签并安装 opens the original checkout’s `release/renew-iphone.command` in Terminal. This runs `--when-near` once. The command prepares the signed build and waits up to an hour for the one paired iPhone over Wi-Fi or USB, unlocked and with the app fully closed. This local workflow adds no host control actions or phone protocol fields.

## What the page must be able to do

Everything from the window: sign in, choose and authorise a phone, pause and go on, revoke, sign out, measure the way to the phone, the three ways to open it on the phone (the app: the address; Safari: address and QR code; Termius: address, port 22, user `herdr`, the host's fingerprints), copy an address, `hint`, `info`, and that Herdr itself is not reachable. `allow` for a phone that was not chosen before, `revoke` and `logout` ask once, in the page, and name the phone or the network. The text for `allow` keeps the substance of today's dialog: this device can then see and use the terminals, run commands and reach the user's files; check the address in Tailscale on the phone first.

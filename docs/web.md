# Web pages from the conversation (contract, frozen 2026-12-27)

## What the user gets
Tap a link in a conversation (also in a request card, a worker report, the terminal) and the page is there, inside the app. No menu entry, no list of addresses, no permission switch. A page that runs on the Mac looks and works exactly as in a browser on the Mac: the same address `http://localhost:5173`, scripts, styles and fonts from the internet, forms, logins, live reload, calls to other local ports. HTML files on the Mac open too.

## How
The web view really opens `http://localhost:5173/...`. While a page is open, the app listens on the phone's own loopback (127.0.0.1 and ::1) on the same port and passes each connection, byte for byte, through the private network to the same port on the Mac's loopback. So origin, secure context, cookies, WebSockets and CORS are those of the Mac. Internet addresses load directly from the phone.

## Messages on /v2/live, handled by the Go host (feature name `web` in `welcome.features`)
    -> {"type":"web.open","nonce":"n1"}
    <- {"type":"web.ready","nonce":"n1","port":49321,"ticket":"<48 hex>","hosts":["192.168.1.5","my-mac.local"]}
    <- {"type":"web.error","nonce":"n1","message":"..."}
    -> {"type":"web.watch","on":true}                       a page is open: report local ports
    <- {"type":"web.ports","ports":[3000,5173,8000]}        at once, then only when changed (looked at every 3 s while on)
    -> {"type":"web.file","nonce":"n2","id":"term_a","path":"/Users/me/site/index.html"}   absolute, ~/..., file://..., or relative to the session's folder
    <- {"type":"web.file.ready","nonce":"n2","token":"<32 hex>","path":"/index.html","name":"index.html"}
    <- {"type":"web.file.error","nonce":"n2","reason":"missing|kind|outside|access|failed"}
    -> {"type":"web.close"}
One lease per socket. It ends with the socket or `web.close`; there is no time limit. A second `web.open` replaces the first. `path` in `web.file.ready` is percent-encoded, ready to be appended to `http://localhost:<port>`; `name` is plain text.
`hosts` are the Mac's own names and addresses: the phone treats `http://<one of them>:<port>` as `localhost:<port>`.
`ports`: TCP ports 1024-65535 in LISTEN state on loopback or any address, of processes of this user, sorted, at most 64; never those of Herdr Link itself.

## The tunnel (TCP to the Mac's private address, `web.ready.port`)
The phone sends one line and, without waiting, the first bytes of the browser:
    HL1 <ticket> <port>\n            a local port
    HL1 <ticket> file:<token>\n      the files of one web.file answer
The Mac answers one byte, `+` (connected) or `-` (nobody listens there / not allowed) and closes after `-`. After `+` both sides are plain bytes. Half-close is passed on in both directions. The Mac tries 127.0.0.1, then ::1.
The Mac checks for every connection: the peer is the authorised phone (same check as today), the lease is current, the ticket (constant time), the port range and that it isn't one of its own ports. The line must arrive within 60 s and be at most 128 bytes, so the phone may keep a connection ready before the tap and send the line when it is needed.

## Files
`web.file` serves over the tunnel as HTTP/1.1, GET and HEAD, with ranges and correct content types, no caching. The page may be html, htm, xhtml, svg, pdf, png, jpg, jpeg, gif, webp or avif. Root: the session's folder when the file is inside it, else the file's own folder; the user's home folder or `/` is never a root (then the file's own folder; if that is the home folder itself, only that one file). Nothing outside the root, no symlink that leaves it, no name that begins with a dot, no folder listing. A page in a folder that begins with a dot opens with its own folder as root. `reason: access`: macOS refuses to read the folder or is asking on the Mac's screen. `reason: outside` is for a relative path that leaves the session's folder.

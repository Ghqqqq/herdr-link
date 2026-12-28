"""Scripted phone page snapshots. No files, processes or network."""
import socket
import weakref


class FakeLink:
    """Use FakeLink("direct"), then link.show("paused"). Inspect link.calls."""

    cases = ("starting", "needs_login", "login_url", "no_phone", "two_phones", "away",
             "direct", "relay", "paused", "closed", "gone", "unreachable", "info", "hint")

    def __init__(self, case="two_phones", **fields):
        self.calls = []
        self._pair = None
        self.show(case, **fields)

    def show(self, case, **fields):
        if case not in self.cases:
            raise ValueError("unknown phone fixture")
        self.installed = True
        self.closed = case == "closed"
        self.online = case not in ("closed", "gone")
        first = dict(id="one", name="小禾的 iPhone", ip="100.64.1.20", online=case != "away")
        second = dict(id="two", name="备用 iPhone", ip="100.64.1.21", online=False)
        login = case in ("needs_login", "login_url")
        ready = not login and case != "starting"
        chosen = ready and case not in ("no_phone", "two_phones")
        enabled = chosen and case != "paused"
        attached = case in ("direct", "relay")
        self.state = dict(
            type="state", version="3.0", build="12",
            state="Running" if ready else "NeedsLogin" if login else "Starting",
            address="100.64.1.18" if ready else "",
            url="https://login.tailscale.com/a/example" if case == "login_url" else "",
            phones=[first, second] if ready and case != "no_phone" else [],
            chosen="one" if chosen else "", second=None, enabled=enabled, attached=attached,
            keys=["ED25519  SHA256:example", "ECDSA  SHA256:example", "RSA  SHA256:example"] if ready else [],
            available=case != "unreachable", webReady=enabled,
            webKind=("ios" if case == "direct" else "safari") if attached else "",
            check="20:18:06  直连  18 ms（5 次）" if case == "hint" else "",
            network={}, inputCheck="", phoneOnline=enabled and first["online"],
            cols=42 if attached else 0, rows=28 if attached else 0,
            route=case if attached else "", rtt=18 if case == "direct" else 86 if case == "relay" else 0,
            info="未能保存设备授权。已暂停本次连接，请检查文件权限。" if case == "info" else "",
            hint="已建立直连，手机可使用原地址。" if case == "hint" else "",
        ) | fields if self.online else {}
        if self._pair:
            try:
                self._pair[1].send(b".")
            except BlockingIOError:
                pass
        return self

    def fileno(self):
        if self._pair is None:
            self._pair = socket.socketpair()
            for sock in self._pair:
                sock.setblocking(False)
                # A simulated home may be discarded without running its exit path.
                weakref.finalize(self, sock.close)
        return self._pair[0].fileno()

    def pump(self):
        if self._pair:
            try:
                return bool(self._pair[0].recv(65536))
            except BlockingIOError:
                pass
        return False

    def close(self):
        self.online = False
        for sock in self._pair or ():
            sock.close()

    def login(self):
        self.calls.append(("login",))

    def allow(self, id):
        self.calls.append(("allow", id))

    def pause(self):
        self.calls.append(("pause",))

    def go_on(self):
        self.allow(self.state["chosen"])

    def revoke(self):
        self.calls.append(("revoke",))

    def drop_second(self, id):
        self.calls.append(("second.remove", id))

    def check(self):
        self.calls.append(("check",))

    def logout(self):
        self.calls.append(("logout",))

    def close_service(self):
        self.calls.append(("close",))

    def start_app(self):
        self.calls.append(("start_app",))

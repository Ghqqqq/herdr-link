import Foundation
import Observation

enum ConnectionWay: String, CaseIterable {
    case external, builtIn
    var label: String { self == .external ? "通过 Tailscale App" : "内置连接" }
}

@MainActor @Observable final class NodeOwner {
    enum State: Equatable {
        case signedOut, starting, browser, administrator, permission, ready, expired, failed(String)
    }
    struct Confirmation: Equatable { let id: String; let session: UUID }
    struct Browser: Identifiable { let id = UUID(); let url: URL }
    private(set) var state: State = .signedOut
    private(set) var owner: UInt64?
    private(set) var identity: String?
    private(set) var pending: String?
    private(set) var canAsk = false
    private(set) var session = UUID()
    var candidate: Confirmation? {
        guard canAsk, state == .permission, let identity, pending == nil else { return nil }
        return Confirmation(id: identity, session: session)
    }
    private(set) var issue: String?
    var browser: Browser?
    var available: Bool { driver.available }
    var usable: Bool { owner != nil && identity != nil && state == .ready }
    @ObservationIgnored private let driver: NodeDriver
    @ObservationIgnored private let clock: LinkClock
    @ObservationIgnored private var epoch = UUID()
    @ObservationIgnored private var poll: LinkTimer?
    @ObservationIgnored private var retryDelay: TimeInterval = 0
    @ObservationIgnored private var timeout: LinkTimer?
    @ObservationIgnored private var loginDeadline: Date?
    @ObservationIgnored private var startingSince: Date?
    @ObservationIgnored private var grant: String?
    @ObservationIgnored private var enabled = false
    @ObservationIgnored private var active = true
    @ObservationIgnored private var busy = false
    @ObservationIgnored private var pathPending = false
    @ObservationIgnored private var unused = false
    @ObservationIgnored private var release: LinkTimer?
    @ObservationIgnored private(set) var sleeping = false
    @ObservationIgnored private var resumed: (id: String?, action: () -> Void)?
    @ObservationIgnored var changed: () -> Void = {}
    @ObservationIgnored var approved: () -> Void = {}
    @ObservationIgnored var remember: (String?) -> Void = { _ in }

    init(clock: LinkClock, driver: NodeDriver) {
        self.clock = clock
        self.driver = driver
    }

    func start(grant: String?) {
        guard !enabled else { return }
        enabled = true
        self.grant = grant
        retry()
    }

    func retry() {
        guard enabled, !busy else { return }
        issue = nil
        startingSince = clock.now
        state = .starting
        request(.start)
    }

    func retryIfNeeded() {
        guard active, retryDelay > 0, case .failed = state else { return }
        retry()
    }

    /// An external line is working. Give back only this Mac's seat, keeping
    /// the grant and the identity shown in Settings until the next start.
    func idle(_ on: Bool) {
        unused = on
        guard on, enabled, !sleeping, !busy, pending == nil, retryDelay == 0,
              state != .starting, state != .browser, state != .administrator else {
            release = nil
            return
        }
        guard release == nil else { return }
        release = clock.after(2) { [weak self] in
            guard let self else { return }
            self.release = nil
            self.poll = nil
            self.sleeping = true
            self.owner = nil
            self.driver.request(.stop) { _ in }
        }
    }

    func wake(then action: (() -> Void)? = nil) {
        guard sleeping else { return }
        resumed = action.map { (identity, $0) }
        retry()
    }

    func stop(signOut: Bool = false) {
        guard enabled else { return }
        let reopen = signOut && sleeping
        epoch = UUID()
        session = UUID()
        enabled = signOut
        busy = false
        pathPending = false
        browser = nil
        loginDeadline = nil
        poll = nil
        release = nil
        resumed = nil
        unused = false
        sleeping = false
        retryDelay = 0
        clearRequest()
        issue = nil
        identity = nil
        owner = nil
        grant = nil
        state = .signedOut
        if signOut {
            remember(nil)
            // Logout needs a live client as well as the identity on the phone.
            if reopen {
                busy = true
                driver.request(.start) { [weak self, epoch] _ in
                    guard let self, self.epoch == epoch else { return }
                    self.request(.signOut)
                }
            } else { request(.signOut) }
            changed()
        } else {
            canAsk = false
            driver.request(.stop) { _ in }
        }
    }

    func foreground(_ on: Bool) {
        active = on
        guard on else { poll = nil; return }
        if !sleeping { pathChanged() }
        else if case .failed = state { wake() }
    }

    func pathChanged() {
        guard enabled, active else { return }
        if sleeping { wake(); return }
        if busy { pathPending = true; return }
        if case .failed = state { retry() }
        else { request(owner == nil ? .start : .path) }
    }

    func signIn() {
        guard enabled, !busy else { return }
        issue = nil
        browser = nil
        state = .browser
        loginDeadline = clock.now.addingTimeInterval(180)
        request(.login)
    }

    private func request(_ action: NodeAction) {
        sleeping = false
        release = nil
        poll = nil
        busy = true
        driver.request(action) { [weak self, epoch] value in
            guard let self, self.epoch == epoch else { return }
            self.busy = false
            self.apply(value, after: action)
            if self.state != .starting, let resume = self.resumed {
                self.resumed = nil
                if self.identity == resume.id { resume.action() }
            }
            if self.pathPending {
                self.pathPending = false
                self.pathChanged()
            }
            self.idle(self.unused)
        }
    }

    static func loginURL(_ string: String) -> URL? {
        guard string.utf8.count <= 4096, let c = URLComponents(string: string),
              c.scheme == "https", c.host == "login.tailscale.com", c.port == nil,
              c.user == nil, c.password == nil, c.fragment == nil,
              c.path.hasPrefix("/a/") || c.path.hasPrefix("/login") else { return nil }
        return c.url
    }

    private func apply(_ value: NodeSnapshot, after action: NodeAction) {
        let previous = identity
        let wasReady = usable
        let wasLoggingIn = loginDeadline != nil
        owner = value.owner
        identity = nil
        switch value.state {
        case "running":
            if let id = value.id, let owner, owner > 0, (1...128).contains(id.utf8.count),
               id.utf8.allSatisfy({ (48...57).contains($0) || (65...90).contains($0) || (97...122).contains($0) || $0 == 45 || $0 == 95 }) {
                identity = id
                state = id == grant ? .ready : .permission
            } else { state = .failed("无法确认内置设备身份") }
        case "starting":
            if startingSince == nil { startingSince = clock.now }
            if let start = startingSince, loginDeadline == nil, clock.now.timeIntervalSince(start) >= 30 {
                state = .failed("启动超时，请检查网络后重试")
            } else { state = loginDeadline == nil ? .starting : .browser }
        case "approval": state = .administrator
        case "signedOut", "expired":
            // Without a handle somebody else has signed out, and this login is over.
            if let deadline = loginDeadline, value.owner != nil {
                if clock.now >= deadline { state = .failed("登录超时，请再试一次") }
                else if let raw = value.login, !raw.isEmpty {
                    if let url = Self.loginURL(raw) {
                        if browser == nil { browser = Browser(url: url) }
                        state = .browser
                    } else { state = .failed("无法验证登录页面") }
                } else { state = .browser }
            } else { state = value.state == "expired" ? .expired : .signedOut }
        case "locked": state = .failed("无法读取设备身份，请解锁后重试")
        case "localOnly": state = .failed("已清除本机身份，请在 Tailscale 中移除旧设备")
        case "unavailable": state = .failed("此版本没有内置连接")
        default: state = .failed("内置连接不可用，请检查网络并重试")
        }
        if state == .browser, let deadline = loginDeadline, clock.now >= deadline { state = .failed("登录超时，请再试一次") }
        if state != .starting { startingSince = nil }
        if state != .browser { browser = nil; loginDeadline = nil }
        // A restart can report "starting" before it proves the same identity.
        if previous != identity, resumed == nil || state != .starting && resumed?.id != identity {
            session = UUID()
            clearRequest()
            issue = nil
        }
        if wasReady != usable || previous != identity { changed() }
        if case .failed = state {
            // Only reopen the node after a failed start or status check, never a login or identity error.
            guard !wasLoggingIn, action != .login, action != .signOut,
                  value.state == "failed" || value.state == "starting" else {
                retryDelay = 0
                return
            }
            retryDelay = min(30, max(1.5, retryDelay * 2))
            if active { poll = clock.after(retryDelay) { [weak self] in self?.retryIfNeeded() } }
            return
        }
        if state != .starting { retryDelay = 0 }
        // Signed out for another Mac, it hears here that somebody has logged in again.
        guard active, owner != nil || state == .signedOut else { return }
        let interval: TimeInterval = state == .ready || state == .permission ? 30 : (state == .signedOut || state == .expired ? 10 : 1)
        poll = clock.after(interval) { [weak self] in self?.request(.status) }
    }

    func dismissBrowser() {
        browser = nil
        loginDeadline = nil
        if state == .browser { state = .signedOut }
        idle(unused)
    }

    func welcome(offersPermission: Bool) { canAsk = offersPermission }
    func detached() {
        resumed = nil
        session = UUID()
        canAsk = false
        if pending != nil { issue = "刚才断线了，再点一次" }
        clearRequest()
    }
    private func clearRequest() { pending = nil; timeout = nil; idle(unused) }

    // Bind the confirmation to the identity that was on screen when it was opened.
    func confirm(_ confirmation: Confirmation, send: (PhoneMessage) -> Bool) {
        guard !sleeping, confirmation == candidate else { return }
        let id = confirmation.id
        let nonce = UUID().uuidString
        pending = nonce
        release = nil
        issue = nil
        timeout = clock.after(12) { [weak self] in
            guard let self, self.pending == nonce else { return }
            self.clearRequest()
            self.issue = "Mac 没有回应，再点一次"
        }
        if !send(PhoneMessage(type: "node.allow", nonce: nonce, stableID: id)) {
            clearRequest()
            issue = "先用 Tailscale App 连上 Mac"
        }
    }

    func answer(_ event: HostMessage) {
        guard canAsk, state == .permission, let pending, pending == event.nonce,
              let id = identity, event.stableID == id else { return }
        clearRequest()
        if event.type == "node.allowed" {
            accept(id)
            approved()
            changed()
        } else {
            switch event.code {
            // It has only just joined, or the Mac was looking at something else.
            case "notVisible", "changed", "busy": issue = "Mac 还没看到这个新身份，过几秒再点一次"
            case "storage": issue = "Mac 没能存下来。看看它的磁盘是不是满了"
            default: issue = "Mac 没有允许。看看登录的是不是和 Mac 一样的账号"
            }
        }
    }

    func accept(_ id: String) {
        guard identity == id else { return }
        clearRequest()
        if grant != id { grant = id; remember(id) }
        issue = nil
        state = .ready
    }

    func refused() {
        guard identity != nil else { return }
        grant = nil
        remember(nil)
        state = .permission
        issue = "Mac 不认这个身份了，请它再允许一次"
    }
}

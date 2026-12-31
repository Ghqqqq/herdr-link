import Foundation
import Network
import Observation
import SwiftUI

@MainActor protocol LinkClock: AnyObject {
    var now: Date { get }
    func after(_ delay: TimeInterval, _ action: @escaping @MainActor () -> Void) -> LinkTimer
}

final class LinkTimer {
    private var stop: (() -> Void)?
    init(_ stop: @escaping () -> Void) { self.stop = stop }
    func cancel() { stop?(); stop = nil }
    deinit { cancel() }
}

@MainActor final class SystemLinkClock: LinkClock {
    var now: Date { Date() }
    func after(_ delay: TimeInterval, _ action: @escaping @MainActor () -> Void) -> LinkTimer {
        let task = Task {
            try? await Task.sleep(for: .seconds(max(0, delay)))
            if !Task.isCancelled { action() }
        }
        return LinkTimer { task.cancel() }
    }
}

@MainActor protocol LinkPath: AnyObject {
    func start(_ changed: @escaping @MainActor () -> Void)
    func stop()
}

@MainActor final class SystemLinkPath: LinkPath {
    private var monitor: NWPathMonitor?
    private var previous: NWPath?
    var availability: ((Bool) -> Void)?

    func start(_ changed: @escaping @MainActor () -> Void) {
        stop()
        let next = NWPathMonitor()
        monitor = next
        next.pathUpdateHandler = { [weak self, weak next] path in
            Task { @MainActor in
                guard let self, let next, self.monitor === next else { return }
                defer { self.previous = path }
                self.availability?(path.status == .satisfied)
                if let previous = self.previous, previous != path { changed() }
            }
        }
        next.start(queue: DispatchQueue(label: "HerdrLink.path"))
    }

    func stop() {
        monitor?.cancel()
        monitor = nil
        previous = nil
    }

    deinit { monitor?.cancel() }
}

extension FeedRequest {
    var opening: PhoneMessage { PhoneMessage(type: "feed.open", id: id, gen: gen, cursor: cursor, limit: limit) }
}

@MainActor @Observable final class Connection {
    private let clock: LinkClock
    private let path: LinkPath
    private let jitter: () -> Double
    private var create: (() -> LiveSocket?)?
    private var socket: LiveSocket?
    private var foreground = true
    // A notice grants one write, never the foreground permissions of a scene.
    private struct NoticeLease {
        var type: String
        var until: Date
        var used = false
    }
    private var notices: [String: NoticeLease] = [:]
    private var partAfterNotice = false
    var hasNotice: Bool { !notices.isEmpty }
    func borrowNotice(_ nonce: String, type: String, until: Date? = nil) {
        guard type == "send" || type == "answer", notices[nonce] == nil else { return }
        notices[nonce] = NoticeLease(type: type, until: until ?? clock.now.addingTimeInterval(25))
        if socket == nil {
            if !foreground, !isKept { partAfterNotice = true }
            if !refused { restart() }
        } else if !foreground, online, notices.count == 1, foregroundProbe == nil {
            // A socket may have slept with the process. Earlier inbox events precede this pong.
            check()
            settle()
        }
    }

    func endNotice(_ nonce: String) {
        notices[nonce] = nil
        if !hasNotice, partAfterNotice {
            partAfterNotice = false
            if !foreground, !isComing, !isKept {
                if carries() { stay() } else { part() }
            }
        }
    }

    func noticeReady(_ nonce: String) -> Bool {
        notices[nonce].map { clock.now < $0.until } == true && online && !isUnsure && foregroundProbe == nil
    }

    func writeNotice(_ command: PhoneMessage) -> Bool {
        guard let nonce = command.nonce, noticeReady(nonce), command.type == notices[nonce]?.type,
              notices[nonce]?.used == false else { return false }
        notices[nonce]?.used = true
        return socket?.offer(command) == true
    }

    private var online = false
    private var hasConnected = false
    // The worker can keep the socket healthy while it cannot reach Herdr.
    // Neither welcome nor pong confirms the contents of the inbox.
    private var herdrStaleSince: Date?
    private var firstRefusal: ConnectionWay?
    private var refused = false
    private var retry = 0
    private var since: Date?
    private var reconnect: LinkTimer?
    private var waiting: LinkTimer?
    private var grace: LinkTimer?
    private var handshake: LinkTimer?
    private var heartbeat: LinkTimer?
    private var deadline: LinkTimer?
    private var longProbe = false
    private var probes: [Int64: Date] = [:]
    private var sequence: Int64 = 0
    private var foregroundProbe: Int64?
    enum Wait { case connecting, checking, sessions }
    private(set) var visibleWait: Wait?
    @ObservationIgnored private var pendingWait: Wait?
    @ObservationIgnored private var reveal: LinkTimer?
    var hasFreshInbox: () -> Bool = { false }
    private var route = AppStore.Route(kind: .unknown, rtt: 0)
    /// A message that waits for files still goes out after the phone locks.
    var carries: () -> Bool = { false }
    var expectsLargeReply: () -> Bool = { false }
    /// For how long it may stay behind other apps. Nil: the app goes on there, and so does this.
    var lingers: () -> TimeInterval? = { 3 }
    var isKept: Bool { !foreground && lingers() == nil }
    var isInFront: Bool { foreground }
    var isConnected: Bool { online }
    var isDialing: Bool { handshake != nil && socket != nil }
    /// The app is on its way to the front. The line is asked already, and nothing else happens yet.
    var isComing: Bool { cameAt != nil }
    private var cameAt: Date?
    private static let beat: TimeInterval = 10
    /// Behind other apps, where nobody looks at the delay and every word costs power.
    private static let slowBeat: TimeInterval = 30

    var pathChanged: (() -> Void)?
    var handshakeLimit: () -> TimeInterval = { 12 }
    /// Called only after detaching the previous transport. True consumes a refusal
    /// when a different, authorized transport can be tried.
    var lost: ((Int?) -> Bool)?
    var tunnelRoute: TunnelRoute? { socket?.tunnelRoute }
    var hello: () -> FeedRequest? = { nil }
    var returningFeed: (() -> FeedRequest?)?
    var changed: ((AppStore.Link) -> Void)?
    var established: (() -> Void)?
    var connected: (() -> Void)?
    var disconnected: (() -> Void)?
    var interrupted: ((LinkIssue) -> Void)?
    var received: ((HostMessage) -> Void)?
    var waitingForHerdr: Bool { online && herdrStaleSince != nil }
    /// The last list was only what the Mac remembers. That stays true when the line ends as well.
    var isUnsure: Bool { herdrStaleSince != nil }
    var writable: Bool { delivers && foreground }
    /// Behind other apps only this: what the Mac says is followed, and what the user has sent goes out.
    /// No key, no answer and no start, whoever has begun it.
    var delivers: Bool { online && herdrStaleSince == nil && foregroundProbe == nil && (foreground || isKept || carries()) }
    /// How much may go out: nothing, what the user has sent, everything.
    private var level: Int { writable ? 2 : delivers ? 1 : 0 }
    private var settled = 0
    private static let quiet: Set<String> = ["send", "send.cancel", "outcome", "file.put", "feed.open", "feed.close", "feed.peek"]

    init(clock: LinkClock, path: LinkPath, jitter: @escaping () -> Double) {
        self.clock = clock
        self.path = path
        self.jitter = jitter
    }

    func start(monitor: Bool, create: @escaping () -> LiveSocket?) {
        stop()
        self.create = create
        if monitor { path.start { [weak self] in self?.checkPath() } }
        restart()
    }

    private func checkPath() {
        pathChanged?()
        guard online else { return restart() }
        // A wake-up or another path change may already be checking this socket.
        guard foregroundProbe == nil, foreground || isComing || isKept else { return }
        check()
        scheduleHeartbeat()
        settle()
    }

    func stop() {
        path.stop()
        create = nil
        hasConnected = false
        firstRefusal = nil
        refused = false
        herdrStaleSince = nil
        grace = nil
        resetRetry()
        detach()
        show(nil)
        changed?(.none)
    }

    private func resetRetry() {
        retry = 0
        reconnect = nil
        waiting = nil
        since = nil
    }

    func restart() {
        guard create != nil else { return }
        resetRetry()
        detach()
        connect()
    }

    func scene(_ phase: ScenePhase) {
        switch phase {
        case .background:
            foreground = false
            show(nil)
            resetRetry()
            clearProbes()
            cameAt = nil
            if refused { detach(); return }
            stay()
            settle()
        case .inactive:
            // Between the last look and this one nobody knows what has become of the line. The Mac is
            // asked while the app still flies in, so that hardly anybody has to wait for it.
            guard !foreground, !isComing, create != nil else { return }
            cameAt = clock.now
            grace = nil
            resetRetry()
            // A line that was still being made may be as old as the last look. Only a new one proves something.
            if online { check() } else { restart() }
            settle()
        case .active:
            notices.removeAll()
            partAfterNotice = false
            guard !foreground else { return }
            // Something held it up on the way. What the Mac said before that is old.
            if let cameAt, abs(clock.now.timeIntervalSince(cameAt)) > 5 { self.cameAt = nil }
            if !isComing { scene(.inactive) }
            cameAt = nil
            foreground = true
            grace = nil
            guard online else { return }
            scheduleHeartbeat()
            settle()
        default: break
        }
    }

    /// Whenever more may go out than a moment ago, everything that waited for it is looked at again:
    /// an answer that came too early, a file that arrived meanwhile, a timer that ran out.
    private func settle() {
        if online, foreground || isComing {
            if foregroundProbe != nil { show(.checking) }
            else { show(hasFreshInbox() || waitingForHerdr ? nil : .sessions) }
        }
        let before = settled
        settled = level
        if settled > before { connected?() }
    }

    /// One delay for a continuous wait, even across a lost probe, a dial and welcome.
    private func show(_ wait: Wait?) {
        guard pendingWait != wait else { return }
        pendingWait = wait
        if wait == nil || visibleWait != nil {
            reveal = nil
            if visibleWait != wait { visibleWait = wait }
        } else if reveal == nil {
            reveal = clock.after(0.4) { [weak self] in
                guard let self else { return }
                self.reveal = nil
                self.visibleWait = self.pendingWait
            }
        }
    }

    /// Behind other apps: for as long as the app runs there, or for a moment.
    private func stay() {
        guard let time = lingers() else {
            grace = nil
            if online { scheduleHeartbeat() } else if socket == nil { restart() }
            return
        }
        grace = clock.after(carries() ? max(25, time) : time) { [weak self] in
            guard let self else { return }
            if self.hasNotice { self.partAfterNotice = true } else { self.detach() }
        }
    }

    /// The app may go on behind others now, or may not any more.
    func lingersChanged() {
        guard !foreground, !refused, create != nil else { return }
        // On the way back the question to the Mac stands, whatever happens to the sound.
        if !isComing {
            clearProbes()
            stay()
        }
        settle()
    }

    /// Nothing is taken before the Mac has answered exactly this.
    private func check() {
        clearProbes()
        sequence += 1
        probes[sequence] = clock.now
        foregroundProbe = sequence
        watchProbe()
        socket?.write(PhoneMessage(type: "ping", t: sequence))
    }

    private func showConnecting() {
        if foreground || isComing { show(.connecting) }
        guard !refused, since == nil else { return }
        let start = clock.now
        since = start
        changed?(.connecting)
        waiting = clock.after(2) { [weak self] in
            guard let self, self.since == start, !self.online else { return }
            self.changed?(.waiting(since: start))
        }
    }

    private func connect() {
        guard foreground || isComing || ((isKept || hasNotice) && !refused), let create, socket == nil else { return }
        showConnecting()
        let candidate = create()
        handshake = clock.after(handshakeLimit()) { [weak self] in self?.failed(nil) }
        // Waiting for the node (or a usable external tunnel) costs part of the
        // same handshake budget. A missing dialer never selects a default route.
        guard let channel = candidate else { return }
        socket = channel
        channel.opened = { [weak self, weak channel] in
            guard let self, let channel, self.socket === channel else { return }
            channel.write(PhoneMessage(type: "hello", client: "ios-2", open: self.hasNotice && !self.foreground ? nil : self.hello()))
        }
        channel.received = { [weak self, weak channel] event in
            guard let self, let channel, self.socket === channel else { return }
            self.accept(event)
        }
        channel.closed = { [weak self, weak channel] status in
            guard let self, let channel, self.socket === channel else { return }
            self.failed(status)
        }
        channel.start()
    }

    private func accept(_ event: HostMessage) {
        // A pong cannot overtake a message already on the wire. The fast check on return
        // still needs its own pong on time unless a transfer was already in progress.
        if deadline != nil, event.type != "pong", foregroundProbe == nil || longProbe { watchProbe() }
        switch event.type {
        case "welcome", "inbox":
            if event.type == "inbox" {
                if event.stale == true {
                    if herdrStaleSince == nil { herdrStaleSince = clock.now }
                } else {
                    guard event.sessions != nil, event.usage != nil else { return }
                    herdrStaleSince = nil
                }
                route.kind = .init(rawValue: event.route ?? "") ?? .unknown
                if let rtt = event.rtt, rtt > 0 { route.rtt = min(rtt, 60_000) }
            }
            let first = !online
            firstRefusal = nil
            refused = false
            online = true
            if first { hasConnected = true; established?() }
            handshake = nil
            resetRetry()
            if let start = herdrStaleSince { changed?(.waiting(since: start)) }
            else { changed?(.online(route)) }
            received?(event)
            if first { scheduleHeartbeat() }
            settle()
        case "pong":
            guard let t = event.t, let start = probes[t] else { return }
            let rtt = clock.now.timeIntervalSince(start) * 1000
            let returning = isComing && foregroundProbe != nil
            if let expected = foregroundProbe {
                // An old answer says nothing about the line of today.
                guard t == expected else { probes[t] = nil; return }
                foregroundProbe = nil
            }
            // The time spent behind a picture is no measure of the next round trip.
            if !longProbe { route.rtt = Int(max(1, min(rtt.rounded(), 60_000))) }
            probes.removeAll()
            deadline = nil
            if !waitingForHerdr { changed?(.online(route)) }
            // During the system's short grace the pong can precede .active without granting writes.
            if returning, !isUnsure, let request = returningFeed?() { socket?.write(request.opening) }
            settle()
        default: received?(event)
        }
    }

    // Release an existing subscription even during a probe or the grace period before detaching.
    func closeFeed(_ id: SessionID) {
        socket?.write(PhoneMessage(type: "feed.close", id: id))
    }

    @discardableResult func send(_ command: PhoneMessage, ping: Bool = false) -> Bool {
        // Pages of the Mac do not need Herdr. Behind other apps they rest, only files still need the way.
        let isFree = command.type == "term.close" || command.type == "web.open" || (command.type == "web.watch" && command.on == false)
            || (command.type == "inbox.refresh" && foreground)
            || (command.type.hasPrefix("web.") && foreground)
            || (command.type == "node.allow" && foreground && foregroundProbe == nil)
        let noticeQuery = command.type == "outcome" && command.nonces?.count == 1 && command.nonces?.first.map(noticeReady) == true
        if hasNotice, !foreground, !delivers, !noticeQuery { return false }
        guard noticeQuery || writable || (online && isFree) || delivers && Self.quiet.contains(command.type), socket?.offer(command) == true else { return false }
        if deadline != nil, !longProbe, foregroundProbe == nil, carries() || expectsLargeReply() { watchProbe() }
        if ping { probe() }
        return true
    }

    private func scheduleHeartbeat() {
        guard online, foreground || isKept else { return }
        heartbeat = clock.after(foreground ? Self.beat : Self.slowBeat) { [weak self] in
            self?.probe()
            self?.scheduleHeartbeat()
        }
    }

    private func probe() {
        guard online, foreground || isKept else { return }
        sequence += 1
        probes[sequence] = clock.now
        // More typing must never postpone the oldest unanswered ping.
        if deadline == nil { watchProbe() }
        socket?.write(PhoneMessage(type: "ping", t: sequence))
    }

    private func watchProbe() {
        // Uploads use their own stream and cannot hold up a handoff pong.
        longProbe = expectsLargeReply() || foregroundProbe == nil && carries()
        let timeout = foregroundProbe != nil ? (longProbe ? 15.0 : 2.5) : max(longProbe ? 15 : 3, Double(route.rtt) * 0.004)
        deadline = clock.after(timeout) { [weak self] in self?.failed(nil, issue: .timeout) }
    }

    private func clearProbes() {
        heartbeat = nil
        deadline = nil
        probes.removeAll()
        foregroundProbe = nil
    }

    /// The app is about to stop behind others. A line that nobody serves only costs time later.
    func part() {
        guard !foreground, !isComing else { return }
        if hasNotice { partAfterNotice = true; return }
        grace = nil
        resetRetry()
        detach()
    }

    private func detach() {
        handshake = nil
        clearProbes()
        route = .init(kind: .unknown, rtt: 0)
        let old = socket
        socket = nil
        online = false
        settled = 0
        old?.end()
        if old != nil { disconnected?() }
    }

    private func failed(_ status: Int?, issue: LinkIssue = .disconnected) {
        if online && foreground { interrupted?(issue) }
        let way: ConnectionWay = tunnelRoute == .external ? .external : .builtIn
        detach()
        // Older Macs also say 403 while the network is coming up. Try the same way once more.
        if !refused, status == 403, firstRefusal != way {
            firstRefusal = way
            guard foreground || isKept || isComing || hasNotice else { return }
            showConnecting()
            reconnect = clock.after(1.5) { [weak self] in self?.connect() }
            return
        }
        firstRefusal = nil
        // A quiet retry can change the way for next time, without forgetting the grant again.
        let switched = lost?(refused ? nil : status) == true
        if !refused, status == 403, !switched {
            refused = true
            changed?(.refused("这部设备未获授权，请在 Mac 上重新允许连接"))
        }
        if refused {
            show(nil)
            resetRetry()
            if foreground || isComing { reconnect = clock.after(60) { [weak self] in self?.connect() } }
            return
        }
        guard foreground || isKept || isComing || hasNotice else { return }
        showConnecting()
        let delays = [0.0, 0.5, 1, 2, 4, 8]
        var delay = retry < delays.count ? delays[retry] : 15 + jitter()
        if foreground, hasConnected, let since, clock.now.timeIntervalSince(since) < 60 { delay = min(3, delay) }
        // The Mac may sleep all night, and nobody is looking.
        if isKept, retry >= delays.count { delay = retry < delays.count + 5 ? 60 : 300 }
        retry += 1
        if delay == 0 { connect() }
        else { reconnect = clock.after(delay) { [weak self] in self?.connect() } }
    }
}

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

    func start(_ changed: @escaping @MainActor () -> Void) {
        stop()
        let next = NWPathMonitor()
        monitor = next
        next.pathUpdateHandler = { [weak self, weak next] path in
            Task { @MainActor in
                guard let self, let next, self.monitor === next else { return }
                defer { self.previous = path }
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

@MainActor @Observable final class Connection {
    private let clock: LinkClock
    private let path: LinkPath
    private let jitter: () -> Double
    private var create: (() -> LiveSocket?)?
    private var socket: LiveSocket?
    private var foreground = true
    private var online = false
    // The worker can keep the socket healthy while it cannot reach Herdr.
    // Neither welcome nor pong confirms the contents of the inbox.
    private var herdrStaleSince: Date?
    private var refused = false
    private var retry = 0
    private var since: Date?
    private var reconnect: LinkTimer?
    private var waiting: LinkTimer?
    private var grace: LinkTimer?
    private var handshake: LinkTimer?
    private var heartbeat: LinkTimer?
    private var deadline: LinkTimer?
    private var probes: [Int64: Date] = [:]
    private var sequence: Int64 = 0
    private var foregroundProbe: Int64?
    private var route = AppStore.Route(kind: .unknown, rtt: 0)
    /// Files are on their way. They make every answer late, and a message that
    /// waits for them still goes out when the phone was locked right after it.
    var carries: () -> Bool = { false }

    var pathChanged: (() -> Void)?
    var handshakeLimit: () -> TimeInterval = { 12 }
    /// Called only after detaching the previous transport. True consumes a refusal
    /// when a different, authorized transport can be tried.
    var lost: ((Int?) -> Bool)?
    var tunnelRoute: TunnelRoute? { socket?.tunnelRoute }
    var hello: () -> FeedRequest? = { nil }
    var changed: ((AppStore.Link) -> Void)?
    var established: (() -> Void)?
    var connected: (() -> Void)?
    var disconnected: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var waitingForHerdr: Bool { online && herdrStaleSince != nil }
    var writable: Bool { online && herdrStaleSince == nil && (foreground || carries()) && foregroundProbe == nil }

    init(clock: LinkClock, path: LinkPath, jitter: @escaping () -> Double) {
        self.clock = clock
        self.path = path
        self.jitter = jitter
    }

    func start(monitor: Bool, create: @escaping () -> LiveSocket?) {
        stop()
        self.create = create
        if monitor { path.start { [weak self] in self?.pathChanged?(); self?.restart() } }
        restart()
    }

    func stop() {
        path.stop()
        create = nil
        refused = false
        herdrStaleSince = nil
        route = .init(kind: .unknown, rtt: 0)
        grace = nil
        resetRetry()
        detach()
        changed?(.none)
    }

    private func resetRetry() {
        retry = 0
        reconnect = nil
        waiting = nil
        since = nil
    }

    func restart() {
        guard !refused, create != nil else { return }
        resetRetry()
        detach()
        connect()
    }

    func scene(_ phase: ScenePhase) {
        switch phase {
        case .background:
            foreground = false
            resetRetry()
            clearProbes()
            grace = clock.after(carries() ? 25 : 3) { [weak self] in self?.detach() }
        case .active:
            let returning = !foreground
            foreground = true
            grace = nil
            guard returning, !refused, create != nil else { return }
            resetRetry()
            if online {
                probe(foregroundCheck: true)
                scheduleHeartbeat()
            } else {
                restart()
            }
        default: break
        }
    }

    private func showConnecting() {
        guard since == nil else { return }
        let start = clock.now
        since = start
        changed?(.connecting)
        waiting = clock.after(2) { [weak self] in
            guard let self, self.since == start, !self.online else { return }
            self.changed?(.waiting(since: start))
        }
    }

    private func connect() {
        guard foreground, !refused, let create, socket == nil else { return }
        showConnecting()
        let candidate = create()
        handshake = clock.after(handshakeLimit()) { [weak self] in self?.failed(nil) }
        // Waiting for the node (or a usable external tunnel) costs part of the
        // same handshake budget. A missing dialer never selects a default route.
        guard let channel = candidate else { return }
        socket = channel
        channel.opened = { [weak self, weak channel] in
            guard let self, let channel, self.socket === channel else { return }
            channel.write(PhoneMessage(type: "hello", client: "ios-2", open: self.hello()))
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
        switch event.type {
        case "welcome", "inbox":
            let wasStale = herdrStaleSince != nil
            if event.type == "inbox" {
                if event.stale == true {
                    if !wasStale { herdrStaleSince = clock.now }
                } else {
                    guard event.sessions != nil, event.usage != nil else { return }
                    herdrStaleSince = nil
                }
                route.kind = .init(rawValue: event.route ?? "") ?? .unknown
                if let rtt = event.rtt, rtt > 0 { route.rtt = min(rtt, 60_000) }
            }
            let first = !online
            online = true
            if first { established?() }
            handshake = nil
            resetRetry()
            if let start = herdrStaleSince { changed?(.waiting(since: start)) }
            else { changed?(.online(route)) }
            received?(event)
            if first { scheduleHeartbeat() }
            if (first || wasStale) && writable { connected?() }
        case "pong":
            guard let t = event.t, let start = probes[t] else { return }
            let rtt = clock.now.timeIntervalSince(start) * 1000
            route.rtt = Int(max(1, min(rtt.rounded(), 60_000)))
            probes.removeAll()
            deadline = nil
            if !waitingForHerdr { changed?(.online(route)) }
            if foregroundProbe != nil {
                foregroundProbe = nil
                if writable { connected?() }
            }
        default: received?(event)
        }
    }

    @discardableResult func send(_ command: PhoneMessage, ping: Bool = false) -> Bool {
        // Pages of the Mac do not need Herdr.
        let isFree = command.type == "term.close" || command.type.hasPrefix("web.")
            || (command.type == "node.allow" && foreground && foregroundProbe == nil)
        guard writable || (online && isFree), socket?.offer(command) == true else { return false }
        if ping { probe() }
        return true
    }

    private func scheduleHeartbeat() {
        guard online, foreground else { return }
        heartbeat = clock.after(10) { [weak self] in
            self?.probe()
            self?.scheduleHeartbeat()
        }
    }

    private func probe(foregroundCheck: Bool = false) {
        guard online, foreground else { return }
        sequence += 1
        probes[sequence] = clock.now
        if foregroundCheck { foregroundProbe = sequence }
        // More typing must never postpone the oldest unanswered ping.
        if deadline == nil {
            let timeout = foregroundCheck ? 2.5 : max(carries() ? 15 : 3, Double(route.rtt) * 0.004)
            deadline = clock.after(timeout) { [weak self] in self?.failed(nil) }
        }
        socket?.write(PhoneMessage(type: "ping", t: sequence))
    }

    private func clearProbes() {
        heartbeat = nil
        deadline = nil
        probes.removeAll()
        foregroundProbe = nil
    }

    private func detach() {
        handshake = nil
        clearProbes()
        let old = socket
        socket = nil
        online = false
        old?.end()
        if old != nil { disconnected?() }
    }

    private func failed(_ status: Int?) {
        detach()
        let switched = lost?(status) == true
        if status == 403 && !switched {
            resetRetry()
            refused = true
            changed?(.refused("这部设备未获授权，请在 Mac 上重新允许连接"))
            return
        }
        guard foreground, !refused else { return }
        showConnecting()
        let delays = [0.0, 0.5, 1, 2, 4, 8]
        let delay = retry < delays.count ? delays[retry] : 15 + jitter()
        retry += 1
        if delay == 0 { connect() }
        else { reconnect = clock.after(delay) { [weak self] in self?.connect() } }
    }
}

import Foundation

/// One node of the phone, and a seat at it for every Mac. It runs as long as anybody sits
/// there. Signing out counts for all of them, and only a new login brings it back.
@MainActor final class NodeHub {
    private typealias Reply = @MainActor (NodeSnapshot) -> Void

    @MainActor private final class Seat: @preconcurrency NodeDriver {
        let id = UUID()
        let hub: NodeHub
        var available: Bool { hub.driver.available }

        init(_ hub: NodeHub) { self.hub = hub }
        deinit { Task { @MainActor [hub, id] in hub.release(id) } }

        func request(_ action: NodeAction, reply: @escaping Reply) {
            hub.request(action, from: id, reply: reply)
        }
    }

    private struct Request {
        let id = UUID()
        let seat: UUID
        let action: NodeAction
        var reply: Reply?
    }

    private enum State { case stopped, live, signedOut }
    private let driver: NodeDriver
    private var state = State.stopped
    private var users = Set<UUID>()
    private var current: Request?
    private var waiting: [Request] = []

    init(_ driver: NodeDriver) { self.driver = driver }
    func seat() -> NodeDriver { Seat(self) }

    private func request(_ action: NodeAction, from seat: UUID, reply: @escaping Reply) {
        switch action {
        case .stop:
            release(seat)
            reply(NodeSnapshot(state: "signedOut"))
        case .signOut:
            let old = [current].compactMap { $0 } + waiting
            current = nil
            waiting.removeAll()
            users.removeAll()
            state = .signedOut
            driver.request(.signOut) { reply(NodeSnapshot(state: $0.state)) }
            // Other owners may already be waiting for a poll or login.
            for request in old { request.reply?(NodeSnapshot(state: "signedOut")) }
        default:
            users.insert(seat)
            waiting.append(Request(seat: seat, action: action, reply: reply))
            sendNext()
        }
    }

    private func release(_ seat: UUID) {
        guard users.remove(seat) != nil else { return }
        waiting.removeAll { $0.seat == seat }
        if current?.seat == seat { current?.reply = nil }
        guard users.isEmpty else { return }
        current = nil
        if state != .signedOut { state = .stopped }
        // Even a failed interactive login can hold a native owner. NativeNode
        // orders the stop before any new start, whatever the reply time.
        driver.request(.stop) { _ in }
    }

    private func sendNext() {
        guard current == nil, !waiting.isEmpty else { return }
        let request = waiting.removeFirst()
        var action = request.action
        if state == .signedOut && action != .login {
            request.reply?(NodeSnapshot(state: "signedOut"))
            sendNext()
            return
        }
        // A failed poll tears down the native owner, even for already queued peers.
        if state == .stopped && (action == .status || action == .path) { action = .start }
        current = request
        driver.request(action) { [weak self, id = request.id] value in
            guard let self, let finished = self.current, finished.id == id else { return }
            self.current = nil
            if value.state != "failed", value.owner != nil { self.state = .live }
            else if self.state != .signedOut { self.state = .stopped }
            finished.reply?(value)
            self.sendNext()
        }
    }
}

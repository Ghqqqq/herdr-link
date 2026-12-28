import Foundation

/// Two Macs may call two sessions the same. Behind this connection every session of one Mac
/// carries the prefix of that Mac, on the phone and nowhere else: what goes out loses it again.
@MainActor final class ScopedSocket: LiveSocket {
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    private let line: LiveSocket
    private let scope: String

    init(_ line: LiveSocket, scope: String) {
        self.line = line
        self.scope = scope
    }

    var tunnelRoute: TunnelRoute { line.tunnelRoute }

    func start() {
        line.opened = { [weak self] in self?.opened?() }
        line.received = { [weak self] message in
            guard let self else { return }
            self.received?(message.scoped(self.scope))
        }
        line.closed = { [weak self] status in self?.closed?(status) }
        line.start()
    }

    func write(_ command: PhoneMessage) { line.write(command.plain(scope)) }
    func offer(_ command: PhoneMessage) -> Bool { line.offer(command.plain(scope)) }
    func end() { line.end() }
}

extension HostMessage {
    /// `id` is a session in every message but the answer to a picture.
    func scoped(_ scope: String) -> HostMessage {
        var message = self
        if type != "look.picture" { message.id = id.map { scope + $0 } }
        message.sessions = sessions?.map { card in
            var card = card
            card.id = scope + card.id
            return card
        }
        message.chats = chats?.map { chat in
            var chat = chat
            chat.open = chat.open.map { scope + $0 }
            return chat
        }
        return message
    }
}

extension PhoneMessage {
    func plain(_ scope: String) -> PhoneMessage {
        func cut(_ id: SessionID) -> SessionID { id.hasPrefix(scope) ? String(id.dropFirst(scope.count)) : id }
        var message = self
        if type != "look.picture" { message.id = id.map(cut) }
        message.ids = ids?.map(cut)
        message.ref = ref.map(cut)
        if let open { message.open = FeedRequest(id: cut(open.id), gen: open.gen, cursor: open.cursor, limit: open.limit) }
        return message
    }
}

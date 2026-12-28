import Foundation
#if canImport(HerdrNode)
import HerdrNode
#endif

enum TunnelRoute: Equatable, Sendable {
    case external
    case builtIn(owner: UInt64, session: UInt64)
}

/// One reservation per socket, even during the handshake. HLClose also wakes
/// both blocking lanes. A stale reservation can never address a later socket.
final class NodeChannel: @unchecked Sendable {
    let id: UInt64
    private let lock = NSLock()
    private var closed = false

    init(owner: UInt64, parent: UInt64) {
        #if canImport(HerdrNode)
        id = HLReserve(owner, parent)
        #else
        id = 0
        #endif
    }

    func open(_ host: String, port: UInt16) -> Int {
        #if canImport(HerdrNode)
        guard id != 0 else { return -1 }
        return host.withCString { Int(HLOpen(id, UnsafeMutablePointer(mutating: $0), port)) }
        #else
        return -1
        #endif
    }

    func read(_ capacity: Int) -> Data? {
        #if canImport(HerdrNode)
        guard id != 0, (1...2097152).contains(capacity) else { return nil }
        var data = Data(count: capacity)
        let n = data.withUnsafeMutableBytes { HLRead(id, $0.baseAddress, Int32(capacity)) }
        guard n >= 0 else { return nil }
        data.count = Int(n)
        return data
        #else
        return nil
        #endif
    }

    func write(_ data: Data, fin: Bool) -> Bool {
        #if canImport(HerdrNode)
        guard id != 0, data.count <= 128 * 1024 + 128 else { return false }
        return data.withUnsafeBytes {
            HLWrite(id, UnsafeMutableRawPointer(mutating: $0.baseAddress), Int32($0.count), fin ? 1 : 0) == 0
        }
        #else
        return false
        #endif
    }

    func close() {
        #if canImport(HerdrNode)
        lock.withLock {
            guard !closed, id != 0 else { return }
            closed = true
            HLClose(id)
        }
        #endif
    }
    deinit { close() }
}

@MainActor final class EmbeddedSocket: LiveSocket {
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    private let host: String
    private let owner: UInt64
    private let channel: NodeChannel
    private let reader = DispatchQueue(label: "HerdrLink.node.reader", qos: .userInitiated)
    private let writer = DispatchQueue(label: "HerdrLink.node.writer", qos: .userInitiated)
    private var ended = false
    private var queued = 0
    private var bytes = 0
    var tunnelRoute: TunnelRoute { .builtIn(owner: owner, session: channel.id) }

    init(_ mac: PrivateMac, owner: UInt64) {
        self.owner = owner
        host = mac.address
        channel = NodeChannel(owner: owner, parent: 0)
    }

    func start() {
        reader.async { [weak self, channel, host] in
            let result = channel.open(host, port: 80)
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.ended else { return }
                guard result == 0 else { self.closed?(result > 0 ? result : nil); return }
                self.opened?()
                self.next()
            }
        }
    }

    // At most one undecoded frame and one main-actor delivery.
    private func next() {
        guard !ended else { return }
        reader.async { [weak self, channel] in
            let frame = channel.read(2 * 1024 * 1024)
            let received = frame != nil
            let message = frame.flatMap { HostMessage.decode(String(decoding: $0, as: UTF8.self)) }
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.ended else { return }
                guard received else { self.closed?(nil); return }
                if let message { self.received?(message) }
                self.next()
            }
        }
    }

    func write(_ command: PhoneMessage) { _ = offer(command) }
    func offer(_ command: PhoneMessage) -> Bool {
        guard !ended, queued < 128, let text = command.encoded(), bytes + text.utf8.count <= 2 * 1024 * 1024 else {
            closed?(nil)
            return false
        }
        let data = Data(text.utf8)
        queued += 1
        bytes += data.count
        writer.async { [weak self, channel] in
            let ok = channel.write(data, fin: false)
            if !ok { channel.close() }
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.ended else { return }
                self.queued -= 1
                self.bytes -= data.count
                if !ok { self.closed?(nil) }
            }
        }
        return true
    }

    func end() {
        ended = true
        opened = nil
        received = nil
        closed = nil
        channel.close()
    }
    deinit { channel.close() }
}

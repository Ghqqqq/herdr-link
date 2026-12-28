import Foundation
import Network

/// One file on its way to the Mac, over the tunnel of docs/web.md. Everything runs on one queue.
final class FilePipe: @unchecked Sendable {
    private let queue = DispatchQueue(label: "HerdrLink.file", qos: .userInitiated)
    private let link: TunnelConnection
    private let file: FileHandle
    private let size: Int
    private var left: Int
    private var isOver = false
    /// Everything has left. Whether it has arrived is for the Mac to say, also when the connection ends now.
    private var isSaid = false
    private let moved: @MainActor (Double) -> Void
    private let failed: @MainActor () -> Void
    private static let piece = 64 * 1024

    /// nil: the file cannot be read. `moved` tells how much has left the phone. That it has arrived, the Mac says itself.
    init?(_ url: URL, size: Int, token: String, over lease: LocalTunnel.Lease, moved: @escaping @MainActor (Double) -> Void, failed: @escaping @MainActor () -> Void) {
        guard let file = try? FileHandle(forReadingFrom: url), lease.port >= 1024 else { return nil }
        self.file = file
        self.size = size
        self.moved = moved
        self.failed = failed
        left = size
        let options = NWProtocolTCP.Options()
        options.noDelay = true
        options.connectionTimeout = 10
        let parameters = NWParameters(tls: nil, tcp: options)
        parameters.preferNoProxies = true
        link = lease.dial(using: parameters)
        link.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed, .waiting: self?.fail()
            default: break
            }
        }
        queue.async { [weak self] in self?.begin(lease: lease, token: token) }
    }

    private func begin(lease: LocalTunnel.Lease, token: String) {
        guard !isOver else { return }
        link.start(queue: queue)
        write(Data("HL1 \(lease.ticket) put:\(token)\n".utf8), isLast: false)
        // `+`, and later the end of the connection. `-`: it does not take the file.
        link.receive(minimumIncompleteLength: 1, maximumLength: 1) { [weak self] data, _, _, _ in
            if data?.first != UInt8(ascii: "+") { self?.fail() }
        }
    }

    deinit { link.stateUpdateHandler = nil; link.cancel(); try? file.close() }

    func cancel() { queue.async { [self] in isOver = true; link.forceCancel() } }

    private func write(_ data: Data?, isLast: Bool) {
        // The end is a message of its own: together with bytes it was never seen to arrive.
        link.send(content: data, contentContext: isLast ? .finalMessage : .defaultMessage, isComplete: isLast, completion: .contentProcessed { [weak self] error in
            guard let self, !self.isOver else { return }
            if error != nil { self.fail() } else if isLast { self.isSaid = true } else { self.next() }
        })
    }

    private func next() {
        // This closes one direction, and so the Mac knows that it has everything.
        guard left > 0 else { return write(nil, isLast: true) }
        guard let data = try? file.read(upToCount: min(left, Self.piece)), !data.isEmpty else { return fail() }
        left -= data.count
        let part = Double(size - left) / Double(size)
        Task { @MainActor [moved] in moved(part) }
        write(data, isLast: false)
    }

    private func fail() {
        guard !isOver, !isSaid else { return }
        isOver = true
        link.forceCancel()
        Task { @MainActor [failed] in failed() }
    }
}

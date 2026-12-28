import Foundation
import Network

protocol TunnelConnection: AnyObject, Sendable {
    var state: NWConnection.State { get }
    var stateUpdateHandler: (@Sendable (NWConnection.State) -> Void)? { get set }
    func start(queue: DispatchQueue)
    func send(content: Data?, contentContext: NWConnection.ContentContext, isComplete: Bool, completion: NWConnection.SendCompletion)
    func receive(minimumIncompleteLength: Int, maximumLength: Int, completion: @escaping @Sendable (Data?, NWConnection.ContentContext?, Bool, NWError?) -> Void)
    func cancel()
    func forceCancel()
}

extension NWConnection: TunnelConnection {}

extension LocalTunnel.Lease {
    func dial(using parameters: NWParameters) -> TunnelConnection {
        switch route {
        case .external:
            return NWConnection(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port) ?? .any, using: parameters)
        case .builtIn(let owner, let session):
            return NodeStream(host: host, port: port, owner: owner, parent: session)
        }
    }
}

/// Its client owns one serial callback queue. The two blocking directions
/// must run independently so a waiting read never prevents a write or FIN.
private final class NodeStream: TunnelConnection, @unchecked Sendable {
    private let host: String
    private let port: UInt16
    private let channel: NodeChannel
    private let readLane = DispatchQueue(label: "HerdrLink.node.in", qos: .userInitiated)
    private let writeLane = DispatchQueue(label: "HerdrLink.node.out", qos: .userInitiated)
    private var queue: DispatchQueue!
    private var started: [() -> Void] = []
    private var reading = false
    private var writes = 0
    private let failure = NWError.posix(.ECONNRESET)
    var stateUpdateHandler: (@Sendable (NWConnection.State) -> Void)?
    private(set) var state: NWConnection.State = .setup {
        didSet { stateUpdateHandler?(state) }
    }

    init(host: String, port: UInt16, owner: UInt64, parent: UInt64) {
        self.host = host
        self.port = port
        channel = NodeChannel(owner: parent == 0 ? 0 : owner, parent: parent)
    }

    func start(queue: DispatchQueue) {
        self.queue = queue
        state = .preparing
        writeLane.async { [weak self, channel, host, port] in
            let ok = channel.open(host, port: port) == 0
            queue.async { [weak self] in
                guard let self, self.state == .preparing else { return }
                let pending = self.started
                self.started = []
                self.state = ok ? .ready : .failed(self.failure)
                if ok { pending.forEach { $0() } } else { self.channel.close() }
            }
        }
    }

    private func whenReady(_ run: @escaping () -> Void) {
        switch state {
        case .preparing: started.append(run)
        case .ready: run()
        default: break
        }
    }

    func send(content: Data?, contentContext: NWConnection.ContentContext, isComplete: Bool, completion: NWConnection.SendCompletion) {
        // At most the HL1 line and the first late browser write can overlap.
        guard case .contentProcessed(let done) = completion else { return }
        guard writes < 2, state == .preparing || state == .ready else { done(failure); return }
        writes += 1
        let fin = isComplete && contentContext.isFinal
        whenReady { [weak self] in
            guard let self else { return }
            self.writeLane.async { [weak self, channel = self.channel, queue = self.queue!] in
                let ok = channel.write(content ?? Data(), fin: fin)
                queue.async { [weak self] in
                    guard let self, self.state == .ready else { return }
                    self.writes -= 1
                    done(ok ? nil : self.failure)
                }
            }
        }
    }

    func receive(minimumIncompleteLength: Int, maximumLength: Int,
                 completion: @escaping @Sendable (Data?, NWConnection.ContentContext?, Bool, NWError?) -> Void) {
        guard !reading, state == .preparing || state == .ready else { completion(nil, nil, false, failure); return }
        reading = true
        whenReady { [weak self] in
            guard let self else { return }
            self.readLane.async { [weak self, channel = self.channel, queue = self.queue!] in
                let data = channel.read(maximumLength)
                queue.async { [weak self] in
                    guard let self, self.state == .ready else { return }
                    self.reading = false
                    completion(data, nil, data?.isEmpty == true, data == nil ? self.failure : nil)
                }
            }
        }
    }

    func cancel() {
        stateUpdateHandler = nil
        started = []
        state = .cancelled
        channel.close()
    }
    func forceCancel() { cancel() }
    deinit { channel.close() }
}

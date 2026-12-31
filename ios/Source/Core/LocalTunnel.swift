import Foundation
import Network

/// Stands in for the Mac on this phone. Whatever the web view sends to
/// `localhost:<port>` goes byte for byte through the private network to the same
/// port of the Mac, see docs/web.md. Everything runs on one queue.
final class LocalTunnel: @unchecked Sendable {
    /// Where the Mac takes connections, and the word that it asks for.
    struct Lease: Equatable, Sendable {
        var host: String
        var port: UInt16
        var ticket: String
        var route: TunnelRoute = .external
    }

    enum Goal: Hashable, Sendable {
        case port(UInt16)
        /// The files of one answer to `web.file`. Nil while a new token is on its way.
        case file(String?)
    }

    /// What became of the last connection to a port.
    enum Outcome: Sendable { case open, refused, unreachable }

    #if DEBUG && targetEnvironment(simulator)
    /// A simulator shares its loopback with the Mac. In tests the page therefore
    /// runs this many ports higher than its address says, so nothing gets there
    /// without this tunnel.
    nonisolated(unsafe) static var fixtureOffset = 0
    #endif

    static func remote(_ port: UInt16) -> UInt16 {
        #if DEBUG && targetEnvironment(simulator)
        return UInt16(clamping: Int(port) + fixtureOffset)
        #else
        return port
        #endif
    }

    /// The other way round, for the list of ports. Nil: not a port of the Mac that the phone may use.
    static func local(_ port: Int) -> UInt16? {
        #if DEBUG && targetEnvironment(simulator)
        let port = port - fixtureOffset
        #endif
        return (1024...65535).contains(port) ? UInt16(port) : nil
    }

    private final class Door {
        var goal: Goal
        var listeners: [NWListener] = []
        var retry: DispatchWorkItem?
        /// How it went, once both addresses have answered.
        var isOpen: Bool?
        var waiting: [@Sendable (Bool) -> Void] = []
        /// Addresses that have not answered yet, and whether one of them said no.
        var missing = 0
        var hasFailed = false
        /// Gone from the list, but a connection still needs its target.
        var retiring = false
        init(_ goal: Goal) { self.goal = goal }
    }

    private final class Once { var isDone = false }

    private let queue = DispatchQueue(label: "HerdrLink.tunnel", qos: .userInitiated)
    private var lease: Lease?
    private var doors: [UInt16: Door] = [:]
    private var pipes: [ObjectIdentifier: Pipe] = [:]
    private struct Spare {
        var link: TunnelConnection
        var born = DispatchTime.now()
        /// The one that stands ready. The others belong to a page that is loading.
        var stands = false
    }
    private var spares: [Spare] = []
    private var isPaused = false
    /// Answers that wait until all ports are open, see `hold`.
    private var held: [() -> Void]?
    private var holds = 0
    /// One connection stands ready for the next tap, see `keepReady`.
    private var keeps = false
    /// The Mac waits sixty seconds for the first line.
    private let patience: Double

    init(patience: Double = 50) { self.patience = patience }

    private let lock = NSLock()
    private var outcomes: [UInt16: Outcome] = [:]
    private var count = 0

    /// From any thread. Nil: nothing has asked for this port yet.
    func outcome(_ port: UInt16) -> Outcome? { lock.withLock { outcomes[port] } }
    /// Connections that the Mac has taken, for tests.
    var served: Int { lock.withLock { count } }
    #if DEBUG
    private var starts = 0
    var listeners: (ports: Set<UInt16>, attempts: Int) { queue.sync { (Set(doors.keys), starts) } }
    func isListening(_ port: UInt16) -> Bool { queue.sync { doors[port]?.isOpen == true } }
    #endif

    // MARK: Control

    /// Connections that came before the lease go on now.
    func use(_ lease: Lease?) {
        queue.async { [self] in
            guard lease != self.lease else { return }
            for pipe in pipes.values where pipe.far != nil { end(pipe) }
            self.lease = lease
            dropSpares()
            guard lease != nil else { return }
            for pipe in pipes.values { advance(pipe) }
            tend()
        }
    }

    /// Opens a port on the phone. False: another app has it. The answer comes
    /// when connections are really taken, a few milliseconds later.
    @MainActor func open(_ port: UInt16, to goal: Goal? = nil) async -> Bool {
        await withCheckedContinuation { next in
            queue.async { [self] in open(port, goal) { next.resume(returning: $0) } }
        }
    }

    private func open(_ port: UInt16, _ goal: Goal?, then answer: @escaping @Sendable (Bool) -> Void) {
        let goal = goal ?? doors[port]?.goal ?? .port(Self.remote(port))
        let door = doors[port] ?? Door(goal)
        doors[port] = door
        door.retiring = false
        if door.goal != goal { aim(port, goal) }
        if door.isOpen == true || isPaused { answer(true); return }
        door.waiting.append(answer)
        if door.listeners.isEmpty { listen(door, port) }
    }

    /// A whole list goes on the queue at once, in order with pause and close.
    func follow(_ ports: Set<UInt16>, keeping needed: Set<UInt16>, ready: @escaping @MainActor @Sendable () -> Void) {
        queue.async { [self] in
            for (port, door) in doors {
                if case .file = door.goal { continue }
                door.retiring = !ports.contains(port) && !needed.contains(port)
                if door.retiring { retire(port) }
            }
            let group = DispatchGroup()
            for port in ports {
                group.enter()
                open(port, nil) { _ in group.leave() }
            }
            group.notify(queue: .main) { MainActor.assumeIsolated { ready() } }
        }
    }

    private func retire(_ port: UInt16) {
        guard let door = doors[port], door.retiring, !pipes.values.contains(where: { $0.port == port }) else { return }
        shut(door)
        doors[port] = nil
        lock.withLock { outcomes[port] = nil }
    }

    /// Another token for the same files. Connections that waited for it go on.
    func point(_ port: UInt16, to goal: Goal) {
        queue.async { [self] in
            // A late file answer cannot take over a server on the same port.
            guard case .file = doors[port]?.goal else { return }
            aim(port, goal)
        }
    }

    private func aim(_ port: UInt16, _ goal: Goal) {
        guard let door = doors[port] else { return }
        door.goal = goal
        for pipe in pipes.values where pipe.port == port { advance(pipe) }
    }

    /// Keeps one connection ready, so that the next request saves the round trip
    /// that setting one up takes. A new one takes its place when it is used, when
    /// it gets old and with every lease.
    func keepReady(_ on: Bool) {
        queue.async { [self] in
            guard keeps != on else { return }
            keeps = on
            if on { tend() } else { dropSpares() }
        }
    }

    /// Use the connection prepared before the tap, without replacing it.
    func fileOnly() {
        queue.async { [self] in
            keeps = false
            letGo()
            sweep()
            while spares.count > 1 { spares.removeLast().link.cancel() }
        }
    }

    private func tend() {
        sweep()
        guard keeps, !isPaused, let lease, !spares.contains(where: \.stands) else { return }
        // One that a page did not need is as good as a new one.
        if let last = spares.indices.last { spares[last].stands = true } else { spares.append(Spare(link: dial(lease), stands: true)) }
        queue.asyncAfter(deadline: .now() + patience + 0.05) { [weak self] in self?.tend() }
    }

    /// A page may ask for another port with its very first line. So nothing of it
    /// goes to the browser before the ports of the Mac are open on the phone, but
    /// never longer than this. The requests themselves are on their way meanwhile.
    func hold(atMost seconds: Double = 0.6) {
        queue.async { [self] in
            holds += 1
            let number = holds
            if held == nil { held = [] }
            queue.asyncAfter(deadline: .now() + seconds) { [weak self] in
                guard let self, self.holds == number else { return }
                self.letGo()
            }
        }
    }

    func release() { queue.async { [self] in letGo() } }

    private func letGo() {
        let waiting = held ?? []
        held = nil
        waiting.forEach { $0() }
    }

    /// Connections that a page will need in a moment, for everything that it
    /// loads at the same time. What is left after four seconds is let go.
    func warm(_ wanted: Int = 6) {
        queue.async { [self] in
            guard !isPaused, let lease else { return }
            sweep()
            while spares.count < wanted { spares.append(Spare(link: dial(lease))) }
            queue.asyncAfter(deadline: .now() + 4.1) { [weak self] in self?.tend() }
        }
    }

    /// The app is in the background: nobody else on the phone may use the ports.
    func pause() {
        queue.async { [self] in
            isPaused = true
            for door in doors.values { shut(door) }
            for pipe in pipes.values { end(pipe) }
            dropSpares()
        }
    }

    /// The same ports again, before the page asks for them.
    func resume() {
        queue.async { [self] in
            guard isPaused else { return }
            isPaused = false
            for (port, door) in doors { listen(door, port) }
            tend()
        }
    }

    /// The page has gone. The connection that stands ready stays for the next tap.
    func close() {
        queue.async { [self] in
            for door in doors.values { shut(door) }
            for pipe in pipes.values { end(pipe) }
            doors.removeAll()
            lock.withLock { outcomes.removeAll() }
            held = nil
            tend()
        }
    }

    // MARK: On the phone

    private static let loopbacks: [NWEndpoint.Host] = [.ipv4(.loopback), .ipv6(.loopback)]

    /// Both addresses, because `localhost` means both. When another app holds
    /// one of them, the page could end up there, so then none is used.
    private func listen(_ door: Door, _ port: UInt16, retry: Bool = true) {
        guard door.listeners.isEmpty, door.retry == nil, let number = NWEndpoint.Port(rawValue: port) else { return }
        door.isOpen = nil
        door.missing = Self.loopbacks.count
        door.hasFailed = false
        // After a quick return our own cancelled listeners can still hold the port.
        if Self.loopbacks.contains(where: { Self.isTaken($0, port) }) {
            guard retry else { door.missing = 1; answered(door, false); return }
            let work = DispatchWorkItem { [weak self, weak door] in
                guard let self, let door else { return }
                door.retry = nil
                self.listen(door, port, retry: false)
            }
            door.retry = work
            queue.asyncAfter(deadline: .now() + 0.05, execute: work)
            return
        }
        for host in Self.loopbacks {
            let parameters = Self.parameters()
            parameters.requiredLocalEndpoint = .hostPort(host: host, port: number)
            // Connections of the last visit may still be closing.
            parameters.allowLocalEndpointReuse = true
            guard let listener = try? NWListener(using: parameters) else { answered(door, false); continue }
            door.listeners.append(listener)
            let once = Once()
            listener.stateUpdateHandler = { [weak self, weak listener, weak door] state in
                guard let self, let door, let listener, door.listeners.contains(where: { $0 === listener }) else { return }
                let isFirst = !once.isDone
                switch state {
                case .ready:
                    once.isDone = true
                    if isFirst { self.answered(door, true) }
                case .failed, .cancelled:
                    once.isDone = true
                    if isFirst { self.answered(door, false); return }
                    // The system took it away. Open it again.
                    guard case .failed = state else { return }
                    self.shut(door)
                    if !self.isPaused { self.listen(door, port) }
                default: break
                }
            }
            listener.newConnectionHandler = { [weak self, weak listener, weak door] link in
                guard let self, let door, let listener, door.listeners.contains(where: { $0 === listener }) else { link.cancel(); return }
                self.accept(link, port)
            }
            #if DEBUG
            starts += 1
            #endif
            listener.start(queue: queue)
        }
    }

    private func answered(_ door: Door, _ isReady: Bool) {
        door.missing -= 1
        if !isReady { door.hasFailed = true }
        guard door.missing == 0 else { return }
        if door.hasFailed {
            let old = door.listeners
            door.listeners = []
            old.forEach { $0.cancel() }
        }
        door.isOpen = !door.hasFailed
        let waiting = door.waiting
        door.waiting = []
        waiting.forEach { $0(!door.hasFailed) }
    }

    private func shut(_ door: Door) {
        door.retry?.cancel()
        door.retry = nil
        let old = door.listeners
        door.listeners = []
        door.isOpen = nil
        old.forEach { $0.cancel() }
        let waiting = door.waiting
        door.waiting = []
        waiting.forEach { $0(false) }
    }

    /// `allowLocalEndpointReuse` would also share a port that another app is
    /// using. A plain socket tells whether there is one.
    private static func isTaken(_ host: NWEndpoint.Host, _ port: UInt16) -> Bool {
        let isOld: Bool
        if case .ipv4 = host { isOld = true } else { isOld = false }
        let probe = socket(isOld ? AF_INET : AF_INET6, SOCK_STREAM, 0)
        guard probe >= 0 else { return false }
        defer { Darwin.close(probe) }
        var on: Int32 = 1
        setsockopt(probe, SOL_SOCKET, SO_REUSEADDR, &on, socklen_t(MemoryLayout<Int32>.size))
        let result: Int32
        if isOld {
            var address = sockaddr_in()
            address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            address.sin_family = sa_family_t(AF_INET)
            address.sin_port = port.bigEndian
            address.sin_addr.s_addr = INADDR_LOOPBACK.bigEndian
            result = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(probe, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        } else {
            var address = sockaddr_in6()
            address.sin6_len = UInt8(MemoryLayout<sockaddr_in6>.size)
            address.sin6_family = sa_family_t(AF_INET6)
            address.sin6_port = port.bigEndian
            address.sin6_addr = in6addr_loopback
            result = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(probe, $0, socklen_t(MemoryLayout<sockaddr_in6>.size)) } }
        }
        return result != 0 && errno == EADDRINUSE
    }

    private static func parameters() -> NWParameters {
        let options = NWProtocolTCP.Options()
        options.noDelay = true
        options.connectionTimeout = 10
        let parameters = NWParameters(tls: nil, tcp: options)
        parameters.preferNoProxies = true
        return parameters
    }

    // MARK: To the Mac

    private func dial(_ lease: Lease) -> TunnelConnection {
        let link = lease.dial(using: Self.parameters())
        link.start(queue: queue)
        return link
    }

    private func dropSpares() {
        spares.forEach { $0.link.cancel() }
        spares = []
    }

    private func sweep() {
        let now = DispatchTime.now()
        spares.removeAll { spare in
            var isUsable = spare.born + (spare.stands ? patience : 4) > now
            switch spare.link.state {
            case .failed, .cancelled, .waiting: isUsable = false
            default: break
            }
            if !isUsable { spare.link.cancel() }
            return !isUsable
        }
    }

    /// Whichever has its handshake behind it comes first.
    private func take(_ lease: Lease) -> (link: TunnelConnection, isSpare: Bool) {
        sweep()
        defer { if keeps { queue.async { [weak self] in self?.tend() } } }
        guard !spares.isEmpty else { return (dial(lease), false) }
        let index = spares.firstIndex { $0.link.state == .ready } ?? 0
        return (spares.remove(at: index).link, true)
    }

    private func note(_ port: UInt16, _ outcome: Outcome) {
        lock.withLock {
            outcomes[port] = outcome
            if outcome == .open { count += 1 }
        }
    }

    // MARK: One connection

    private final class Pipe {
        let port: UInt16
        let near: TunnelConnection
        var far: TunnelConnection?
        /// What the browser said before the Mac was asked.
        var head: Data?
        /// The browser has nothing more to say.
        var isNearDone = false
        var isFarDone = false
        var isLate = false
        /// It goes over a connection that stood ready, and nothing has come back.
        var isUnproven = false
        /// The browser is being read beyond its first piece.
        var isReading = false
        init(_ port: UInt16, _ near: NWConnection) { self.port = port; self.near = near }
    }

    /// One piece on its way. The next one is only read when it has left, so a
    /// slow side slows the other one down and nothing piles up.
    private static let piece = 128 * 1024

    private func accept(_ near: NWConnection, _ port: UInt16) {
        guard doors[port] != nil, !isPaused else { near.cancel(); return }
        let pipe = Pipe(port, near)
        pipes[ObjectIdentifier(pipe)] = pipe
        near.stateUpdateHandler = { [weak self, weak pipe] state in
            guard case .failed = state, let self, let pipe else { return }
            self.end(pipe)
        }
        near.start(queue: queue)
        near.receive(minimumIncompleteLength: 1, maximumLength: Self.piece) { [weak self, weak pipe] data, _, isDone, error in
            guard let self, let pipe else { return }
            guard error == nil else { return self.end(pipe) }
            pipe.head = data ?? Data()
            pipe.isNearDone = isDone
            if pipe.far == nil { self.advance(pipe) } else { self.speak(pipe) }
        }
        // A browser may connect before it has something to say. The Mac wants its line soon.
        queue.asyncAfter(deadline: .now() + 0.15) { [weak self, weak pipe] in
            guard let self, let pipe, pipe.head == nil else { return }
            pipe.isLate = true
            self.advance(pipe)
        }
        queue.asyncAfter(deadline: .now() + 12) { [weak self, weak pipe] in
            guard let self, let pipe, pipe.far == nil else { return }
            self.note(port, .unreachable)
            self.end(pipe)
        }
    }

    /// Asks the Mac, as soon as there is a lease, a target and something to say.
    private func advance(_ pipe: Pipe) {
        guard pipe.far == nil, pipe.head != nil || pipe.isLate, let lease, let door = doors[pipe.port] else { return }
        let target: String
        switch door.goal {
        case .port(let port): target = String(port)
        case .file(let token):
            guard let token else { return }
            target = "file:" + token
        }
        let (far, isSpare) = take(lease)
        pipe.far = far
        pipe.isUnproven = isSpare
        far.stateUpdateHandler = { [weak self, weak pipe, weak far] state in
            guard let self, let pipe, let far, pipe.far === far else { return }
            switch state {
            case .failed, .waiting: self.lost(pipe)
            default: break
            }
        }
        if case .waiting = far.state { return lost(pipe) }
        var line = Data("HL1 \(lease.ticket) \(target)\n".utf8)
        let isWhole = pipe.head != nil
        line.append(pipe.head ?? Data())
        write(line, to: far, isLast: pipe.isNearDone, pipe) { [weak self, weak pipe] in
            guard let self, let pipe, isWhole, !pipe.isNearDone, !pipe.isReading else { return }
            pipe.isReading = true
            self.pump(pipe, outward: true)
        }
        far.receive(minimumIncompleteLength: 1, maximumLength: Self.piece) { [weak self, weak pipe] data, _, isDone, error in
            guard let self, let pipe, pipe.far === far else { return }
            guard error == nil, let data, let first = data.first else { return self.lost(pipe) }
            pipe.isUnproven = false
            guard first == UInt8(ascii: "+") else {
                self.note(pipe.port, .refused)
                return self.end(pipe)
            }
            self.note(pipe.port, .open)
            let answer = { [weak self, weak pipe] in
                guard let self, let pipe, self.pipes[ObjectIdentifier(pipe)] != nil else { return }
                self.pass(data.dropFirst(), isDone, pipe, outward: false)
            }
            if self.held == nil { answer() } else { self.held?.append(answer) }
        }
    }

    /// The first words of a browser that was slower than the line.
    private func speak(_ pipe: Pipe) {
        guard pipe.isLate, let head = pipe.head else { return }
        pipe.isReading = true
        pass(head, pipe.isNearDone, pipe, outward: true)
    }

    private func pump(_ pipe: Pipe, outward: Bool) {
        guard let source = outward ? pipe.near : pipe.far else { return }
        source.receive(minimumIncompleteLength: 1, maximumLength: Self.piece) { [weak self, weak pipe] data, _, isDone, error in
            guard let self, let pipe else { return }
            guard error == nil else { return self.end(pipe) }
            self.pass(data ?? Data(), isDone, pipe, outward: outward)
        }
    }

    private func pass(_ data: Data, _ isDone: Bool, _ pipe: Pipe, outward: Bool) {
        if isDone { if outward { pipe.isNearDone = true } else { pipe.isFarDone = true } }
        if outward { pipe.isUnproven = false }
        guard let sink = outward ? pipe.far : pipe.near else { return end(pipe) }
        guard !data.isEmpty || isDone else { return pump(pipe, outward: outward) }
        write(data, to: sink, isLast: isDone, pipe) { [weak self, weak pipe] in
            guard let self, let pipe else { return }
            if !isDone { self.pump(pipe, outward: outward) } else if pipe.isNearDone, pipe.isFarDone { self.end(pipe, softly: true) }
        }
    }

    /// `isLast` closes this direction only. The other one goes on.
    private func write(_ data: Data, to link: TunnelConnection, isLast: Bool, _ pipe: Pipe, then next: @escaping () -> Void) {
        link.send(content: data.isEmpty ? nil : data, contentContext: isLast ? .finalMessage : .defaultMessage, isComplete: isLast,
                  completion: .contentProcessed { [weak self, weak pipe] error in
            guard let self, let pipe, link === pipe.near || link === pipe.far else { return }
            if error == nil { next() } else if link === pipe.far { self.lost(pipe) } else { self.end(pipe) }
        })
    }

    private func lost(_ pipe: Pipe) {
        guard pipes[ObjectIdentifier(pipe)] != nil else { return }
        // The connection had died while it stood ready. Asking for a page once more
        // is harmless. Something that changes the Mac is never sent twice.
        if pipe.isUnproven, let head = pipe.head, head.starts(with: Data("GET ".utf8)) || head.starts(with: Data("HEAD ".utf8)), !pipe.isNearDone {
            pipe.far?.stateUpdateHandler = nil
            pipe.far?.forceCancel()
            pipe.far = nil
            dropSpares()
            return advance(pipe)
        }
        note(pipe.port, .unreachable)
        end(pipe)
    }

    /// `softly`: everything was said, and what is still on its way arrives.
    private func end(_ pipe: Pipe, softly: Bool = false) {
        guard pipes.removeValue(forKey: ObjectIdentifier(pipe)) != nil else { return }
        retire(pipe.port)
        for link in [pipe.near, pipe.far].compactMap({ $0 }) {
            link.stateUpdateHandler = nil
            if softly { link.cancel() } else { link.forceCancel() }
        }
    }
}

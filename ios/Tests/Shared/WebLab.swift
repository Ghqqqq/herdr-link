import CryptoKit
import Foundation
import Network
import Security

extension DispatchQueue {
    /// Exactly then. An ordinary timer may come late, and times are measured here.
    func exactly(at deadline: DispatchTime, _ work: @escaping () -> Void) {
        let timer = DispatchSource.makeTimerSource(flags: .strict, queue: self)
        timer.schedule(deadline: deadline, leeway: .nanoseconds(0))
        // It lives until it has fired.
        timer.setEventHandler { work(); timer.cancel() }
        timer.resume()
    }
}

/// The Mac's side of docs/web.md for tests: the tunnel, files, and small web
/// servers. Used by unit tests and by UI tests. A round trip can be set, and it
/// is also taken for setting up a connection, as in a real network.
final class WebLab: @unchecked Sendable {
    struct Request {
        var method = "GET"
        var path = "/"
        var headers: [String: String] = [:]
        var body = Data()
    }

    struct Response {
        var status = 200
        var headers: [String: String] = [:]
        var body = Data()
        /// When set, declare the full Content-Length then close after this many bytes.
        var truncate: Int? = nil
        static func html(_ text: String, status: Int = 200) -> Response { Response(status: status, headers: ["Content-Type": "text/html; charset=utf-8"], body: Data(text.utf8)) }
        static func text(_ text: String, _ kind: String = "text/plain", _ more: [String: String] = [:]) -> Response {
            Response(headers: ["Content-Type": kind].merging(more) { $1 }, body: Data(text.utf8))
        }
    }

    typealias Handler = (Request) -> Response

    let queue = DispatchQueue(label: "WebLab", qos: .userInteractive)
    private(set) var ticket = String(repeating: "a1b2c3", count: 8)
    /// Seconds for one round trip.
    var roundTrip = 0.0
    private(set) var tunnelPort: UInt16 = 0
    private var listeners: [UInt16: NWListener] = [:]
    private var links: [NWConnection] = []
    private var files: [String: Handler] = [:]
    /// Connections of the phone that have not said anything yet, and all that ever came.
    private var silent: [ObjectIdentifier: (link: NWConnection, opens: DispatchTime)] = [:]
    private var came = 0
    var idle: Int { queue.sync { silent.count } }
    /// A connection can be accepted while its simulated handshake is still on its way.
    func ready(for seconds: Double = 0) -> Int {
        queue.sync { silent.values.filter { $0.opens + seconds <= .now() }.count }
    }
    var accepted: Int { queue.sync { came } }
    /// How long each connection had been there when it said its first word.
    var ages: [Double] { queue.sync { spoken } }
    private var spoken: [Double] = []
    /// Ends the ones that wait, as a network does without telling.
    func cutIdle() { queue.sync { silent.values.forEach { $0.link.forceCancel() }; silent = [:] } }
    /// Targets that the phone asked for, in order.
    private var asked: [String] = []
    var targets: [String] { queue.sync { asked } }
    /// A file of the phone has come, or nil: it broke off.
    var put: (String, Data?) -> Void = { _, _ in }
    /// Seconds between two pieces of a file, and how many of the next ones break off in the middle.
    var putPace = 0.0, putBreaks = 0
    /// Bytes of a connection arrive in as many pieces as they were sent.
    init() throws { tunnelPort = try listen(0, using: Self.tcp()) { [weak self] in self?.tunnel($0) } }

    func stop() {
        queue.sync {
            listeners.values.forEach { $0.cancel() }
            links.forEach { $0.forceCancel() }
            listeners = [:]
            links = []
        }
    }

    /// Cuts what runs through the tunnel, as a lost lease does.
    func cut() { queue.sync { links.forEach { $0.forceCancel() }; links = [] } }

    /// Another lease. The old one and everything that ran over it is gone.
    func renew() -> String {
        queue.sync {
            links.forEach { $0.forceCancel() }
            links = []
            spoken = []
            ticket = (0..<24).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
            return ticket
        }
    }

    func close(_ port: UInt16) { queue.sync { listeners.removeValue(forKey: port)?.cancel() } }

    private static func tcp(tls: NWProtocolTLS.Options? = nil) -> NWParameters {
        let options = NWProtocolTCP.Options()
        options.noDelay = true
        let parameters = NWParameters(tls: tls, tcp: options)
        parameters.allowLocalEndpointReuse = true
        return parameters
    }

    private func listen(_ port: UInt16, using parameters: NWParameters, everywhere: Bool = false, _ accept: @escaping (NWConnection) -> Void) throws -> UInt16 {
        let number = port == 0 ? NWEndpoint.Port.any : NWEndpoint.Port(rawValue: port)!
        if !everywhere { parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: number) }
        let listener = everywhere ? try NWListener(using: parameters, on: number) : try NWListener(using: parameters)
        let ready = DispatchSemaphore(value: 0)
        listener.stateUpdateHandler = { state in
            switch state {
            case .ready, .failed, .waiting(.posix(.EADDRINUSE)): ready.signal()
            default: break
            }
        }
        listener.newConnectionHandler = { [weak self] link in
            guard let self else { return }
            self.links.append(link)
            link.start(queue: self.queue)
            accept(link)
        }
        listener.start(queue: queue)
        guard ready.wait(timeout: .now() + 5) == .success, case .ready = listener.state, let number = listener.port?.rawValue else {
            let state = listener.state
            listener.cancel()
            switch state {
            case .failed(let error), .waiting(let error): throw error
            default: throw URLError(.cannotConnectToHost)
            }
        }
        queue.sync { listeners[number] = listener }
        return number
    }

    // MARK: Tunnel

    private func tunnel(_ phone: NWConnection) {
        // Nothing can arrive before the handshake is over.
        let open = DispatchTime.now() + roundTrip, born = ContinuousClock.now
        silent[ObjectIdentifier(phone)] = (phone, open)
        came += 1
        phone.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isDone, error in
            self?.silent[ObjectIdentifier(phone)] = nil
            guard let self, error == nil, let data, let end = data.firstIndex(of: 10) else { phone.cancel(); return }
            self.spoken.append(born.duration(to: .now) / .seconds(1))
            let line = String(decoding: data[..<end], as: UTF8.self), rest = data[data.index(after: end)...]
            self.queue.exactly(at: max(.now(), open) + self.roundTrip / 2) { self.answer(phone, line, Data(rest), isDone) }
        }
    }

    private func answer(_ phone: NWConnection, _ line: String, _ rest: Data, _ isDone: Bool) {
        let parts = line.split(separator: " ").map(String.init)
        func refuse() { later { phone.send(content: Data("-".utf8), completion: .contentProcessed { _ in phone.cancel() }) } }
        guard parts.count == 3, parts[0] == "HL1", line.utf8.count < 128 else { return refuse() }
        // The real Mac has closed that door together with the lease.
        guard parts[1] == ticket else { return phone.forceCancel() }
        asked.append(parts[2])
        if parts[2].hasPrefix("put:") {
            phone.send(content: Data("+".utf8), completion: .idempotent)
            return take(phone, String(parts[2].dropFirst(4)), rest, isDone)
        }
        if parts[2].hasPrefix("file:") {
            guard let handler = files[String(parts[2].dropFirst(5))] else { return refuse() }
            later { phone.send(content: Data("+".utf8), completion: .idempotent) }
            Web(phone, handler, self, delay: roundTrip / 2).begin(rest, isDone)
            return
        }
        guard let port = NWEndpoint.Port(parts[2]) else { return refuse() }
        let page = NWConnection(host: "127.0.0.1", port: port, using: Self.tcp())
        links.append(page)
        var isAnswered = false
        page.stateUpdateHandler = { [weak self] state in
            guard let self, !isAnswered else { return }
            switch state {
            case .ready:
                isAnswered = true
                self.later { phone.send(content: Data("+".utf8), completion: .idempotent) }
                self.pass(rest, isDone, phone, page)
                self.pump(page, phone)
            case .waiting, .failed:
                isAnswered = true
                page.cancel()
                refuse()
            default: break
            }
        }
        page.start(queue: queue)
    }

    /// The phone closes its side when everything is said.
    private func take(_ phone: NWConnection, _ token: String, _ data: Data, _ isDone: Bool) {
        if putBreaks > 0, isDone || !data.isEmpty { putBreaks -= 1; phone.forceCancel(); return put(token, nil) }
        if isDone { phone.cancel(); return put(token, data) }
        phone.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] more, _, isDone, error in
            guard let self, error == nil else { self?.put(token, nil); return }
            let goOn = { self.take(phone, token, data + (more ?? Data()), isDone) }
            if self.putPace > 0 { self.queue.asyncAfter(deadline: .now() + self.putPace, execute: goOn) } else { goOn() }
        }
    }

    private func later(_ work: @escaping () -> Void) {
        if roundTrip > 0 { queue.exactly(at: .now() + roundTrip / 2, work) } else { work() }
    }

    /// With a delay the next piece is read at once, as on a long line. Without
    /// one it waits until the last has left, so that nothing piles up here.
    private func pump(_ from: NWConnection, _ to: NWConnection) {
        from.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [weak self] data, _, isDone, error in
            guard let self, error == nil else { from.forceCancel(); to.forceCancel(); return }
            guard self.roundTrip > 0 else { return self.pass(data ?? Data(), isDone, from, to) }
            self.later { self.pass(data ?? Data(), isDone, from, to, goesOn: false) }
            if !isDone { self.pump(from, to) }
        }
    }

    private func pass(_ data: Data, _ isDone: Bool, _ from: NWConnection, _ to: NWConnection, goesOn: Bool = true) {
        guard !data.isEmpty || isDone else { if goesOn { pump(from, to) }; return }
        to.send(content: data.isEmpty ? nil : data, contentContext: isDone ? .finalMessage : .defaultMessage, isComplete: isDone, completion: .contentProcessed { [weak self] error in
            if error != nil { from.forceCancel() } else if goesOn, !isDone { self?.pump(from, to) }
        })
    }

    // MARK: Pages

    /// `identity`: https with a certificate that nobody has signed.
    @discardableResult
    func serve(_ port: UInt16 = 0, identity: SecIdentity? = nil, everywhere: Bool = false, _ handler: @escaping Handler) throws -> UInt16 {
        var tls: NWProtocolTLS.Options?
        if let identity, let own = sec_identity_create(identity) {
            tls = NWProtocolTLS.Options()
            sec_protocol_options_set_local_identity(tls!.securityProtocolOptions, own)
        }
        return try listen(port, using: Self.tcp(tls: tls), everywhere: everywhere) { [weak self] link in
            guard let self else { return }
            Web(link, handler, self, delay: 0).begin(Data(), false)
        }
    }

    /// The files of one answer to `web.file`. Returns the token.
    func share(_ handler: @escaping Handler) -> String {
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        queue.sync { files[token] = handler }
        return token
    }

    func forgetFiles() { queue.sync { files = [:] } }

    /// HTTP/1.1 with connections that stay, and an echo for WebSockets.
    private final class Web {
        let link: NWConnection, handler: Handler, delay: Double
        weak var lab: WebLab?
        var data = Data()

        init(_ link: NWConnection, _ handler: @escaping Handler, _ lab: WebLab, delay: Double) {
            self.link = link
            self.handler = handler
            self.lab = lab
            self.delay = delay
        }

        func begin(_ first: Data, _ isDone: Bool) {
            data = first
            work(isDone)
        }

        private func read() {
            link.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [self] part, _, isDone, error in
                guard error == nil else { link.cancel(); return }
                later { [self] in
                    data.append(part ?? Data())
                    work(isDone)
                }
            }
        }

        private func later(_ work: @escaping () -> Void) {
            if delay > 0, let queue = lab?.queue { queue.exactly(at: .now() + delay, work) } else { work() }
        }

        private func write(_ data: Data, isLast: Bool = false) {
            later { [self] in link.send(content: data, contentContext: isLast ? .finalMessage : .defaultMessage, isComplete: isLast, completion: .idempotent) }
        }

        private func work(_ isDone: Bool) {
            while let end = data.range(of: Data("\r\n\r\n".utf8)) {
                let lines = String(decoding: data[..<end.lowerBound], as: UTF8.self).components(separatedBy: "\r\n")
                let words = lines[0].split(separator: " ").map(String.init)
                guard words.count == 3 else { link.cancel(); return }
                var request = Request(method: words[0], path: words[1])
                for line in lines.dropFirst() {
                    guard let colon = line.firstIndex(of: ":") else { continue }
                    request.headers[line[..<colon].lowercased()] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                }
                let length = request.headers["content-length"].flatMap(Int.init) ?? 0
                guard data.distance(from: end.upperBound, to: data.endIndex) >= length else { break }
                request.body = Data(data[end.upperBound...].prefix(length))
                data = Data(data[end.upperBound...].dropFirst(length))
                if let key = request.headers["sec-websocket-key"] { return upgrade(key) }
                let response = handler(request)
                var head = "HTTP/1.1 \(response.status) X\r\nContent-Length: \(response.body.count)\r\n"
                for (name, value) in response.headers { head += "\(name): \(value)\r\n" }
                if let cut = response.truncate, request.method != "HEAD" {
                    // A part arrives, and only then the line breaks. An end that is only announced never left this side.
                    write(Data((head + "\r\n").utf8) + response.body.prefix(cut))
                    lab?.queue.asyncAfter(deadline: .now() + 0.3) { [link] in link.cancel() }
                    return
                }
                write(Data((head + "\r\n").utf8) + (request.method == "HEAD" ? Data() : response.body))
            }
            if isDone { write(Data(), isLast: true) } else { read() }
        }

        private func upgrade(_ key: String) {
            let hash = Data(Insecure.SHA1.hash(data: Data((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").utf8))).base64EncodedString()
            write(Data("HTTP/1.1 101 X\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: \(hash)\r\n\r\n".utf8))
            echo()
        }

        /// Short texts only, which is all that the tests send.
        private func echo() {
            while data.count >= 6 {
                let bytes = [UInt8](data), size = Int(bytes[1] & 127)
                guard size < 126, bytes.count >= 6 + size else { break }
                let mask = bytes[2..<6].map { $0 }, text = (0..<size).map { bytes[6 + $0] ^ mask[$0 % 4] }
                data = Data(data.dropFirst(6 + size))
                if bytes[0] & 15 == 8 { link.cancel(); return }
                write(Data([0x81, UInt8(size)] + text))
            }
            link.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [self] part, _, isDone, error in
                guard error == nil, !isDone else { link.cancel(); return }
                later { [self] in data.append(part ?? Data()); echo() }
            }
        }
    }
}

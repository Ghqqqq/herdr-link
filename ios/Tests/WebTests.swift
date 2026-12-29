import Network
import SwiftUI
import XCTest
@testable import HerdrLink

final class PageAddressTests: XCTestCase {
    private func address(_ text: String, hosts: [String] = []) -> PageAddress? { URL(string: text).flatMap { PageAddress($0, hosts: hosts) } }

    func testAPageOfTheMacKeepsItsAddress() {
        for text in ["http://localhost:5173/app?x=1#top", "http://127.0.0.1:8000/", "http://[::1]:3000/a", "https://localhost:8443/", "http://shop.localhost:3000/"] {
            XCTAssertEqual(address(text), .local(URL(string: text)!), text)
        }
        XCTAssertEqual(address("http://0.0.0.0:3000/a?b#c"), .local(URL(string: "http://localhost:3000/a?b#c")!))
        XCTAssertEqual(address("http://192.168.1.5:3000/a", hosts: ["192.168.1.5"]), .local(URL(string: "http://localhost:3000/a")!))
        XCTAssertEqual(address("http://My-Mac.local:3000/", hosts: ["my-mac.local"]), .local(URL(string: "http://localhost:3000/")!))
        XCTAssertEqual(address("http://192.168.1.5:3000/a"), .web(URL(string: "http://192.168.1.5:3000/a")!))
        XCTAssertEqual(address("https://example.com/localhost:3000"), .web(URL(string: "https://example.com/localhost:3000")!))
        XCTAssertEqual(address("http://localhost.example.org:8080/"), .web(URL(string: "http://localhost.example.org:8080/")!))
        for text in ["mailto:a@b.c", "tel:123", "javascript:alert(1)", "about:blank", "ftp://example.com/a"] { XCTAssertNil(address(text), text) }
    }

    func testPortsThatThePhoneCanStandInFor() {
        XCTAssertEqual(address("http://localhost:5173")?.port, 5173)
        for text in ["http://localhost/", "http://localhost:80/", "http://localhost:1023/", "https://example.com:5173/"] { XCTAssertNil(address(text)?.port, text) }
    }

    func testTypedAddresses() {
        func typed(_ text: String) -> String? {
            switch PageAddress.typed(text, hosts: ["my-mac.local"]) {
            case .local(let url)?: return "local " + url.absoluteString
            case .web(let url)?: return "web " + url.absoluteString
            case .file(let file)?: return "file " + file.path
            case nil: return nil
            }
        }
        XCTAssertEqual(typed("5173"), "local http://localhost:5173/")
        XCTAssertEqual(typed(" localhost:3000/x "), "local http://localhost:3000/x")
        XCTAssertEqual(typed("127.0.0.1:8000"), "local http://127.0.0.1:8000")
        XCTAssertEqual(typed("my-mac.local:3000/x"), "local http://localhost:3000/x")
        XCTAssertEqual(typed("example.com"), "web https://example.com")
        XCTAssertEqual(typed("http://example.com/a"), "web http://example.com/a")
        XCTAssertEqual(typed("~/site/index.html"), "file ~/site/index.html")
        for text in ["", "hello", "two words", "javascript:alert(1)", "99999", "me@example.com", "/etc/hosts"] { XCTAssertNil(typed(text), text) }
    }

    func testLabels() {
        func label(_ text: String) -> String { PageAddress.label(URL(string: text)!) }
        XCTAssertEqual(label("http://localhost:5173/"), "localhost:5173")
        XCTAssertEqual(label("http://localhost:5173/%E9%A1%B5?x=1"), "localhost:5173/页")
        XCTAssertEqual(label("http://[::1]:3000/"), "[::1]:3000")
        XCTAssertEqual(label("https://www.example.com/a/b"), "example.com")
    }
}

final class MacFileTests: XCTestCase {
    func testPathsInLinks() {
        for (link, path, tail) in [("docs/a.html", "docs/a.html", ""), ("./a.htm", "./a.htm", ""), ("../a.svg", "../a.svg", ""), ("~/a/b.PDF", "~/a/b.PDF", ""),
                                   ("/Users/me/My%20Site/a.html", "/Users/me/My Site/a.html", ""), ("</Users/me/My Site/a.html>", "/Users/me/My Site/a.html", ""),
                                   ("a.html?x=1#top", "a.html", "?x=1#top"), ("file:///Users/me/a%20b.html#c", "file:///Users/me/a%20b.html", "#c"),
                                   (".lab/ui/index.html", ".lab/ui/index.html", ""), ("shot.png", "shot.png", "")] {
            let file = MacFile(link: link)
            XCTAssertEqual(file?.path, path, link)
            XCTAssertEqual(file?.tail, tail, link)
        }
        for link in ["", "a.txt", "index.html:42", "index.html#L42", "https://example.com/a.html", "javascript:a.html", "/a/b", ".html", "a/.html", "//host/a.html", "file://host/a.html", "a\\b.html", "docs/"] {
            XCTAssertNil(MacFile(link: link), link)
        }
        XCTAssertEqual(MacFile(link: "file:///Users/me/a%20b.html")?.name, "a b.html")
    }

    func testCodeThatIsExactlyAPath() {
        for code in ["index.html", "docs/index.html", "~/site/a.html", "/Users/me/My Site/index.html", "file:///Users/me/a.html", "./out/a.svg", ".lab/ui/index.html",
                     ".dev/index.html", ".app/a.html", "~/.cache/a.html", "report(1).pdf", "页面/首页.html"] {
            XCTAssertNotNil(MacFile(code: code), code)
        }
        for code in ["open index.html", "./build.sh index.html", "/usr/bin/open /a/b.html", "*.html", ".html", "a{b}.html", "cat a.html | less", "--out=a.html", "example.com/a.html",
                     "index.html:42", "$DIR/a.html", "a.html, b.html", "<a>.html", "text/html", "document.html()", "index.js", "GET /a.html", "/a/x -o b.html"] {
            XCTAssertNil(MacFile(code: code), code)
        }
    }

    func testItTravelsAsAnAddress() throws {
        for text in ["docs/a.html", "/Users/me/页面 (1)/a&b=c.html?x=1&y=%20#顶", "file:///a/b%20c.html"] {
            let file = try XCTUnwrap(MacFile(link: text)), url = try XCTUnwrap(file.url)
            XCTAssertEqual(MacFile(url: url), file, text)
            XCTAssertEqual(PageAddress(url), .file(file))
        }
    }
}

final class LinkTextTests: XCTestCase {
    private func links(_ source: String) -> [String] {
        MarkdownPages.blocks(source).flatMap { block -> [AttributedString] in
            switch block.kind {
            case .paragraph(let text), .heading(_, let text): return [text]
            case .list(let items): return items.map(\.text)
            case .table(let table): return table.rows.flatMap { $0 }
            default: return []
            }
        }.flatMap { text in text.runs.compactMap { run in run.link.map { "\(String(text[run.range].characters).replacingOccurrences(of: "\u{2060}", with: "")) -> \(MacFile(url: $0)?.path ?? $0.absoluteString)" } } }
    }

    func testFilesAndAddressesInALinkAndInCode() {
        XCTAssertEqual(links("看 [报告](docs/report.html)。"), ["报告 -> docs/report.html"])
        XCTAssertEqual(links("看 [报告](</Users/me/My Site/report.html>)。"), ["报告 -> /Users/me/My Site/report.html"])
        XCTAssertEqual(links("[a (1)](docs/%E9%A1%B5%201.html)"), ["a (1) -> docs/页 1.html"])
        XCTAssertEqual(links("![图](out/shot.png)"), ["图 -> out/shot.png"])
        XCTAssertEqual(links("写好了：`docs/index.html`"), ["docs/index.html -> docs/index.html"])
        XCTAssertEqual(links("`.lab/ui/index.html`"), [".lab/ui/index.html -> .lab/ui/index.html"])
        XCTAssertEqual(links("- `/Users/me/site/index.html`"), ["~/site/index.html -> /Users/me/site/index.html"])
        XCTAssertEqual(links("| 页面 |\n| --- |\n| `a.html` |"), ["a.html -> a.html"])
        XCTAssertEqual(links("在 `http://localhost:5173` 和 `localhost:3000/a`"), ["http://localhost:5173 -> http://localhost:5173", "localhost:3000/a -> http://localhost:3000/a"])
        XCTAssertEqual(links("file:///Users/me/a.html，看看"), ["file:///Users/me/a.html -> file:///Users/me/a.html"])
        XCTAssertEqual(links("[`a.html`](https://example.com/x)"), ["a.html -> https://example.com/x"])
        XCTAssertEqual(links("[`a.html`](docs/a.html) 和 `b.html`"), ["a.html -> docs/a.html", "b.html -> b.html"])
    }

    /// Prose, commands, places in the source and other files stay what they are.
    func testNothingElseBecomesALink() {
        for text in ["改了 index.html 和 docs/a.html。", "打开 ~/site/index.html 看看", "/Users/me/site/index.html", "运行 `open index.html`", "`npm run build`", "`*.html`", "`<a href=\"a.html\">`",
                     "[App.swift](/Users/me/App.swift:42)", "[index.html](/Users/me/index.html:42)", "`index.html:42`", "`text/html`", "[x](javascript:alert(1))", "[x](/etc/hosts)", "`src/app.js`",
                     "```\nindex.html\nhttp://localhost:3000\n```", "node.js 的 a.svg", "比例 16:9.png", "`example.com/a.html`"] {
            XCTAssertEqual(links(text), [], text)
        }
    }

    func testAddressesInPlainWords() {
        func found(_ text: String) -> [String] { LinkWords.text(text).runs.compactMap { $0.link?.absoluteString } }
        XCTAssertEqual(found("看 http://localhost:3000/apps?id=1，然后 localhost:4000."), ["http://localhost:3000/apps?id=1", "http://localhost:4000"])
        XCTAssertEqual(found("(https://example.com/a_(b))"), ["https://example.com/a_(b)"])
        XCTAssertEqual(found("index.html, a:b, 12:30, host:80"), [])
        XCTAssertEqual(String(LinkWords.text("在 /Users/me/a 里看 http://localhost:1234/ 吧", shown: PathWords.home).characters), "在 ~/a 里看 http://localhost:1234/ 吧")
    }

    func testAPlanStaysExact() {
        XCTAssertTrue(PlanPage.isExact("改 `docs/index.html`，看 `http://localhost:5173`。"))
    }

    func testLinksInTheTerminal() {
        func found(_ text: String) -> [String] {
            var grid = TerminalGrid(cols: 100, rows: 4)
            grid.apply(Data(text.utf8), cols: 100, rows: 4, full: true)
            return TerminalLinks.find(in: grid.lines).map { MacFile(url: $0.url)?.path ?? $0.url.absoluteString }
        }
        XCTAssertEqual(found("  Local: http://localhost:5173/"), ["http://localhost:5173/"])
        XCTAssertEqual(found("wrote /Users/me/site/index.html (4 kB)"), ["/Users/me/site/index.html"])
        XCTAssertEqual(found("see ~/.lab/a.html."), ["~/.lab/a.html"])
        XCTAssertEqual(found("file:///Users/me/a%20b.html"), ["file:///Users/me/a%20b.html"])
        XCTAssertEqual(found("\u{1B}]8;;file:///Users/me/a.html\u{1B}\\report\u{1B}]8;;\u{1B}\\"), ["file:///Users/me/a.html"])
        XCTAssertEqual(found("https://example.com/a/b.html"), ["https://example.com/a/b.html"])
        XCTAssertEqual(found("docs/a.html index.html /etc/hosts /a/b.html:12 and/or.html"), [])
    }
}

/// The tunnel against a Mac that runs inside of the test.
final class LocalTunnelTests: XCTestCase {
    fileprivate var lab: WebLab!
    fileprivate var tunnel: LocalTunnel!

    override func setUpWithError() throws {
        lab = try WebLab()
        tunnel = LocalTunnel()
        LocalTunnel.fixtureOffset = 10_000
        tunnel.use(lease)
    }

    override func tearDown() {
        tunnel.close()
        lab.stop()
        LocalTunnel.fixtureOffset = 0
    }

    fileprivate var lease: LocalTunnel.Lease { .init(host: "127.0.0.1", port: lab.tunnelPort, ticket: lab.ticket) }

    /// A port for the phone whose place on the Mac is free as well.
    fileprivate func freePort() -> UInt16 { UInt16.random(in: 30_000...39_000) }

    private static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 8
        return URLSession(configuration: configuration)
    }()

    fileprivate func get(_ url: String, body: Data? = nil) async throws -> (Data, Int) {
        var request = URLRequest(url: URL(string: url)!)
        if let body { request.httpMethod = "POST"; request.httpBody = body }
        let (data, response) = try await Self.session.data(for: request)
        return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
    }

    func testBytesGoThroughUnchangedInBothDirections() async throws {
        let port = freePort()
        try lab.serve(port + 10_000) { .init(headers: ["X": "1"], body: Data($0.body.reversed())) }
        let isOpen = await tunnel.open(port)
        XCTAssertTrue(isOpen)
        let sent = Data((0..<6_000_000).map { UInt8(truncatingIfNeeded: $0 &* 31 ^ $0 >> 8) })
        for host in ["127.0.0.1", "localhost", "[::1]"] {
            let (data, status) = try await get("http://\(host):\(port)/", body: sent)
            XCTAssertEqual(status, 200)
            XCTAssertEqual(data, Data(sent.reversed()), host)
        }
        XCTAssertEqual(Set(lab.targets), [String(port + 10_000)])
        XCTAssertEqual(tunnel.outcome(port), .open)
    }

    func testNobodyThere() async throws {
        let port = freePort()
        _ = await tunnel.open(port)
        do { _ = try await get("http://localhost:\(port)/"); XCTFail("There is no page") } catch {}
        XCTAssertEqual(tunnel.outcome(port), .refused)
    }

    func testAMacThatCannotBeReached() async throws {
        lab.stop()
        let port = freePort()
        _ = await tunnel.open(port)
        do { _ = try await get("http://localhost:\(port)/"); XCTFail("There is no Mac") } catch {}
        XCTAssertEqual(tunnel.outcome(port), .unreachable)
    }

    func testAPortOfAnotherAppIsNotShared() async throws {
        let other = try NWListener(using: { let p = NWParameters.tcp; p.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any); return p }())
        let ready = expectation(description: "ready")
        other.stateUpdateHandler = { if case .ready = $0 { ready.fulfill() } }
        other.newConnectionHandler = { $0.cancel() }
        other.start(queue: .global())
        await fulfillment(of: [ready], timeout: 5)
        let port = try XCTUnwrap(other.port?.rawValue)
        let isOpen = await tunnel.open(port)
        XCTAssertFalse(isOpen)
        other.cancel()
        try await Task.sleep(for: .milliseconds(200))
        let again = await tunnel.open(port)
        XCTAssertTrue(again, "It is free now")
    }

    /// The first tap may come before the Mac has answered.
    func testConnectionsWaitForTheLease() async throws {
        tunnel.use(nil)
        let port = freePort()
        try lab.serve(port + 10_000) { _ in .text("hello") }
        _ = await tunnel.open(port)
        async let page = get("http://localhost:\(port)/")
        try await Task.sleep(for: .milliseconds(500))
        XCTAssertEqual(lab.targets, [])
        tunnel.use(lease)
        let (data, _) = try await page
        XCTAssertEqual(String(decoding: data, as: UTF8.self), "hello")
    }

    func testTheBackgroundClosesThePortsAndTheFrontOpensThemAgain() async throws {
        let port = freePort()
        try lab.serve(port + 10_000) { _ in .text("hello") }
        _ = await tunnel.open(port)
        _ = try await get("http://localhost:\(port)/")
        for _ in 0..<3 {
            tunnel.pause()
            do { _ = try await get("http://localhost:\(port)/"); XCTFail("The port is still open") } catch {}
            tunnel.resume()
            try await Task.sleep(for: .milliseconds(60))
            let (data, _) = try await get("http://localhost:\(port)/")
            XCTAssertEqual(String(decoding: data, as: UTF8.self), "hello")
        }
        tunnel.close()
        do { _ = try await get("http://localhost:\(port)/"); XCTFail("The page has gone") } catch {}
    }

    func testFilesWaitForTheirWord() async throws {
        let port = freePort(), token = lab.share { .text("file " + $0.path) }
        _ = await tunnel.open(port, to: .file(nil))
        async let page = get("http://localhost:\(port)/%E9%A1%B5/index.html")
        try await Task.sleep(for: .milliseconds(300))
        tunnel.point(port, to: .file(token))
        let (data, _) = try await page
        XCTAssertEqual(String(decoding: data, as: UTF8.self), "file /%E9%A1%B5/index.html")
        XCTAssertEqual(lab.targets, ["file:" + token])
    }

    func testAChangingListKeepsLiveReloadAndFiles() async throws {
        let port = freePort(), file = port + 1
        try lab.serve(port + 10_000) { _ in .text("hello") }
        let token = lab.share { .text("file " + $0.path) }
        _ = await tunnel.open(file, to: .file(token))
        func follow(_ ports: Set<UInt16>) async {
            await withCheckedContinuation { done in tunnel.follow(ports, keeping: []) { done.resume() } }
        }
        await follow([port, file])
        let socket = Self.session.webSocketTask(with: try XCTUnwrap(URL(string: "ws://127.0.0.1:\(port)/")))
        socket.resume()
        defer { socket.cancel() }
        func echo(_ text: String) async throws {
            try await socket.send(.string(text))
            guard case .string(let answer) = try await socket.receive() else { return XCTFail("No text") }
            XCTAssertEqual(answer, text)
        }
        try await echo("before")
        await follow([])
        try await echo("after")
        XCTAssertEqual(tunnel.listeners.ports, [port, file])
        socket.cancel(with: .normalClosure, reason: nil)
        let retired = await until { self.tunnel.listeners.ports == [file] }
        XCTAssertTrue(retired)
        let (data, _) = try await get("http://127.0.0.1:\(file)/page")
        XCTAssertEqual(String(decoding: data, as: UTF8.self), "file /page")
        tunnel.close()
        try lab.serve(file + 10_000) { _ in .text("new server") }
        await follow([file])
        tunnel.point(file, to: .file(token))
        let (new, _) = try await get("http://localhost:\(file)/again")
        XCTAssertEqual(String(decoding: new, as: UTF8.self), "new server")
    }

    /// One side has said everything, the other one still answers.
    func testHalfClosedConnections() async throws {
        let port = freePort()
        let server = try NWListener(using: .tcp, on: NWEndpoint.Port(rawValue: port + 10_000)!)
        server.newConnectionHandler = { link in
            link.start(queue: .global())
            var all = Data()
            func read() {
                link.receive(minimumIncompleteLength: 1, maximumLength: 4096) { data, _, isDone, error in
                    all.append(data ?? Data())
                    if isDone { link.send(content: Data("got \(all.count)".utf8), contentContext: .finalMessage, isComplete: true, completion: .idempotent) }
                    else if error == nil { read() }
                }
            }
            read()
        }
        server.start(queue: .global())
        defer { server.cancel() }
        _ = await tunnel.open(port)
        let link = NWConnection(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!, using: .tcp)
        link.start(queue: .global())
        defer { link.cancel() }
        link.send(content: Data(repeating: 7, count: 50_000), completion: .idempotent)
        link.send(content: nil, contentContext: .finalMessage, isComplete: true, completion: .idempotent)
        let answer = await withCheckedContinuation { next in
            link.receive(minimumIncompleteLength: 9, maximumLength: 100) { data, _, _, _ in next.resume(returning: String(decoding: data ?? Data(), as: UTF8.self)) }
        }
        XCTAssertEqual(answer, "got 50000")
    }

    /// Someone who does not read must not fill the memory of the phone. Plain
    /// sockets on both ends, so that nothing but the tunnel can hold anything.
    func testASlowReaderSlowsTheMacDown() async throws {
        func address(_ port: UInt16) -> sockaddr_in {
            var address = sockaddr_in()
            address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            address.sin_family = sa_family_t(AF_INET)
            address.sin_port = port.bigEndian
            address.sin_addr.s_addr = INADDR_LOOPBACK.bigEndian
            return address
        }
        func with(_ port: UInt16, _ call: (UnsafePointer<sockaddr>, socklen_t) -> Int32) -> Int32 {
            var address = address(port)
            return withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { call($0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        }
        let port = freePort(), server = socket(AF_INET, SOCK_STREAM, 0), reader = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(server); close(reader) }
        XCTAssertEqual(with(port + 10_000) { bind(server, $0, $1) }, 0)
        XCTAssertEqual(listen(server, 4), 0)
        _ = await tunnel.open(port)
        XCTAssertEqual(with(port) { connect(reader, $0, $1) }, 0)
        XCTAssertEqual(send(reader, "go", 2, 0), 2)
        let sent = await withCheckedContinuation { next in
            DispatchQueue.global().async {
                let link = accept(server, nil, nil)
                defer { close(link) }
                var on: Int32 = 1, wait = timeval(tv_sec: 1, tv_usec: 0), total = 0
                setsockopt(link, SOL_SOCKET, SO_NOSIGPIPE, &on, 4)
                setsockopt(link, SOL_SOCKET, SO_SNDTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
                let piece = [UInt8](repeating: 1, count: 65_536)
                while total < 200 << 20 {
                    let count = send(link, piece, piece.count, 0)
                    guard count > 0 else { break }
                    total += count
                }
                next.resume(returning: total)
            }
        }
        print("TUNNEL held \(sent / 1024) kB for a reader that does not read")
        XCTAssertGreaterThan(sent, 0)
        XCTAssertLessThan(sent, 24 << 20, "Of 200 MB only what fits into buffers has left")
    }

    /// With a spare connection the handshake is over before the page asks.
    func testASpareConnectionSavesARoundTrip() async throws {
        lab.roundTrip = 0.4
        let port = freePort()
        try lab.serve(port + 10_000) { _ in .text("hello", "text/plain", ["Connection": "close"]) }
        _ = await tunnel.open(port)
        func time() async throws -> Double {
            let start = ContinuousClock.now
            let session = URLSession(configuration: .ephemeral)
            _ = try await session.data(from: URL(string: "http://127.0.0.1:\(port)/")!)
            return start.duration(to: .now) / .seconds(1)
        }
        let cold = try await time()
        tunnel.warm(2)
        try await Task.sleep(for: .milliseconds(600))
        let warm = try await time()
        print("TUNNEL cold \(cold) warm \(warm)")
        XCTAssertGreaterThan(cold, 0.78)
        XCTAssertLessThan(warm, cold - 0.25)
        // The one that stood ready for long is used when a page begins to load.
        tunnel.keepReady(true)
        try await Task.sleep(for: .milliseconds(5000))
        tunnel.warm()
        let ready = try await time()
        print("TUNNEL ready \(ready)")
        XCTAssertLessThan(ready, cold - 0.25)
        tunnel.keepReady(false)
        // They are not kept longer than the Mac waits for them.
        tunnel.warm(2)
        try await Task.sleep(for: .milliseconds(4600))
        let later = try await time()
        XCTAssertGreaterThan(later, 0.78)
    }
}

extension LocalTunnelTests {
    private func until(_ seconds: Double = 3, _ isTrue: () -> Bool) async -> Bool {
        for _ in 0..<Int(seconds * 50) { if isTrue() { return true }; try? await Task.sleep(for: .milliseconds(20)) }
        return isTrue()
    }

    func testOneConnectionStandsReady() async throws {
        let port = freePort()
        try lab.serve(port + 10_000) { _ in .text("hello", "text/plain", ["Connection": "close"]) }
        _ = await tunnel.open(port)
        XCTAssertEqual(lab.idle, 0)
        tunnel.keepReady(true)
        var isRight = await until { self.lab.idle == 1 }
        XCTAssertTrue(isRight)
        // Longer than a page would leave the others.
        try await Task.sleep(for: .milliseconds(4500))
        XCTAssertEqual(lab.idle, 1)
        XCTAssertEqual(lab.accepted, 1)
        // A page closes, and it stays for the next one.
        tunnel.close()
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(lab.idle, 1)
        XCTAssertEqual(lab.accepted, 1)
        _ = await tunnel.open(port)
        // The one that is used has a follower.
        _ = try await get("http://127.0.0.1:\(port)/")
        isRight = await until { self.lab.idle == 1 && self.lab.accepted == 2 }
        XCTAssertTrue(isRight, "\(lab.idle) of \(lab.accepted)")
        // What a page needs for its beginning goes, one stays.
        tunnel.warm()
        isRight = await until { self.lab.idle == 6 }
        XCTAssertTrue(isRight)
        isRight = await until(6) { self.lab.idle == 1 }
        XCTAssertTrue(isRight, "\(lab.idle)")
        tunnel.pause()
        isRight = await until { self.lab.idle == 0 }
        XCTAssertTrue(isRight, "None in the background")
        tunnel.resume()
        isRight = await until { self.lab.idle == 1 }
        XCTAssertTrue(isRight)
        // A new lease has a new door.
        let next = try WebLab()
        defer { next.stop() }
        tunnel.use(.init(host: "127.0.0.1", port: next.tunnelPort, ticket: next.ticket))
        isRight = await until { self.lab.idle == 0 && next.idle == 1 }
        XCTAssertTrue(isRight)
        tunnel.keepReady(false)
        isRight = await until { next.idle == 0 }
        XCTAssertTrue(isRight)
    }

    /// Whatever the page wants first, the other ports are there.
    func testThePageWaitsForThePorts() async throws {
        let port = freePort()
        try lab.serve(port + 10_000) { _ in .text("hello") }
        _ = await tunnel.open(port)
        tunnel.hold(atMost: 5)
        let start = ContinuousClock.now
        async let page = get("http://127.0.0.1:\(port)/")
        let isAsked = await until { !self.lab.targets.isEmpty }
        XCTAssertTrue(isAsked, "The Mac is asked meanwhile")
        try await Task.sleep(for: .milliseconds(300))
        tunnel.release()
        let (data, _) = try await page
        XCTAssertEqual(String(decoding: data, as: UTF8.self), "hello")
        XCTAssertGreaterThan(start.duration(to: .now), .milliseconds(290))
        // A Mac that never names them holds nobody up for long.
        tunnel.hold(atMost: 0.3)
        let again = ContinuousClock.now
        _ = try await get("http://127.0.0.1:\(port)/")
        XCTAssertLessThan(again.duration(to: .now), .seconds(1))
    }

    func testItIsReplacedBeforeTheMacGivesUp() async throws {
        let other = LocalTunnel(patience: 0.5)
        other.use(lease)
        other.keepReady(true)
        try await Task.sleep(for: .milliseconds(1800))
        XCTAssertEqual(lab.idle, 1)
        XCTAssertTrue((3...5).contains(lab.accepted), "\(lab.accepted)")
        other.keepReady(false)
        other.close()
    }

    /// It died while it stood ready. A page never notices, a form is not sent twice.
    func testADeadOneIsNoticedOnlyByForms() async throws {
        let port = freePort()
        final class Count: @unchecked Sendable { let lock = NSLock(); var value = 0; func add() { lock.withLock { value += 1 } }; var now: Int { lock.withLock { value } } }
        let posts = Count()
        try lab.serve(port + 10_000) { if $0.method == "POST" { posts.add() }; return .text("hello", "text/plain", ["Connection": "close"]) }
        _ = await tunnel.open(port)
        tunnel.keepReady(true)
        for round in 1...3 {
            let isThere = await until { self.lab.idle == 1 }
            XCTAssertTrue(isThere)
            lab.cutIdle()
            let (data, _) = try await get("http://127.0.0.1:\(port)/")
            XCTAssertEqual(String(decoding: data, as: UTF8.self), "hello", "\(round)")
        }
        let isThere = await until { self.lab.idle == 1 }
        XCTAssertTrue(isThere)
        lab.cutIdle()
        _ = try? await get("http://127.0.0.1:\(port)/", body: Data("a=1".utf8))
        XCTAssertLessThanOrEqual(posts.now, 1)
    }
}

/// When the way to the Mac is made ready before a tap.
@MainActor final class ReadyTests: XCTestCase {
    private var lab: WebLab!

    override func setUp() async throws {
        lab = try WebLab()
        WebPages.fixtureHost = "127.0.0.1"
    }

    override func tearDown() async throws {
        lab.stop()
        WebPages.fixtureHost = nil
    }

    private func until(_ count: Int) async -> Bool {
        for _ in 0..<100 { if lab.idle == count { return true }; try? await Task.sleep(for: .milliseconds(20)) }
        return false
    }

    func testOnlyWithALinkInSightAndAtRest() async throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: ["web"]))
        let pages = WebPages(store: store, calm: .milliseconds(150))
        func ready() { rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: Int(lab.tunnelPort), ticket: lab.ticket)) }
        pages.sees("a", in: "term_a", true)
        pages.comes("term_a", true)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(lab.accepted, 0, "There is no lease yet")
        ready()
        var isRight = await until(1)
        XCTAssertTrue(isRight)
        pages.sees("a", in: "term_a", false)
        isRight = await until(0)
        XCTAssertTrue(isRight)
        // While the finger scrolls past, nothing is set up.
        let before = lab.accepted
        for _ in 0..<6 {
            pages.sees("a", in: "term_a", true)
            try await Task.sleep(for: .milliseconds(30))
            pages.sees("a", in: "term_a", false)
        }
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(lab.accepted, before)
        // Another conversation without a link.
        pages.sees("a", in: "term_a", true)
        pages.comes("term_a", false)
        pages.comes("term_b", true)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(lab.idle, 0)
        pages.comes("term_a", true)
        isRight = await until(1)
        XCTAssertTrue(isRight)
        pages.scene(.background)
        isRight = await until(0)
        XCTAssertTrue(isRight)
        pages.scene(.active)
        isRight = await until(1)
        XCTAssertTrue(isRight)
        rig.current.closed?(nil)
        isRight = await until(0)
        XCTAssertTrue(isRight, "The lease has gone")
        XCTAssertTrue(rig.sockets.allSatisfy { $0.sent("web.watch").isEmpty }, "No page is open")
    }

    func testOnlyTheLatestPortsAndThePageComeBack() async throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: ["web"]))
        let pages = WebPages(store: store)
        LocalTunnel.fixtureOffset = 10_000
        defer { pages.forget(); LocalTunnel.fixtureOffset = 0 }
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: Int(lab.tunnelPort), ticket: lab.ticket))
        let port = UInt16.random(in: 30_000...34_000)
        try lab.serve(port + 10_000) { _ in .text("hello") }
        let url = try XCTUnwrap(URL(string: "http://localhost:\(port)/"))
        pages.open(try XCTUnwrap(pages.link(url, session: rig.id)))
        let page = try XCTUnwrap(pages.current)
        for _ in 0..<100 where rig.current.sent("web.watch").isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        func report(_ ports: [UInt16]) {
            rig.current.emit(HostMessage(type: "web.ports", ports: ports.map { Int($0) + 10_000 }))
        }
        for step in 1...8 {
            let first = port + UInt16(step * 4)
            report([first, first + 1, first + 2])
            try await Task.sleep(for: .milliseconds(30))
        }
        let last: Set<UInt16> = [port, port + 32, port + 33, port + 34]
        let before = pages.tunnel.listeners
        XCTAssertEqual(before.ports, last)
        pages.scene(.background)
        report([port + 40])
        pages.scene(.active)
        for _ in 0..<100 where pages.tunnel.listeners.attempts - before.attempts < last.count * 2 { try await Task.sleep(for: .milliseconds(10)) }
        let resumed = pages.tunnel.listeners
        print("WEB rotating retained=\(before.ports.count) resume_attempts=\(resumed.attempts - before.attempts)")
        XCTAssertEqual(resumed.ports, last)
        XCTAssertEqual(resumed.attempts - before.attempts, last.count * 2)
        report([])
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertEqual(pages.tunnel.listeners.ports, [port])
        for step in 1...10 { report([port + UInt16(step)]) }
        XCTAssertEqual(pages.tunnel.listeners.ports, [port, port + 10])
        report([port + 41])
        pages.close()
        report([port + 42])
        let late = await pages.reach(port + 43, for: page)
        XCTAssertFalse(late)
        XCTAssertFalse(pages.tunnel.listeners.ports.contains(port + 42))
        try await Task.sleep(for: .milliseconds(750))
        XCTAssertTrue(pages.tunnel.listeners.ports.isEmpty)
        pages.forget()
        let forgotten = await pages.reach(port + 44, for: page)
        XCTAssertFalse(forgotten)
        XCTAssertTrue(pages.tunnel.listeners.ports.isEmpty)
    }

    func testWhichAnswersLinkToTheMac() {
        for text in ["It runs at http://localhost:5173/", "`docs/a.html`", "- [a](/Users/me/a.html)", "> see `localhost:3000`", "| a |\n| --- |\n| `a.html` |"] { XCTAssertTrue(MarkdownPages.page(text).linksMac, text) }
        for text in ["https://example.com", "index.html", "```\nhttp://localhost:3000\n```", "[a](mailto:a@b.c)", ""] { XCTAssertFalse(MarkdownPages.page(text).linksMac, text) }
    }
}

/// What is said to the Mac, and what is believed of its answers.
@MainActor final class WebStoreTests: XCTestCase {
    private let key = String(repeating: "ab", count: 24)

    private func ready(_ rig: Rig, hosts: [String] = ["my-mac.local"]) {
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: 49_321, ticket: key, hosts: hosts))
    }

    private func start(_ rig: Rig, features: [String]? = ["web"]) throws -> AppStore {
        let store = rig.make()
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: features))
        return store
    }

    func testTheLeaseIsThereBeforeAnybodyAsks() throws {
        let rig = Rig(), store = try start(rig)
        XCTAssertEqual(rig.current.sent("web.open").count, 1, "Also while Herdr has said nothing yet")
        XCTAssertNil(store.webLease)
        rig.current.emit(HostMessage(type: "web.ready", nonce: "other", port: 49_321, ticket: key))
        XCTAssertNil(store.webLease)
        ready(rig)
        XCTAssertEqual(store.webLease, WebLease(address: rig.address, port: 49_321, ticket: key))
        XCTAssertEqual(store.webHosts, ["my-mac.local"])
        rig.current.closed?(nil)
        XCTAssertNil(store.webLease)
        XCTAssertEqual(store.webHosts, ["my-mac.local"], "The names stay")
        rig.current.emit(HostMessage(type: "welcome", features: ["web"]))
        XCTAssertEqual(rig.current.sent("web.open").count, 1, "A new one for the new connection")
    }

    func testAnOldMacIsNotAsked() throws {
        let rig = Rig(), store = try start(rig, features: nil)
        XCTAssertEqual(store.hasWeb, false)
        store.openWeb()
        store.watchWeb(true)
        XCTAssertTrue(rig.current.writes.filter { $0.type.hasPrefix("web.") }.isEmpty)
    }

    func testBadAnswersAreNoLease() throws {
        for event in [HostMessage(type: "web.ready", port: 80, ticket: key), HostMessage(type: "web.ready", port: 49_321, ticket: "ab"), HostMessage(type: "web.error", message: "x")] {
            let rig = Rig(), store = try start(rig)
            var answer = event
            answer.nonce = rig.current.sent("web.open").last?.nonce
            rig.current.emit(answer)
            XCTAssertNil(store.webLease)
            store.openWeb()
            XCTAssertEqual(rig.current.sent("web.open").count, 2, "The next page asks again")
        }
    }

    func testPortsAreWatchedOnlyWhileAPageIsOpen() throws {
        let rig = Rig(), store = try start(rig)
        ready(rig)
        rig.current.emit(HostMessage(type: "web.ports", ports: [3000]))
        XCTAssertEqual(store.webPorts, [])
        store.watchWeb(true)
        store.watchWeb(true)
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true])
        rig.current.emit(HostMessage(type: "web.ports", ports: [80, 3000, 70_000, 5173]))
        XCTAssertEqual(store.webPorts, [3000, 5173])
        rig.current.closed?(nil)
        rig.current.emit(HostMessage(type: "welcome", features: ["web"]))
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true], "Said again after the connection was lost")
        ready(rig)
        store.watchWeb(false)
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true, false])
        XCTAssertEqual(store.webPorts, [])
    }

    func testFiles() async throws {
        let rig = Rig(), store = try start(rig)
        func ask(_ path: String, id: String = "term_a", _ answer: @escaping (String?) -> HostMessage?) async -> Result<WebFile, WebFileProblem> {
            rig.current.onWrite = { [weak rig] message in
                guard message.type == "web.file", let event = answer(message.nonce) else { return }
                Task { @MainActor in rig?.current.emit(event) }
            }
            return await store.webFile(path, in: id)
        }
        let early = await ask("a.html") { _ in nil }
        XCTAssertEqual(early, .failure(.lost))
        ready(rig)
        // The path is ready to be used. Encoding it again would break it.
        let token = String(repeating: "c", count: 32)
        let page = await ask("页面/index.html") { HostMessage(type: "web.file.ready", nonce: $0, token: token, path: "/%E9%A1%B5%E9%9D%A2/index.html", name: "index.html") }
        XCTAssertEqual(page, .success(WebFile(token: token, path: "/%E9%A1%B5%E9%9D%A2/index.html", name: "index.html")))
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "页面/index.html")
        for reason in ["missing", "kind", "outside", "access", "failed"] {
            let answer = await ask("a.html") { HostMessage.decode(#"{"type":"web.file.error","nonce":"\#($0 ?? "")","reason":"\#(reason)"}"#) }
            XCTAssertEqual(answer, .failure(WebFileProblem(rawValue: reason)!), reason)
        }
        let unknown = await ask("a.html") { HostMessage.decode(#"{"type":"web.file.error","nonce":"\#($0 ?? "")","reason":"later"}"#) }
        XCTAssertEqual(unknown, .failure(.failed))
        for path in ["//example.com/x", "x"] {
            let answer = await ask("a.html") { HostMessage(type: "web.file.ready", nonce: $0, token: token, path: path) }
            XCTAssertEqual(answer, .failure(.failed), path)
        }
        // The Mac ends the connection for a message in the wrong form, so it is never sent.
        let count = rig.current.sent("web.file").count
        for (path, id) in [("a\nb.html", "term_a"), ("a.html", "other")] {
            let answer = await ask(path, id: id) { _ in nil }
            XCTAssertEqual(answer, .failure(.kind))
        }
        XCTAssertEqual(rig.current.sent("web.file").count, count)
        // The connection goes while the Mac is looking.
        rig.current.onWrite = { [weak rig] message in if message.type == "web.file" { Task { @MainActor in rig?.current.closed?(nil) } } }
        let lost = await store.webFile("a.html", in: "term_a")
        XCTAssertEqual(lost, .failure(.lost))
    }
}

/// A page among the columns.
@MainActor final class PageRouteTests: XCTestCase {
    private let site = URL(string: "http://localhost:5173")!

    private func demo() async throws -> AppModel {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "0"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        return app
    }

    func testAPageLiesOnWhateverItsLinkWasIn() {
        XCTAssertEqual(Route(session: "a", page: .session).stack, [.inbox, .session, .page])
        XCTAssertEqual(Route(session: "a", terminal: true, page: .terminal).stack, [.inbox, .session, .terminal, .page])
        XCTAssertEqual(Route(session: "a", terminal: true, page: .session).stack, [.inbox, .session, .page])
        XCTAssertEqual(Route(session: "a", isShell: true, page: .terminal).stack, [.inbox, .terminal, .page])
        XCTAssertEqual(Route(session: "a", page: .inbox).stack, [.inbox, .page])
        XCTAssertEqual(Route(page: .inbox).stack, [.inbox, .page])
        XCTAssertTrue(Route(session: "a", terminal: true, page: .terminal).showsTerminal)
        XCTAssertFalse(Route(session: "a", terminal: true, page: .session).showsTerminal)
    }

    func testOpenedItStandsBesideTheConversation() {
        let wide = Screenful(size: CGSize(width: 951, height: 669), insets: EdgeInsets(top: 0, leading: 0, bottom: 24, trailing: 84), division: CGRect(x: 463.5, y: 0, width: 24, height: 669))
        func shown(_ route: Route, _ screen: Screenful) -> [Column] {
            let slots = Arrangement(screen, route: route).slots
            return Column.allCases.filter { slots[$0]?.place == .shown }
        }
        XCTAssertEqual(shown(Route(session: "a", page: .session), wide), [.session, .page])
        XCTAssertEqual(shown(Route(session: "a", page: .inbox), wide), [.inbox, .page])
        XCTAssertEqual(shown(Route(session: "a", isShell: true, page: .terminal), wide), [.terminal, .page])
        let pad = Screenful(size: CGSize(width: 1366, height: 1024))
        XCTAssertEqual(shown(Route(session: "a", page: .session), pad), [.inbox, .session, .page])
        XCTAssertEqual(shown(Route(session: "a", terminal: true, page: .terminal), pad), [.session, .terminal, .page])
        let phone = Screenful(size: CGSize(width: 402, height: 874))
        XCTAssertEqual(shown(Route(session: "a", page: .session), phone), [.page])
        XCTAssertEqual(Arrangement(phone, route: Route(session: "a", page: .session)).slots[.session]?.place, .under)
    }

    func testTheWayBackIsWhereTheUserWas() async throws {
        let app = try await demo()
        app.router.open("term_done")
        app.router.openTerminal()
        XCTAssertTrue(app.router.openPage(site, from: "term_done", over: .terminal))
        XCTAssertTrue(app.router.pages.isOpen)
        app.router.back()
        XCTAssertEqual(app.router.route.stack, [.inbox, .session, .terminal])
        app.router.back()
        app.router.openPage(site, from: "term_done", over: .session)
        app.router.back()
        XCTAssertEqual(app.router.route.stack, [.inbox, .session])
        app.router.back()
        app.router.openPage(site, from: "term_p1", over: .inbox)
        XCTAssertEqual(app.router.route.stack, [.inbox, .page])
        app.router.back()
        XCTAssertEqual(app.router.route.stack, [.inbox])
        XCTAssertFalse(app.router.openPage(URL(string: "mailto:a@b.c")!, from: "term_p1", over: .inbox))
        XCTAssertNil(app.router.route.page)
    }

    func testAPageOnlyStopsDrawingInOneColumn() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        let controller = ShellController(app: app)
        let phone = Screenful(size: CGSize(width: 402, height: 874))
        let wide = Screenful(size: CGSize(width: 951, height: 669))
        func show(_ screen: Screenful) { controller.apply(screen: screen, route: app.router.route, animated: false) }
        app.router.open(rig.id, terminal: true)
        show(phone)
        let session = app.terminals.session(rig.id), canvas = session.canvas
        defer { session.end(); app.router.pages.forget() }
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        canvas.layoutIfNeeded()
        session.open()
        let view = session.link.view
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: view))
        func frame(_ text: String, full: Bool = false) {
            rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: 44, rows: 28, full: full, bytes: Data(text.utf8), view: view))
        }
        frame("old http://localhost:3000", full: true)
        XCTAssertTrue(app.router.openPage(site, from: rig.id, over: .terminal))
        show(phone)
        XCTAssertFalse(app.pane(.terminal).isShown)
        canvas.layoutIfNeeded()
        let layouts = canvas.layouts, draws = canvas.redraws, places = canvas.placements, searches = canvas.linkSearches
        let requests = rig.current.sent("term.history").count
        session.readyChanged(true, online: true)
        frame("new ", full: true)
        frame("\u{1B}[3")
        frame("1mhttp://localhost:")
        frame("4321")
        try await Task.sleep(for: .milliseconds(160))
        canvas.layoutIfNeeded()
        XCTAssertEqual(canvas.latest.lines[0].text, "new http://localhost:4321")
        XCTAssertEqual(canvas.latest.lines[0][4].ink, TerminalCell.paletteBit | 1)
        print("TERMINAL covered layouts=\(canvas.layouts - layouts) redraws=\(canvas.redraws - draws) placements=\(canvas.placements - places) scans=\(canvas.linkSearches - searches)")
        XCTAssertEqual(canvas.layouts, layouts)
        XCTAssertEqual(canvas.redraws, draws)
        XCTAssertEqual(canvas.placements, places)
        XCTAssertEqual(canvas.linkSearches, searches)
        XCTAssertEqual(rig.current.sent("term.history").count, requests)
        show(wide)
        XCTAssertTrue(app.pane(.terminal).isShown)
        XCTAssertTrue(app.pane(.page).isShown)
        XCTAssertEqual(canvas.redraws, draws + 1)
        XCTAssertEqual(canvas.placements, places + 1)
        XCTAssertEqual(canvas.shown, canvas.latest)
        XCTAssertEqual(canvas.linkSearches, searches + 1)
        XCTAssertEqual(rig.current.sent("term.history").count, requests + 1)
        frame("!")
        XCTAssertEqual(canvas.shown.lines[0].text, "new http://localhost:4321!")
        show(phone)
        frame("back", full: true)
        let before = canvas.redraws
        app.router.back()
        show(phone)
        XCTAssertEqual(canvas.redraws, before + 1)
        XCTAssertEqual(canvas.shown.lines[0].text, "back")
        app.terminals.isBehind = true
        frame(" in front")
        XCTAssertEqual(canvas.redraws, before + 1)
        app.terminals.isBehind = false
        XCTAssertEqual(canvas.redraws, before + 2)
        XCTAssertEqual(canvas.shown.lines[0].text, "back in front")
    }

    func testTheSameLinkShowsTheSamePage() async throws {
        let app = try await demo(), pages = app.router.pages
        app.router.open("term_done")
        app.router.openPage(site, from: "term_done", over: .session)
        let first = try XCTUnwrap(pages.current)
        app.router.back()
        XCTAssertTrue(pages.current === first, "It is still seen while it slides away")
        try await Task.sleep(for: .milliseconds(800))
        XCTAssertNil(pages.current)
        app.router.openPage(site, from: "term_done", over: .session)
        XCTAssertTrue(pages.current === first)
        app.router.openPage(URL(string: "http://localhost:3000")!, from: "term_done", over: .session)
        XCTAssertFalse(pages.current === first)
        app.router.openPage(site, from: "term_done", over: .session)
        XCTAssertTrue(pages.current === first)
        app.purge()
        XCTAssertNil(pages.current)
        app.router.open("term_done")
        app.router.openPage(site, from: "term_done", over: .session)
        XCTAssertFalse(pages.current === first, "Nothing of one Mac is left for the next")
    }

    func testFoldingKeepsAPageThatCameFromTheInbox() async throws {
        let app = try await demo()
        app.router.adapt(to: .pair)
        XCTAssertTrue(app.router.isAutomatic)
        app.router.openPage(site, from: "term_p1", over: .inbox)
        app.router.adapt(to: .single)
        XCTAssertEqual(app.router.route, Route(page: .inbox))
        app.router.adapt(to: .pair)
        XCTAssertEqual(app.router.route, Route(page: .inbox))
        app.router.back()
        app.router.adapt(to: .pair)
        XCTAssertNotNil(app.router.route.session)
    }

    /// Whoever has just started an assistant knows better than an inbox that still shows its terminal.
    func testWhatWasStartedDecidesTheView() async throws {
        let app = try await demo()
        app.router.open("term_shell")
        XCTAssertTrue(app.router.route.isShell)
        app.router.open("term_shell", isShell: false)
        XCTAssertEqual(app.router.route.stack, [.inbox, .session])
        app.router.open("term_done", isShell: true)
        XCTAssertTrue(app.router.route.isShell)
    }

    func testAPageStaysWhenItsSessionEnds() async throws {
        let app = try await demo()
        app.router.open("term_gone", isShell: false)
        app.router.openPage(site, from: "term_gone", over: .session)
        let old = app.store.sessions + [SessionCard(id: "term_gone", agent: .claude, title: "", folder: "", state: .idle, stateAt: 0, feed: .none)]
        XCTAssertTrue(app.router.leaveIfGone(since: old))
        // A drawer leaves as high as it is, so the height stays.
        XCTAssertEqual(app.router.route, Route(page: .inbox, share: app.router.route.share))
    }

    func testTheDemoSaysThatThereIsNoMac() async throws {
        let app = try await demo()
        app.router.open("term_done")
        app.router.openPage(site, from: "term_done", over: .session)
        for _ in 0..<50 where app.router.pages.current?.problem == nil { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(app.router.pages.current?.problem, .demo)
    }

    /// A prepared view that is still busy with its own empty page takes nothing back.
    func testAnEmptyPageOnItsWayKeepsWhatWentWrong() async throws {
        let app = try await demo()
        app.router.open("term_done")
        app.router.openPage(site, from: "term_done", over: .session)
        let page = try XCTUnwrap(app.router.pages.current)
        for _ in 0..<50 where page.problem == nil { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(page.problem, .demo)
        page.web.loadHTMLString("", baseURL: nil)
        try await Task.sleep(for: .milliseconds(600))
        XCTAssertEqual(page.problem, .demo)
        XCTAssertFalse(page.hasPainted)
    }

    func testOneSentenceForEverything() {
        let site = URL(string: "http://localhost:5173/")!, web = URL(string: "https://example.com/a")!
        func words(_ code: Int, _ url: URL) -> PageProblem { .failure(NSError(domain: NSURLErrorDomain, code: code), at: url) }
        let all = [.demo, .offline, .unreachable, .old, .closedPort, .crashed, .silent(5173), .taken(5173), .unsupported(web), .unsupported(site),
                   words(NSURLErrorTimedOut, web), words(NSURLErrorCannotFindHost, web), words(NSURLErrorNotConnectedToInternet, web), words(NSURLErrorServerCertificateUntrusted, web),
                   words(NSURLErrorSecureConnectionFailed, site), words(NSURLErrorBadServerResponse, site)]
            + [WebFileProblem.missing, .kind, .outside, .access, .failed, .lost].map { PageProblem.file($0, name: "index.html") }
        for problem in all {
            XCTAssertTrue(problem.text.hasSuffix("。"), problem.text)
            XCTAssertEqual(problem.text.filter { $0 == "。" }.count, 1, problem.text)
            XCTAssertLessThan(problem.text.count, 50, problem.text)
        }
        XCTAssertEqual(words(NSURLErrorServerCertificateUntrusted, web).remedy, .safari(web))
        XCTAssertEqual(PageProblem.unsupported(site).remedy, .copy)
        XCTAssertEqual(PageProblem.file(.access, name: "a").remedy, .retry)
    }
}

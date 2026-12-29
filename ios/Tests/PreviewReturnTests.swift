import WebKit
import XCTest
@testable import HerdrLink

@MainActor final class PreviewReturnTests: XCTestCase {
    private var rig: Rig!
    private var lab: WebLab!
    private var pages: WebPages!

    override func setUp() async throws {
        rig = Rig()
        lab = try WebLab()
        WebPages.fixtureHost = "127.0.0.1"
        LocalTunnel.fixtureOffset = 10_000
        let store = try rig.online()
        pages = WebPages(store: store)
        rig.current.emit(HostMessage(type: "welcome", features: ["web"]))
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: Int(lab.tunnelPort), ticket: lab.ticket))
    }

    override func tearDown() async throws {
        pages?.forget()
        lab?.stop()
        WebPages.fixtureHost = nil
        LocalTunnel.fixtureOffset = 0
    }

    private func wait(_ ready: () -> Bool) async throws {
        for _ in 0..<300 where !ready() { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(ready())
    }

    func testRetryAndCopyKeepTheEditedFile() async throws {
        let token = lab.share { _ in .html("ok") }
        var reason: String?
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let name = request.path, let nonce = request.nonce else { return }
            let answer = reason.flatMap { HostMessage.decode(#"{"type":"web.file.error","nonce":"\#(nonce)","reason":"\#($0)"}"#) }
                ?? HostMessage(type: "web.file.ready", nonce: nonce, token: token, path: "/" + name, name: name)
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        pages.open(PageLink(.file(try XCTUnwrap(MacFile(link: "a.html"))), session: rig.id))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.hasPainted && !page.isLoading }
        for failure in ["missing", "access", "lost"] {
            let name = failure + ".html"
            reason = failure
            page.open(.file(try XCTUnwrap(MacFile(link: name))))
            XCTAssertEqual(page.address, name)
            try await wait { page.problem != nil }
            XCTAssertTrue(page.canGoBack)
            XCTAssertEqual(page.place, name)
            XCTAssertEqual(page.address, name)
            reason = nil
            page.reload()
            try await wait { !page.isLoading }
            XCTAssertEqual(rig.current.sent("web.file").last?.path, name)
            XCTAssertEqual(page.address, name)
        }
        page.webView(page.web, didFail: nil, withError: URLError(.networkConnectionLost))
        XCTAssertEqual(page.problem?.remedy, .retry)
    }

    private func dashboard(_ script: String) async throws -> (PageLink, HerdrLink.WebPage) {
        let port = UInt16.random(in: 30_000...34_000)
        try lab.serve(port + 10_000) { _ in .html("<body>ready<script>\(script)</script></body>") }
        let link = PageLink(.local(try XCTUnwrap(URL(string: "http://localhost:\(port)/"))), session: nil)
        pages.open(link)
        let page = try XCTUnwrap(pages.current)
        try await wait { !self.rig.current.sent("web.watch").isEmpty }
        rig.current.emit(HostMessage(type: "web.ports", ports: [Int(port) + 10_000]))
        try await wait { page.hasPainted && !page.isLoading }
        return (link, page)
    }

    func testReturnAfterTheSocketClosedOffersReload() async throws {
        let (link, page) = try await dashboard("""
        window.socket = new WebSocket("ws://" + location.host + "/live");
        socket.onopen = () => document.title = "connected";
        """)
        try await wait { page.title == "connected" }
        pages.close()
        try await wait { self.pages.current == nil }
        let before = lab.targets.count
        pages.open(link)
        try await wait { page.note?.contains("刷新") == true }
        XCTAssertEqual(lab.targets.count, before)
        page.reload()
        try await wait { self.lab.targets.count > before }
    }

    func testAMissingSocketNamesItsPort() async throws {
        let port = UInt16.random(in: 35_000...39_000)
        try lab.serve(port + 10_000) { _ in .text("live") }
        let (_, page) = try await dashboard("""
        window.socket = new WebSocket('ws://localhost:\(port)/live');
        socket.onopen = () => document.title = "connected";
        """)
        try await wait { page.note?.contains(String(port)) == true }
        // The simulator offset leaves these lower Mac ports outside its range.
        let main = try XCTUnwrap(page.url?.port)
        rig.current.emit(HostMessage(type: "web.ports", ports: Array(1024..<1087) + [main + 10_000, Int(port) + 10_000]))
        XCTAssertFalse(pages.tunnel.listeners.ports.contains(port))
        page.reload()
        try await wait { page.title == "connected" }
        XCTAssertTrue(lab.targets.contains(String(port + 10_000)))
    }
}

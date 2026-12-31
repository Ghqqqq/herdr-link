import UIKit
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
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: Int(lab.tunnelPort), ticket: lab.ticket, hosts: ["preview.local"]))
    }

    override func tearDown() async throws {
        pages?.forget()
        lab?.stop()
        WebPages.fixtureHost = nil
        LocalTunnel.fixtureOffset = 0
    }

    private func wait(line: UInt = #line, _ ready: () -> Bool) async throws {
        for _ in 0..<300 where !ready() { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(ready(), "title=\(pages.current?.title ?? "-"), note=\(pages.current?.note ?? "-"), loading=\(pages.current?.isLoading == true), served=\(pages.tunnel.served)", line: line)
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

    private func dashboard(_ script: String, from session: SessionID? = nil) async throws -> (PageLink, HerdrLink.WebPage) {
        let port = UInt16.random(in: 30_000...34_000)
        try lab.serve(port + 10_000) { _ in .html("<body>ready<script>\(script)</script></body>") }
        let link = PageLink(.local(try XCTUnwrap(URL(string: "http://localhost:\(port)/"))), session: nil)
        pages.open(link, from: session)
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

    func testLocalServerReturnsWithoutReplacingTheForm() async throws {
        let (_, page) = try await dashboard("""
        document.body.insertAdjacentHTML('beforeend', '<form><input></form>');
        window.connect = () => {
          const socket = new WebSocket("ws://" + location.host + "/live");
          socket.onopen = () => document.title = "connected";
          socket.onclose = () => document.title = "closed";
          window.socket = socket;
        };
        connect();
        """)
        try await wait { page.title == "connected" }
        let local = try XCTUnwrap(page.url?.port)
        let port = local + 10_000
        _ = try await page.web.evaluateJavaScript("""
        const field = document.querySelector('input');
        field.value = '还没提交';
        field.dispatchEvent(new Event('input', {bubbles:true}));
        """)
        lab.close(UInt16(port))
        lab.cut()
        rig.current.emit(HostMessage(type: "web.ports", ports: []))
        try await wait { page.title == "closed" && page.note?.contains("刷新") == true }
        page.say("已拷贝网址")
        page.clearNote()
        XCTAssertTrue(page.note?.contains("刷新") == true)
        try lab.serve(UInt16(port)) { _ in .html("replacement") }
        rig.current.emit(HostMessage(type: "web.ports", ports: [port]))
        XCTAssertNotNil(page.note, "The listener is back but the socket has not reconnected")
        _ = try await page.web.evaluateJavaScript("connect()")
        try await wait { page.title == "connected" && page.note == nil }
        pages.scene(.background)
        pages.scene(.active)
        // The old socket can close before both loopback listeners have reopened.
        try await wait { page.title == "closed" && page.note != nil && self.pages.tunnel.isListening(UInt16(local)) }
        rig.current.emit(HostMessage(type: "web.ports", ports: [port]))
        _ = try await page.web.evaluateJavaScript("connect()")
        try await wait { page.title == "connected" && page.note == nil }
        _ = try await page.web.evaluateJavaScript("socket.close()")
        try await wait { page.title == "closed" && page.note != nil }
        try await Task.sleep(for: .milliseconds(4100))
        XCTAssertNotNil(page.note)
        let value = try await page.web.evaluateJavaScript("document.querySelector('input').value")
        XCTAssertEqual(value as? String, "还没提交")
        page.reload()
        try await wait { !page.isLoading && page.note == nil }
        let updated = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertEqual(updated as? String, "replacement")
    }

    func testChangedSessionLeavesRefreshOfAnEditedFormToTheUser() async throws {
        let (link, page) = try await dashboard("""
        document.body.insertAdjacentHTML('beforeend', '<form><textarea></textarea></form>');
        """, from: rig.id)
        _ = try await page.web.evaluateJavaScript("document.querySelector('textarea').value = '未提交'")
        pages.close()
        try await wait { self.pages.current == nil }
        var card = rig.card()
        card.lastItem = "new"
        rig.current.inbox([card])
        let before = lab.targets.count
        pages.open(link, from: rig.id)
        rig.current.emit(HostMessage(type: "web.ports", ports: [try XCTUnwrap(page.url?.port) + 10_000]))
        try await wait { page.note?.contains("更新") == true }
        let value = try await page.web.evaluateJavaScript("document.querySelector('textarea').value")
        XCTAssertEqual(value as? String, "未提交")
        XCTAssertEqual(lab.targets.count, before)
        page.reload()
        try await wait { self.lab.targets.count > before }
    }

    func testLocalPagesKeepTheConversationThatOpenedThem() async throws {
        let other = "term_b"
        rig.current.inbox([rig.card(), rig.card(other)])
        let (link, first) = try await dashboard("", from: rig.id)
        pages.close()
        pages.open(link, from: other)
        let second = try XCTUnwrap(pages.current)
        XCTAssertFalse(first === second)
        XCTAssertEqual(second.origin, other)
        XCTAssertEqual(first.web.configuration.websiteDataStore.identifier, second.web.configuration.websiteDataStore.identifier)
        try await wait { second.hasPainted && !second.isLoading }
        pages.close()
        try await wait { self.pages.current == nil }
        pages.open(link, from: rig.id)
        XCTAssertTrue(pages.current === first)
        pages.open(link, from: other)
        XCTAssertTrue(pages.current === second)
        let token = lab.share { _ in .text("report") }
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file" else { return }
            let answer = HostMessage(type: "web.file.ready", nonce: request.nonce, token: token, path: "/README.md", name: "README.md")
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        second.open(try XCTUnwrap(PageAddress.typed("./README.md")))
        try await wait { !second.isLoading }
        XCTAssertEqual(rig.current.sent("web.file").last?.id, other)
    }

    func testFormPostedToAnotherNameOfTheMac() async throws {
        let port = UInt16.random(in: 30_000...34_000)
        var received: [WebLab.Request] = []
        try lab.serve(port + 10_000) { request in
            if request.path == "/" {
                return .html(#"<form method="post" action="http://preview.local:\#(port)/save?book=2"><input name="note"></form>"#)
            }
            received.append(request)
            return .html("<title>received</title>")
        }
        let url = try XCTUnwrap(URL(string: "http://localhost:\(port)/"))
        pages.open(PageLink(.local(url), session: nil))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.hasPainted && !page.isLoading }
        _ = try await page.web.evaluateJavaScript("document.querySelector('input').value = 'two words'; document.forms[0].submit()")
        try await wait { page.title == "received" || page.note != nil }
        let requests = lab.queue.sync { received }
        if requests.isEmpty {
            XCTAssertEqual(page.note, "这个表单没有发出去，请改用 localhost 的地址打开这一页")
            XCTAssertEqual(page.url, url)
            let value = try await page.web.evaluateJavaScript("document.querySelector('input').value")
            XCTAssertEqual(value as? String, "two words")
        } else {
            XCTAssertEqual(requests.map(\.method), ["POST"])
            XCTAssertEqual(requests.first?.path, "/save?book=2")
            XCTAssertEqual(requests.first?.body, Data("note=two+words".utf8))
            XCTAssertEqual(requests.first?.headers["content-type"], "application/x-www-form-urlencoded")
        }
    }

    func testBackUncoversTheFormAfterAPostToItsOwnAddressFails() async throws {
        let (_, page) = try await dashboard("""
        document.body.insertAdjacentHTML('beforeend', '<form method="post"><input name="note"></form>');
        """)
        let url = try XCTUnwrap(page.url)
        let port = try XCTUnwrap(url.port) + 10_000
        _ = try await page.web.evaluateJavaScript("document.querySelector('input').value = '还没提交'")
        lab.close(UInt16(port))
        lab.cut()
        rig.current.emit(HostMessage(type: "web.ports", ports: []))
        _ = try await page.web.evaluateJavaScript("document.forms[0].submit()")
        try await wait { page.problem != nil }
        XCTAssertEqual(page.web.url, url)
        XCTAssertFalse(page.web.canGoBack)
        XCTAssertTrue(page.canGoBack)
        try lab.serve(UInt16(port)) { _ in .html("replacement") }
        let before = lab.targets.count
        rig.current.emit(HostMessage(type: "web.ports", ports: [port]))
        let retained = try await page.web.evaluateJavaScript("document.querySelector('input').value")
        XCTAssertEqual(retained as? String, "还没提交")
        XCTAssertTrue(page.canGoBack)
        page.goBack()
        XCTAssertNil(page.problem)
        XCTAssertFalse(page.canGoBack)
        try await wait { page.note?.contains("正在等") != true }
        let value = try await page.web.evaluateJavaScript("document.querySelector('input').value")
        XCTAssertEqual(value as? String, "还没提交")
        XCTAssertEqual(lab.targets.count, before)
    }

    func testMissingFileKeepsTheAppsIdleAPIPort() async throws {
        try await checkIdlePort(stop: false)
    }

    func testStoppingAFileLookupKeepsTheAppsIdleAPIPort() async throws {
        try await checkIdlePort(stop: true)
    }

    private func checkIdlePort(stop: Bool) async throws {
        let api = UInt16.random(in: 35_000...39_000)
        try lab.serve(api + 10_000) { _ in .text("ready", "text/plain", ["Access-Control-Allow-Origin": "*"]) }
        let (_, page) = try await dashboard("document.title = 'app'", from: rig.id)
        let port = try XCTUnwrap(page.url?.port)
        rig.current.emit(HostMessage(type: "web.ports", ports: [port + 10_000, Int(api) + 10_000]))
        try await wait { self.pages.tunnel.listeners.ports.contains(api) }
        let target = try XCTUnwrap(PageAddress.typed("./notes.txt"))
        page.open(target)
        try await wait { self.rig.current.sent("web.file").count == 1 }
        let nonce = try XCTUnwrap(rig.current.sent("web.file").last?.nonce)
        let missing = try XCTUnwrap(HostMessage.decode(#"{"type":"web.file.error","nonce":"\#(nonce)","reason":"missing"}"#))
        XCTAssertTrue(pages.tunnel.listeners.ports.contains(api))
        if stop {
            page.stop()
            rig.current.emit(missing)
        } else {
            rig.current.emit(missing)
            try await wait { page.problem != nil }
            XCTAssertTrue(page.canGoBack)
            page.goBack()
        }
        XCTAssertNil(page.problem)
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true])
        XCTAssertTrue(pages.tunnel.listeners.ports.contains(api))
        // The Mac can find the name and still lose the file before WebKit reads it.
        var available = false
        let token = lab.share { _ in available ? .text("notes") : .init(status: 404) }
        page.open(target)
        try await wait { self.rig.current.sent("web.file").count == 2 }
        rig.current.emit(HostMessage(type: "web.file.ready", nonce: rig.current.sent("web.file").last?.nonce, token: token, path: "/notes.txt", name: "notes.txt"))
        try await wait { page.problem != nil }
        XCTAssertTrue(pages.tunnel.listeners.ports.contains(api))
        page.goBack()
        let reply = try await page.web.callAsyncJavaScript("return (await fetch('http://localhost:\(api)/data')).text()", arguments: [:], in: nil, contentWorld: .page)
        XCTAssertEqual(reply as? String, "ready")
        // The same HTTP connection can serve the file once it appears.
        lab.queue.sync { available = true }
        page.open(target)
        try await wait { self.rig.current.sent("web.file").count == 3 }
        rig.current.emit(HostMessage(type: "web.file.ready", nonce: rig.current.sent("web.file").last?.nonce, token: token, path: "/notes.txt", name: "notes.txt"))
        try await wait { !page.isLoading && page.isFile }
        XCTAssertNil(page.problem)
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true, false])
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

extension PreviewReturnTests {
    private func preview(_ path: String, _ handler: @escaping WebLab.Handler) async throws -> HerdrLink.WebPage {
        let token = lab.share(handler)
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let name = request.path, let nonce = request.nonce else { return }
            let real = name.hasPrefix("./") ? String(name.dropFirst(2)) : name
            let answer = HostMessage(type: "web.file.ready", nonce: nonce, token: token, path: "/" + real, name: (real as NSString).lastPathComponent)
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        pages.open(PageLink(.file(try XCTUnwrap(MacFile(link: path))), session: rig.id))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.hasPainted && !page.isLoading }
        return page
    }

    func testStaticFilesNeedOneConnectionAndNoPortWatchUntilAWebAppOpens() async throws {
        let pdf = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 80, height: 80)).pdfData { $0.beginPage() }
        let png = UIGraphicsImageRenderer(size: CGSize(width: 4, height: 4)).pngData { $0.fill(CGRect(x: 0, y: 0, width: 4, height: 4)) }
        lab.roundTrip = 0.04
        for (path, type, bytes) in [("notes.txt", "text/plain", Data("报告".utf8)), ("notes.pdf", "application/pdf", pdf), ("chart.png", "image/png", png)] {
            let before = lab.accepted
            let page = try await preview(path) { _ in .init(headers: ["Content-Type": type], body: bytes) }
            XCTAssertNil(page.problem)
            XCTAssertEqual(lab.accepted - before, 1, path)
            XCTAssertEqual(lab.idle, 0, path)
            XCTAssertTrue(rig.current.sent("web.watch").isEmpty, path)
        }
        pages.scene(.background)
        pages.scene(.active)
        XCTAssertTrue(rig.current.sent("web.watch").isEmpty)
        let app = try XCTUnwrap(pages.current)
        let before = lab.accepted
        let port = UInt16.random(in: 30_000...34_000)
        try lab.serve(port + 10_000) { _ in .html("<title>app</title>") }
        app.open(.local(try XCTUnwrap(URL(string: "http://localhost:\(port)/"))))
        try await wait { self.rig.current.sent("web.watch").last?.on == true }
        rig.current.emit(HostMessage(type: "web.ports", ports: [Int(port) + 10_000, Int(port) + 10_001]))
        try await wait { app.title == "app" && self.lab.accepted >= before + 6 }
        XCTAssertTrue(pages.tunnel.listeners.ports.contains(port + 1))
        _ = try await preview("another.md") { _ in .text("# Report") }
        XCTAssertEqual(rig.current.sent("web.watch").map(\.on), [true, false])
        XCTAssertEqual(lab.idle, 0)
    }

    func testLineIsMarkedOnTheMountedTextOnly() async throws {
        let source = (1...300).map { "line \($0) <b>字</b>" }.joined(separator: "\r\n")
        let page = try await preview("src/app.py:142:7") { _ in .text(source, "text/plain; charset=utf-8") }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "./src/app.py")
        XCTAssertEqual(page.address, "src/app.py")
        let mark = try await page.web.evaluateJavaScript("document.querySelector('mark')?.textContent")
        XCTAssertEqual(mark as? String, "line 142 <b>字</b>")
        // The scroll view of the phone moves first and tells the page afterwards.
        var scrolled = false
        for _ in 0..<150 where !scrolled {
            scrolled = try await page.web.evaluateJavaScript("scrollY > 0") as? Bool == true
            if !scrolled { try await Task.sleep(for: .milliseconds(20)) }
        }
        XCTAssertTrue(scrolled)
        let plain = try await page.web.evaluateJavaScript("!document.querySelector('b')")
        XCTAssertEqual(plain as? Bool, true)
        // A line past a trailing newline must report missing instead of marking EOF.
        let short = try await preview("short.py:3") { _ in .text("one\ntwo\n", "text/plain; charset=utf-8") }
        XCTAssertEqual(short.note, "这里没有第 3 行。")
        let absent = try await short.web.evaluateJavaScript("document.querySelector('mark') == null")
        XCTAssertEqual(absent as? Bool, true)
        // An empty line in the middle is still marked.
        let blank = try await preview("blank.py#L2") { _ in .text("one\n\nthree\n", "text/plain; charset=utf-8") }
        XCTAssertNil(blank.note)
        let emptyMark = try await blank.web.evaluateJavaScript("document.querySelector('mark')?.textContent")
        XCTAssertEqual(emptyMark as? String, "")
    }

    func testMarkdownAndItsSourceUseTheSamePage() async throws {
        let page = try await preview("docs/notes.md") { _ in .text("# Heading\n\n| A | B |\n|---|---|\n| 1 | 2 |") }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "./docs/notes.md")
        let blocks = try XCTUnwrap(page.markdown).blocks
        guard case .heading? = blocks.first?.kind, case .table? = blocks.last?.kind else { return XCTFail("unformatted") }
        XCTAssertFalse(page.source)
        page.source = true
        let words = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertTrue((words as? String)?.hasPrefix("# Heading") == true)
        XCTAssertEqual(rig.current.sent("web.file").count, 1)
        // A Markdown link with a line opens in source mode with that line marked and still offers formatted view.
        let atLine = try await preview("docs/plan.md:3") { _ in .text("# Heading\n\nTarget line\n") }
        XCTAssertTrue(atLine.source)
        XCTAssertNotNil(atLine.markdown)
        let marked = try await atLine.web.evaluateJavaScript("document.querySelector('mark')?.textContent")
        XCTAssertEqual(marked as? String, "Target line")
    }

    func testOnlyAnAdvertisedLogEndIsOffered() async throws {
        var tailCalls = 0
        let tailText = (1...200).map { "tail \($0)" }.joined(separator: "\n") + "\nlast error"
        let page = try await preview("build.log") { request in
            let end = request.headers["x-herdr-tail"] == "1"
            if end { tailCalls += 1 }
            return .text(end ? "\(tailText) #\(tailCalls)" : "first part", "text/plain", ["X-Herdr-Truncated": "1", "X-Herdr-Tail": end ? "1" : "available"])
        }
        XCTAssertEqual(page.part, .headWithTail)
        do {
            _ = try await page.fileCopy()
            XCTFail("exported a truncated log")
        } catch {}
        page.showEnd(true)
        try await wait { !page.isLoading && page.part == .tail }
        let last = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertTrue((last as? String)?.hasSuffix("last error #1") == true)
        // The page goes to its end once it has been laid out.
        var scrolled = false
        for _ in 0..<40 where !scrolled {
            scrolled = try await page.web.evaluateJavaScript("scrollY > 0") as? Bool == true
            if !scrolled { try await Task.sleep(for: .milliseconds(50)) }
        }
        XCTAssertTrue(scrolled)
        // Refreshing the tail keeps X-Herdr-Tail: 1 and fetches the newer end.
        page.reload()
        try await wait { !page.isLoading && tailCalls == 2 }
        XCTAssertEqual(page.part, .tail)
        let refreshed = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertTrue((refreshed as? String)?.hasSuffix("last error #2") == true)
        page.showEnd(false)
        try await wait { !page.isLoading && page.part == .headWithTail }
        let old = try await preview("old.log") { _ in .text("first part", "text/plain", ["X-Herdr-Truncated": "1"]) }
        XCTAssertEqual(old.part, .head)
    }

    func testReportLinkOpensTheLogAsTextBeforeReadingIt() async throws {
        var whole = 0
        let page = try await preview("docs/index.html") { request in
            if request.path == "/docs/index.html" {
                return .html(#"<script src="app.js"></script><a href="../logs/build.log?run=1">log</a>"#)
            }
            if request.path == "/docs/app.js" { return .text("document.title='report'", "application/javascript") }
            whole += 1
            return .text("whole log")
        }
        XCTAssertEqual(page.title, "report")
        let token = lab.share { request in
            let end = request.headers["x-herdr-tail"] == "1"
            return .text(end ? "last" : "first", "text/plain", ["X-Herdr-Truncated": "1", "X-Herdr-Tail": end ? "1" : "available"])
        }
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file" else { return }
            let answer = HostMessage(type: "web.file.ready", nonce: request.nonce, token: token, path: "/logs/build.log", name: "build.log")
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        _ = try await page.web.evaluateJavaScript("document.querySelector('a').click()")
        try await wait { !page.isLoading && page.url?.pathExtension == "log" }
        XCTAssertEqual(lab.queue.sync { whole }, 0)
        XCTAssertEqual(rig.current.sent("web.file").compactMap(\.path), ["docs/index.html", "./logs/build.log"])
        XCTAssertEqual(page.url?.query, "run=1")
        XCTAssertEqual(page.part, .headWithTail)
        guard page.part == .headWithTail else { return }
        page.showEnd(true)
        try await wait { !page.isLoading && page.part == .tail }
        let tail = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertEqual(tail as? String, "last")
    }

    func testExportOfAChangedFileRequiresAnotherTapAfterRefresh() async throws {
        var version = "first"
        let page = try await preview("report.md") { _ in
            .text(version, "text/plain", ["X-Herdr-File-Version": version])
        }
        let original = try await page.fileCopy()
        XCTAssertEqual(try Data(contentsOf: original.url), Data("first".utf8))
        lab.queue.sync { version = "later" }
        do {
            _ = try await page.fileCopy()
            XCTFail("shared a replacement without showing it")
            return
        } catch {}
        try await wait { !page.isLoading && page.note != nil }
        XCTAssertEqual(page.note, "文件刚刚变了，已换成最新的，请再分享一次")
        let text = try await page.web.evaluateJavaScript("document.body.textContent")
        XCTAssertEqual(text as? String, "later")
        let latest = try await page.fileCopy()
        XCTAssertEqual(try Data(contentsOf: latest.url), Data("later".utf8))
    }

    func testChangedHTMLCannotBeExportedOverAnEditedForm() async throws {
        var version = "first"
        let page = try await preview("form.html") { _ in
            .text("<input>", "text/html", ["X-Herdr-File-Version": version])
        }
        _ = try await page.web.evaluateJavaScript("document.querySelector('input').value = 'edit'")
        lab.queue.sync { version = "later" }
        do {
            _ = try await page.fileCopy()
            XCTFail("shared a replacement")
        } catch {}
        try await wait { !page.isLoading && page.note != nil }
        XCTAssertEqual(page.note, "网页可能有更新，刷新后查看。")
        let value = try await page.web.evaluateJavaScript("document.querySelector('input').value")
        XCTAssertEqual(value as? String, "edit")
    }

    func testCompleteNamedCopiesAndCleanup() async throws {
        let page = try await preview("index.html") { request in
            switch request.path {
            case "/": return .init(status: 404)
            case "/index.html": return .html("page")
            case "/short": return .text("prefix", "text/plain", ["X-Herdr-Truncated": "1"])
            case "/range": return .init(status: 206, body: Data([1]))
            case "/gone": return .init(status: 404)
            case "/cut": return .init(headers: ["Content-Type": "application/pdf"], body: Data(repeating: 0x41, count: 4000), truncate: 100)
            case "/gzip": return .init(headers: ["Content-Type": "text/plain", "Content-Encoding": "gzip"], body: Data([1, 2, 3]))
            default: return .init(headers: ["Content-Type": "application/octet-stream"], body: Data([0, 255, 12, 10]) + Data(request.path.utf8))
            }
        }
        let root = try XCTUnwrap(page.url).deletingLastPathComponent()
        for ext in ["pdf", "zip", "png", "txt"] {
            let name = "图 100%." + ext
            var copy: PageCopy? = try await PageCopy.fetch(root.appending(path: ext), name: name)
            let url = try XCTUnwrap(copy?.url)
            XCTAssertEqual(url.lastPathComponent, name)
            XCTAssertEqual(try Data(contentsOf: url), Data([0, 255, 12, 10]) + Data(("/" + ext).utf8))
            copy = nil
            XCTAssertFalse(FileManager.default.fileExists(atPath: url.deletingLastPathComponent().path))
        }
        for path in ["short", "range", "gone", "cut", "gzip"] {
            do {
                _ = try await PageCopy.fetch(root.appending(path: path), name: "report.txt")
                XCTFail("shared a partial copy: \(path)")
            } catch let issue as PageCopy.Issue {
                if path == "short" { XCTAssertEqual(issue, .truncated) }
            } catch {}
        }
        let short = try PageCopy(name: "../../notes.txt")
        XCTAssertEqual(short.url.lastPathComponent, "notes.txt")
        XCTAssertEqual(short.url.deletingLastPathComponent().deletingLastPathComponent().standardizedFileURL, PageCopy.folder.standardizedFileURL)
        try Data([0]).write(to: short.url)
        XCTAssertThrowsError(try short.check(length: 2))
        // Mounted files export exact bytes through fileCopy() and refuse vanished/cut copies.
        let pdfBytes = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 120, height: 120)).pdfData { ctx in
            ctx.beginPage()
            ("Atlas" as NSString).draw(at: CGPoint(x: 10, y: 10), withAttributes: [.font: UIFont.systemFont(ofSize: 16)])
        }
        var broken = false
        let pdfPage = try await preview("docs/report.pdf") { _ in
            broken ? .init(headers: ["Content-Type": "application/pdf"], body: pdfBytes, truncate: 16)
                   : .init(headers: ["Content-Type": "application/pdf"], body: pdfBytes)
        }
        let copied = try await pdfPage.fileCopy()
        XCTAssertEqual(copied.url.lastPathComponent, "report.pdf")
        XCTAssertEqual(try Data(contentsOf: copied.url), pdfBytes)
        broken = true
        do {
            _ = try await pdfPage.fileCopy()
            XCTFail("exported a cut PDF")
        } catch {}
        // Encoded downloads rely on WebKit framing instead of comparing compressed and decoded sizes.
        let gzipped = try XCTUnwrap(HTTPURLResponse(url: root.appending(path: "a.csv"), statusCode: 200, httpVersion: "HTTP/1.1",
                                                    headerFields: ["Content-Length": "10", "Content-Encoding": "gzip"]))
        XCTAssertThrowsError(try PageCopy.length(gzipped, allowEncoded: false))
        XCTAssertEqual(try PageCopy.length(gzipped, allowEncoded: true), -1)
    }

    func testOutsideRelativeTextPathIsRefused() async throws {
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let nonce = request.nonce else { return }
            let answer = HostMessage.decode(#"{"type":"web.file.error","nonce":"\#(nonce)","reason":"outside"}"#)!
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        pages.open(PageLink(.file(try XCTUnwrap(MacFile(link: "../outside.md"))), session: rig.id))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.problem != nil }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "../outside.md")
        XCTAssertEqual(page.problem, .file(.outside, name: "outside.md"))
    }

    func testALocalPageCanBeSharedAsPDF() async throws {
        let (_, page) = try await dashboard("document.title = 'Chart'")
        let copy = try await page.snapshot()
        XCTAssertEqual(copy.url.lastPathComponent, "Chart.pdf")
        XCTAssertTrue(try Data(contentsOf: copy.url).starts(with: Data("%PDF-".utf8)))
    }

    func testRelativeMarkdownLinksAndPicturesResolveAgainstOpenFile() async throws {
        let token = lab.share { request in
            if request.path.hasSuffix(".png") {
                return .init(headers: ["Content-Type": "image/png"], body: Data([0x89, 0x50, 0x4E, 0x47]))
            }
            return .text("""
            # Protocol
            [Interaction](interaction.md)
            [Guide](./guide.md)
            [Overview](../README.md)
            ![Diagram](diagram.png)
            [Escape](../../outside.md)
            """)
        }
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let name = request.path, let nonce = request.nonce else { return }
            if name.hasPrefix("../") {
                let answer = HostMessage.decode(#"{"type":"web.file.error","nonce":"\#(nonce)","reason":"outside"}"#)!
                Task { @MainActor in self?.rig.current.emit(answer) }
                return
            }
            let real = name.hasPrefix("./") ? String(name.dropFirst(2)) : name
            let baseName = (real as NSString).lastPathComponent
            let served: String
            if real.hasPrefix("/") || real.hasPrefix("~/") || real.lowercased().hasPrefix("file:") {
                served = "/" + (baseName.removingPercentEncoding ?? baseName)
            } else {
                served = "/" + real
            }
            let escaped = served.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? served
            let answer = HostMessage(type: "web.file.ready", nonce: nonce, token: token, path: escaped, name: baseName.removingPercentEncoding ?? baseName)
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        pages.open(PageLink(.file(try XCTUnwrap(MacFile(link: "docs/protocol-v2.md"))), session: rig.id))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.hasPainted && !page.isLoading && page.markdown != nil }
        let urls = try XCTUnwrap(page.markdown).blocks.flatMap { block -> [URL] in
            if case .paragraph(let text) = block.kind { return text.runs.compactMap(\.link) }
            return []
        }
        XCTAssertEqual(urls.count, 5)
        for (url, expectedRequest, expectedAddress) in [
            (urls[0], "./docs/interaction.md", "docs/interaction.md"),
            (urls[1], "./docs/guide.md", "docs/guide.md"),
            (urls[2], "./README.md", "README.md"),
            (urls[3], "docs/diagram.png", "docs/diagram.png")
        ] {
            let link = try XCTUnwrap(pages.link(url, session: page.origin))
            let resolved = page.resolved(link.address)
            guard case .file(let file) = resolved else { return XCTFail("expected file for \(url)") }
            XCTAssertEqual(file.requestPath, expectedRequest)
            XCTAssertEqual(file.path, expectedAddress)
        }
        // Opening a relative link inside docs/protocol-v2.md actually requests ./docs/interaction.md.
        let interaction = try XCTUnwrap(pages.link(urls[0], session: page.origin))
        page.open(page.resolved(interaction.address))
        try await wait { !page.isLoading && page.address == "docs/interaction.md" }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "./docs/interaction.md")

        // Escaping the session folder is still refused by the Mac.
        let escape = try XCTUnwrap(pages.link(urls[4], session: page.origin))
        page.open(page.resolved(escape.address))
        try await wait { page.problem != nil }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "../outside.md")
        XCTAssertEqual(page.problem, .file(.outside, name: "outside.md"))

        // Home, absolute and file: Markdown documents resolve relative links and pictures too.
        for (openPath, relativeTarget, wantPath) in [
            ("~/notes/sub/index.md", "../plan.md", "~/notes/plan.md"),
            ("~/notes/sub/index.md", "fig.png", "~/notes/sub/fig.png"),
            ("/Users/me/notes/sub/index.md", "../README.md", "/Users/me/notes/README.md"),
            ("file:///Users/me/My%20Notes/sub/index.md", "../other%20doc.md", "file:///Users/me/My%20Notes/other%20doc.md")
        ] {
            page.open(.file(try XCTUnwrap(MacFile(link: openPath))))
            try await wait { !page.isLoading && page.address == openPath }
            let target = PageAddress.file(try XCTUnwrap(MacFile(link: relativeTarget)))
            guard case .file(let resolved) = page.resolved(target) else { return XCTFail(openPath) }
            XCTAssertEqual(resolved.path, wantPath, openPath)
        }
    }

    func testQuickTapOnMarkdownResolvesAgainstRenderedDocumentPath() async throws {
        let token = lab.share { request in
            if request.path.hasSuffix(".png") {
                return .init(headers: ["Content-Type": "image/png"], body: Data([0x89, 0x50, 0x4E, 0x47]))
            }
            return .text("""
            # Index
            [Intro](sub/intro.md)
            [API](api.md)
            ![Diagram](diagram.png)
            """)
        }
        var holdIntro = true
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let name = request.path, let nonce = request.nonce else { return }
            if holdIntro && name == "./docs/sub/intro.md" { return }
            let real = name.hasPrefix("./") ? String(name.dropFirst(2)) : name
            let baseName = (real as NSString).lastPathComponent
            let answer = HostMessage(type: "web.file.ready", nonce: nonce, token: token, path: "/" + real, name: baseName)
            Task { @MainActor in self?.rig.current.emit(answer) }
        }
        pages.open(PageLink(.file(try XCTUnwrap(MacFile(link: "docs/index.md"))), session: rig.id))
        let page = try XCTUnwrap(pages.current)
        try await wait { page.hasPainted && !page.isLoading && page.markdownDocument != nil }
        let report = try XCTUnwrap(page.markdownDocument)
        XCTAssertEqual(report.path, "docs/index.md")
        let urls = report.page.blocks.flatMap { block -> [URL] in
            if case .paragraph(let text) = block.kind { return text.runs.compactMap(\.link) }
            return []
        }
        XCTAssertEqual(urls.count, 3)

        // Tap 1: start loading docs/sub/intro.md, which does not answer yet.
        let intro = try XCTUnwrap(pages.link(urls[0], session: page.origin))
        page.open(page.resolved(intro.address, beside: report.path))
        XCTAssertEqual(page.address, "docs/sub/intro.md")
        XCTAssertEqual(page.markdownDocument?.path, "docs/index.md")

        // Tap 2 before Mac answers: must still resolve against docs/index.md, not docs/sub/intro.md.
        let api = try XCTUnwrap(pages.link(urls[1], session: page.origin))
        let diagram = try XCTUnwrap(pages.link(urls[2], session: page.origin))
        guard case .file(let apiFile) = page.resolved(api.address),
              case .file(let apiFromReport) = page.resolved(api.address, beside: report.path),
              case .file(let diagramFile) = page.resolved(diagram.address) else { return XCTFail("expected files") }
        XCTAssertEqual(apiFile.path, "docs/api.md")
        XCTAssertEqual(apiFromReport.path, "docs/api.md")
        XCTAssertEqual(diagramFile.path, "docs/diagram.png")

        // Even while a web link is loading (so isFile is false), links in the rendered Markdown still resolve against docs/index.md.
        page.open(.web(try XCTUnwrap(URL(string: "https://example.invalid/slow"))))
        XCTAssertFalse(page.isFile)
        guard case .file(let whileWeb) = page.resolved(api.address) else { return XCTFail("expected file") }
        XCTAssertEqual(whileWeb.path, "docs/api.md")

        // Completing the second tap actually requests ./docs/api.md.
        holdIntro = false
        page.open(page.resolved(api.address, beside: report.path))
        try await wait { !page.isLoading && page.address == "docs/api.md" }
        XCTAssertEqual(rig.current.sent("web.file").last?.path, "./docs/api.md")
    }

    func testReopeningFileLinkShowsThatFileAndNotNavigatedTarget() async throws {
        let token = lab.share { request in
            switch request.path {
            case "/docs/other.md": return .text("# Other\n\nSecond document\n")
            case "/src/app.py": return .text((1...60).map { "line \($0)" }.joined(separator: "\n"))
            default: return .text("# Index\n\n[Other](other.md)\n")
            }
        }
        rig.current.onWrite = { [weak self] request in
            guard request.type == "web.file", let name = request.path, let nonce = request.nonce else { return }
            let real = name.hasPrefix("./") ? String(name.dropFirst(2)) : name
            let baseName = (real as NSString).lastPathComponent
            let answer = HostMessage(type: "web.file.ready", nonce: nonce, token: token, path: "/" + real, name: baseName)
            Task { @MainActor in self?.rig.current.emit(answer) }
        }

        // Open docs/index.md, follow link to docs/other.md, close, then reopen docs/index.md.
        let indexLink = PageLink(.file(try XCTUnwrap(MacFile(link: "docs/index.md"))), session: rig.id)
        pages.open(indexLink, from: rig.id)
        let first = try XCTUnwrap(pages.current)
        try await wait { first.hasPainted && !first.isLoading && first.address == "docs/index.md" }
        first.open(.file(try XCTUnwrap(MacFile(link: "docs/other.md"))))
        try await wait { !first.isLoading && first.address == "docs/other.md" }

        pages.close()
        try await wait { self.pages.current == nil }
        pages.open(indexLink, from: rig.id)
        let reopened = try XCTUnwrap(pages.current)
        XCTAssertFalse(reopened === first)
        try await wait { reopened.hasPainted && !reopened.isLoading && reopened.address == "docs/index.md" }

        // Immediate reopen while still sliding away also restores docs/index.md.
        reopened.open(.file(try XCTUnwrap(MacFile(link: "docs/other.md"))))
        try await wait { !reopened.isLoading && reopened.address == "docs/other.md" }
        pages.close()
        pages.open(indexLink, from: rig.id)
        let immediate = try XCTUnwrap(pages.current)
        XCTAssertFalse(immediate === reopened)
        try await wait { immediate.hasPainted && !immediate.isLoading && immediate.address == "docs/index.md" }

        // Navigating back to docs/index.md inside Preview lets the kept page be reused with Forward intact.
        immediate.open(.file(try XCTUnwrap(MacFile(link: "docs/other.md"))))
        try await wait { !immediate.isLoading && immediate.address == "docs/other.md" }
        immediate.goBack()
        try await wait { !immediate.isLoading && immediate.address == "docs/index.md" && immediate.canGoForward }
        pages.close()
        try await wait { self.pages.current == nil }
        pages.open(indexLink, from: rig.id)
        XCTAssertTrue(pages.current === immediate)
        XCTAssertTrue(immediate.canGoForward)

        // File link with a line number reopens at that line when the page moved to another line.
        let line10 = PageLink(.file(try XCTUnwrap(MacFile(link: "src/app.py:10"))), session: rig.id)
        pages.open(line10, from: rig.id)
        let codePage = try XCTUnwrap(pages.current)
        try await wait { codePage.hasPainted && !codePage.isLoading }
        codePage.open(.file(try XCTUnwrap(MacFile(link: "src/app.py:42"))))
        try await wait { !codePage.isLoading }
        pages.close()
        try await wait { self.pages.current == nil }
        pages.open(line10, from: rig.id)
        let backTo10 = try XCTUnwrap(pages.current)
        XCTAssertFalse(backTo10 === codePage)
        try await wait { backTo10.hasPainted && !backTo10.isLoading }
        let mark = try await backTo10.web.evaluateJavaScript("document.querySelector('mark')?.textContent")
        XCTAssertEqual(mark as? String, "line 10")

        // Ordinary web/local address still resumes where the person left it.
        let port = UInt16.random(in: 30_000...34_000)
        try lab.serve(port + 10_000) { request in .html("<body>path \(request.path)</body>") }
        let webLink = PageLink(.local(try XCTUnwrap(URL(string: "http://localhost:\(port)/"))), session: nil)
        pages.open(webLink)
        let webPage = try XCTUnwrap(pages.current)
        rig.current.emit(HostMessage(type: "web.ports", ports: [Int(port) + 10_000]))
        try await wait { webPage.hasPainted && !webPage.isLoading }
        let subURL = try XCTUnwrap(URL(string: "http://localhost:\(port)/sub"))
        webPage.open(.local(subURL))
        try await wait { !webPage.isLoading && webPage.url == subURL }
        pages.close()
        try await wait { self.pages.current == nil }
        pages.open(webLink)
        XCTAssertTrue(pages.current === webPage)
        XCTAssertEqual(webPage.url, subURL)
    }
}

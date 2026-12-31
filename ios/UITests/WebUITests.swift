import Network
import XCTest

/// Pages in the app, against a Mac inside of the test. The simulator shares its
/// loopback with the Mac, so every page runs 10000 ports higher than its address
/// says: nothing gets there without the tunnel.
final class WebUITests: WalkCase {
    private var host: TalkHost!
    private var lab: WebLab!
    private let session = "term_" + UUID().uuidString.prefix(8)
    /// Page, a second server of the same project, another host, https.
    private var page = Int.random(in: 30_000...38_000)
    private var api: Int { page + 1 }
    private var cdn: Int { page + 2 }
    private var safe: Int { page + 3 }
    private let offset = 10_000
    private var look = "dark"
    /// Bodies of forms and how often each page was asked for.
    private var posts: [String] = []
    private var visits: [String: Int] = [:]
    private let lock = NSLock()

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        lab = try WebLab()
        host.lab = lab
        // Before any page is asked for: it starts a server of its own.
        _ = outside
        look = ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark"
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
        lab.stop()
    }

    // MARK: Site

    private static let icons: Data = {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appending(path: "Resources/Icons.ttf")
        return (try? Data(contentsOf: file)) ?? Data()
    }()

    private func count(_ path: String) -> Int { lock.withLock { visits[path] ?? 0 } }

    private func site(_ request: WebLab.Request, dark: Bool = false) -> WebLab.Response {
        lock.withLock { visits[request.path, default: 0] += 1 }
        switch request.path.split(separator: "?").first.map(String.init) ?? "/" {
        case "/", "/dark": return .html(home(dark: request.path == "/dark"))
        case "/save":
            lock.withLock { posts.append(String(decoding: request.body, as: UTF8.self)) }
            return .html("<title>Saved</title><h1>Saved</h1><p>\(request.method) \(String(decoding: request.body, as: UTF8.self))</p>")
        case "/second": return .html("<title>Second</title><meta name=viewport content='width=device-width'><h1>The second page</h1>")
        case "/window": return .html("<title>Window</title><meta name=viewport content='width=device-width'><h1>The new window</h1>")
        case "/file.zip": return .init(headers: ["Content-Type": "application/zip"], body: Data([80, 75, 3, 4]))
        case "/slow":
            Thread.sleep(forTimeInterval: 1.6)
            return .html("<title>Slow</title><h1>It took a while</h1>")
        default: return .html("<title>404</title><h1>Not found</h1>", status: 404)
        }
    }

    private func home(dark: Bool) -> String {
        let rows = (1...60).map { "<section><h2>Row \($0)</h2><p>Harbor \($0), three ships and a crane.</p></section>" }.joined()
        return """
        <!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1"><title>Atlas</title>
        <link rel=stylesheet href="http://127.0.0.1:\(cdn)/style.css">
        <style>
        :root { --back: \(dark ? "#10131f" : "#ffffff"); --ink: \(dark ? "#e8eaf6" : "#1a1c28"); --card: \(dark ? "#1b2033" : "#f1f3fa") }
        body { margin: 0; padding: 20px; background: var(--back); color: var(--ink); font: 17px/1.5 -apple-system }
        section, form { background: var(--card); border-radius: 14px; padding: 12px 16px; margin: 12px 0 } h2 { margin: 0; font-size: 18px } p { margin: 2px 0 }
        a { color: \(dark ? "#9db4ff" : "#2b4bd8"); display: inline-block; padding: 8px 0; margin-right: 14px } input, button { font-size: 17px; padding: 8px }
        </style></head><body><h1>Atlas</h1>
        <p id=secure></p><p id=style></p><p id=font></p><p id=fetch></p><p id=socket></p><p id=stored></p><p id=width></p>
        <form method=post action=/save><input name=who value=Anna aria-label=Who> <button>Save</button></form>
        <a href="/second">Second page</a><a href="\(outside ?? "https://example.com/")">Outside</a><a target=_blank href="/window">New window</a>
        <a href="/file.zip">Archive</a><a download href="/second">Download</a><a href="http://lab-mac.local:\(page)/second">Other name</a><a href="#" onclick="again();return false">Ask again</a>
        \(rows)
        <script>
        const say = (id, text) => document.getElementById(id).textContent = text;
        say('secure', 'secure ' + isSecureContext + ' at ' + location.origin);
        localStorage.visits = 1 + Number(localStorage.visits || 0); say('stored', 'visit ' + localStorage.visits);
        const width = () => say('width', 'width ' + innerWidth); width(); addEventListener('resize', width);
        const again = () => fetch('http://localhost:\(api)/data').then(r => r.text()).then(t => say('fetch', 'answer ' + t), e => say('fetch', 'answer ' + e)); again();
        addEventListener('load', () => say('style', 'style ' + getComputedStyle(document.querySelector('h1')).letterSpacing));
        document.fonts.load('20px Lab').then(f => say('font', 'font ' + f.length), e => say('font', 'font ' + e));
        const ws = new WebSocket('ws://localhost:\(page)/live'); ws.onopen = () => ws.send('ping 7'); ws.onmessage = m => say('socket', 'socket ' + m.data); ws.onerror = () => say('socket', 'socket error');
        </script></body></html>
        """
    }

    /// An address of this Mac that the app does not know: for the phone it is the internet.
    private lazy var outside: String? = {
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0 else { return nil }
        defer { freeifaddrs(first) }
        var next = first
        while let item = next?.pointee {
            next = item.ifa_next
            guard item.ifa_addr?.pointee.sa_family == UInt8(AF_INET), String(cString: item.ifa_name).hasPrefix("en") else { continue }
            var name = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(item.ifa_addr, socklen_t(item.ifa_addr.pointee.sa_len), &name, socklen_t(name.count), nil, 0, NI_NUMERICHOST) == 0 else { continue }
            guard let port = try? lab.serve(everywhere: true, { _ in .html("<title>Elsewhere</title><meta name=viewport content='width=device-width'><h1>Somewhere else</h1><a href='/deeper'>Deeper</a>") }) else { return nil }
            return "http://\(String(cString: name)):\(port)/"
        }
        return nil
    }()

    private func serve(keepingAddress: Bool = false) throws {
        let sites: [WebLab.Handler] = [
            { [self] in site($0) },
            { [self] _ in
                lock.withLock { visits["api", default: 0] += 1 }
                return .text("42", "text/plain", ["Access-Control-Allow-Origin": "*"])
            },
            { request in
                request.path == "/style.css" ? .text("@font-face { font-family: Lab; src: url(/lab.ttf) } h1 { letter-spacing: 3px }", "text/css")
                    : .init(headers: ["Content-Type": "font/ttf", "Access-Control-Allow-Origin": "*"], body: Self.icons)
            }
        ]
        for attempt in 1...8 {
            let ports = [page, api, cdn].map { $0 + offset }
            var opened: [UInt16] = []
            do {
                for (port, site) in zip(ports, sites) { opened.append(try lab.serve(UInt16(port), site)) }
                host.listen(on: ports)
                return
            } catch {
                opened.forEach { lab.close($0) }
                guard case NWError.posix(.EADDRINUSE) = error, !keepingAddress, attempt < 8 else { throw error }
                page = Int.random(in: 30_000...38_000)
            }
        }
    }

    // MARK: Steps

    private func talk(_ text: String, before count: Int = 0) {
        let earlier = (0..<count).flatMap { [TalkHost.item("q\($0)", "user", ["text": "Question \($0)"]), TalkHost.item("a\($0)", "assistant", ["text": "Answer \($0), with a few words more than one line needs on a phone."])] }
        host.add(session, title: "Atlas site", items: earlier + [TalkHost.item("u", "user", ["text": "Build it"]), TalkHost.item("page", "assistant", ["text": text])])
    }

    private func open(_ more: String..., waits: Bool = true) {
        app.launchArguments = ["--fixture-port", String(host.port), "--web-offset", String(offset), "--screen", "session", "--session", session, "--appearance", look] + more
        app.launch()
        if waits { wait("draft", 12) }
    }

    private func link(_ label: String, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let link = app.links.matching(NSPredicate(format: "label CONTAINS %@", label)).firstMatch
        XCTAssertTrue(link.appears(within: 8), "No link “\(label)”", file: file, line: line)
        return link
    }

    private func see(_ text: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) {
        let found = app.webViews.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
        if !found.appears(within: seconds) {
            capture("unseen-" + text.filter(\.isLetter))
            XCTFail("“\(text)” is not on the page. There is: \(app.webViews.staticTexts.allElementsBoundByIndex.prefix(12).map(\.label))", file: file, line: line)
        }
    }

    private func press(_ label: String, file: StaticString = #filePath, line: UInt = #line) {
        let thing = app.webViews.descendants(matching: .any).matching(NSPredicate(format: "label == %@", label)).firstMatch
        XCTAssertTrue(thing.appears(within: 6), "No “\(label)” on the page", file: file, line: line)
        thing.tapAtRest()
    }

    private func says(_ text: String, _ id: String = "pageProblem", _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) {
        if !item(id).matches(NSPredicate(format: "label CONTAINS %@", text), within: seconds) {
            capture("unsaid-\(id)")
            XCTFail("“\(text)” is not said, but “\(item(id).exists ? item(id).label : "nothing")”", file: file, line: line)
        }
    }

    private func more(_ label: String) {
        tap("pageMore")
        let button = app.buttons[label].firstMatch
        XCTAssertTrue(button.appears(within: 4), "No “\(label)”")
        button.tap()
    }

    private var address: String { "http://localhost:\(page)" }

    // MARK: Tests

    /// Styles and fonts of another host, a second port, a socket, a form, storage.
    func testAPageOfTheMacIsTheRealThing() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        XCTAssertFalse(app.buttons["网页预览"].exists)
        tap("sessionMore")
        XCTAssertTrue(app.buttons["重命名"].firstMatch.appears(within: 4))
        XCTAssertFalse(app.buttons["网页预览"].exists)
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.45)).tap()
        settle()
        link("localhost:\(page)").tap()
        see("Atlas")
        // The menu opens at the first touch, before anything else was touched.
        tap("pageMore")
        XCTAssertTrue(app.buttons["拷贝网址"].firstMatch.appears(within: 3), "The menu does not open")
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.45)).tap()
        settle()
        see("secure true at \(address)")
        see("style 3px")
        see("font 1")
        see("answer 42")
        see("socket ping 7")
        see("visit ")
        settle()
        capture("web-local-\(look)")
        XCTAssertEqual(item("pageAddress").label, "Atlas，localhost:\(page)")
        let asked = Set(lab.targets)
        for port in [page, api, cdn] { XCTAssertTrue(asked.contains(String(port + offset)), "\(port) did not go through the tunnel: \(asked)") }
        press("Save")
        see("POST who=Anna")
        XCTAssertEqual(lock.withLock { posts }, ["who=Anna"])
        tap("pageBack")
        see("secure true")
        // Another name of the same Mac is the same page.
        press("Other name")
        see("The second page")
        says("localhost:\(page)/second", "pageAddress")
    }

    func testToTheInternetAndBack() throws {
        try XCTSkipIf(outside == nil, "This Mac has no address in a network")
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("Atlas")
        XCTAssertFalse(item("pageForward").exists)
        press("Outside")
        see("Somewhere else")
        tap("pageMore")
        XCTAssertTrue(app.buttons["用 Safari 打开"].firstMatch.appears(within: 4))
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.45)).tap()
        settle()
        tap("pageBack")
        see("secure true")
        tap("pageForward")
        see("Somewhere else")
        tap("pageBack")
        see("secure true")
        press("New window")
        see("The new window")
        tap("pageBack")
        see("secure true")
        press("Archive")
        says("file.zip", "pageDownload")
        capture("web-note-\(look)")
        tap("downloadClose")
        gone("pageDownload")
        see("secure true")
        press("Download")
        wait("pageDownload")
        XCTAssertFalse(item("pageDownload").label.contains("file.zip"))
        see("secure true")
    }

    /// A link to a website is opened here as well, not in Safari.
    func testALinkToTheInternetStaysInTheApp() throws {
        let site = try XCTUnwrap(outside)
        talk("Docs: \(site)deeper and [mail](mailto:anna@example.com)")
        open()
        link("deeper").tap()
        see("Somewhere else")
        XCTAssertEqual(lab.targets, [], "It does not go through the Mac")
        tap("pageClose")
        gone("pageContent")
        XCTAssertEqual(app.state, .runningForeground)
    }

    func testTheSamePageAtTheSamePlace() throws {
        try serve()
        talk("It runs at \(address)/", before: 12)
        open()
        let place = link("localhost:\(page)").frame
        link("localhost:\(page)").tap()
        see("Row 1")
        for _ in 0..<3 { item("pageContent").swipeUp() }
        settle(1.2)
        let visible = app.webViews.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Row '")).allElementsBoundByIndex.first { $0.isHittable }
        let row = try XCTUnwrap(visible), name = row.label, top = row.frame.minY
        XCTAssertNotEqual(name, "Row 1")
        let loads = count("/")
        tap("pageClose")
        gone("pageContent")
        XCTAssertEqual(link("localhost:\(page)").frame, place, "The conversation has not moved")
        settle(1)
        link("localhost:\(page)").tap()
        let again = app.webViews.staticTexts[name].firstMatch
        XCTAssertTrue(again.appears(within: 2))
        settle()
        XCTAssertEqual(again.frame.minY, top, accuracy: 1)
        XCTAssertEqual(count("/"), loads, "It was not loaded again")
        tap("pageClose")
        settle(1)
        // The assistant has worked on it since: the same page, but the new one.
        host.push(session, [TalkHost.item("later", "assistant", ["text": "Changed the colours."])])
        host.change(session, ["lastItem": "later"])
        settle()
        link("localhost:\(page)").tap()
        XCTAssertTrue(app.webViews.staticTexts[name].firstMatch.appears(within: 2))
        XCTAssertTrue(eventually(5) { count("/") == loads + 1 })
        settle(1.5)
        XCTAssertEqual(app.webViews.staticTexts[name].firstMatch.frame.minY, top, accuracy: 60, "Still at the same place")
        // What it stored is there after the app was closed.
        app.terminate()
        open()
        link("localhost:\(page)").tap()
        see("visit 3")
    }

    func testFiles() throws {
        let token = lab.share { request in
            switch request.path {
            case "/%E9%A1%B5%E9%9D%A2/index.html": return .html("<title>Report</title><meta name=viewport content='width=device-width'><h1>Report</h1><a href='more.html'>More</a><p id=o></p><script>o.textContent='origin '+location.host+' '+isSecureContext</script>")
            case "/%E9%A1%B5%E9%9D%A2/more.html": return .html("<meta name=viewport content='width=device-width'><h1>More of it</h1>")
            default: return .init(status: 404)
            }
        }
        host.share = { path in
            switch path {
            case "页面/index.html", "/Users/anna/site/页面/index.html": return .page(token: token, path: "/%E9%A1%B5%E9%9D%A2/index.html", name: "index.html")
            case ".lab/ui/late.html": return .no("access")
            case "../up.html": return .no("outside")
            default: return .no("missing")
            }
        }
        talk("Done: `页面/index.html`, [the same](/Users/anna/site/页面/index.html), `gone.html`, `.lab/ui/late.html`, [up](../up.html). The file index.html is short.")
        open()
        capture("web-links-\(look)")
        XCTAssertEqual(app.links.count, 5, "Prose is no link")
        link("页面/index.html").tap()
        see("Report")
        see("origin localhost:")
        XCTAssertEqual(item("pageAddress").label, "Report，index.html", "The name of the file and no port")
        capture("web-file-\(look)")
        press("More")
        see("More of it")
        says("more.html", "pageAddress")
        tap("pageBack")
        see("Report")
        tap("pageAddress")
        XCTAssertEqual(wait("addressField").value as? String, "页面/index.html")
        tap("addressCancel")
        tap("pageClose")
        gone("pageContent")
        link("the same").tap()
        see("Report")
        tap("pageClose")
        gone("pageContent")
        link("gone.html").tap()
        says("找不到 gone.html")
        capture("web-missing-\(look)")
        tap("pageClose")
        settle()
        link("late.html").tap()
        says("在 Mac 上点“允许”")
        XCTAssertEqual(item("pageRemedy").label, "再试一次")
        tap("pageClose")
        settle()
        link("up").tap()
        says("不在这个会话的文件夹里")
        XCTAssertEqual(host.askedFiles, ["页面/index.html", "/Users/anna/site/页面/index.html", "gone.html", ".lab/ui/late.html", "../up.html"])
    }

    func testAServerThatStartsLater() throws {
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        says("\(page) 端口上没有网页在运行")
        capture("web-silent-\(look)")
        tap("pageRemedy")
        says("\(page) 端口上没有网页在运行")
        try serve(keepingAddress: true)
        see("secure true")
    }

    func testAMacThatIsAwayAndComesBack() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        host.close(true)
        settle(3)
        link("localhost:\(page)").tap()
        says("还没连上 Mac")
        capture("web-offline-\(look)")
        host.close(false)
        see("secure true", 25)
        // The connection breaks while the page is open. It goes on by itself.
        host.drop()
        lab.cut()
        settle(3)
        press("Ask again")
        settle()
        see("answer 42")
        press("Second page")
        see("The second page", 12)
    }

    func testAnOldMacAndABusyPort() throws {
        host.lab = nil
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        says("版本太旧")
        capture("web-old-\(look)")
        host.lab = lab
        try serve(keepingAddress: true)
        tap("pageRemedy")
        see("secure true", 15)
        tap("pageClose")
        gone("pageContent")
        // Another app of the phone has the port.
        let busy = page + 7, socket = try lab.serve(UInt16(busy)) { _ in .html("Not the Mac") }
        try lab.serve(UInt16(busy + offset)) { _ in .html("<h1>The right one</h1>") }
        host.push(session, [TalkHost.item("busy", "assistant", ["text": "And http://localhost:\(busy)/"])])
        settle()
        link("localhost:\(busy)").tap()
        says("另一个 App 正占用 \(busy) 端口")
        lab.close(socket)
        tap("pageRemedy")
        see("The right one")
    }

    func testEveryWayToClose() throws {
        try serve()
        talk("It runs at \(address)/", before: 12)
        open()
        let place = link("localhost:\(page)").frame
        func shut(_ name: String, _ way: () -> Void) {
            link("localhost:\(page)").tap()
            see("Atlas")
            settle()
            way()
            gone("pageContent")
            settle()
            XCTAssertEqual(link("localhost:\(page)").frame, place, name)
            XCTAssertTrue(item("draft").isHittable, name)
        }
        shut("button") { tap("pageClose") }
        shut("edge") {
            app.coordinate(withNormalizedOffset: CGVector(dx: 0.002, dy: 0.5)).press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.85, dy: 0.5)))
        }
        shut("pull") {
            item("pageContent").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.25)).press(forDuration: 0.05, thenDragTo: item("pageContent").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.85)))
        }
        // A short pull comes back, and in the middle of a page a pull only scrolls.
        link("localhost:\(page)").tap()
        see("Atlas")
        settle()
        let web = item("pageContent")
        web.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3)).press(forDuration: 0.1, thenDragTo: web.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.42)), withVelocity: .slow, thenHoldForDuration: 0.3)
        settle()
        XCTAssertTrue(item("pageClose").isHittable)
        XCTAssertTrue(app.webViews.staticTexts["Atlas"].firstMatch.isHittable)
        web.swipeUp()
        web.swipeUp()
        settle()
        web.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3)).press(forDuration: 0.05, thenDragTo: web.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7)), withVelocity: .slow, thenHoldForDuration: 0.1)
        settle()
        XCTAssertTrue(item("pageClose").isHittable, "It has only scrolled")
    }

    func testEditingAFileAndSharingIt() throws {
        let token = lab.share { request in
            .html("<meta name=viewport content='width=device-width'><h1>Path " + request.path + "</h1>")
        }
        host.share = { path in .page(token: token, path: "/" + path, name: (path as NSString).lastPathComponent) }
        talk("See [report](docs/index.html).")
        open()
        link("report").tap()
        see("Path /docs/index.html")
        tap("pageAddress")
        wait("addressField").typeText("\n")
        gone("addressField")
        see("Path /docs/index.html")
        tap("pageAddress")
        wait("addressField").typeText("next.html\n")
        gone("addressField")
        see("Path /docs/next.html")
        XCTAssertEqual(host.askedFiles.last, "docs/next.html")
        tap("pageMore")
        for label in ["拷贝路径", "分享文件", "存到“文件”"] {
            XCTAssertTrue(app.buttons[label].firstMatch.appears(within: 4))
        }
    }

    func testLinksInShortAndLongMarkdownTablesOpenBesideTheFile() {
        let token = lab.share { request in
            let count = request.path == "/docs/grid.md" ? 9 : 300
            if request.path == "/docs/guide.md" { return .text("# Right folder") }
            let link = count == 9 ? "[More](list.md)" : "[Guide](guide.md)"
            let rows = (1...count).map { "| \($0) | \($0 == 9 ? link : "ok") |" }
            return .text("| Key | Value |\n|---|---|\n" + rows.joined(separator: "\n"))
        }
        host.share = { path in
            let clean = path.hasPrefix("./") ? String(path.dropFirst(2)) : path
            return .page(token: token, path: "/" + clean, name: (clean as NSString).lastPathComponent)
        }
        talk("See [Grid](docs/grid.md).")
        open()
        link("Grid").tap()
        XCTAssertTrue(labelled("表格，9 行").appears(within: 8))
        link("More").tap()
        link("Guide").tap()
        XCTAssertTrue(labelled("Right folder").appears(within: 8))
        XCTAssertEqual(host.askedFiles.suffix(2), ["./docs/list.md", "./docs/guide.md"])
    }

    func testMarkdownSourceSwitchAndLogEnd() throws {
        let token = lab.share { request in
            switch request.path {
            case "/docs/report.md":
                return .text("# Report Heading\n\n| ColA | ColB |\n|---|---|\n| 1 | 2 |\n")
            case "/src/app.py":
                return .text((1...80).map { "code line \($0)" }.joined(separator: "\n"), "text/plain; charset=utf-8")
            case "/build.log":
                let end = request.headers["x-herdr-tail"] == "1"
                return .text(end ? "final failure line" : "first log line", "text/plain; charset=utf-8",
                             ["X-Herdr-Truncated": "1", "X-Herdr-Tail": end ? "1" : "available"])
            case "/old.log":
                return .text("old host log head", "text/plain; charset=utf-8", ["X-Herdr-Truncated": "1"])
            default:
                return .init(status: 404)
            }
        }
        host.share = { path in
            let clean = path.hasPrefix("./") ? String(path.dropFirst(2)) : path
            return .page(token: token, path: "/" + clean, name: (clean as NSString).lastPathComponent)
        }
        talk("See [报告](docs/report.md), `src/app.py:42:7`, [日志](build.log), [旧日志](old.log).")
        open()
        link("报告").tap()
        XCTAssertTrue(labelled("Report Heading").appears(within: 8))
        says("源码", "pageSource")
        tap("pageSource")
        see("# Report Heading")
        says("排版", "pageSource")
        tap("pageSource")
        XCTAssertTrue(labelled("Report Heading").appears(within: 4))
        XCTAssertEqual(host.askedFiles.filter { $0 == "./docs/report.md" }.count, 1)
        tap("pageClose")
        gone("pageSource")
        link("42:7").tap()
        see("code line 42")
        XCTAssertEqual(host.askedFiles.last, "./src/app.py")
        tap("pageClose")
        gone("pageContent")
        link("日志").tap()
        see("first log line")
        says("只显示开头 1 MB", "pagePart")
        says("看末尾", "pageEnd")
        tap("pageEnd")
        see("final failure line")
        says("只显示末尾 1 MB", "pagePart")
        says("看开头", "pageEnd")
        tap("pageEnd")
        see("first log line")
        says("只显示开头 1 MB", "pagePart")
        tap("pageClose")
        gone("pagePart")
        link("旧日志").tap()
        see("old host log head")
        says("只显示开头 1 MB", "pagePart")
        XCTAssertFalse(item("pageEnd").exists)
    }

    /// The links stand further down: a tap at the very edge belongs to the system.
    func testIncompleteDownloadIsReportedAndNotShared() throws {
        try lab.serve(UInt16(page + offset)) { request in
            switch request.path {
            case "/":
                return .html("<title>Downloads</title><meta name=viewport content='width=device-width'><p style='margin:160px 20px'><a href='/broken.zip'>Broken</a> <a href='/good.zip'>Good</a></p>")
            case "/broken.zip":
                return .init(headers: ["Content-Type": "application/zip"], body: Data(repeating: 0x50, count: 4000), truncate: 2000)
            case "/good.zip":
                return .init(headers: ["Content-Type": "application/zip"], body: Data([80, 75, 3, 4, 1, 2]))
            default:
                return .init(status: 404)
            }
        }
        host.listen(on: [page + offset])
        talk("Open \(address)/")
        open()
        link("localhost:\(page)").tap()
        press("Broken")
        says("文件没有下载完整", "pageNote")
        XCTAssertFalse(item("pageDownload").exists)
        press("Good")
        says("good.zip", "pageDownload")
        tap("pageDownload")
        for label in ["分享文件", "存到“文件”"] {
            XCTAssertTrue(app.buttons[label].firstMatch.appears(within: 4))
        }
    }

    func testEditingTheAddress() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("Atlas")
        tap("pageAddress")
        let field = wait("addressField")
        XCTAssertEqual(field.value as? String, address + "/")
        settle()
        capture("web-editing-\(look)")
        field.typeText("nothing here\n")
        wait("addressProblem")
        tap("addressClear")
        field.typeText("localhost:\(page)/second\n")
        see("The second page")
        gone("addressField")
        tap("pageAddress")
        wait("addressField")
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.2)).tap()
        gone("addressField")
        see("The second page")
    }

    func testAHardwareKeyboard() throws {
        // Seen on iOS 27.3: not even a letter in the composer arrives there.
        try XCTSkipIf(hasHinge, "The Duo simulator does not hand over hardware keys")
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("Atlas")
        let loads = count("/")
        settle()
        app.typeKey("r", modifierFlags: .command)
        XCTAssertTrue(eventually(5) { count("/") > loads }, "Cmd-R")
        press("Second page")
        see("The second page")
        app.typeKey("[", modifierFlags: .command)
        see("secure true")
        app.typeKey("]", modifierFlags: .command)
        see("The second page")
        app.typeKey("l", modifierFlags: .command)
        wait("addressField")
        // XCTest does not deliver Escape, neither here nor in the composer.
        tap("addressCancel")
        gone("addressField")
        app.typeKey("w", modifierFlags: .command)
        gone("pageContent")
        wait("draft")
    }

    /// Nobody has signed the certificate. That is fine on the Mac itself only.
    func testHttpsOfTheMac() throws {
        let identity = try XCTUnwrap(WebLab.identity())
        try lab.serve(UInt16(safe + offset), identity: identity) { [self] _ in
            .html("<title>Safe</title><meta name=viewport content='width=device-width'><h1>Safe page</h1><p id=a></p><script>a.textContent='secure '+isSecureContext;const w=new WebSocket('wss://localhost:\(safe)/live');w.onopen=()=>w.send('safe 1');w.onmessage=m=>a.textContent+=' socket '+m.data;w.onerror=()=>a.textContent+=' socket error'</script>")
        }
        host.listen(on: [safe + offset])
        talk("It runs at https://localhost:\(safe)/")
        open()
        link("localhost:\(safe)").tap()
        see("Safe page")
        see("secure true")
        see("socket safe 1")
        tap("pageClose")
        gone("pageContent")
        // The same certificate from anywhere else is refused.
        guard let name = outside.flatMap({ URL(string: $0)?.host }) else { return }
        let port = try lab.serve(identity: identity, everywhere: true) { _ in .html("<h1>Not safe</h1>") }
        host.push(session, [TalkHost.item("other", "assistant", ["text": "Also https://\(name):\(port)/"])])
        settle()
        link("https://\(name)").tap()
        says("证书有问题")
        XCTAssertEqual(item("pageRemedy").label, "用 Safari 打开")
        capture("web-certificate-\(look)")
    }

    /// What a server prints when it starts stands in the output of a tool.
    func testAnAddressInTheOutputOfATool() throws {
        try serve()
        host.body("run", "> vite\n\n  VITE ready in 212 ms\n\n  Local:   \(address)/second\n" + (1...40).map { "line \($0)" }.joined(separator: "\n"))
        host.add(session, title: "Atlas site", items: [TalkHost.item("run", "tool", ["tool": "run", "label": "Start it", "sub": "npm run dev", "state": "ok", "more": true]),
                                                       TalkHost.item("end", "assistant", ["text": "It runs."])])
        open()
        labelled("Start it").tap()
        tap("output-run")
        let text = wait("readerText")
        settle()
        capture("web-reader-\(look)")
        let link = text.links.firstMatch
        XCTAssertTrue(link.appears(within: 4))
        link.tap()
        see("The second page")
        tap("pageClose")
        gone("pageContent")
        wait("readerText")
    }

    /// The page is faster than the list of ports. What it wants from another port
    /// with its first line works all the same.
    func testTheFirstLineMayAskForAnotherPort() throws {
        try serve()
        try lab.serve(UInt16(page + 8 + offset)) { [self] _ in
            .html("<title>Quick</title><meta name=viewport content='width=device-width'><script>fetch('http://localhost:\(api)/data').then(r=>r.text(),e=>'failed '+e).then(t=>{document.body.append('answer '+t)})</script><body><h1>Quick</h1>")
        }
        talk("It runs at http://localhost:\(page + 8)/")
        host.roundTrip = 0.4
        for _ in 0..<3 {
            let before = lab.accepted
            open()
            XCTAssertTrue(eventually(3) { lab.accepted > before && lab.idle == 1 })
            link("localhost:\(page + 8)").tap()
            see("answer 42")
        }
    }

    /// Many small servers say nothing about how long a file stays right. What the
    /// assistant has changed since must be there all the same.
    func testNothingOldIsShown() throws {
        let old = ["Last-Modified": "Mon, 01 Jun 2026 08:00:00 GMT", "Date": "Sun, 27 Dec 2026 08:00:00 GMT"]
        var round = 1
        try lab.serve(UInt16(page + offset)) { [self] request in
            lock.withLock {
                visits[request.path, default: 0] += 1
                if request.path == "/a.css" { return .text("h1 { letter-spacing: \(round)px }", "text/css", old) }
                if request.path == "/a.js" { return .text("document.getElementById('b').textContent = 'script \(round)'", "text/javascript", old) }
                return .init(headers: old.merging(["Content-Type": "text/html"]) { $1 }, body: Data("""
                <title>Round</title><meta name=viewport content='width=device-width'><link rel=stylesheet href=/a.css><h1>Round \(round)</h1><p id=a></p><p id=b></p><script src=/a.js></script>
                <script>addEventListener('load', () => a.textContent = 'style ' + getComputedStyle(document.querySelector('h1')).letterSpacing)</script>
                """.utf8))
            }
        }
        talk("It runs at \(address)/")
        for next in 1...3 {
            lock.withLock { round = next }
            // The third time the page is still in memory.
            if next < 3 { open() } else {
                tap("pageClose")
                gone("pageContent")
                host.push(session, [TalkHost.item("later", "assistant", ["text": "Changed it."])])
                host.change(session, ["lastItem": "later"])
                settle()
            }
            link("localhost:\(page)").tap()
            see("Round \(next)")
            see("style \(next)px")
            see("script \(next)")
        }
    }

    /// A link that leads nowhere does not take the page away.
    func testBackFromALinkThatLeadsNowhere() throws {
        try lab.serve(UInt16(page + offset)) { [self] _ in .html("<title>Start</title><meta name=viewport content='width=device-width'><h1>The start</h1><a href='http://localhost:\(page + 6)/'>Nowhere</a>") }
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("The start")
        XCTAssertFalse(item("pageBack").isEnabled)
        press("Nowhere")
        says("\(page + 6) 端口上没有网页在运行")
        XCTAssertEqual(item("pageAddress").label, "localhost:\(page + 6)")
        tap("pageBack")
        see("The start")
        XCTAssertEqual(item("pageAddress").label, "Start，localhost:\(page)")
    }

    /// The keyboard for a form comes over the page and squeezes nothing.
    func testTypingIntoAForm() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("Atlas")
        let field = app.webViews.textFields.firstMatch
        XCTAssertTrue(field.appears(within: 6))
        field.tap()
        field.typeText(" and Ben")
        settle()
        capture("web-form-\(look)")
        press("Save")
        see("and+Ben")
    }

    func testTheSecondPortIsTaken() throws {
        let other = try WebLab()
        defer { other.stop() }
        page = Int(other.tunnelPort) - offset - 1
        let first = UInt16(page + offset)
        try serve()
        XCTAssertFalse([page, api, cdn].contains(Int(other.tunnelPort) - offset))
        // Even the page that had already started has given its port back.
        try other.serve(first) { _ in .html("Free") }
    }

    func testTheBackground() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("answer 42")
        for seconds in [1.0, 6] {
            backgroundApp()
            settle(seconds)
            app.activate()
            // activate() can return while the other app is still sliding away.
            XCTAssertTrue(eventually(6) { app.state == .runningForeground && !item("privacyCover").exists })
            // At once, before the Mac has given a new lease.
            press("Second page")
            see("The second page", 12)
            tap("pageBack")
            see("secure true")
        }
    }

    /// Request cards, reports of workers and the terminal open pages as well.
    func testFromEverywhere() throws {
        try serve()
        let card = "term_card" + UUID().uuidString.prefix(4), shell = "term_sh" + UUID().uuidString.prefix(4)
        let worker: TalkHost.Message = ["id": "w1", "name": "Frege", "task": "Look at it", "backend": "codex", "state": "done", "round": 1, "startedAt": 1_790_000_000_000, "roundAt": 1_790_000_000_000, "endedAt": 1_790_000_100_000]
        host.report = "Look at \(address)/second"
        host.add(session, title: "Atlas site", items: [TalkHost.item("page", "assistant", ["text": "Working"])], crew: ["workers": [worker]])
        host.addWithoutRecord(String(card), title: "Ask", ["state": "needs_you", "prompt": ["id": "p", "fp": "f", "kind": "choice", "title": "Is \(address)/second fine?", "freeText": false, "assurance": "checked",
                                                          "options": [["id": "y", "label": "Yes", "role": "neutral"], ["id": "n", "label": "No", "role": "neutral"]]]])
        host.addWithoutRecord(String(shell), title: "Shell", ["agent": "shell", "state": "shell"])
        host.screen = "\u{1B}[2J\u{1B}[H\(address)/second\r\n$ "
        app.launchArguments = ["--fixture-port", String(host.port), "--web-offset", String(offset), "--appearance", look]
        app.launch()
        wait("inboxTitle", 12)
        // The card in the inbox. The question itself stays open.
        link("/second").tap()
        see("The second page")
        capture("web-from-inbox-\(look)")
        tap("pageClose")
        gone("pageContent")
        wait("inboxTitle")
        XCTAssertTrue(item("card-\(card)").exists)
        find("session-\(session)")
        tap("session-\(session)")
        tap("crewBar")
        tap("worker-w1")
        link("/second").tap()
        see("The second page")
        tap("pageClose")
        gone("pageContent")
        tap("panelDone")
        app.terminate()
        app.launchArguments = ["--fixture-port", String(host.port), "--web-offset", String(offset), "--appearance", look, "--screen", "terminal", "--session", String(shell)]
        app.launch()
        wait("terminalReady", 15).coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 90, dy: 8)).tap()
        see("The second page")
        capture("web-from-terminal-\(look)")
        tap("pageClose")
        gone("pageContent")
        wait("terminalReady")
    }

    func testComputerWidth() throws {
        try serve()
        talk("It runs at \(address)/")
        open()
        link("localhost:\(page)").tap()
        see("width ")
        func width() -> Int { Int(app.webViews.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'width '")).firstMatch.label.dropFirst(6)) ?? 0 }
        let phone = width()
        XCTAssertLessThan(phone, 500)
        more("按电脑宽度显示")
        XCTAssertTrue(eventually(8) { width() >= 900 }, "\(width())")
        capture("web-wide-\(look)")
    }

    /// The real host and worker of the Mac, see .lab/realhost.zsh: a page and a
    /// file whose names stand in the first two rows of a terminal.
    func testTheRealMac() throws {
        let values = ProcessInfo.processInfo.environment
        guard let port = values["HL_PORT"], let shell = values["HL_SHELL"], let site = values["HL_SITE"] else { throw XCTSkip("Needs the real host") }
        app.launchArguments = ["--fixture-port", port, "--web-offset", String(offset), "--appearance", look, "--screen", "terminal", "--session", shell, "--meter"]
        app.launch()
        let screen = wait("terminalReady", 30)
        settle(2)
        capture("real-terminal")
        screen.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 90, dy: 8)).tap()
        see("Harbor", 15)
        see("origin http://localhost:\(site) secure true")
        see("second port forty-two")
        print("TIME real host, content", item("pageMeter").label)
        capture("real-page")
        press("Second page")
        see("The second page")
        tap("pageBack")
        see("Harbor")
        tap("pageClose")
        gone("pageContent")
        settle(1)
        wait("terminalReady").coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 90, dy: 26)).tap()
        see("File report", 15)
        see("style 4px")
        XCTAssertEqual(item("pageAddress").label, "报告，index.html")
        capture("real-file")
    }

    /// Pictures of every pose, for a light and a dark page.
    func testHowItLooks() throws {
        try serve()
        talk("The site runs at \(address)/ and the dark one at \(address)/dark. Everything else is in `docs/report.html`.", before: 6)
        open()
        for (name, target) in [("light", "localhost:\(page)/ "), ("dark", "/dark")] {
            let link = name == "light" ? app.links.matching(NSPredicate(format: "label ENDSWITH %@", "\(page)/")).firstMatch : self.link(target)
            XCTAssertTrue(link.appears(within: 6))
            link.tap()
            see("answer 42")
            settle(1)
            capture("look-\(look)-\(name)-folded")
            if hasHinge {
                pose(.wide)
                settle(1.4)
                XCTAssertLessThan(item("draft").frame.maxX, item("pageContent").frame.minX, "Side by side")
                capture("look-\(look)-\(name)-wide")
                pose(.tall)
                settle(1.4)
                capture("look-\(look)-\(name)-tall")
                pose(.outer)
                settle(1.4)
            } else {
                XCUIDevice.shared.orientation = .landscapeLeft
                settle(1.6)
                capture("look-\(look)-\(name)-landscape")
                XCUIDevice.shared.orientation = .portrait
                settle(1.4)
            }
            see("answer 42")
            tap("pageClose")
            gone("pageContent")
            settle()
        }
    }

    func testLargeText() throws {
        try serve()
        talk("It runs at \(address)/")
        open("-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXL")
        link("localhost:\(page)").tap()
        see("secure true")
        settle(1)
        capture("web-large-\(look)")
        for id in ["pageClose", "pageAddress", "pageReload", "pageMore"] { XCTAssertTrue(item(id).isHittable, id) }
        tap("pageAddress")
        wait("addressField")
        settle()
        capture("web-large-editing-\(look)")
    }

    /// The way to the Mac is there before the tap, only when a link to it is in sight.
    func testTheWayIsReadyBeforeTheTap() throws {
        try serve()
        talk("It runs at \(address)/", before: 12)
        open()
        func idle(_ count: Int, _ what: String) {
            XCTAssertTrue(eventually(6) { lab.idle == count }, "\(what): \(lab.idle) of \(lab.accepted)")
        }
        idle(1, "The link is in sight")
        for _ in 0..<3 { app.swipeDown() }
        idle(0, "It has scrolled away")
        for _ in 0..<4 { app.swipeUp() }
        idle(1, "It is back")
        XCTAssertTrue(eventually(6) { lab.ready(for: 0.5) == 1 })
        let before = lab.accepted
        link("localhost:\(page)").tap()
        see("Atlas")
        XCTAssertGreaterThan(lab.ages.first ?? 0, 0.5, "The first request goes over the connection that stood ready")
        settle(5)
        idle(1, "One stays while the page is open")
        print("READY \(before) before, \(lab.accepted) after, ages \(lab.ages)")
        tap("pageClose")
        gone("pageContent")
        settle(1.5)
        idle(1, "And it is there for the next tap")
        link("localhost:\(page)").tap()
        see("Atlas")
        backgroundApp()
        idle(0, "In the background")
    }

    /// One request over a connection whose handshake is over, in milliseconds. The
    /// times below rest on it, so it is measured where and when they are.
    private func delay(to port: UInt16) -> Int {
        let link = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(link) }
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = lab.tunnelPort.bigEndian
        address.sin_addr.s_addr = INADDR_LOOPBACK.bigEndian
        let isOpen = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(link, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        guard isOpen == 0 else { return -1 }
        // The phone's connection and this one have both finished their handshake.
        guard eventually(lab.roundTrip + 0.3, { lab.ready() == 2 }) else { return -1 }
        let words = "HL1 \(lab.ticket) \(port)\nGET / HTTP/1.1\r\nHost: x\r\n\r\n", start = ContinuousClock.now
        guard send(link, words, words.utf8.count, 0) > 0 else { return -1 }
        var bytes = [UInt8](repeating: 0, count: 65_536), all = ""
        while !all.contains("</h1>") {
            let count = recv(link, &bytes, bytes.count, 0)
            guard count > 0 else { return -1 }
            all += String(decoding: bytes[0..<count], as: UTF8.self)
        }
        return Int(start.duration(to: .now) / .milliseconds(1))
    }

    /// From the lifted finger to the first change and to the first content.
    func testHowLongItTakes() throws {
        try serve()
        try lab.serve(UInt16(page + 5 + offset)) { _ in .html("<title>Plain</title><h1>Plain</h1>") }
        talk("Full \(address)/ and plain http://localhost:\(page + 5)/")
        var lines: [String] = []
        for delay in ProcessInfo.processInfo.environment["HL_DELAYS"]?.split(separator: ",").compactMap({ Int($0) }) ?? [40, 300, 600] {
            host.roundTrip = Double(delay) / 1000
            lab.roundTrip = Double(delay) / 1000
            for (name, port) in [("plain", page + 5), ("full", page)] {
                for round in 1...3 {
                    let before = lab.accepted
                    open("--meter")
                    let target = link("localhost:\(port)")
                    // Calibrate with the link on screen and the same head start as in testTheWayIsReadyBeforeTheTap.
                    XCTAssertTrue(eventually(3) {
                        lab.accepted > before && lab.idle == 1 && lab.ready(for: 0.5) == 1 && target.isHittable
                    }, "No connection ready before the tap")
                    let real = self.delay(to: UInt16(page + 5 + offset))
                    XCTAssertEqual(Double(real), Double(delay), accuracy: 30, "The measuring itself is wrong")
                    let came = lab.accepted
                    target.tap()
                    XCTAssertTrue(item("pageMeter").matches(NSPredicate(format: "label != '-'"), within: 15))
                    let first = item("meter").label.split(separator: " ").first.map(String.init) ?? "-"
                    let content = item("pageMeter").label
                    lines.append("TIME \(delay) ms\t\(name)\t\(round)\tfirst change \(first)\tcontent \(content)\tdelay \(real), age of the first \(String(format: "%.1f", lab.ages.dropFirst().first ?? 0)) s, came \(lab.accepted - came)")
                    XCTAssertLessThanOrEqual(Int(first) ?? 999, 150)
                    if round == 3 {
                        tap("pageClose")
                        gone("pageContent")
                        let again = link("localhost:\(port)")
                        // The page can leave several spare connections for the next tap.
                        XCTAssertTrue(eventually(1) { lab.ready() > 0 && again.isHittable }, "No way back to the page, \(lab.idle) idle")
                        again.tap()
                        XCTAssertTrue(item("pageMeter").matches(NSPredicate(format: "label != '-' AND label != %@", content), within: 5))
                        lines.append("TIME \(delay) ms\t\(name)\tagain\tfirst change \(item("meter").label.split(separator: " ").first ?? "-")\tcontent \(item("pageMeter").label)")
                    }
                }
            }
        }
        print(lines.joined(separator: "\n"))
        let note = XCTAttachment(string: lines.joined(separator: "\n"))
        note.lifetime = .keepAlways
        add(note)
    }
}

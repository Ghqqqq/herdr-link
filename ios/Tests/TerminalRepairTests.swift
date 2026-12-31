import UIKit
import XCTest
@testable import HerdrLink

@MainActor final class TerminalRepairTests: XCTestCase {
    private var rig: Rig!
    private var store: AppStore!
    private var session: TerminalSession!
    private var agent: AgentKind = .codex

    override func setUp() async throws {
        rig = Rig()
        store = try rig.online()
        session = TerminalSession(id: rig.id, link: store.terminal(rig.id), canvas: TerminalCanvas(size: 13),
                                  predicts: false, accepts: { true }, occupant: { [unowned self] in (self.agent, "here") })
        session.canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        session.canvas.layoutIfNeeded()
        open()
    }

    override func tearDown() async throws { session.end() }

    private func open() {
        session.open()
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, features: ["term.keys"], view: session.link.view))
        session.readyChanged(true, online: true)
        frame(48, 30)
    }

    private func frame(_ cols: Int, _ rows: Int, full: Bool = true) {
        rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: cols, rows: rows, full: full, bytes: Data("$ ".utf8), view: session.link.view))
    }

    func testModifiedKeys() throws {
        func key(_ code: UIKeyboardHIDUsage, _ flags: UIKeyModifierFlags, _ plain: String = "") -> CatcherView.Meaning? {
            CatcherView.meaning(code: code, characters: "", plain: plain, flags: flags, composes: false)
        }
        let newline = ControlKey(rawValue: "ctrl-j")
        XCTAssertEqual(ControlKey(control: "j"), newline)
        XCTAssertEqual(key(.keyboardReturnOrEnter, []), .key(.enter))
        XCTAssertEqual(key(.keyboardReturnOrEnter, .shift), .key(newline))
        XCTAssertEqual(key(.keypadEnter, .shift), .key(newline))
        XCTAssertEqual(key(.keyboardJ, .control, "j"), .key(newline))
        XCTAssertEqual(key(.keyboardLeftArrow, .shift), .key(ControlKey(rawValue: "shift-left")))
        XCTAssertEqual(key(.keyboardRightArrow, .shift), .key(ControlKey(rawValue: "shift-right")))
        XCTAssertEqual(key(.keyboardUpArrow, .shift), .key(ControlKey(rawValue: "shift-up")))
        XCTAssertEqual(key(.keyboardDownArrow, .alternate), .key(ControlKey(rawValue: "alt-down")))
        XCTAssertEqual(key(.keyboardLeftArrow, .control), .key(ControlKey(rawValue: "ctrl-left")))
        let catcher = session.canvas.catcher
        catcher.keyboard = session.keyboard
        var pressed: [ControlKey] = []
        catcher.pressed = { pressed.append($0) }
        session.keyboard.holdsControl = true
        catcher.insertText("j")
        XCTAssertEqual(pressed, [newline])
        for kind: AgentKind in [.codex, .claude, .agy] {
            agent = kind
            XCTAssertTrue(ControlHint.hints(for: kind).contains { $0.letter == "j" && $0.text == "换行" })
            XCTAssertTrue(session.press(newline))
            let sent = try XCTUnwrap(rig.current.sent("term.key").last)
            XCTAssertEqual(sent.key, kind == .codex ? "ctrl-j" : "newline")
            XCTAssertEqual(sent.agent, kind)
            XCTAssertEqual(sent.to, "here")
            XCTAssertTrue(session.press(.enter))
            XCTAssertEqual(rig.current.sent("term.key").last?.key, "enter")
        }
        agent = .shell
        XCTAssertFalse(session.press(newline), "A shell Return must go through review")
    }

    func testLeaveWithUnansweredKeys() {
        XCTAssertTrue(session.type("tail"))
        XCTAssertTrue(session.press(.enter))
        session.rest()
        open()
        XCTAssertTrue(session.hasLostKeys)
        XCTAssertEqual(rig.current.sent("term.text").count, 1)
        XCTAssertEqual(rig.current.sent("term.key").count, 1)
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
    }

    func testLegacyBridgeCannotTurnANewlineIntoReturn() {
        session.rest()
        session.open()
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: session.link.view))
        session.readyChanged(true, online: true)
        frame(48, 30)
        XCTAssertTrue(session.press(.newline))
        XCTAssertTrue(session.press(.shiftLeft))
        XCTAssertFalse(session.press(ControlKey(rawValue: "ctrl-right")))
        agent = .claude
        XCTAssertFalse(session.press(.newline))
        agent = .agy
        XCTAssertFalse(session.press(.newline))
        XCTAssertTrue(session.press(.enter))
        XCTAssertEqual(rig.current.sent("term.key").compactMap(\.key), ["ctrl-j", "shift-left", "enter"])
    }

    func testCandidateStopsAccessoryKeys() async throws {
        let catcher = session.canvas.catcher
        catcher.composing = session.compose
        agent = .shell
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: session.link.view))
        rig.current.emit(HostMessage(type: "term.echo", id: rig.id, n: 1, echo: true, view: session.link.view))
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(session.isTrusted)
        XCTAssertTrue(session.type("x"))
        XCTAssertTrue(session.isFamiliar)
        catcher.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        for kind: AgentKind in [.shell, .codex] {
            agent = kind
            XCTAssertFalse(session.press(.enter))
            XCTAssertFalse(session.press(.left))
            XCTAssertFalse(session.type("/"))
            XCTAssertNotNil(session.paste(try XCTUnwrap(TerminalPaste("paste")), for: session.target)?.note)
        }
        XCTAssertNotNil(catcher.markedTextRange)
        XCTAssertEqual(rig.current.sent("term.key").count, 1)
        XCTAssertEqual(rig.current.sent("term.text").count, 1)
        catcher.insertText("你")
        XCTAssertTrue(session.press(.enter))
    }

    func testHeredocAndInterruptedBlanks() throws {
        agent = .shell
        let lines = ["cat <<'END'", "\tfirst", ""] + Array(repeating: "next", count: 196) + ["END"]
        let paste = try XCTUnwrap(TerminalPaste(lines.joined(separator: "\r\n")))
        let draft = try XCTUnwrap(session.paste(paste, for: session.target))
        XCTAssertTrue(draft.note?.contains("制表符") == true)
        XCTAssertEqual(draft.steps.lineCount, 200)
        XCTAssertEqual(draft.steps.filter { $0 == .enter }.count, 200)
        XCTAssertEqual(draft.steps.text, paste.text)
        XCTAssertTrue(paste.text.contains("    first\n\nnext"))
        let rest = PasteResult(reason: .stopped, rest: [.enter, .enter, .text("END"), .enter])
        XCTAssertEqual(rest.rest.text, "\n\nEND")
        XCTAssertEqual(rest.rest.lineCount, 3)
        XCTAssertFalse(rest.canGoOn)
        XCTAssertTrue(try XCTUnwrap(TerminalPaste("a\tb")).needsReview)
    }

    func testOversizeHasNoAssistantPrefix() throws {
        let paste = try XCTUnwrap(TerminalPaste(String(repeating: "x", count: TerminalPaste.mostBytes + 1)))
        let draft = try XCTUnwrap(session.paste(paste, for: session.target))
        XCTAssertNotNil(draft.problem)
        XCTAssertTrue(draft.text.isEmpty)
        XCTAssertFalse(draft.runs)
        XCTAssertTrue(rig.current.sent("term.text").isEmpty)
    }

    func testHistoryWrapsOnlyAtTheEdge() {
        frame(24, 12)
        let canvas = session.canvas
        let url = "http://localhost:8080/a"
        let wide = String(repeating: "中", count: 12)
        let rows = [url, "done", url + "b", "cd", wide, "続", "short ", "next", "中", "文"]
        canvas.showHistory(rows, hasMore: false, limit: 384)
        canvas.choose(TerminalSelection(from: .init(row: -rows.count, col: 0), to: .init(row: -1, col: 24)))
        XCTAssertEqual(canvas.selectedText, "\(url)\ndone\n\(url)bcd\n\(wide)続\nshort\nnext\n中\n文")
        XCTAssertEqual(canvas.link(at: .init(row: 1_000_000, col: 8))?.absoluteString, url)
        XCTAssertEqual(canvas.link(at: .init(row: 1_000_002, col: 8))?.absoluteString, url + "bcd")
    }

    func testResizeWaitsForMatchingFullFrame() {
        let link = session.link
        link.resize(cols: 60, rows: 20)
        link.resize(cols: 72, rows: 18)
        frame(60, 20)
        frame(72, 18, full: false)
        rig.clock.advance(3600)
        let sizes = rig.current.sent("term.size")
        XCTAssertGreaterThan(sizes.count, 2)
        XCTAssertTrue(sizes.dropFirst().allSatisfy { $0.cols == 72 && $0.rows == 18 && $0.view == link.view })
        frame(72, 18)
        rig.clock.advance(4000)
        XCTAssertEqual(rig.current.sent("term.size").count, sizes.count)
        XCTAssertTrue(link.ready)
    }

    func testUnansweredResizeClosesOnlyTheOldView() {
        let link = session.link
        link.resize(cols: 72, rows: 18)
        let old = link.view
        rig.clock.advance(12000)
        XCTAssertFalse(link.ready)
        XCTAssertEqual(rig.current.sent("term.close").map(\.view), [old])
        if let t = rig.current.sent("ping").last?.t { rig.current.emit(HostMessage(type: "pong", t: t)) }
        open()
        XCTAssertNotEqual(link.view, old)
        rig.clock.advance(4000)
        XCTAssertTrue(link.ready)
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
    }

    func testLargeFontInSplitPane() {
        let canvas = TerminalCanvas(size: 24)
        defer { canvas.close() }
        let full = canvas.ink.x(24)
        canvas.frame = CGRect(x: 0, y: 0, width: 242, height: 500)
        canvas.layoutIfNeeded()
        XCTAssertLessThanOrEqual(canvas.ink.x(24), canvas.bounds.width)
        canvas.frame.size.width = 600
        canvas.layoutIfNeeded()
        XCTAssertEqual(canvas.ink.x(24), full)
    }

    func testRefusedBeforeReadyWithAndWithoutAPicture() throws {
        for cached in [false, true] {
            let rig = Rig(), store = try rig.online(), rack = TerminalRack(store: store)
            let terminal = rack.session(rig.id), canvas = terminal.canvas
            defer { rack.forget() }
            if cached { canvas.recall(session.canvas.latest, history: []) }
            canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
            canvas.layoutIfNeeded()
            terminal.open()
            let view = terminal.link.view
            XCTAssertGreaterThan(view, 0)
            rig.current.emit(HostMessage(type: "term.closed", id: rig.id, code: "busy", view: view + 1))
            XCTAssertFalse(terminal.isLost)
            rig.current.emit(HostMessage(type: "term.closed", id: rig.id, code: "busy", view: view))
            XCTAssertTrue(terminal.isLost)
            XCTAssertEqual(terminal.closeCode, "busy")
            XCTAssertFalse(terminal.isLive)
            XCTAssertEqual(canvas.hasPicture, cached)
            terminal.open()
            XCTAssertFalse(terminal.isLost)
            XCTAssertNil(terminal.closeCode)
            XCTAssertNotEqual(terminal.link.view, view)
            rig.current.emit(HostMessage(type: "term.closed", id: rig.id, code: "busy", view: view))
            XCTAssertFalse(terminal.isLost)
            XCTAssertEqual(rig.current.sent("term.open").count, 2)
        }
    }

    func testDrawerFitsBothKeyRowsAndReturnsToItsShare() throws {
        let route = Route(session: rig.id, terminal: true, share: 0.46)
        var phone = Screenful(size: CGSize(width: 402, height: 874))
        phone.insets.top = 54
        let normal = Arrangement(phone, route: route)
        for extra in [false, true] {
            for size in [13, TerminalInk.sizes.upperBound] {
                let line = TerminalInk(size: size, scale: 3).cell.height
                let keys = KeyBar.typing(extra: extra)
                XCTAssertEqual(keys, extra ? 114 : 62)
                phone.typingRoom = Drawer.room(keys: keys, line: line, hasRail: false)
                let typed = Arrangement(phone, route: route, typing: 366)
                let drawer = try XCTUnwrap(typed.slots[.terminal])
                XCTAssertGreaterThanOrEqual(drawer.drawer - 366 - 54 - keys - 6 - 8, 7 * line)
                XCTAssertGreaterThanOrEqual(drawer.frame.minY, phone.insets.top + Size.touch)
                XCTAssertEqual(typed.slots[.session]?.drawer, drawer.drawer)
                XCTAssertEqual(Arrangement(phone, route: route), normal)
            }
        }
        phone.size.height = 678
        XCTAssertGreaterThanOrEqual(try XCTUnwrap(Arrangement(phone, route: route, typing: 366).slots[.terminal]).frame.minY, phone.insets.top + Size.touch)
    }

    func testPagingToTheFirstOfFifteenHundredLines() throws {
        let canvas = session.canvas, lines = (1...1500).map { "line \($0)" }
        canvas.showHistory(Array(lines.suffix(384)), hasMore: true, limit: 384)
        var asked = rig.current.sent("term.history").count
        for step in 0..<100 {
            if step.isMultiple(of: 2) { canvas.page(older: true) }
            else { XCTAssertTrue(canvas.accessibilityScroll(.down)) }
            let requests = rig.current.sent("term.history")
            if requests.count > asked {
                let limit = try XCTUnwrap(requests.last?.lines)
                let first = canvas.accessibilityContent(forLineNumber: 0)
                canvas.showHistory(Array(lines.suffix(limit)), hasMore: lines.count > limit, limit: limit)
                XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), first)
                asked = requests.count
            }
            if canvas.contentOffset.y == 0 { break }
        }
        XCTAssertEqual(rig.current.sent("term.history").compactMap(\.lines), [384, 1152, 2048])
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "line 1")
    }

    func testPagingAnnouncesTheLineAndByteLimitsOnce() {
        for lines in [(1...2048).map(String.init), (1...434).map { String($0) + String(repeating: "字", count: 199) }] {
            let canvas = session.canvas
            var notes: [String] = []
            canvas.historyNotice = { notes.append($0) }
            canvas.showHistory(lines, hasMore: true, limit: 2048)
            canvas.contentOffset.y = 0
            let asked = rig.current.sent("term.history").count
            canvas.page(older: true)
            XCTAssertTrue(canvas.accessibilityScroll(.down))
            XCTAssertEqual(notes.count, 1)
            XCTAssertEqual(rig.current.sent("term.history").count, asked)
        }
    }

    func testCopyWrappedLinkAndScreenOrRows() throws {
        let canvas = session.canvas
        let url = "https://example.org/abcdef"
        let text = "中 " + url + " 末"
        canvas.show(.init(bytes: Data((text + "\r\n换行").utf8), cols: 24, rows: 10, full: true))
        XCTAssertEqual(canvas.visibleText, text + "\n换行")
        XCTAssertEqual(canvas.visibleRowsText, "中 https://example.org/a\nbcdef 末\n换行")
        for point in [TerminalPoint(row: 1_000_000, col: 6), TerminalPoint(row: 1_000_001, col: 2)] {
            XCTAssertTrue(canvas.select(at: point))
            XCTAssertEqual(canvas.selectedText, url)
            XCTAssertEqual(canvas.selectedLink?.absoluteString, url)
            canvas.clearSelection()
            XCTAssertNil(canvas.selectedLink)
        }
    }

    func testCopyFileLinkAsPath() throws {
        let canvas = session.canvas
        let source = "\u{1B}]8;;/tmp/demo.swift#L17C4\u{7}source\u{1B}]8;;\u{7}"
        for (text, expected) in [("/tmp/demo.pdf", "/tmp/demo.pdf"), ("/tmp/图.png", "/tmp/图.png"),
                                 ("/tmp/photo%20copy.jpg", "/tmp/photo copy.jpg"), (source, "/tmp/demo.swift:17:4")] {
            canvas.show(.init(bytes: Data(text.utf8), cols: 24, rows: 10, full: true))
            let point = TerminalPoint(row: 1_000_000, col: 3)
            let file = try XCTUnwrap(canvas.link(at: point).flatMap(MacFile.init(url:)))
            XCTAssertTrue(canvas.select(at: point))
            let copied = try XCTUnwrap(canvas.selectedLinkText)
            XCTAssertEqual(copied, expected)
            XCTAssertEqual(PageAddress.typed(copied), .file(file))
            canvas.clearSelection()
        }
    }

    func testLongLinkFromFirstMiddleAndLastRows() {
        let canvas = session.canvas
        let url = "https://example.org/page?signature=" + String(repeating: "x", count: 210) + "&end=1_"
        func check(_ row: Int) {
            let point = TerminalPoint(row: 1_000_000 + row, col: 6)
            XCTAssertEqual(canvas.link(at: point)?.absoluteString, url)
            XCTAssertTrue(canvas.select(at: point))
            XCTAssertEqual(canvas.selectedText, url)
            XCTAssertEqual(canvas.selectedLinkText, url)
            canvas.clearSelection()
        }
        canvas.show(.init(bytes: Data(("中 " + url + " 末\r\nnext").utf8), cols: 24, rows: 20, full: true))
        for row in [0, 5, 10] { check(row) }
        // The start has gone into history and only the last three rows are live.
        canvas.show(.init(bytes: Data(url.dropFirst(192).utf8), cols: 24, rows: 20, full: true))
        canvas.showHistory((0..<8).map { String(url.dropFirst($0 * 24).prefix(24)) }, hasMore: true, limit: 384)
        for row in [0, 5, 10] { check(row) }
    }

    func testNoLinkActionForAnUnseenEnd() {
        let canvas = session.canvas
        let url = "https://example.org/" + String(repeating: "a", count: 1570)
        let edge = String(url.prefix(192))
        let point = TerminalPoint(row: 1_000_000, col: 4)
        for (text, rows) in [(edge, 8), (url, 80), ("localhost:5173/" + String(repeating: "b", count: 1560), 80)] {
            canvas.show(.init(bytes: Data(text.utf8), cols: 24, rows: rows, full: true))
            XCTAssertNil(canvas.link(at: point))
            XCTAssertTrue(canvas.select(at: point))
            XCTAssertNil(canvas.selectedLinkText)
            XCTAssertFalse(canvas.selectedText.isEmpty)
            canvas.clearSelection()
        }
        // The same eight full rows followed by a blank row have a known end.
        canvas.show(.init(bytes: Data(edge.utf8), cols: 24, rows: 9, full: true))
        XCTAssertEqual(canvas.link(at: point)?.absoluteString, edge)
        let nearLimit = String(url.prefix(1500))
        canvas.show(.init(bytes: Data(nearLimit.utf8), cols: 24, rows: 80, full: true))
        XCTAssertEqual(canvas.link(at: .init(row: 1_000_062, col: 4))?.absoluteString, nearLimit)
    }

    func testAnswersWaitForTheVisibleEnd() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        app.router.open(rig.id, terminal: true)
        app.router.shows(end: false, of: rig.id)
        let pane = app.pane(.terminal)
        pane.isShown = true
        let terminal = app.terminals.session(rig.id), canvas = terminal.canvas
        defer { app.terminals.forget(); app.router.pages.forget() }
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        canvas.layoutIfNeeded()
        canvas.reachedEnd = { app.router.markVisible() }
        terminal.open()
        let view = terminal.link.view
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: view))
        func answer(_ n: Int) {
            var card = rig.card()
            card.lastItem = "i\(n)"
            card.state = .done
            rig.current.inbox([card])
            app.router.markVisible()
            XCTAssertTrue(store.isUnread(rig.id))
        }
        answer(2)
        rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: 48, rows: 30, full: true, bytes: Data("answer".utf8), view: view))
        app.router.markVisible()
        XCTAssertFalse(store.isUnread(rig.id))
        canvas.showHistory((0..<80).map(String.init), hasMore: false, limit: 384)
        canvas.page(older: true)
        answer(3)
        canvas.toEnd(animated: false)
        XCTAssertFalse(store.isUnread(rig.id))
        let words = TerminalSelection(from: .init(row: 0, col: 0), to: .init(row: 0, col: 6))
        canvas.choose(words)
        answer(4)
        canvas.clearSelection()
        XCTAssertFalse(store.isUnread(rig.id))
        XCTAssertTrue(app.router.openPage(try XCTUnwrap(URL(string: "http://localhost:5173")), from: rig.id, over: .terminal))
        answer(5)
        app.router.closePage()
        app.router.markVisible()
        XCTAssertFalse(store.isUnread(rig.id))
        canvas.choose(words)
        pane.mode = .pair
        app.pane(.session).isShown = true
        answer(6)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i6", kind: .assistant)])
        app.router.shows(end: true, of: rig.id)
        XCTAssertFalse(store.isUnread(rig.id), "The conversation beside it shows the answer")
    }
}

@MainActor final class TerminalWidthTests: XCTestCase {
    private var rig: Rig!
    private var rack: TerminalRack!
    private var session: TerminalSession!
    private var canvas: TerminalCanvas { session.canvas }

    override func setUp() async throws {
        rig = Rig()
        rack = TerminalRack(store: try rig.online())
        session = rack.session(rig.id)
        canvas.setFont(13)
        fit(46, 20)
        open()
    }

    override func tearDown() async throws { rack.forget() }

    private func fit(_ cols: Int, _ rows: Int) {
        let cell = canvas.ink.cell
        canvas.frame = CGRect(x: 0, y: 0, width: (CGFloat(cols) + 0.5) * cell.width, height: CGFloat(rows) * cell.height)
        canvas.layoutIfNeeded()
    }

    private func open() {
        session.open()
        XCTAssertEqual(rig.current.sent("term.open").last?.cols, 46)
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: session.link.view))
        session.readyChanged(true, online: true)
        frame(46)
    }

    private func frame(_ cols: Int, _ text: String = "$ ", rows: Int = 20, full: Bool = true) {
        rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: cols, rows: rows, full: full, bytes: Data(text.utf8), view: session.link.view))
        canvas.layoutIfNeeded()
    }

    func testWidthAndHistory() {
        let ink = canvas.ink
        canvas.showHistory((0..<80).map { "old \($0)" }, hasMore: false, limit: 384)
        canvas.page(older: true)
        session.toggleWidth()
        XCTAssertEqual(rig.current.sent("term.size").last?.cols, 100)
        XCTAssertEqual(canvas.contentSize.width, canvas.bounds.width)
        frame(100)
        XCTAssertTrue(canvas.ink === ink)
        XCTAssertEqual(canvas.contentSize.width, ink.x(100))
        XCTAssertFalse(canvas.knowsAbove)
        XCTAssertNil(canvas.rowAbove)
        XCTAssertEqual(rig.current.sent("term.history").count, 2)
        let wide = String(repeating: "中", count: 36)
        canvas.showHistory((0..<80).map { "\(wide) \($0)" }, hasMore: false, limit: 384)
        XCTAssertTrue(session.isReading)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "\(wide) 61")
        canvas.contentOffset.x = ink.x(40)
        canvas.page(older: true)
        XCTAssertEqual(canvas.contentOffset.x, ink.x(40), accuracy: 1)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "\(wide) 42")
        canvas.choose(.init(from: .init(row: -38, col: 73), to: .init(row: -38, col: 75)))
        XCTAssertEqual(canvas.selectedText, "42")
        canvas.clearSelection()
        session.toggleWidth()
        frame(46)
        XCTAssertEqual(rig.current.sent("term.size").compactMap(\.cols), [100, 46])
        XCTAssertEqual(rig.current.sent("term.history").count, 3)
        canvas.showHistory((0..<80).map { "narrow \($0)" }, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "narrow 42")
        XCTAssertTrue(canvas.ink === ink)
        XCTAssertEqual(canvas.contentOffset.x, 0)
        XCTAssertEqual(canvas.contentSize.width, canvas.bounds.width)
    }

    func testJoinedHistoryStaysVisibleAcrossWidthChanges() {
        let entries = (0..<180).map { "entry-\($0) " + String(repeating: "x", count: 70) + "-end-\($0)" }
        let rows = entries.flatMap { [String($0.prefix(46)), String($0.dropFirst(46))] }
        canvas.showHistory(rows, hasMore: false, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 61 * canvas.ink.cell.height
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), rows[61])
        session.toggleWidth()
        frame(100)
        let padded = entries.map { $0.padding(toLength: 100, withPad: " ", startingAt: 0) }
        canvas.showHistory(padded, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), entries[30])
        session.toggleWidth()
        frame(46)
        canvas.showHistory(rows, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), rows[60])
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 1), rows[61])
        XCTAssertTrue(session.isReading)
    }

    func testReadingPartwayThroughOneLongHistoryLine() {
        let text = (0..<400).map { String(format: "%04d.", $0) }.joined()
        func rows(_ width: Int) -> [String] {
            stride(from: 0, to: text.count, by: width).map { String(text.dropFirst($0).prefix(width)) }
        }
        session.toggleWidth()
        frame(100)
        canvas.showHistory(rows(100), hasMore: false, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = canvas.ink.cell.height * 17
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        session.toggleWidth()
        frame(46)
        let narrow = rows(46)
        canvas.showHistory(narrow, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), narrow[1700 / 46])
    }

    func testFoldRefreshesHistoryAtRepeatedHeading() {
        let entries = (0..<100).map { "entry-\($0) " + String(repeating: "x", count: 60) }
        let rows = entries.flatMap { ["heading", String($0.prefix(46)), String($0.dropFirst(46))] }
        canvas.showHistory(rows, hasMore: false, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 90 * canvas.ink.cell.height
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        let requests = rig.current.sent("term.history").count
        session.link.resize(cols: 80, rows: 20)
        frame(80)
        XCTAssertEqual(rig.current.sent("term.history").count, requests + 1)
        canvas.isSuspended = true
        let offset = canvas.contentOffset
        canvas.showHistory(entries.flatMap { ["heading", $0] }, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.contentOffset, offset)
        canvas.isSuspended = false
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "heading")
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 1), entries[30])
    }

    func testDragSelectionAcrossBothEdges() throws {
        session.toggleWidth()
        let text = String(repeating: "0123456789", count: 10)
        frame(100, "\u{1B}[6;1H" + text)
        let y = canvas.ink.cell.height * 5.5
        canvas.choose(.init(from: .init(row: 5, col: 2), to: .init(row: 5, col: 4)))
        canvas.extend(to: CGPoint(x: canvas.bounds.maxX - 1, y: y), moving: false)
        canvas.slideSelection(by: 2)
        XCTAssertEqual(canvas.selectedText, String(text.dropFirst(2)))
        let handles = canvas.subviews.compactMap { $0 as? TerminalHandle }
        XCTAssertEqual(try XCTUnwrap(handles.first { !$0.isStart }).center.x, canvas.ink.x(100), accuracy: 1)
        canvas.contentOffset.x = canvas.ink.x(28)
        let menu = try XCTUnwrap(canvas.interactions.compactMap { $0 as? UIEditMenuInteraction }.first)
        let target = canvas.editMenuInteraction(menu, targetRectFor: UIEditMenuConfiguration(identifier: nil, sourcePoint: .zero))
        XCTAssertEqual(target.minX, canvas.bounds.minX, accuracy: 1)
        XCTAssertEqual(target.maxX, canvas.bounds.maxX, accuracy: 1)
        canvas.extend(to: CGPoint(x: canvas.bounds.minX + 1, y: y), moving: true)
        canvas.slideSelection(by: 2)
        XCTAssertEqual(canvas.selectedText, text)
        XCTAssertEqual(try XCTUnwrap(handles.first { $0.isStart }).center.x, 0, accuracy: 1)
        canvas.clearSelection()
    }

    func testHiddenLinkAndCursorWhileTyping() {
        let mark = UIView()
        canvas.widthMark = mark
        session.toggleWidth()
        let url = "https://example.org/table"
        let line = String(repeating: "中", count: 33) + " " + url
        frame(100, line + "\u{1B}[1;2H")
        canvas.showHistory([], hasMore: false, limit: 384)
        XCTAssertEqual(canvas.contentOffset.x, 0)
        XCTAssertFalse(mark.isHidden)
        XCTAssertEqual(mark.frame.minX, 0)
        XCTAssertTrue(session.type("x"))
        frame(100, "\u{1B}[1;99Hx", full: false)
        XCTAssertGreaterThanOrEqual(canvas.bounds.maxX, canvas.ink.x(100) - 1)
        XCTAssertEqual(mark.frame.maxX, canvas.bounds.width, accuracy: 1)
        let finger = CGPoint(x: canvas.bounds.minX + canvas.ink.x(20), y: canvas.ink.cell.height / 2)
        let point = canvas.point(at: finger)
        XCTAssertEqual(canvas.link(at: point)?.absoluteString, url)
        XCTAssertTrue(canvas.select(at: point))
        XCTAssertEqual(canvas.selectedText, url)
        canvas.clearSelection()
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.x = 0
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        frame(100, "\u{1B}[1;95H", full: false)
        XCTAssertEqual(canvas.contentOffset.x, 0, "Passive output must leave the reader alone")
        XCTAssertTrue(session.type("y"))
        XCTAssertGreaterThanOrEqual(canvas.bounds.maxX, canvas.ink.x(95) - 1)
        frame(100, "\u{1B}[2;1H", full: false)
        XCTAssertEqual(canvas.contentOffset.x, 0)
        XCTAssertTrue(rig.current.sent("term.scroll").isEmpty)
    }

    func testFoldAndKeyboardKeepWideColumns() async throws {
        session.toggleWidth()
        frame(100)
        canvas.contentOffset.x = canvas.ink.x(50)
        for (cols, rows) in [(78, 26), (46, 20)] {
            fit(cols, rows)
            try await Task.sleep(for: .milliseconds(250))
            XCTAssertEqual(rig.current.sent("term.size").last?.rows, rows)
            frame(100, rows: rows)
            XCTAssertLessThanOrEqual(canvas.bounds.maxX, canvas.ink.x(100) + 1)
            XCTAssertEqual(canvas.contentSize.width, canvas.ink.x(100))
            canvas.covered = 150
            canvas.layoutIfNeeded()
            canvas.covered = 0
            canvas.layoutIfNeeded()
        }
        XCTAssertEqual(rig.current.sent("term.size").compactMap(\.cols), [100, 100, 100])
        XCTAssertEqual(rig.current.sent("term.size").compactMap(\.rows), [20, 26, 20])
        // Restore during a fold, before the delayed size message.
        fit(72, 20)
        session.toggleWidth()
        XCTAssertEqual(rig.current.sent("term.size").last?.cols, 72)
    }

    func testLeaveAndSwitchSessions() {
        session.toggleWidth()
        frame(100)
        canvas.contentOffset.x = canvas.ink.x(30)
        let first = session.link.view
        rack.rest(rig.id)
        XCTAssertFalse(session.isWide)
        XCTAssertEqual(canvas.contentOffset.x, 0)
        open()
        session.toggleWidth()
        let second = session.link.view
        let other = rack.session("term_b")
        XCTAssertFalse(other.isWide)
        XCTAssertFalse(session.isWide)
        XCTAssertEqual(rig.current.sent("term.close").compactMap(\.view), [first, second])
        XCTAssertFalse(rack.session(rig.id).isWide)
    }

    func testWrongWidthRetriesAtNormalSize() {
        session.toggleWidth()
        frame(80)
        XCTAssertEqual(canvas.latest.cols, 46)
        XCTAssertEqual(canvas.contentSize.width, canvas.bounds.width)
        rig.clock.advance(10000)
        XCTAssertFalse(session.link.ready)
        session.readyChanged(false, online: true)
        XCTAssertTrue(session.isLost)
        XCTAssertFalse(session.isWide)
        XCTAssertEqual(rig.current.sent("term.open").count, 1)
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
        open()
        XCTAssertTrue(session.isLive)
        XCTAssertEqual(rig.current.sent("term.open").compactMap(\.cols), [46, 46])
    }

    func testNormalFrameDrawingCounts() {
        let window = UIWindow(frame: canvas.bounds)
        window.addSubview(canvas)
        window.isHidden = false
        defer { window.isHidden = true }
        func draw(_ text: String) -> Int {
            let before = TerminalRowView.drawings
            frame(46, text, full: false)
            for case let row as TerminalRowView in canvas.subviews { row.layer.displayIfNeeded() }
            return TerminalRowView.drawings - before
        }
        _ = draw("first")
        #if DEBUG
        let before = canvas.redraws
        #endif
        XCTAssertEqual(draw("\u{1B}[10;5Hchanged\u{1B}[12;1H中"), 2)
        XCTAssertEqual(draw("\u{1B}[3;3H"), 0)
        XCTAssertEqual(draw("\u{1B}[3;3H"), 0)
        #if DEBUG
        XCTAssertEqual(canvas.redraws - before, 3)
        #endif
    }
}

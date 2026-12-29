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
}

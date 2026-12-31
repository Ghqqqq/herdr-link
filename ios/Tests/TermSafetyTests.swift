import SwiftUI
import XCTest
@testable import HerdrLink

private func grid(_ text: String, cols: Int = 24, rows: Int = 6) -> TerminalGrid {
    var grid = TerminalGrid(cols: cols, rows: rows)
    grid.apply(Data(text.utf8), cols: cols, rows: rows, full: true)
    return grid
}

/// What is typed and what may be shown of it.
final class TerminalEchoTests: XCTestCase {
    func testEchoIsShownOnlyAfterTheLineHasProvedItself() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        echo.type("l")
        XCTAssertFalse(echo.isProven)
        echo.type("s")
        // Only the first one has arrived.
        echo.compare(with: grid("$ l"))
        XCTAssertTrue(echo.isProven)
        XCTAssertEqual(echo.steps, [.text("s")])
        XCTAssertEqual(TerminalGuess(steps: echo.steps).applied(to: grid("$ l")).lines[0].text, "$ ls")
        echo.type(" 中")
        echo.compare(with: grid("$ ls 中"))
        XCTAssertEqual(echo.steps, [])
        // Deleting is known as well.
        echo.press(.backspace)
        XCTAssertEqual(TerminalGuess(steps: echo.steps).applied(to: grid("$ ls 中")).cursor.col, 5)
        echo.press(.backspace)
        echo.compare(with: grid("$ ls"))
        XCTAssertEqual(echo.steps, [])
        XCTAssertTrue(echo.isProven)
        // The next line starts from the beginning.
        echo.press(.enter)
        XCTAssertFalse(echo.isProven)
    }

    /// Review 4, first case: one letter is confirmed, then a password is asked for.
    func testProofEndsWithTheLine() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        echo.type("a")
        echo.compare(with: grid("$ a"))
        XCTAssertTrue(echo.isProven)
        echo.compare(with: grid("$ a\r\nPassword: "))
        XCTAssertFalse(echo.isProven)
        echo.type("s")
        XCTAssertFalse(echo.isProven)
        // Also when only the cursor has moved.
        echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        echo.type("a")
        echo.compare(with: grid("$ a"))
        echo.compare(with: grid("$ a    pass: "))
        XCTAssertFalse(echo.isProven)
        // And after every key that can lead to another field on the same line.
        for key in [ControlKey.tab, .backtab, .up, .down, .left, .right, .home, .end, .esc, .enter] {
            echo = TerminalEcho()
            echo.compare(with: grid("name: "))
            echo.type("a")
            echo.compare(with: grid("name: a"))
            XCTAssertTrue(echo.isProven)
            echo.press(key)
            XCTAssertFalse(echo.isProven, key.rawValue)
        }
    }

    /// Review 4, second case: typed and deleted while nothing changes.
    func testAnUnchangedPictureProvesNothing() {
        var echo = TerminalEcho()
        echo.compare(with: grid("Password: "))
        echo.type("s")
        echo.press(.backspace)
        echo.compare(with: grid("Password: "))
        XCTAssertFalse(echo.isProven)
        for letter in "secret" { echo.type(String(letter)); echo.compare(with: grid("Password: ")); XCTAssertFalse(echo.isProven) }
        XCTAssertFalse(echo.hasUnseen)
        echo.settle()
        XCTAssertTrue(echo.hasUnseen, "The Mac has them and does not show them")
        XCTAssertEqual(echo.steps, [])
    }

    /// Stars, blanks and hidden text move the cursor, but they are not what was typed.
    func testMasksProveNothing() {
        for (typed, shown) in [("s", "*"), ("s", "\u{1B}[8ms\u{1B}[0m"), ("s", "\u{1B}[38;5;4;48;5;4ms\u{1B}[0m"), (" ", " "), (" ", "\u{1B}[8m \u{1B}[0m")] {
            var echo = TerminalEcho()
            echo.compare(with: grid("Password: "))
            echo.type(typed)
            echo.compare(with: grid("Password: " + shown + "\u{1B}[1;12H"))
            XCTAssertFalse(echo.isProven, shown.debugDescription)
        }
    }

    func testEchoGivesWayToAnotherProgram() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        echo.type("a")
        echo.compare(with: grid("$ a"))
        echo.type("j")
        // The key moved the cursor instead of writing.
        echo.compare(with: grid("$ a\u{1B}[2;1H"))
        XCTAssertFalse(echo.isProven)
        echo.settle()
        XCTAssertEqual(echo.steps, [])
        XCTAssertTrue(echo.hasUnseen)
        echo.compare(with: grid("$ git status\u{1B}[1;5H"))
        XCTAssertFalse(echo.hasRoom, "Inside of a line a guess would cover text")
        echo.compare(with: grid("$ g\u{1B}[38;5;8mit status\u{1B}[1;4H"))
        XCTAssertTrue(echo.hasRoom, "A suggestion of the shell may be covered")
    }

    /// Shells draw a line in several steps, and what lies between is no reason for doubt.
    func testHalfDrawnLines() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        for letter in "git" { echo.type(String(letter)) }
        echo.compare(with: grid("$ g"))
        XCTAssertTrue(echo.isProven)
        echo.compare(with: grid("$ gi\u{1B}[1;3H"))
        XCTAssertFalse(echo.isProven, "Nothing is shown while a picture is not understood")
        echo.compare(with: grid("$ git"))
        XCTAssertTrue(echo.isProven)
        echo.settle()
        XCTAssertFalse(echo.hasUnseen)
        // A password asked for in the middle of it stays invisible.
        for letter in "abc" { echo.type(String(letter)) }
        echo.compare(with: grid("$ git\r\nPassword: "))
        for letter in "secret" { echo.type(String(letter)); echo.compare(with: grid("$ git\r\nPassword: ")); XCTAssertFalse(echo.isProven) }
        echo.settle()
        XCTAssertTrue(echo.hasUnseen)
        echo.type("x")
        echo.compare(with: grid("$ git\r\nPassword: "))
        XCTAssertFalse(echo.isProven)
    }

    /// The first picture may come before the message that the terminal is ready.
    func testFirstCharacterIsNotShownTwice() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        echo.clear()
        echo.type("a")
        echo.compare(with: grid("$ a"))
        XCTAssertEqual(echo.steps, [])
        echo.type("b")
        echo.compare(with: grid("$ ab", cols: 30))
        XCTAssertEqual(echo.steps, [], "After a new size nothing is known")
    }

    /// Review 6, second part: 31 characters on 24 columns.
    func testAGuessGoesOnInTheNextRow() {
        let command = "echo abcdefghijklmnopqrstuvwxyz"
        let guess = TerminalGuess(steps: command.map { .text(String($0)) })
        XCTAssertEqual(guess.applied(to: grid("$ ")).text.prefix(2).joined(), "$ " + command)
        // At the end of the screen it stops. It never writes over itself.
        let low = guess.applied(to: grid("\u{1B}[6;1H$ "))
        XCTAssertEqual(low.lines[5].text, "$ " + command.prefix(22))
        // Wrapped lines of a shell are confirmed as well.
        var echo = TerminalEcho()
        echo.compare(with: grid("$ "))
        for letter in command { echo.type(String(letter)) }
        echo.compare(with: grid("$ " + command))
        XCTAssertEqual(echo.steps, [])
        XCTAssertTrue(echo.isProven)
    }

    /// Review 15: a long line must not be replayed again and again.
    func testLongInputIsNotGuessed() {
        var echo = TerminalEcho()
        echo.compare(with: grid("$ ", cols: 100, rows: 50))
        let long = String(repeating: "x", count: 16_384)
        let start = ContinuousClock.now
        echo.type(long)
        XCTAssertEqual(echo.steps, [])
        for _ in 0..<20 { echo.compare(with: grid("$ xx", cols: 100, rows: 50)) }
        for _ in 0..<TerminalEcho.limit * 3 { echo.type("y") }
        XCTAssertLessThanOrEqual(echo.steps.count, TerminalEcho.limit)
        XCTAssertTrue(echo.hasUnseen)
        // Afterwards everything is as before.
        echo.settle()
        echo.press(.enter)
        echo.compare(with: grid("$ ", cols: 100, rows: 50))
        for _ in 0..<TerminalEcho.limit { echo.type("z") }
        echo.compare(with: grid("$ ", cols: 100, rows: 50))
        XCTAssertEqual(echo.steps.count, TerminalEcho.limit)
        XCTAssertLessThan(start.duration(to: .now), .milliseconds(400))
    }
}

/// What is known about the line at the cursor.
final class TerminalPromptTests: XCTestCase {
    private func line(_ text: String, cols: Int = 24, above: String? = nil, knows: Bool = true) -> (text: String, isCertain: Bool) {
        TerminalPrompt.line(grid(text, cols: cols), above: above.map { TerminalRow(plain: $0) }, knowsAbove: knows)
    }

    func testOrdinaryLinesAreCertain() {
        for text in ["$ ls -la", "❯ git status", "~/dir main [!+]\r\n❯ ls", "harbor % make", "user@host:~/a$ ls", "Password: ", "Go on? [y/N] ", "one\r\n\r\n➜ x"] {
            XCTAssertTrue(line(text).isCertain, text)
        }
        XCTAssertEqual(line("out\r\n$ ls").text, "$ ls")
        XCTAssertTrue(line("❯ x", above: nil, knows: false).isCertain, "This sign is no part of a command")
        XCTAssertFalse(line("$ x", above: nil, knows: false).isCertain, "Nobody knows what stands above")
    }

    func testReturnReviewsOnlyTheAcceptedCommand() {
        for style in ["2", "38;5;8", "90"] {
            for tail in [" --dry-run", " --dry-run --verbose"] {
                let screen = grid("$ git push\u{1B}[\(style)m\(tail)\u{1B}[0m\u{1B}[1;11H")
                let command = TerminalPrompt.line(screen, above: nil, knowsAbove: true)
                XCTAssertEqual(command.text, "$ git push")
                XCTAssertTrue(command.isCertain)
                XCTAssertFalse(TerminalPrompt.isAtEnd(screen))
            }
        }
        XCTAssertEqual(line("$ git push --dry-run\u{1B}[1;11H").text, "$ git push --dry-run")
        XCTAssertEqual(line("$ git push\u{1B}[2m --dry-run\u{1B}[0m").text, "$ git push --dry-run")
        XCTAssertEqual(line("$ git push\u{1B}[2m --dry-run\u{1B}[0m x\u{1B}[1;11H").text, "$ git push --dry-run x")
    }

    /// Second review, 2: the wrap falls onto a blank, and only the end was shown.
    func testLinesThatWrap() {
        XCTAssertEqual(line("$ echo abcdefghijklmnopqrstuvwxyz").text, "$ echo abcdefghijklmnopqrstuvwxyz")
        XCTAssertTrue(line("$ echo abcdefghijklmnopqrstuvwxyz").isCertain)
        XCTAssertFalse(line("$ rm -rf /important/data/ && echo done").isCertain && !line("$ rm -rf /important/data/ && echo done").text.contains("rm"))
        // 24 columns: the blank is the first cell of the second row, or the last of the first.
        XCTAssertFalse(line("$ rm -rf /important/data echo done").isCertain)
        XCTAssertFalse(line("$ rm -rf /importan/data echo done").isCertain)
        XCTAssertFalse(line("$ rm -rf /imp                echo done").isCertain)
        // Exactly full, the cursor waits in the next row.
        XCTAssertEqual(line("$ echo abcdefghijklmnopq\u{1B}[2;1H").text, "$ echo abcdefghijklmnopq")
        // The beginning lies above the screen.
        XCTAssertFalse(line("tail", above: "$ echo abcdefghijklmnopqr").isCertain)
        // The cursor went back to the beginning of a long line.
        XCTAssertEqual(line("$ echo abcdefghijklmnopqrstuvwxyz\u{1B}[1;3H").text, "$ echo abcdefghijklmnopqrstuvwxyz")
    }

    /// Only the last row of a command that goes over several.
    func testContinuedCommandsAreNotCertain() {
        for text in ["❯ echo 'a\r\n∙ b", "$ echo 'a\r\n> b", "% echo 'a\r\nquote> b", ">>> def f():\r\n... x"] { XCTAssertFalse(line(text).isCertain, text) }
    }

    func testPrivateFields() {
        for text in ["Password: ", "Enter passphrase for key: ", "PIN: ", "API token: ", "Client Secret: ", "请输入密码：", "验证码: ", "API 密钥\r\n> ", "Enter key: ***", "key: ••", "x ●"] {
            XCTAssertTrue(TerminalPrompt.isPrivate(grid(text, cols: 40)), text)
        }
        for text in ["$ ls", "$ ls *.txt", "spinning wheel: ", "# ls", "password\r\n\r\n$ ls"] { XCTAssertFalse(TerminalPrompt.isPrivate(grid(text, cols: 40)), text) }
    }
}

/// Text that a program hides is nowhere.
@MainActor final class ConcealedTextTests: XCTestCase {
    private let secret = "user \u{1B}[8mhunter2\u{1B}[0m and \u{1B}[38;2;9;9;9;48;2;9;9;9mhttp://localhost:5173/key\u{1B}[0m end"

    func testNowhereInTheGrid() {
        let screen = grid(secret, cols: 60)
        XCTAssertEqual(screen.lines[0].text, "user         and                           end")
        XCTAssertFalse(screen.lines.joined().contains { $0.code == UInt32(UInt8(ascii: "h")) })
        XCTAssertTrue(TerminalLinks.find(in: screen.lines).isEmpty)
        XCTAssertEqual(grid("\u{1B}[8me\u{301}中\u{1B}[0mx", cols: 10).lines[0].text, "  x")
    }

    func testNotCopiedAndNotSpoken() {
        let canvas = TerminalCanvas(size: 13)
        canvas.frame = CGRect(x: 0, y: 0, width: 600, height: canvas.ink.cell.height * 6)
        canvas.layoutIfNeeded()
        canvas.show(.init(bytes: Data(("\u{1B}[H" + secret).utf8), cols: 60, rows: 6, full: true))
        canvas.layoutIfNeeded()
        canvas.choose(TerminalSelection(from: TerminalPoint(row: 0, col: 0), to: TerminalPoint(row: 0, col: 60)))
        for text in [canvas.selectedText, canvas.visibleText, canvas.accessibilityValue ?? "", canvas.accessibilityContent(forLineNumber: 0) ?? "", canvas.accessibilityPageContent() ?? "",
                     canvas.keepsake.grid.text.joined()] {
            XCTAssertTrue(text.contains("user"))
            XCTAssertFalse(text.contains("hunter2") || text.contains("localhost"), text)
        }
        canvas.close()
    }
}

@MainActor final class TerminalSelectionSafetyTests: XCTestCase {
    private func canvas(rows: Int) -> TerminalCanvas {
        let canvas = TerminalCanvas(size: 13)
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: canvas.ink.cell.height * CGFloat(rows))
        canvas.layoutIfNeeded()
        show(canvas, rows: rows)
        return canvas
    }

    private func show(_ canvas: TerminalCanvas, rows: Int, from first: Int = 0) {
        let text = (first..<(first + rows)).map { "line \($0)\u{1B}[K" }.joined(separator: "\r\n")
        canvas.show(.init(bytes: Data(("\u{1B}[H" + text).utf8), cols: 46, rows: rows, full: true))
        canvas.layoutIfNeeded()
    }

    /// Review 1: row 25 of 30, a fold to 15 rows, another size, then copy.
    func testFoldWhileTextIsSelected() {
        let canvas = canvas(rows: 30)
        canvas.choose(TerminalSelection(from: TerminalPoint(row: 25, col: 0), to: TerminalPoint(row: 25, col: 7)))
        XCTAssertEqual(canvas.selectedText, "line 25")
        canvas.frame.size.height = canvas.ink.cell.height * 15
        canvas.layoutIfNeeded()
        canvas.setFont(16)
        canvas.layoutIfNeeded()
        // Until the Mac answers it is still the same picture.
        XCTAssertEqual(canvas.selectedText, "line 25")
        show(canvas, rows: 15)
        XCTAssertFalse(canvas.hasSelection)
        XCTAssertEqual(canvas.selectedText, "")
        canvas.setFont(11)
        canvas.layoutIfNeeded()
        XCTAssertEqual(canvas.selectedText, "")
        // A selection beyond the end is empty, never a crash.
        canvas.choose(TerminalSelection(from: TerminalPoint(row: 40, col: 0), to: TerminalPoint(row: 44, col: 3)))
        XCTAssertEqual(canvas.selectedText, "")
        canvas.close()
    }

    /// Second review, 16: one line, 2,048 lines ending in it, and again.
    func testRowNumbersMayBecomeNegative() {
        let canvas = canvas(rows: 20)
        let long = (0..<2047).map { "older \($0)" } + ["marker"]
        for _ in 0..<520 {
            canvas.showHistory(["marker"], hasMore: true, limit: 384)
            canvas.showHistory(long, hasMore: false, limit: 2048)
        }
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 0), "older 0")
        canvas.close()
    }

    /// Review 20: output that arrives behind a selection has an end.
    func testHeldLinesAreBounded() {
        let canvas = canvas(rows: 20)
        canvas.showHistory(["older"], hasMore: false, limit: 384)
        canvas.choose(TerminalSelection(from: TerminalPoint(row: 0, col: 0), to: TerminalPoint(row: 0, col: 4)))
        for step in 1...1500 { show(canvas, rows: 20, from: step) }
        XCTAssertEqual(canvas.selectedText, "line")
        XCTAssertLessThanOrEqual(canvas.heldCount, TerminalCanvas.mostHeld)
        canvas.clearSelection()
        XCTAssertEqual(canvas.heldCount, 0)
        canvas.close()
    }

    /// Review 20: after forgetting the Mac its text is gone, and old cells never turn into new text.
    func testPurge() {
        let before = grid("👩‍💻 \u{1B}]8;;https://example.com/private\u{1B}\\x\u{1B}]8;;\u{1B}\\")
        XCTAssertEqual(before.lines[0].text, "👩‍💻 x")
        XCTAssertEqual(TerminalLinks.find(in: before.lines).count, 1)
        Purge.run()
        XCTAssertFalse(before.lines[0].text.contains("👩‍💻"))
        XCTAssertTrue(TerminalLinks.find(in: before.lines).isEmpty)
        let after = grid("👨‍👩‍👧 \u{1B}]8;;https://example.com/other\u{1B}\\y\u{1B}]8;;\u{1B}\\")
        XCTAssertEqual(after.lines[0].text, "👨‍👩‍👧 y")
        XCTAssertEqual(TerminalLinks.find(in: after.lines).first?.url.path, "/other")
        XCTAssertFalse(before.lines[0].text.contains("👨‍👩‍👧"))
        XCTAssertTrue(TerminalLinks.find(in: before.lines).isEmpty)
    }
}

private extension TerminalSession.CommandLine {
    /// Without the place of the cursor.
    var plain: Self { var line = self; line.cursor = nil; return line }
}

/// The session with the real link and a Mac of the tests.
@MainActor final class TerminalSessionTests: XCTestCase {
    private var rig: Rig!
    private var store: AppStore!
    private var session: TerminalSession!
    private var view = 0

    override func setUp() async throws {
        rig = Rig()
        store = try rig.online()
        make(predicts: true)
        session.open()
        try start("$ ")
    }

    override func tearDown() async throws { session.end() }

    private func make(predicts: Bool) {
        rig.current.inbox([shell()])
        session = TerminalSession(id: rig.id, link: store.terminal(rig.id), canvas: TerminalCanvas(size: 13), predicts: predicts,
                                  accepts: { [store] in store!.accepts }, occupant: { [store, rig] in store!.sessions.first { $0.id == rig!.id }.map { ($0.agent, $0.key) } })
        session.canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        session.canvas.layoutIfNeeded()
    }

    private func shell(_ agent: AgentKind = .shell, key: String = "k1") -> SessionCard {
        SessionCard(id: rig.id, agent: agent, title: "测试", folder: "Atlas", state: .idle, stateAt: 1, feed: .ready, key: key)
    }

    private func start(_ text: String) throws {
        view = try XCTUnwrap(rig.current.sent("term.open").last?.view)
        try event("ready")
        session.readyChanged(true, online: true)
        try show(text)
        try event("history", ",\"lines\":[],\"hasMore\":false")
    }

    private func event(_ type: String, _ extra: String = "", view other: Int? = nil) throws {
        rig.current.emit(try XCTUnwrap(HostMessage.decode("{\"type\":\"term.\(type)\",\"id\":\"\(rig.id)\",\"view\":\(other ?? view)\(extra)}")))
    }

    private func show(_ text: String, view other: Int? = nil) throws {
        let bytes = Data(("\u{1B}[2J\u{1B}[H" + text).utf8).base64EncodedString()
        try event("frame", ",\"cols\":44,\"rows\":28,\"full\":true,\"bytes\":\"\(bytes)\"", view: other)
    }

    private func passed(_ n: Int, dropped: Bool = false) throws { try event("echo", ",\"n\":\(n),\"echo\":false" + (dropped ? ",\"dropped\":true" : "")) }

    private var opened: Int { rig.current.sent("term.open").count }
    /// The first picture of the terminal that was opened again by itself.
    private func renewed(_ text: String) throws {
        let next = try XCTUnwrap(rig.current.sent("term.open").last?.view)
        XCTAssertNotEqual(next, view, "It was not opened again")
        XCTAssertTrue(session.isRenewing)
        view = next
        try event("ready")
        session.readyChanged(false, online: true)
        session.readyChanged(true, online: true)
        try show(text)
        XCTAssertFalse(session.isRenewing)
    }

    /// What went to the Mac as keys: texts, and names in brackets.
    private var keys: [String] { rig.current.writes.compactMap { $0.type == "term.text" ? $0.text : $0.type == "term.key" ? "<\($0.key ?? "")>" : nil } }
    private var shown: String { session.canvas.shown.text.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines) }
    private func pause(_ seconds: Double) async { try? await Task.sleep(for: .seconds(seconds)) }

    func testUnansweredBatchIsUncertainAsSoonAsTheViewCloses() throws {
        XCTAssertTrue(session.press(.enter))
        XCTAssertTrue(session.type("next"))
        try passed(2, dropped: true)
        try event("closed", ",\"code\":\"input_failed\"")
        XCTAssertTrue(session.link.unconfirmed)
        XCTAssertTrue(session.hasLostKeys)
        XCTAssertTrue(session.isLost)
        session.open()
        try start("$ ")
        XCTAssertEqual(keys, ["<enter>", "next"])
        XCTAssertTrue(session.hasLostKeys)
    }

    func testSuggestionDoesNotHoldBackASingleReturn() throws {
        try show("$ git push\u{1B}[2m --dry-run\u{1B}[0m\u{1B}[1;11H")
        var first = FirstRun(session.commandLine, now: Date() - 1)
        XCTAssertEqual(first.line.text, "$ git push")
        XCTAssertTrue(first.canRun())
        XCTAssertFalse(first.isKnown(), "A paste still needs the end of the line")
        try show("$ git push --dry-run")
        first.look(at: session.commandLine)
        XCTAssertFalse(first.canRun(), "Accepting the suggestion changes the command")
    }

    func testLateSingleLinePasteCanStillBeReviewed() throws {
        let paste = try XCTUnwrap(TerminalPaste("argument"))
        let draft = try XCTUnwrap(session.paste(paste, for: session.target, review: true))
        XCTAssertEqual(draft.text, paste.text)
        XCTAssertEqual(draft.steps, [.text("argument")])
        XCTAssertFalse(draft.runs)
        XCTAssertTrue(keys.isEmpty)
    }

    // MARK: 4

    /// Second review, 4: a star that was typed, and a mask that looks like it.
    func testAStarProvesNothing() throws {
        try show("Enter key: ")
        session.type("*")
        try show("Enter key: *")
        session.type("s")
        session.compose("mi")
        XCTAssertEqual(shown, "Enter key: *…")
        // Also when the line had proved itself before.
        session.compose("")
        try show("$ ")
        session.press(.enter)
        session.type("a")
        try show("$ a")
        session.type("b")
        XCTAssertEqual(shown, "$ ab")
        try show("Vault passphrase\r\n$ a")
        XCTAssertEqual(shown, "Vault passphrase\n$ a")
    }

    func testNothingOfAPasswordIsShown() async throws {
        session.type("l")
        try show("$ l")
        try passed(1)
        session.type("s")
        XCTAssertEqual(shown, "$ ls", "The line has proved itself")
        try show("$ l\r\nPassword: ")
        for letter in "secret" { session.type(String(letter)) }
        session.compose("mima")
        XCTAssertEqual(shown, "$ l\nPassword: …")
        XCTAssertFalse((session.canvas.accessibilityValue ?? "").contains("mima"))
        session.compose("")
        for n in 2...8 { try passed(n) }
        await pause(0.5)
        XCTAssertEqual(shown, "$ l\nPassword:")
        XCTAssertEqual(session.commandLine.plain, .init(text: "Password:", isSettled: true, hasUnseen: true))
    }

    func testPinyinIsShownWhereTheLineHasProvedItself() throws {
        session.type("a")
        session.compose("ni")
        XCTAssertEqual(shown, "$ …")
        try show("$ a")
        XCTAssertEqual(shown, "$ ani")
        session.compose("")
        XCTAssertEqual(shown, "$ a")
    }

    // MARK: 5

    /// Review 5: the first line is too long. Nothing at all may be sent.
    func testATooLongLineStopsTheWholePaste() async throws {
        let paste = try XCTUnwrap(TerminalPaste(String(repeating: "x", count: 16_385) + "\necho short"))
        XCTAssertNotNil(paste.problem)
        // Even without looking at the problem the first refusal ends it.
        let result = await session.paste([.text(String(repeating: "x", count: 16_385)), .enter, .text("echo short"), .enter], after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .refused)
        XCTAssertEqual(paste.steps, [])
        XCTAssertEqual(keys, [])
        XCTAssertFalse(session.isTrusted)
        XCTAssertNotNil(TerminalPaste((0..<257).map { "echo \($0)" }.joined(separator: "\n"))?.problem)
        XCTAssertNil(TerminalPaste("a\nb")?.problem)
    }

    func testPasteWaitsForEveryAnswer() async throws {
        let steps = try XCTUnwrap(TerminalPaste("one\n\ntwo\n")).steps
        XCTAssertEqual(steps, [.text("one"), .enter, .enter, .text("two"), .enter])
        let run = Task { await session.paste(steps, after: session.commandLine, for: session.target) }
        for n in 1...5 {
            await pause(0.06)
            XCTAssertEqual(keys.count, n, "One step at a time")
            XCTAssertEqual(session.pasteLeft, 6 - n)
            try passed(n)
        }
        let result = await run.value
        XCTAssertEqual(result, PasteResult(reason: .done))
        XCTAssertEqual(keys, ["one", "<enter>", "<enter>", "two", "<enter>"])
        XCTAssertNil(session.pasteLeft)
        XCTAssertFalse(session.isTrusted, "A paste proves nothing for the next command")
    }

    func testPasteStopsAtTheFirstRefusalAndKeepsTheRest() async throws {
        let steps: [PasteStep] = [.text("one"), .enter, .text("two"), .enter]
        let run = Task { await session.paste(steps, after: session.commandLine, for: session.target) }
        await pause(0.05)
        try passed(1, dropped: true)
        var result = await run.value
        XCTAssertEqual(result, PasteResult(reason: .refused, rest: steps))
        XCTAssertTrue(result.canGoOn)
        XCTAssertEqual(keys, ["one"], "No Return after a line that did not arrive")

        // Taken up again only behind a line that is known again.
        result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        session.followsLine = true
        await pause(0.5)
        try renewed("$ ")
        XCTAssertTrue(session.commandLine.isKnown, "What did not arrive hides nothing")

        // The Return is refused: the rest begins with it.
        let second = Task { await session.paste(steps, after: session.commandLine, for: session.target) }
        await pause(0.05)
        try passed(1)
        await pause(0.05)
        try passed(2, dropped: true)
        result = await second.value
        XCTAssertEqual(result.rest, [.enter, .text("two"), .enter])
        XCTAssertFalse(result.canGoOn, "A line without its Return is not taken up again")

        // Another key of the user ends it as well, and so does a new opening.
        await pause(0.5)
        try renewed("$ ")
        let third = Task { await session.paste(steps, after: session.commandLine, for: session.target) }
        await pause(0.05)
        session.press(.interrupt)
        try passed(1)
        try passed(2)
        result = await third.value
        XCTAssertEqual(result.reason, .stopped)
        XCTAssertEqual(result.rest, Array(steps.dropFirst()))
        var other = session.target
        other.view += 1
        let old = await session.paste(steps, after: session.commandLine, for: other)
        XCTAssertEqual(old, PasteResult(reason: .moved, rest: steps))
    }

    // MARK: 6

    /// Review 6: a key after the look, then Return before the next picture.
    func testConfirmationFollowsTheLine() async throws {
        try show("$ rm old")
        var line = session.commandLine
        XCTAssertTrue(line.isSettled)
        let start = Date()
        var check = FirstRun(line, now: start)
        XCTAssertFalse(check.canRun(start + 0.2), "A double tap does not confirm")
        XCTAssertTrue(check.canRun(start + 0.5))
        session.followsLine = true
        session.press(.up)
        line = session.commandLine
        XCTAssertFalse(line.isSettled, "The Mac has not drawn yet what the key did")
        check.look(at: line, now: start + 0.6)
        XCTAssertFalse(check.canRun(start + 5))
        try show("$ rm -rf everything")
        try passed(1)
        XCTAssertEqual(opened, 1, "The Mac gets time to draw first")
        await pause(0.6)
        XCTAssertEqual(opened, 2)
        XCTAssertFalse(session.commandLine.isSettled)
        check.look(at: session.commandLine, now: start + 0.7)
        XCTAssertFalse(check.canRun(start + 60))
        try renewed("$ rm -rf everything")
        check.look(at: session.commandLine, now: start + 1)
        XCTAssertEqual(check.line.plain, .init(text: "$ rm -rf everything", isSettled: true))
        XCTAssertFalse(check.canRun(start + 1.2), "Another line has to be seen again")
        XCTAssertTrue(check.canRun(start + 1.5))
        await pause(0.6)
        XCTAssertEqual(opened, 2, "Once is enough")
    }

    func testTheLineToRunIsNeverAGuess() async throws {
        session.followsLine = true
        session.type("e")
        try show("$ e")
        try passed(1)
        for letter in "cho abcdefghijklmnopqrstuvwxyz0123456789" { session.type(String(letter)) }
        XCTAssertTrue(shown.contains("cho abc"), "Predicted on the screen")
        XCTAssertEqual(session.commandLine.text, "$ e")
        XCTAssertFalse(session.commandLine.isSettled)
        try show("$ echo abcdefghijklmnopqrstuvwxyz0123456789")
        XCTAssertFalse(session.commandLine.isSettled, "The Mac has not answered yet")
        for n in 2...41 { try passed(n) }
        await pause(0.5)
        XCTAssertEqual(session.commandLine.plain, .init(text: "$ echo abcdefghijklmnopqrstuvwxyz0123456789", isSettled: true))
    }

    func testTrustComesWithTheAnswer() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        XCTAssertFalse(session.isTrusted)
        try passed(1)
        await pause(0.05)
        XCTAssertTrue(session.isTrusted)
        // A new opening begins again.
        session.rest()
        XCTAssertFalse(session.isTrusted)
        session.open()
        try start("$ ")
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        session.type("x")
        // Second review, 2: the answer for the later key comes first.
        try passed(2)
        await pause(0.05)
        XCTAssertFalse(session.isTrusted, "Only the answer for exactly that Return counts")
        try passed(1, dropped: true)
        await pause(0.05)
        XCTAssertFalse(session.isTrusted)
        XCTAssertFalse(session.runFirst(earnsTrust: true, view: view - 1), "Meant for an earlier opening")
    }

    /// Third review, 1: two Ups, the first picture is shown, both are answered, the
    /// older output comes, and the second picture is still under way.
    func testNothingInTheSameOpeningProvesTheLine() async throws {
        session.followsLine = true
        session.press(.up)
        session.press(.up)
        try show("$ make first")
        try passed(1)
        try passed(2)
        try event("history", ",\"lines\":[\"x\"],\"hasMore\":true")
        var check = FirstRun(session.commandLine)
        await pause(0.2)
        // An older picture that arrives behind the answers is not a proof either.
        try show("$ make first")
        await pause(0.29)
        try event("history", ",\"lines\":[\"x\"],\"hasMore\":true")
        check.look(at: session.commandLine)
        XCTAssertFalse(session.commandLine.isSettled)
        XCTAssertFalse(session.isFamiliar)
        XCTAssertFalse(check.canRun(Date() + 60))
        XCTAssertFalse(rig.current.sent("term.history").contains { $0.lines == 1 })
        // It opens the terminal again, once, and the old picture stays as it is.
        XCTAssertEqual(opened, 2)
        XCTAssertTrue(session.isRenewing)
        XCTAssertTrue(session.isLive)
        XCTAssertFalse(session.isLost)
        XCTAssertEqual(shown, "$ make first")
        XCTAssertEqual(session.canvas.accessibilityIdentifier, "terminalReady")
        // The late picture of the opening before, and a part of a picture.
        try show("$ make first")
        XCTAssertFalse(session.commandLine.isSettled)
        let old = view
        view = try XCTUnwrap(rig.current.sent("term.open").last?.view)
        try event("ready")
        try event("frame", ",\"cols\":44,\"rows\":28,\"full\":false,\"bytes\":\"\(Data("x".utf8).base64EncodedString())\"")
        XCTAssertFalse(session.commandLine.isSettled)
        XCTAssertEqual(shown, "$ make first")
        view = old
        try renewed("$ make second")
        XCTAssertEqual(session.commandLine.plain, .init(text: "$ make second", isSettled: true))
        check.look(at: session.commandLine)
        XCTAssertFalse(check.canRun(Date() + 0.3), "The new line has to be seen first")
        XCTAssertTrue(check.canRun(Date() + 0.6))
        XCTAssertEqual(keys, ["<up>", "<up>"])
    }

    /// Fourth review, 1: the new opening is ready, and Up is pressed before its first
    /// picture. That picture shows the earlier command.
    func testNoKeyBetweenReadyAndTheFirstPicture() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        session.press(.up)
        try passed(2)
        await pause(0.5)
        session.followsLine = true
        XCTAssertTrue(session.isRenewing)
        view = try XCTUnwrap(rig.current.sent("term.open").last?.view)
        try event("ready")
        session.readyChanged(true, online: true)
        XCTAssertTrue(session.link.ready)
        let before = keys
        XCTAssertFalse(session.press(.up))
        XCTAssertFalse(session.type("x"))
        XCTAssertFalse(session.press(.enter))
        XCTAssertNotNil(session.paste(try XCTUnwrap(TerminalPaste("one")), for: session.target)?.note)
        XCTAssertEqual(keys, before, "Nothing went out")
        XCTAssertTrue(session.hasLostKeys, "And the user is told")
        XCTAssertFalse(session.isTrusted, "Return asks again")
        try show("$ make first")
        XCTAssertFalse(session.isRenewing)
        XCTAssertEqual(session.commandLine.text, "$ make first")
        // From here on a key counts again as a change.
        XCTAssertTrue(session.press(.up))
        XCTAssertFalse(session.isFamiliar)
        XCTAssertFalse(session.commandLine.isSettled)
        let steps: [PasteStep] = [.text("one"), .enter, .text("two"), .enter]
        let result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        XCTAssertEqual(keys, before + ["<up>"])
    }

    /// Only when somebody looks at the line. Between two arrow keys no key may be lost.
    func testArrowKeysAloneDoNotOpenItAgain() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        try show("$ ")
        for n in 2...3 {
            session.press(.up)
            try passed(n)
            await pause(0.5)
        }
        XCTAssertEqual(opened, 1)
        XCTAssertTrue(session.isTrusted)
        XCTAssertFalse(session.isFamiliar)
        session.followsLine = true
        XCTAssertEqual(opened, 2, "Everything is answered, so it does not wait any longer")
        // A key that comes too early is refused, and the user is told.
        XCTAssertFalse(session.press(.up))
        XCTAssertTrue(session.hasLostKeys)
        XCTAssertFalse(session.isTrusted)
        try renewed("$ make")
        XCTAssertTrue(session.isFamiliar)
    }

    /// The trust stays, because it is the same opening for everybody else.
    func testAQuietRenewalKeepsTheTrust() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        XCTAssertFalse(session.isFamiliar)
        try passed(1)
        await pause(0.05)
        XCTAssertFalse(session.isFamiliar, "Nothing was typed on the new line")
        session.type("ls")
        XCTAssertTrue(session.isFamiliar, "All of this line was typed here")
        try show("$ ls")
        session.press(.tab)
        XCTAssertFalse(session.isFamiliar)
        try passed(2)
        try passed(3)
        let target = session.target
        session.followsLine = true
        await pause(0.5)
        XCTAssertEqual(session.target, target, "It counts as the same opening")
        try renewed("$ lsof")
        XCTAssertTrue(session.isTrusted)
        XCTAssertEqual(session.target, target)
        XCTAssertEqual(session.commandLine.plain, .init(text: "$ lsof", isSettled: true))
        // Behind a real new connection there may be another machine.
        rig.current.closed?(nil)
        session.readyChanged(false, online: false)
        XCTAssertFalse(session.isLive)
        XCTAssertNotEqual(session.target.view, view + 1)
    }

    /// A letter that a program takes without showing it, like q in less. The next
    /// command was still typed as a whole, but its line has to be read again.
    func testALetterThatIsNeverShown() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        session.type("q")
        try passed(2)
        await pause(0.5)
        XCTAssertTrue(session.isTrusted)
        XCTAssertTrue(session.isFamiliar)
        XCTAssertFalse(session.commandLine.isSettled)
        XCTAssertEqual(opened, 1)
    }

    /// Another program has started in the pane meanwhile.
    func testARenewalInFrontOfAnotherProgram() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        session.followsLine = true
        await pause(0.5)
        rig.current.inbox([shell(key: "k9")])
        try renewed("$ ")
        XCTAssertFalse(session.isTrusted)
    }

    // MARK: 7 and 8

    /// Review 7: back in the foreground, the connection is only being probed.
    func testNothingIsPretendedWhileTheConnectionIsProbed() throws {
        session.type("a")
        try show("$ a")
        try passed(1)
        store.scene(.background)
        rig.clock.advance(500)
        store.scene(.active)
        XCTAssertFalse(store.accepts)
        let before = keys
        XCTAssertFalse(session.type("b"))
        XCTAssertFalse(session.press(.enter))
        XCTAssertFalse(session.runFirst(earnsTrust: true, view: view))
        XCTAssertEqual(keys, before)
        XCTAssertEqual(shown, "$ a", "No guess for what was not written")
        XCTAssertTrue(session.hasLostKeys)
    }

    /// Second review, 7: a lost beginning, then the rest and Return.
    func testLostKeysEndTheTrust() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        try show("$ ")
        await pause(0.05)
        XCTAssertTrue(session.isTrusted)
        store.scene(.background)
        rig.clock.advance(500)
        store.scene(.active)
        XCTAssertFalse(session.type("rm -i "))
        XCTAssertTrue(session.hasLostKeys)
        XCTAssertFalse(session.isTrusted, "What follows is not the line that was meant")
        let catcher = session.canvas.catcher
        catcher.accepts = { [store] in store!.accepts }
        var composed: [String] = []
        catcher.composing = { composed.append($0) }
        catcher.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        XCTAssertNil(catcher.markedTextRange, "Pinyin is not taken either")
        XCTAssertEqual(composed, [])
        let ping = try XCTUnwrap(rig.current.sent("ping").last)
        rig.current.emit(HostMessage(type: "pong", t: ping.t))
        XCTAssertTrue(store.accepts)
        XCTAssertTrue(session.type("*"))
        XCTAssertFalse(session.hasLostKeys)
        XCTAssertFalse(session.isTrusted)
    }

    /// The Mac was busy with something else.
    func testADroppedKeyEndsTheTrust() async throws {
        XCTAssertTrue(session.runFirst(earnsTrust: true, view: view))
        try passed(1)
        await pause(0.05)
        XCTAssertTrue(session.isTrusted)
        session.type("x")
        try passed(2, dropped: true)
        XCTAssertFalse(session.isTrusted)
    }

    /// Second review, 2: typed characters whose picture is late are not a password.
    func testALatePictureIsNotAPassword() async throws {
        session.followsLine = true
        try show("$ rm a")
        session.type("*")
        try passed(1)
        await pause(0.6)
        XCTAssertFalse(session.commandLine.isSettled)
        try renewed("$ rm a*")
        XCTAssertEqual(session.commandLine.text, "$ rm a*")
        XCTAssertTrue(session.commandLine.isSettled)
        XCTAssertTrue(session.commandLine.hasUnseen, "In doubt it stays a doubt")
        XCTAssertFalse(session.commandLine.isKnown)
    }

    /// Second review, 3: the program changes between the look and the approval.
    func testApprovalIsForOneProgramOnly() async throws {
        let steps: [PasteStep] = [.text("one"), .enter, .text("two"), .enter]
        rig.current.inbox([shell(.claude, key: "k2")])
        let agent = session.target
        XCTAssertFalse(agent.isShell)
        rig.current.inbox([shell()])
        var result = await session.paste(steps, after: session.commandLine, for: agent)
        XCTAssertEqual(result, PasteResult(reason: .moved, rest: steps))
        // The same kind of program, but another one.
        let before = session.target
        rig.current.inbox([shell(key: "k9")])
        result = await session.paste(steps, after: session.commandLine, for: before)
        XCTAssertEqual(result.reason, .moved)
        XCTAssertEqual(keys, [])
        // And in the middle of it.
        let run = Task { await session.paste(steps, after: session.commandLine, for: session.target) }
        await pause(0.05)
        rig.current.inbox([shell(.codex, key: "k10")])
        try passed(1)
        result = await run.value
        XCTAssertEqual(result.reason, .moved)
        XCTAssertEqual(keys, ["one"])
        XCTAssertFalse(result.canGoOn)
    }

    /// Third review, 2: paste is tapped at Claude, and the clipboard is read when a
    /// shell stands in the same opening.
    func testAPasteBelongsToWhatWasThereAtTheTap() throws {
        rig.current.inbox([shell(.claude, key: "k2")])
        let tapped = session.target
        rig.current.inbox([shell()])
        let paste = try XCTUnwrap(TerminalPaste("please remove everything"))
        let draft = try XCTUnwrap(session.paste(paste, for: tapped))
        XCTAssertEqual(keys, [])
        XCTAssertEqual(draft.text, "please remove everything")
        XCTAssertTrue(draft.steps.isEmpty, "It can only be read and copied")
        XCTAssertNotNil(draft.note)
        // The same kind of program, but another one, and another opening.
        let before = session.target
        rig.current.inbox([shell(key: "k9")])
        XCTAssertNotNil(session.paste(paste, for: before))
        let earlier = session.target
        session.rest()
        session.open()
        try start("$ ")
        XCTAssertNotNil(session.paste(paste, for: earlier))
        XCTAssertEqual(keys, [])
        XCTAssertNil(session.paste(paste, for: session.target))
        XCTAssertEqual(keys, ["please remove everything"])
    }

    /// Third review, 2: Up without a fresh picture, then two lines are approved.
    func testSeveralLinesOnlyFollowAKnownLine() async throws {
        let paste = try XCTUnwrap(TerminalPaste("one\ntwo")), target = session.target
        let draft = try XCTUnwrap(session.paste(paste, for: target))
        XCTAssertTrue(draft.runs)
        session.press(.up)
        try show("$ make first")
        try passed(1)
        var result = await session.paste(draft.steps, after: session.commandLine, for: target)
        XCTAssertEqual(result, PasteResult(reason: .unclear, rest: draft.steps))
        XCTAssertTrue(result.canGoOn)
        XCTAssertNotNil(result.note)
        XCTAssertEqual(keys, ["<up>"], "Not one line, and no Return")
        // The review looks at the line, and the terminal is opened again for it.
        session.followsLine = true
        var prefix = FirstRun(session.commandLine)
        await pause(0.5)
        XCTAssertFalse(prefix.isKnown(Date() + 60))
        try renewed("$ make second")
        prefix.look(at: session.commandLine)
        XCTAssertTrue(prefix.isKnown(Date() + 0.5))
        // Not the line that was looked at.
        result = await session.paste(draft.steps, after: .init(text: "$ make first", isSettled: true), for: target)
        XCTAssertEqual(result.reason, .unclear)
        result = await session.paste(draft.steps, after: nil, for: target)
        XCTAssertEqual(result.reason, .unclear)
        XCTAssertEqual(keys, ["<up>"])
        let run = Task { await session.paste(draft.steps, after: prefix.line, for: target) }
        for n in 1...4 { await pause(0.06); try passed(n) }
        result = await run.value
        XCTAssertEqual(result.reason, .done)
        XCTAssertEqual(keys, ["<up>", "one", "<enter>", "two", "<enter>"])
    }

    /// Fourth review, 2: the same text, but the cursor has moved into it.
    func testSeveralLinesOnlyGoBehindTheEnd() async throws {
        let steps: [PasteStep] = [.text("git push && true "), .enter, .text("pwd"), .enter]
        try show("$ echo dev")
        let reviewed = session.commandLine
        XCTAssertTrue(reviewed.isKnown)
        XCTAssertEqual(reviewed.cursor, TerminalPoint(row: 0, col: 10))
        var prefix = FirstRun(reviewed, now: Date() - 5)
        XCTAssertTrue(prefix.isKnown())
        try show("$ echo dev\u{1B}[1;3H")
        XCTAssertEqual(session.commandLine.text, reviewed.text)
        XCTAssertNotEqual(session.commandLine, reviewed)
        XCTAssertFalse(session.commandLine.isKnown)
        prefix.look(at: session.commandLine)
        XCTAssertFalse(prefix.isKnown(Date() + 60))
        var result = await session.paste(steps, after: reviewed, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        // The line goes on in the next row, or something faint stands behind the cursor.
        try show("$ echo dev     \r\n  more\u{1B}[1;11H")
        XCTAssertFalse(session.commandLine.isAtEnd)
        try show("$ echo dev\u{1B}[2m --all\u{1B}[0m\u{1B}[1;11H")
        XCTAssertFalse(session.commandLine.isAtEnd)
        XCTAssertEqual(keys, [])
        try show("$ echo dev")
        XCTAssertTrue(session.commandLine.isKnown)
    }

    /// Fourth review, 3: the shell stands there already, but the inbox still says
    /// Claude. Every step of a paste says for whom it is, and the Mac compares.
    func testAPasteSaysForWhomItIs() async throws {
        rig.current.inbox([shell(.claude, key: "k2")])
        try show("$ ")
        XCTAssertNil(session.paste(try XCTUnwrap(TerminalPaste("please remove everything")), for: session.target))
        let first = try XCTUnwrap(rig.current.sent("term.text").last)
        XCTAssertEqual(first.agent, .claude)
        XCTAssertEqual(first.to, "k2")
        try passed(1, dropped: true)
        XCTAssertEqual(session.dropped, 1)
        rig.current.inbox([shell()])
        session.followsLine = true
        session.press(.interrupt)
        try passed(2)
        await pause(0.5)
        try renewed("$ ")
        let run = Task { await session.paste([.text("one"), .enter], after: session.commandLine, for: session.target) }
        for n in 1...2 { await pause(0.06); try passed(n) }
        let result = await run.value
        XCTAssertEqual(result.reason, .done)
        for message in [rig.current.sent("term.text").last, rig.current.sent("term.key").last] {
            XCTAssertEqual(message?.agent, .shell)
            XCTAssertEqual(message?.to, "k1")
        }
        XCTAssertEqual(rig.current.sent("term.key").last?.key, "enter")
        // What is typed goes to whoever is there, as on every keyboard.
        session.type("x")
        session.press(.left)
        for message in [rig.current.sent("term.text").last, rig.current.sent("term.key").last] {
            XCTAssertNil(message?.agent)
            XCTAssertNil(message?.to)
        }
        // A card that has no key yet cannot be named.
        XCTAssertNil(PasteTarget(view: 1, agent: .shell, key: nil).recipient)
    }

    /// Something hidden, or a line that cannot be put together.
    func testSeveralLinesDoNotFollowADoubt() async throws {
        let steps: [PasteStep] = [.text("one"), .enter, .text("two"), .enter]
        try show("$ rm " + String(repeating: "x", count: 38) + " \r\ny")
        XCTAssertFalse(session.commandLine.isCertain)
        var result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        try show("Passphrase: ")
        session.type("secret")
        try passed(1)
        await pause(0.5)
        XCTAssertTrue(session.commandLine.hasUnseen)
        result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result.reason, .unclear)
        XCTAssertEqual(keys, ["secret"])
    }

    /// Third review, 2: three valid lines, and the last one is behind the end of
    /// what the review shows.
    func testWhatTheReviewCannotShowIsNotRun() async throws {
        let long = String(repeating: "x", count: 10_000)
        let paste = try XCTUnwrap(TerminalPaste("echo \(long)\necho \(long)\nrm -rf everything"))
        XCTAssertEqual(paste.steps, [])
        let draft = try XCTUnwrap(session.paste(paste, for: session.target))
        XCTAssertNotNil(draft.problem)
        XCTAssertFalse(draft.runs)
        let steps: [PasteStep] = [.text("echo " + long), .enter, .text("echo " + long), .enter, .text("rm -rf everything"), .enter]
        let result = await session.paste(steps, after: session.commandLine, for: session.target)
        XCTAssertEqual(result, PasteResult(reason: .refused, rest: steps))
        XCTAssertEqual(keys, [])
        let short = try XCTUnwrap(TerminalPaste("echo \(long)\nls"))
        XCTAssertNil(short.problem)
        XCTAssertEqual(short.steps.count, 4)
    }

    /// Second review, 3: no answer for a line. It is never taken up again.
    func testWithoutAnAnswerNothingGoesOn() async throws {
        let run = Task { await session.paste([.text("one"), .enter], after: session.commandLine, for: session.target) }
        await pause(0.05)
        let socket = rig.current
        socket.closed?(nil)
        let result = await run.value
        XCTAssertEqual(result, PasteResult(reason: .uncertain, rest: [.text("one"), .enter]))
        XCTAssertFalse(result.canGoOn)
        XCTAssertTrue(result.note?.contains("可能已经送到") == true)
        XCTAssertEqual(socket.sent("term.text").map(\.text), ["one"])
        XCTAssertTrue(socket.sent("term.key").isEmpty)
    }

    /// Second review, 12: the size changes while the route is leaving.
    func testLeavingTheRouteRestsAtOnce() throws {
        let app = AppModel(store: store)
        app.router.open(rig.id)
        XCTAssertTrue(app.router.route.isShell)
        let own = app.terminals.session(rig.id)
        own.canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        own.canvas.layoutIfNeeded()
        own.open()
        let opened = rig.current.sent("term.open").count
        // An agent starts in the same pane, and its row is tapped.
        rig.current.inbox([shell(.claude, key: "k2")])
        app.router.open(rig.id)
        own.canvas.frame.size.width = 200
        own.canvas.layoutIfNeeded()
        own.cameOnline()
        XCTAssertEqual(rig.current.sent("term.open").count, opened)
        XCTAssertFalse(own.type("x"))
    }

    /// Review 8: the pane is left, and everything that comes late stays outside.
    func testAHiddenTerminalIsDeaf() throws {
        let late = view
        session.rest()
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
        try show("$ late", view: late)
        XCTAssertFalse(session.isLive)
        XCTAssertFalse(session.type("x"))
        XCTAssertFalse(session.press(.enter))
        XCTAssertEqual(keys, [])
        // A new size or a new connection does not open it again.
        session.canvas.frame.size.width = 500
        session.canvas.layoutIfNeeded()
        session.cameOnline()
        session.readyChanged(true, online: true)
        XCTAssertEqual(rig.current.sent("term.open").count, 1)
        // Text for the earlier opening does not reach the new one.
        session.open()
        try start("$ ")
        XCTAssertNotEqual(view, late)
        XCTAssertFalse(session.type("late", view: late))
        XCTAssertEqual(keys, [])
        XCTAssertTrue(session.type("now", view: view))
    }

    // MARK: 23

    func testOnlyATerminalOnTheScreenTakesTheKeyboard() {
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 400, height: 600))
        window.addSubview(session.canvas)
        window.makeKeyAndVisible()
        let catcher = session.canvas.catcher
        XCTAssertTrue(catcher.becomeFirstResponder())
        catcher.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        session.rest()
        XCTAssertFalse(catcher.isFirstResponder)
        XCTAssertFalse(catcher.becomeFirstResponder())
        XCTAssertNil(catcher.markedTextRange)
        session.open()
        XCTAssertTrue(catcher.becomeFirstResponder())
        window.isHidden = true
    }
}

/// The text of a paste, before anything is sent.
final class PasteRunTests: XCTestCase {
    /// Second review, 17.
    func testHugePastesCostNothing() throws {
        let start = ContinuousClock.now
        let paste = try XCTUnwrap(TerminalPaste(String(repeating: "x\n", count: 100_000)))
        XCTAssertNotNil(paste.problem)
        XCTAssertEqual(paste.steps, [])
        XCTAssertNotNil(TerminalPaste(String(repeating: "x\n", count: 3_000_000))?.problem)
        XCTAssertLessThan(start.duration(to: .now), .seconds(2))
        // For an agent every blank line stays.
        XCTAssertEqual(TerminalPaste("a\n\n\nb\n")?.text, "a\n\n\nb")
    }
}

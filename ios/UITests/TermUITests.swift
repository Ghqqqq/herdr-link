import XCTest

/// Terminal. The first half runs on the demo. The second half needs
/// mac/qa/simhost.zsh: TEST_RUNNER_HL_PORT, TEST_RUNNER_HL_SHELL (terminal id of
/// an own shell tab), TEST_RUNNER_HL_CLAUDE. Web pages have `WebUITests`.
final class TermUITests: XCTestCase {
    private let app = XCUIApplication()
    private let values = ProcessInfo.processInfo.environment

    override func setUpWithError() throws {
        continueAfterFailure = false
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
    }

    override func tearDownWithError() throws {
        app.terminate()
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
    }

    // MARK: Helpers

    private func fold(open: Bool) {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { XCUIDevice.shared.hinge?.angle = open ? .pi : 0 }
        #endif
    }

    private var hasHinge: Bool {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { return XCUIDevice.shared.hinge != nil }
        #endif
        return false
    }

    private func demo(_ arguments: String..., latency: Int = 600) {
        app.launchArguments = ["--demo", "--latency", String(latency)] + arguments
        app.launch()
    }

    private func real(_ session: String, _ arguments: String...) throws {
        guard let port = values["HL_PORT"] else { throw XCTSkip("Needs the test host") }
        app.launchArguments = ["--fixture-port", port, "--screen", "terminal", "--session", session] + arguments
        app.launch()
        wait("terminalReady", 20)
        // Whatever an earlier test has left at the prompt.
        tap("key-ctrl")
        tap("ctrl-c")
        Thread.sleep(forTimeInterval: 1.2)
    }

    private func item(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }

    @discardableResult
    private func wait(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let element = item(id)
        if !element.appears(within: seconds) { capture("missing-\(id)"); XCTFail("\(id) is missing", file: file, line: line) }
        return element
    }

    private func tap(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        let element = wait(id, file: file, line: line)
        XCTAssertTrue(element.isEnabled, "\(id) is disabled", file: file, line: line)
        element.tapAtRest()
    }

    /// Waits until a button may be used, and tells how long that took.
    @discardableResult
    private func ready(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) -> TimeInterval {
        let start = Date(), element = item(id)
        while !(element.exists && element.isEnabled) {
            if Date().timeIntervalSince(start) > seconds { capture("not-ready-\(id)"); XCTFail("\(id) cannot be used", file: file, line: line); break }
            Thread.sleep(forTimeInterval: 0.02)
        }
        return Date().timeIntervalSince(start)
    }

    private func gone(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item(id).disappears(within: seconds), "\(id) is still there", file: file, line: line)
    }

    private var screen: String { item("terminalReady").value as? String ?? "" }

    /// Waits until the terminal shows a text.
    private func shows(_ text: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) {
        let end = Date() + seconds
        while Date() < end { if screen.contains(text) { return }; Thread.sleep(forTimeInterval: 0.1) }
        capture("not-shown")
        XCTFail("No “\(text)” in:\n\(screen)", file: file, line: line)
    }

    private func capture(_ name: String) {
        let picture = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: picture)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let folder = values["HL_SHOTS"] { try? picture.pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: name + ".png")) }
    }

    /// Text of a web page.
    private func page(_ text: String, file: StaticString = #filePath, line: UInt = #line) {
        if !app.staticTexts[text].firstMatch.appears(within: 10) { capture("page-missing"); XCTFail("No “\(text)” on the page", file: file, line: line) }
    }

    private func type(_ text: String) {
        if item("terminalKeyboard").label == "键盘" { tap("terminalKeyboard") }
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4))
        app.enter(text)
    }

    // MARK: Demo

    /// The safety rule of 1.2 in one glance: the line stands above the keys.
    func testFirstCommandIsSeenAboveTheKeys() {
        demo("--screen", "terminal")
        wait("terminalReady", 12)
        type("ls")
        tap("key-enter")
        let run = wait("approveExecution", 1)
        XCTAssertGreaterThan(item("key-enter").frame.minY, run.frame.maxY, "The strip stands on the keys")
        XCTAssertGreaterThanOrEqual(run.frame.height, 44)
        capture("first-command")
        tap("cancelExecution")
        gone("approveExecution")
        tap("key-enter")
        wait("approveExecution")
        Thread.sleep(forTimeInterval: 1)
        // The second Return is enough.
        tap("key-enter")
        gone("approveExecution")
        type("pwd")
        tap("key-enter")
        XCTAssertFalse(item("approveExecution").waitForExistence(timeout: 1), "Later commands are not asked about")
    }

    func testMoreKeysOnDemand() {
        demo("--screen", "terminal")
        wait("terminalReady", 12)
        XCTAssertFalse(item("key-up").exists)
        tap("joystick")
        for key in ["key-left", "key-up", "key-down", "key-right"] { XCTAssertTrue(wait(key).isHittable) }
        capture("keys-arrows")
        tap("key-ctrl")
        tap("ctrl-c")
        gone("ctrl-c")
        tap("key-ctrl")
        wait("ctrl-d")
        capture("keys-control")
        type("c")
        gone("ctrl-d")
        // The stick, dragged.
        let stick = wait("joystick")
        stick.press(forDuration: 0.1, thenDragTo: stick.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: -0.8)).referencedElement)
        tap("terminalBack")
    }

    func testKeyboardDoesNotCoverTheEnd() {
        demo("--screen", "terminal")
        wait("terminalReady", 12)
        let before = item("terminalReady").frame
        type("a")
        XCTAssertGreaterThan(app.keyboards.firstMatch.frame.minY, item("key-esc").frame.maxY - 1)
        XCTAssertEqual(item("terminalReady").frame.minY, before.minY, accuracy: 1)
        capture("keyboard")
        tap("terminalKeyboard")
        XCTAssertTrue(app.keyboards.firstMatch.disappears(within: 3))
    }

    /// Pinyin stands at the cursor while it is composed. Only the characters go out.
    func testPinyin() throws {
        demo("--screen", "terminal", latency: 100)
        wait("terminalReady", 12)
        type("a")
        // The keyboard is still coming up on a busy Mac.
        let key = app.keyboards.keys["n"].firstMatch, end = Date() + 10
        while Date() < end, !key.exists || key.frame.maxY > app.frame.maxY { Thread.sleep(forTimeInterval: 0.2) }
        Thread.sleep(forTimeInterval: 1)
        let candidate = app.descendants(matching: .any).matching(NSPredicate(format: "label == '你好'")).firstMatch
        var composes = false
        for _ in 0..<4 {
            for key in ["n", "i", "h", "a", "o"] { app.keyboards.keys[key].firstMatch.tap() }
            composes = candidate.appears(within: 1.5)
            if composes { break }
            for _ in 0..<5 { app.keyboards.keys.matching(NSPredicate(format: "identifier == 'delete'")).firstMatch.tap() }
            app.keyboards.buttons.matching(NSPredicate(format: "identifier == 'Next keyboard'")).firstMatch.tap()
            Thread.sleep(forTimeInterval: 0.5)
        }
        guard composes else { throw XCTSkip("This simulator has no Pinyin keyboard") }
        capture("pinyin-composing")
        // The keyboard puts a thin space between the syllables.
        XCTAssertTrue(screen.contains("❯ ani\u{2006}hao"), screen)
        tap("terminalKeyboard")
        XCTAssertTrue(candidate.exists)
        item("terminalReady").coordinate(withNormalizedOffset: CGVector(dx: 0.8, dy: 0.1)).tap()
        XCTAssertTrue(candidate.exists)
        XCTAssertTrue(screen.contains("❯ ani\u{2006}hao"), screen)
        if hasHinge {
            fold(open: true)
            Thread.sleep(forTimeInterval: 1)
            // In the new size the line has not proved itself yet, so there is only a sign.
            XCTAssertTrue(screen.contains("❯ a…"), "The composition ended with the fold: \(screen)")
            capture("pinyin-wide")
            fold(open: false)
            Thread.sleep(forTimeInterval: 1)
        }
        candidate.tap()
        shows("❯ a你好")
        XCTAssertFalse(screen.contains("你好你好"))
        capture("pinyin-chosen")
        // Ctrl takes a letter also here.
        tap("key-ctrl")
        app.keyboards.keys["c"].firstMatch.tap()
        gone("ctrl-d")
        XCTAssertFalse(candidate.exists)
    }

    func testWideTableOfNinetyColumns() throws {
        let host = try TalkHost(), id = "term_table"
        defer { host.stop() }
        host.add(id, agent: "shell", title: "Table", state: "shell", items: [])
        host.change(id, ["feed": "none"])
        let cells = (1...10).map { String(format: "col-%04d|", $0) }
        let row = cells.joined()
        XCTAssertEqual(row.count, 90)
        // Only the right half has a link. A long press proves what is under the finger.
        let linked = cells.prefix(5).joined() + "\u{1B}]8;;https://example.org/table\u{7}" + cells.suffix(5).joined() + "\u{1B}]8;;\u{7}"
        host.screen = Array(repeating: linked, count: 8).joined(separator: "\r\n")
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "terminal", "--session", id]
        app.launch()
        let terminal = wait("terminalReady", 12)
        let original = try XCTUnwrap(host.terminal.last?["cols"] as? Int)
        func choose(_ title: String) {
            tap("terminalMore")
            let button = app.buttons[title].firstMatch
            XCTAssertTrue(button.appears(within: 4))
            button.tapAtRest()
        }
        choose("看宽一点")
        shows(row)
        XCTAssertEqual(host.terminal.last?["cols"] as? Int, 100)
        capture("table-left")
        terminal.swipeLeft(velocity: .fast)
        capture("table-right")
        terminal.coordinate(withNormalizedOffset: CGVector(dx: 0.52, dy: 0.08)).press(forDuration: 0.8)
        XCTAssertTrue(app.staticTexts["拷贝链接"].appears(within: 3) || app.buttons["拷贝链接"].exists || app.menuItems["拷贝链接"].exists)
        terminal.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.8)).tap()
        choose("恢复宽度")
        XCTAssertTrue(eventually(4) { host.terminal.last?["cols"] as? Int == original })
        XCTAssertEqual(host.terminal.filter { $0["type"] as? String == "term.open" }.count, 1)
    }

    func testNewTaskHereAfterChangingShellFolders() throws {
        let host = try TalkHost(), id = "term_shell"
        defer { host.stop() }
        host.add(id, agent: "shell", title: "Terminal", state: "shell", items: [])
        host.change(id, ["feed": "none", "path": "~/work/atlas"])
        host.add("term_other", title: "Project", items: [])
        host.change("term_other", ["folder": "lumen", "path": "~/work/lumen"])
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "terminal", "--session", id]
        app.launch()
        wait("terminalReady", 12)
        func move(_ name: String) {
            host.change(id, ["folder": name, "path": "~/work/" + name])
            XCTAssertTrue(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "在 " + name)).firstMatch.appears(within: 4))
        }
        func startHere() {
            tap("terminalMore")
            let entry = app.buttons["在这里开新任务"].firstMatch
            XCTAssertTrue(entry.appears(within: 4))
            entry.tapAtRest()
            wait("folder")
            XCTAssertTrue(item("folder").label.contains("lumen"))
        }
        move("one")
        move("lumen")
        startHere()
        tap("agent-claude")
        wait("taskDraft").enter("tidy up")
        tap("panelDone")
        gone("taskDraft")
        move("two")
        startHere()
        XCTAssertEqual(wait("taskDraft").value as? String, "tidy up")
        tap("startTask")
        XCTAssertTrue(eventually(6) { host.launches.count == 1 })
        XCTAssertEqual(host.launches.first?["ref"] as? String, "term_other")
        XCTAssertEqual(host.launches.first?["text"] as? String, "tidy up")
        XCTAssertTrue(host.closes.isEmpty)
    }

    func testFoldKeepsTheTerminal() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        demo("--screen", "terminal", "--session", "term_done")
        wait("terminalReady", 12)
        type("hello")
        fold(open: true)
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 5), "The keyboard went away")
        wait("draft")
        XCTAssertTrue(eventually(4) { item("draft").frame.maxX < item("terminalReady").frame.minX }, "The conversation stands beside")
        app.typeText("x")
        capture("fold-wide-keyboard")
        XCUIDevice.shared.orientation = .landscapeRight
        Thread.sleep(forTimeInterval: 1)
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        capture("fold-tall-keyboard")
        XCUIDevice.shared.orientation = .portrait
        fold(open: false)
        wait("terminalReady")
        capture("fold-outer-again")
    }

    /// METER lines go into the log of the app.
    func testOpeningForTheMeter() throws {
        guard values["HL_METER"] != nil else { throw XCTSkip("Only for measuring") }
        demo("--meter", "--appearance", values["HL_LOOK"] ?? "light", latency: 600)
        for id in ["term_done", "term_work", "term_done", "term_crew", "term_work"] {
            wait("inboxTitle")
            for _ in 0..<6 {
                if item("session-\(id)").exists && item("session-\(id)").isHittable { break }
                app.swipeUp()
            }
            tap("session-\(id)")
            wait("draft")
            Thread.sleep(forTimeInterval: 1.6)
            NSLog("METER open terminal \(id)")
            tap("openTerminal")
            Thread.sleep(forTimeInterval: 2)
            NSLog("METER back")
            tap("terminalBack")
            Thread.sleep(forTimeInterval: 0.8)
            tap("back")
            Thread.sleep(forTimeInterval: 0.8)
        }
    }

    // MARK: The real bridge

    func testRealShell() throws {
        guard let shell = values["HL_SHELL"] else { throw XCTSkip("Needs a shell tab") }
        try real(shell)
        type("echo marker-$((40+2))")
        capture("real-typing")
        tap("key-enter")
        wait("approveExecution")
        capture("real-first-command")
        ready("approveExecution")
        tap("approveExecution")
        shows("marker-42")
        type("seq 1 300")
        tap("key-enter")
        shows("300")
        tap("terminalKeyboard")
        Thread.sleep(forTimeInterval: 2.5)
        for _ in 0..<3 { item("terminalReady").swipeDown(velocity: .fast) }
        wait("latest")
        capture("real-scrollback")
        XCTAssertFalse(screen.contains("300"))
        tap("latest")
        shows("300")
    }

    /// Up, then Return: the terminal is opened again by itself, and nothing shows
    /// it. The line that really stands there is confirmed, and the trust stays.
    func testRealArrowThenReturn() throws {
        guard let shell = values["HL_SHELL"] else { throw XCTSkip("Needs a shell tab") }
        try real(shell)
        type("clear; echo line-$((40+1))")
        tap("key-enter")
        ready("approveExecution")
        tap("approveExecution")
        shows("line-41\n")
        type("echo line-$((40+3))")
        tap("key-enter")
        shows("line-43\n")
        XCTAssertFalse(item("approveExecution").exists)
        tap("joystick")
        for (index, wait) in [0, 1.5].enumerated() {
            Thread.sleep(forTimeInterval: 1.5)
            tap("key-up")
            tap("key-up")
            Thread.sleep(forTimeInterval: wait)
            tap("key-enter")
            let start = Date()
            self.wait("approveExecution")
            capture("arrow-waiting-\(index)")
            while !item("approveExecution").isEnabled, Date().timeIntervalSince(start) < 8 {
                XCTAssertTrue(item("terminalReady").exists, "The old picture stays")
                XCTAssertFalse(item("retryTerminal").exists)
                Thread.sleep(forTimeInterval: 0.02)
            }
            print("PERF Up, Up, \(wait) s, Return: confirmed after \(Int(Date().timeIntervalSince(start) * 1000)) ms (with the time of the test runner)")
            capture("arrow-ready-\(index)")
            tap("key-enter")
            gone("approveExecution")
            shows(index == 0 ? "line-41\n" : "line-43\n")
        }
        type("echo line-$((40+5))")
        tap("key-enter")
        shows("line-45\n")
        XCTAssertFalse(item("approveExecution").exists, "It is still the shell that was trusted")
        // Several lines behind a line that an arrow has brought.
        tap("terminalKeyboard")
        UIPasteboard.general.string = "X\necho pasted-$((40+6))"
        tap("key-up")
        tap("key-paste")
        ready("approvePaste", 8)
        capture("paste-behind-a-line")
        tap("approvePaste")
        shows("line-45X\n")
        shows("pasted-46\n")
    }

    func testRealSelection() throws {
        guard let shell = values["HL_SHELL"] else { throw XCTSkip("Needs a shell tab") }
        try real(shell)
        type("clear; echo choose-this-word and more")
        tap("key-enter")
        ready("approveExecution")
        tap("approveExecution")
        shows("choose-this-word and more\n")
        tap("terminalKeyboard")
        Thread.sleep(forTimeInterval: 1.5)
        let terminal = item("terminalReady")
        terminal.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 40, dy: 8)).press(forDuration: 0.8)
        XCTAssertTrue(app.staticTexts["拷贝"].appears(within: 3) || app.buttons["拷贝"].exists || app.menuItems["拷贝"].exists)
        capture("real-selection")
        terminal.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.9)).tap()
        terminal.pinch(withScale: 1.6, velocity: 2)
        Thread.sleep(forTimeInterval: 1.5)
        capture("real-larger")
        terminal.pinch(withScale: 0.4, velocity: -2)
        Thread.sleep(forTimeInterval: 1.5)
        capture("real-smaller")
        tap("terminalMore")
        capture("real-menu")
    }

    func testRealFullScreenPrograms() throws {
        guard let shell = values["HL_SHELL"] else { throw XCTSkip("Needs a shell tab") }
        try real(shell)
        type("less /etc/services")
        tap("key-enter")
        ready("approveExecution")
        tap("approveExecution")
        // The keyboard covers the upper half of the program, so it goes first.
        tap("terminalKeyboard")
        shows("Network services")
        Thread.sleep(forTimeInterval: 2.5)
        item("terminalReady").swipeUp()
        Thread.sleep(forTimeInterval: 2)
        capture("real-less")
        XCTAssertFalse(screen.contains("Network services"), "The wheel has turned on the Mac")
        type("q")
        type("vim -u NONE -N -c 'set shortmess=I' notes.txt\n")
        tap("terminalKeyboard")
        shows("Harbor notes")
        capture("real-vim")
        type(":q!\n")
        Thread.sleep(forTimeInterval: 1.5)
    }

    /// The last picture stands there at once, the live one follows.
    func testRealReopening() throws {
        guard let port = values["HL_PORT"], let claude = values["HL_CLAUDE"], let shell = values["HL_SHELL"] else { throw XCTSkip("Needs two sessions") }
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", claude, "--appearance", "dark"]
        app.launch()
        wait("draft", 20)
        Thread.sleep(forTimeInterval: 1.5)
        func open(_ name: String) {
            let start = Date()
            tap("openTerminal")
            capture(name)
            wait("terminalReady", 12)
            print("PERF \(name) live after \(Int(Date().timeIntervalSince(start) * 1000)) ms (with the time of the test runner)")
        }
        open("open-first")
        Thread.sleep(forTimeInterval: 1.5)
        type("hello from the phone")
        Thread.sleep(forTimeInterval: 1.5)
        capture("claude-typing")
        tap("key-ctrl"); capture("claude-control"); tap("ctrl-u")
        tap("terminalBack")
        Thread.sleep(forTimeInterval: 1)
        open("open-again")
        tap("terminalBack")
        tap("back")
        // Another terminal in between. The first one is only remembered.
        func openRow(_ id: String) {
            wait("inboxTitle")
            let row = item("session-" + id)
            for _ in 0..<4 { app.swipeDown(velocity: .fast) }
            for _ in 0..<12 {
                if row.exists && row.isHittable { break }
                app.swipeUp(velocity: .slow)
            }
            row.tap()
        }
        openRow(shell)
        wait("terminalReady", 12)
        tap("terminalBack")
        openRow(claude)
        wait("draft")
        Thread.sleep(forTimeInterval: 1.5)
        open("open-remembered")
    }

    /// Hardware keys, a paste of several lines, and a quote into the conversation.
    func testRealKeysPasteAndQuote() throws {
        guard !hasHinge else { throw XCTSkip("The Duo simulator does not pass on hardware keys") }
        guard let shell = values["HL_SHELL"], let claude = values["HL_CLAUDE"], let port = values["HL_PORT"] else { throw XCTSkip("Needs two sessions") }
        try real(shell)
        type("clear; sleep 60\n")
        wait("approveExecution")
        ready("approveExecution")
        type("\n")
        gone("approveExecution")
        Thread.sleep(forTimeInterval: 1)
        app.typeKey("c", modifierFlags: .control)
        shows("^C")
        type("echo one two")
        app.typeKey("w", modifierFlags: .control)
        type("three\n")
        // Ctrl-W has changed the line, so it is shown first.
        ready("approveExecution")
        tap("approveExecution")
        shows("one three\n")
        UIPasteboard.general.string = "echo first\necho second\n"
        tap("terminalKeyboard")
        tap("joystick")
        let paste = wait("key-paste")
        capture("keys-paste")
        paste.tap()
        ready("approvePaste", 8)
        capture("paste-review")
        tap("approvePaste")
        shows("second\n")
        app.terminate()

        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", claude]
        app.launch()
        wait("draft", 20)
        Thread.sleep(forTimeInterval: 1)
        tap("openTerminal")
        let terminal = wait("terminalReady", 12)
        Thread.sleep(forTimeInterval: 1.5)
        terminal.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.5)).press(forDuration: 0.8)
        let quote = app.descendants(matching: .any).matching(NSPredicate(format: "label == '引用到对话'")).firstMatch
        XCTAssertTrue(quote.appears(within: 3))
        capture("quote-menu")
        quote.tap()
        let draft = wait("draft")
        Thread.sleep(forTimeInterval: 1)
        XCTAssertTrue((draft.value as? String ?? "").hasPrefix(">"), draft.value as? String ?? "")
        capture("quoted")
        draft.typeText(XCUIKeyboardKey.delete.rawValue)
    }

    /// Pictures of the terminal in every pose, with and without the keyboard.
    func testRealPoses() throws {
        guard let port = values["HL_PORT"], let claude = values["HL_CLAUDE"], values["HL_SHOTS"] != nil else { throw XCTSkip("Only for pictures") }
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", claude, "--appearance", values["HL_LOOK"] ?? "dark"]
        app.launch()
        wait("draft", 20)
        Thread.sleep(forTimeInterval: 1)
        tap("openTerminal")
        wait("terminalReady", 12)
        func picture(_ pose: String) {
            Thread.sleep(forTimeInterval: 3)
            capture("pose-\(pose)")
            tap("terminalKeyboard")
            Thread.sleep(forTimeInterval: 1.5)
            XCTAssertLessThanOrEqual(item("key-esc").frame.maxY, app.keyboards.firstMatch.frame.minY + 1)
            capture("pose-\(pose)-keyboard")
            tap("terminalKeyboard")
            Thread.sleep(forTimeInterval: 0.8)
        }
        picture("upright")
        if hasHinge {
            fold(open: true)
            picture("wide")
            XCUIDevice.shared.orientation = .landscapeRight
            picture("tall")
        } else {
            XCUIDevice.shared.orientation = .landscapeLeft
            picture("landscape")
        }
    }

    /// A password asked for by a real shell. Nothing of it on the screen, and the
    /// line with it earns no trust.
    func testRealPassword() throws {
        guard let shell = values["HL_SHELL"] else { throw XCTSkip("Needs a shell tab") }
        try real(shell)
        type("read -s '?Pass''phrase: ' secret; echo done-reading")
        Thread.sleep(forTimeInterval: 1.6)
        tap("key-enter")
        wait("approveExecution")
        ready("approveExecution")
        // Another key ends the look at the line.
        app.typeText(" ")
        gone("approveExecution", 2)
        Thread.sleep(forTimeInterval: 1.6)
        tap("key-enter")
        ready("approveExecution")
        tap("approveExecution")
        shows("Passphrase:")
        for letter in ["g", "e", "h", "e", "i", "m"] {
            app.typeText(letter)
            XCTAssertEqual(screen.components(separatedBy: "Passphrase:").last?.trimmingCharacters(in: .whitespacesAndNewlines), "", screen)
        }
        capture("real-password")
        tap("key-enter")
        shows("done-reading\n")
        XCTAssertFalse(screen.contains("geheim"))
    }
}

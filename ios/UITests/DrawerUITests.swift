import XCTest

/// The terminal over the lower half of its conversation, against `TalkHost`.
final class DrawerUITests: WalkCase {
    private var host: TalkHost!
    private let session = "term_w" + UUID().uuidString.prefix(8)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        // A list at the end of a screen of 40 lines, as /mcp and the like paint it.
        host.screen = "\u{1B}[2J\u{1B}[H" + (1...26).map { "line \($0) of an earlier answer\r\n" }.joined()
            + "\u{1B}[1m Manage servers\u{1B}[0m\r\n\r\n\u{1B}[36m ❯ 1. notes        connected\u{1B}[0m\r\n   2. calendar     needs sign-in\r\n   3. atlas-search connected\r\n\r\n"
            + "\u{1B}[2m ↑↓ to move, Enter to choose, Esc to close\u{1B}[0m\u{1B}[29;2H"
        host.add(session, title: "Cache", items: (1...14).flatMap { n in
            [TalkHost.item("u\(n)", "user", ["text": "Question \(n)"]),
             TalkHost.item("a\(n)", "assistant", ["text": "Answer \(n). The cache was read twice. Every search went through the whole index first, and then once more through the part in memory. It is read once now."])]
        })
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func open(_ more: [String] = []) {
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", session] + (more.contains("--appearance") ? [] : ["--appearance", "dark"]) + more
        app.launch()
        wait("draft", 10)
        XCTAssertTrue(labelled("Answer 14").appears(within: 5))
    }

    private func types(_ type: String) -> [TalkHost.Message] { host.terminal.filter { $0["type"] as? String == type } }
    private var keys: [String] { host.terminal.compactMap { $0["key"] as? String ?? $0["text"] as? String } }

    private func until(_ what: String, _ seconds: TimeInterval = 5, file: StaticString = #filePath, line: UInt = #line, _ holds: () -> Bool) {
        let end = Date().addingTimeInterval(seconds)
        while !holds(), Date() < end { Thread.sleep(forTimeInterval: 0.05) }
        XCTAssertTrue(holds(), what, file: file, line: line)
    }

    /// The handle, or the header of the whole screen, to a height of the screen.
    private func pull(to y: CGFloat) {
        let handle = item("terminalHandle"), start = handle.exists ? handle.frame.midY : hasHinge ? 30 : 84
        let origin = app.coordinate(withNormalizedOffset: .zero)
        origin.withOffset(CGVector(dx: 200, dy: start)).press(forDuration: 0.05, thenDragTo: origin.withOffset(CGVector(dx: 200, dy: app.frame.height * y)),
                                                              withVelocity: .slow, thenHoldForDuration: 0.2)
        settle()
    }

    func testOpensOverTheLowerHalf() {
        open()
        let last = labelled("Answer 14").frame, room = item("draft").frame.minY
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        capture("half")
        let top = item("terminalHandle").frame.minY
        XCTAssertEqual(top / app.frame.height, 0.5, accuracy: 0.03)
        XCTAssertLessThan(item("draft").frame.maxY, top)
        XCTAssertEqual(labelled("Answer 14").frame.maxY - last.maxY, item("draft").frame.minY - room, accuracy: 2, "What was read stays above the editor")
        XCTAssertTrue(item("back").isHittable)
        // The conversation scrolls, the terminal stands.
        let place = labelled("Answer 14").frame.minY
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.22))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 90)), withVelocity: .slow, thenHoldForDuration: 0.2)
        settle(0.5)
        XCTAssertGreaterThan(labelled("Answer 14").frame.minY, place + 40)
        XCTAssertEqual(item("terminalHandle").frame.minY, top, accuracy: 1)
        // The keys of a list.
        for key in ["key-down", "key-up", "key-tab", "key-slash", "key-enter", "key-esc"] { tap(key) }
        until("Every key arrives, in this order: \(keys)") { self.keys == ["down", "up", "tab", "/", "enter", "esc"] }
        tap("terminalBack")
        gone("terminalReady")
        until("The Mac gets its size back") { self.host.terminal.last?["type"] as? String == "term.close" }
        settle()
        XCTAssertEqual(item("draft").frame.minY, room, accuracy: 1)
    }

    func testPullUpAndDown() {
        open()
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        tap("terminalHandle")
        gone("terminalHandle")
        settle()
        capture("whole")
        XCTAssertFalse(item("draft").isHittable)
        // From the header to a place in between, where it stays.
        pull(to: 0.42)
        capture("in-between")
        let share = item("terminalHandle").frame.minY / app.frame.height
        XCTAssertEqual(share, 0.42, accuracy: 0.06)
        XCTAssertTrue(item("draft").isHittable)
        // Down closes it, and it comes back as high as it was.
        pull(to: 0.9)
        gone("terminalReady")
        until("The Mac gets its size back") { self.host.terminal.last?["type"] as? String == "term.close" }
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        XCTAssertEqual(item("terminalHandle").frame.minY / app.frame.height, share, accuracy: 0.01)
        pull(to: 0.1)
        gone("terminalHandle")
        XCTAssertFalse(item("draft").isHittable)
        tap("terminalBack")
        reachable("openTerminal")
        XCTAssertEqual(types("term.size").count, 0, "Only opening tells the Mac a size")
        XCTAssertEqual(Set(types("term.open").compactMap { $0["rows"] as? Int }).count, 1, "The size of the whole screen, whatever the height")
    }

    func testTheKeyboardOfEach() {
        open()
        tap("openTerminal")
        wait("terminalReady", 12)
        tap("terminalKeyboard")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4))
        settle()
        capture("typing")
        let keyboard = app.keyboards.firstMatch.frame.minY
        XCTAssertLessThan(item("key-enter").frame.maxY, keyboard + 1)
        XCTAssertGreaterThan(item("key-enter").frame.minY - item("terminalHandle").frame.maxY, 60, "Some lines stay in sight")
        XCTAssertGreaterThan(item("terminalHandle").frame.minY - item("sessionTitle").frame.maxY, 60, "And some of the conversation")
        app.enter("x")
        until("It writes into the terminal") { self.keys == ["x"] }
        tap("terminalKeyboard")
        settle()
        XCTAssertEqual(item("terminalHandle").frame.minY / app.frame.height, 0.5, accuracy: 0.03)
        // The keyboard of the conversation lies on the drawer, nothing else moves.
        let editor = item("draft").frame.minY
        item("draft").tap()
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4))
        settle()
        capture("writing")
        XCTAssertEqual(item("draft").frame.minY, editor, accuracy: 1)
        item("draft").enter("hello")
        XCTAssertEqual(item("draft").value as? String, "hello")
        XCTAssertEqual(keys, ["x"])
        // A tap into the terminal takes it over, and the drawer rises again. On the outer
        // screen of the Duo only the handle is left above the keyboard.
        guard !hasHinge else { return }
        item("terminalReady").coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 160, dy: 30)).tap()
        settle(1.2)
        XCTAssertLessThan(item("key-enter").frame.maxY, app.keyboards.firstMatch.frame.minY + 1)
    }

    func testFromARefusal() {
        open()
        host.refuse("rejected", "unavailable", "x", showing: ["screen": ["What's new", "Press any key to go on"]])
        item("draft").tap()
        item("draft").enter("mine")
        tap("send")
        wait("retryLook")
        tap("retryLook")
        wait("terminalReady", 12)
        settle()
        capture("refusal")
        XCTAssertTrue(item("terminalHandle").exists)
        XCTAssertTrue(item("send-sure").isHittable, "The way on stays in sight")
        XCTAssertFalse(app.keyboards.firstMatch.exists)
        tap("key-enter")
        until("The key arrives") { self.keys == ["enter"] }
        tap("send-sure")
        until("Sent anyway") { self.host.sends.count == 2 }
    }

    func testFoldWhileItIsOpen() throws {
        try needsHinge()
        open()
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        XCTAssertTrue(item("terminalHandle").exists)
        pose(.wide)
        wait("draft")
        XCTAssertLessThan(item("draft").frame.maxX, item("terminalReady").frame.minX, "Beside the conversation, as always")
        XCTAssertFalse(item("terminalHandle").exists)
        capture("beside")
        item("draft").tap()
        item("draft").enter("kept")
        pose(.outer)
        wait("terminalHandle")
        XCTAssertTrue(app.keyboards.firstMatch.exists, "The editor is still in sight, and writing goes on")
        app.enter("!")
        XCTAssertEqual(item("draft").value as? String, "kept!")
        tap("dismissKeyboard")
        settle()
        capture("folded")
        XCTAssertEqual(types("term.open").count, 1)
        XCTAssertEqual(types("term.close").count, 0)
        // The conversation takes its drawer along.
        tap("back")
        wait("inboxTitle")
        until("The Mac gets its size back") { self.host.terminal.last?["type"] as? String == "term.close" }
    }

    /// The conversation waited below the terminal and got stuck when it came back with another width.
    func testUnfoldWithTheTerminalOnTheWholeScreen() throws {
        try needsHinge()
        launch("--screen", "session", "--session", "term_done", latency: 100)
        tap("openTerminal")
        tap("terminalHandle")
        gone("terminalHandle")
        settle()
        pose(.wide)
        reachable("draft")
        XCTAssertTrue(item("terminalReady").exists)
    }

    func testFromTheEdges() {
        open()
        func swipe(from x: CGFloat, to end: CGFloat) {
            app.coordinate(withNormalizedOffset: CGVector(dx: x, dy: 0.35))
                .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: end, dy: 0.35)), withVelocity: .slow, thenHoldForDuration: 0.2)
            settle(1.2)
        }
        // Given up. The key then opens the drawer as always.
        swipe(from: 0.998, to: 0.8)
        XCTAssertTrue(item("draft").isHittable)
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        XCTAssertEqual(item("terminalHandle").frame.minY / app.frame.height, 0.5, accuracy: 0.03)
        // The conversation takes its drawer along.
        swipe(from: 0.002, to: 0.8)
        reachable("newTask")
        XCTAssertFalse(item("terminalReady").exists)
        until("The Mac gets its size back") { self.host.terminal.last?["type"] as? String == "term.close" }
        // Texts that other tests have left unsent can stand above it.
        find("session-" + session)
        tap("session-" + session)
        wait("draft")
        settle(1.2)
        swipe(from: 0.998, to: 0.2)
        wait("terminalReady", 12)
        XCTAssertFalse(item("terminalHandle").exists, "From that edge it is the whole screen")
        swipe(from: 0.002, to: 0.8)
        XCTAssertTrue(item("draft").isHittable)
    }

    // MARK: For the eye

    func testLook() throws {
        guard let look = ProcessInfo.processInfo.environment["HL_LOOK"] else { throw XCTSkip("Only for a look") }
        open(["--appearance", look == "light" ? "light" : "dark", "-UIPreferredContentSizeCategoryName", look == "large" ? "UICTContentSizeCategoryAccessibilityXXL" : "UICTContentSizeCategoryL"])
        for pose in hasHinge && look != "large" ? [Pose.outer, .tall] : [.outer] {
            if hasHinge { self.pose(pose) }
            let name = "drawer-\(hasHinge ? pose.rawValue : "17")-\(look)-"
            tap("openTerminal")
            wait("terminalReady", 12)
            settle()
            capture(name + "1-half")
            tap("terminalKeyboard")
            settle(1.2)
            capture(name + "2-typing")
            tap("terminalKeyboard")
            settle()
            item("draft").tap()
            settle(1.2)
            capture(name + "3-writing")
            if item("dismissKeyboard").exists { item("dismissKeyboard").tap() }
            settle()
            tap("terminalHandle")
            settle()
            capture(name + "4-whole")
            if look != "large" {
                tap("terminalMore")
                settle()
                capture(name + "5-menu")
                app.buttons["只占下半屏"].firstMatch.tapAtRest()
                wait("terminalHandle")
            }
            tap("terminalBack")
            settle()
        }
    }
}

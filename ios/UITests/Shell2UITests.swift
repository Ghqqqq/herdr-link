import XCTest

/// Runs the 2.0 interface on the demo. Every step answers to a tap at once,
/// while the demo takes 600 milliseconds for each answer.
final class Shell2UITests: XCTestCase {
    private let app = XCUIApplication()

    override func setUpWithError() throws {
        continueAfterFailure = false
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
    }

    override func tearDownWithError() throws {
        app.terminate()
        guard ProcessInfo.processInfo.environment["HL_HOLD"] == nil else { return }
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

    private func launch(_ arguments: String..., latency: Int = 600) {
        app.launchArguments = ["--demo", "--latency", String(latency)] + arguments
        app.launch()
    }

    private func item(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }

    @discardableResult
    private func wait(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let element = item(id)
        XCTAssertTrue(element.appears(within: seconds), "\(id) is missing", file: file, line: line)
        return element
    }

    private func tap(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        let element = wait(id, file: file, line: line)
        // Some keys wait for a moment, against a tap that was meant for something else.
        XCTAssertTrue(eventually(2) { element.isEnabled }, "\(id) is disabled", file: file, line: line)
        element.tapAtRest()
    }

    /// Waits until a finger could reach it, for example after a column has moved.
    private func reachable(_ id: String, _ seconds: TimeInterval = 4, file: StaticString = #filePath, line: UInt = #line) {
        let element = item(id)
        let hit = eventually(seconds) { element.exists && element.isHittable }
        if !hit { capture("unreachable-\(id)"); print(app.debugDescription) }
        XCTAssertTrue(hit, "\(id) cannot be reached", file: file, line: line)
    }

    /// Scrolls the inbox until a row is there.
    private func find(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        wait("inboxTitle", file: file, line: line)
        for _ in 0..<6 {
            if item(id).exists && item(id).isHittable { break }
            app.swipeUp()
        }
        tap(id, file: file, line: line)
    }

    private func gone(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item(id).disappears(within: seconds), "\(id) is still there", file: file, line: line)
    }

    private func text(_ part: String, _ seconds: TimeInterval = 4, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", part)).firstMatch
        XCTAssertTrue(match.appears(within: seconds), "No text “\(part)”", file: file, line: line)
    }

    private func capture(_ name: String) {
        let picture = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: picture)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let folder = ProcessInfo.processInfo.environment["HL_SHOTS"] {
            try? picture.pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: name + ".png"))
        }
    }

    // MARK: One column

    func testApproveFromInbox() {
        // Slow enough for the test runner to see each step.
        launch(latency: 1500)
        XCTAssertTrue(wait("approve-term_p1").stands())
        XCTAssertEqual(wait("inboxTitle").label, "4 件事等你")
        tap("approve-term_p1")
        // Long before the Mac can have answered.
        XCTAssertTrue(item("answered-term_p1").appears(within: 1))
        XCTAssertTrue(item("answered-term_p1").label.hasPrefix("已批准"), item("answered-term_p1").label)
        text("3 件事等你")
        gone("card-term_p1")
        for _ in 0..<4 {
            if item("session-term_p1").exists { break }
            app.swipeUp()
        }
        wait("session-term_p1", 1)
    }

    func testWiderPermissionAsksAgain() {
        launch()
        tap("wider-term_p1-always")
        wait("widerConfirm")
        tap("widerBack")
        wait("approve-term_p1")
        tap("wider-term_p1-always")
        XCTAssertTrue(item("widerConfirm").stands())
        tap("widerConfirm")
        wait("answered-term_p1", 1)
        gone("card-term_p1")
    }

    func testAnswerInWordsIsKeptWhenRefused() {
        launch("--screen", "session", "--session", "term_p4")
        let draft = wait("draft")
        draft.tap()
        draft.enter("Afterglow 3")
        tap("send")
        // The demo changes this question once.
        wait("remark-term_p4")
        XCTAssertEqual(draft.value as? String, "Afterglow 3")
        // It was written for the question before, so the first tap only asks.
        Thread.sleep(forTimeInterval: 0.8)
        tap("send")
        text("这句话不是对着这个问题写的。要用它来回答，请再点一次发送。")
        XCTAssertEqual(draft.value as? String, "Afterglow 3")
        Thread.sleep(forTimeInterval: 0.8)
        tap("send")
        // “回答已送达” stands for one second only, too short for a busy Mac.
        wait("liveRow", 12)
        XCTAssertFalse(item("remark-term_p4").exists)
    }

    func testSendStopAndReturn() {
        launch(latency: 2500)
        find("session-term_done")
        wait("sessionTitle", 1)
        XCTAssertFalse(item("send").isEnabled)
        let draft = wait("draft")
        draft.tap()
        draft.enter("run the tests")
        tap("send")
        XCTAssertEqual(draft.value as? String ?? "", "")
        text("发送中", 1)
        text("已送达")
        tap("stop")
        gone("stop")
        tap("dismissKeyboard")
        XCTAssertTrue(app.keyboards.firstMatch.disappears(within: 3))
        tap("back")
        reachable("newTask")
    }

    func testQueueWhileOffline() {
        launch("--screen", "session", "--session", "term_done")
        let draft = wait("draft")
        tap("sessionMore")
        app.buttons["模拟断线"].firstMatch.tapAtRest()
        draft.tap()
        draft.enter("later")
        tap("send")
        XCTAssertEqual(draft.value as? String ?? "", "")
        text("later")
        // It goes out by itself after the connection is back.
        text("已送达", 9)
    }

    func testOlderMessagesArriveWithoutAJump() {
        launch("--screen", "session", "--session", "term_done", latency: 300)
        wait("draft")
        let old = app.staticTexts["第 40 条历史记录"]
        for _ in 0..<8 {
            if old.exists && old.isHittable { break }
            app.swipeDown(velocity: .slow)
        }
        XCTAssertTrue(old.isHittable)
        let place = old.frame
        // More rows are added above now. The page must stand still.
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(old.frame.minY, place.minY, accuracy: 1)
        let first = app.staticTexts["第 2 条历史记录"]
        for _ in 0..<14 {
            if first.exists && first.isHittable { break }
            app.swipeDown(velocity: .fast)
        }
        XCTAssertTrue(first.isHittable, "The beginning cannot be reached")
        tap("latest")
        gone("latest")
        XCTAssertTrue(app.staticTexts["12 项检查全部通过"].firstMatch.exists)
    }

    func testRenameFromTheInbox() {
        launch(latency: 300)
        wait("inboxTitle")
        for _ in 0..<6 {
            if item("session-term_done").exists && item("session-term_done").isHittable { break }
            app.swipeUp()
        }
        // Half of the row can still lie under the bar.
        if item("session-term_done").frame.maxY > app.frame.maxY - 110 { app.swipeUp() }
        item("session-term_done").swipeLeft()
        app.buttons["重命名"].firstMatch.tapAtRest()
        let field = wait("renameField")
        field.tap()
        field.enter(" 2")
        tap("renameSave")
        gone("renameField")
        XCTAssertTrue(item("session-term_done").label.hasPrefix("核对发布说明 2"), item("session-term_done").label)
    }

    func testLandscape() throws {
        guard !hasHinge else { throw XCTSkip("Normal iPhone only") }
        launch("--screen", "session", "--session", "term_p1", latency: 100)
        wait("draft")
        XCUIDevice.shared.orientation = .landscapeLeft
        reachable("draft")
        capture("landscape-session")
        XCTAssertLessThan(item("openTerminal").frame.midY, item("draft").frame.minY, "The buttons stay at the top")
        tap("openTerminal")
        wait("terminalReady", 12)
        capture("landscape-terminal")
        tap("terminalBack")
        tap("back")
        reachable("newTask")
        capture("landscape-inbox")
    }

    func testEdgeSwipeGoesBack() {
        launch("--screen", "session")
        wait("draft")
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.002, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.75, dy: 0.5)))
        reachable("newTask")
        XCTAssertFalse(item("draft").isHittable)
    }

    func testNewTask() {
        launch()
        tap("newTask")
        let draft = wait("taskDraft")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        draft.enter("tidy up")
        tap("agent-codex")
        tap("startTask")
        gone("taskDraft", 1)
        wait("draft")
        text("tidy up")
    }

    func testCrew() {
        launch("--screen", "session", "--session", "term_crew")
        tap("crewBar")
        tap("worker-scope")
        text("由主会话回答，不需要你处理")
        tap("panelDone")
        gone("panelDone")
    }

    func testShellAsksBeforeTheFirstCommand() {
        launch("--screen", "terminal")
        wait("terminalReady", 12)
        tap("terminalKeyboard")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        app.enter("ls")
        tap("key-enter")
        wait("approveExecution")
        capture("terminal-confirm")
        tap("cancelExecution")
        gone("approveExecution")
        tap("key-enter")
        tap("approveExecution")
        gone("approveExecution")
        tap("joystick")
        tap("key-up")
        tap("terminalBack")
        reachable("newTask")
    }

    /// Writes “METER n ms” for every tap into the log of the app, see `TapMeter`.
    func testTapsForTheMeter() throws {
        guard ProcessInfo.processInfo.environment["HL_METER"] != nil else { throw XCTSkip("Only for measuring") }
        launch("--meter")
        func tap(_ id: String) { NSLog("METER tap %@", id); self.tap(id); Thread.sleep(forTimeInterval: 0.6) }
        tap("approve-term_p1")
        tap("option-term_p2-dark")
        for _ in 0..<4 {
            if item("session-term_done").exists { break }
            app.swipeUp()
        }
        tap("session-term_done")
        let draft = wait("draft")
        draft.tap()
        draft.enter("hello")
        tap("send")
        tap("dismissKeyboard")
        tap("openTerminal")
        tap("terminalBack")
        tap("back")
        for _ in 0..<4 {
            if item("session-term_crew").exists { break }
            app.swipeDown()
        }
        tap("session-term_crew")
        tap("openTerminal")
        tap("terminalBack")
        tap("back")
        tap("newTask")
        tap("agent-codex")
        tap("panelDone")
        tap("usage")
    }

    /// Apple's own check for contrast, touch areas, labels and cut text.
    func testAccessibilityAudit() throws {
        guard ProcessInfo.processInfo.environment["HL_AUDIT"] != nil else { throw XCTSkip("Slow, on request") }
        for screen in ["inbox", "session", "crew", "newtask", "settings", "terminal"] {
            launch("--screen", screen, latency: 100)
            Thread.sleep(forTimeInterval: 2)
            try app.performAccessibilityAudit { issue in
                print("AUDIT", screen, issue.compactDescription, "|", issue.element?.identifier ?? "", "|", issue.element?.label ?? "", "|", issue.element?.frame ?? .zero)
                return true
            }
        }
    }

    /// Inbox, open, send and approve through mac/qa/simhost.zsh. Needs a running
    /// host and a Claude Code session in it. HL_PORT, HL_TITLE.
    func testThroughTheRealBridge() throws {
        let values = ProcessInfo.processInfo.environment
        guard let port = values["HL_PORT"], let title = values["HL_TITLE"] else { throw XCTSkip("Needs the test host") }
        app.launchArguments = ["--fixture-port", port, "--appearance", "dark"]
        app.launch()
        if values["HL_APPROVE"] != nil {
            let card = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'card-' AND label BEGINSWITH %@", title)).firstMatch
            XCTAssertTrue(card.appears(within: 15))
            let id = card.identifier.dropFirst("card-".count)
            tap("approve-\(id)")
            XCTAssertTrue(item("answered-\(id)").appears(within: 1))
            capture("real-approving")
            gone("card-\(id)", 15)
            capture("real-approved")
            return
        }
        let row = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'session-' AND label BEGINSWITH %@", title)).firstMatch
        XCTAssertTrue(row.appears(within: 15))
        row.tap()
        let draft = wait("draft")
        capture("real-session")
        draft.tap()
        draft.enter("Use the Bash tool to run exactly this command: touch /tmp/hl-foundation-check")
        tap("send")
        XCTAssertEqual(draft.value as? String ?? "", "")
        text("已送达", 20)
        capture("real-sent")
        let approve = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'approve-'")).firstMatch
        let asked = approve.appears(within: 70)
        capture("real-asked")
        XCTAssertTrue(asked, "No request arrived")
        approve.tap()
        XCTAssertTrue(approve.disappears(within: 20))
        Thread.sleep(forTimeInterval: 8)
        capture("real-approved")
    }

    // MARK: iPhone Duo

    func testFoldKeepsFocusAndDraft() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        launch("--screen", "session", "--session", "term_done")
        let draft = wait("draft")
        draft.tap()
        draft.enter("outer")
        fold(open: true)
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 5))
        XCTAssertTrue(wait("dismissKeyboard").exists, "Focus was lost")
        draft.enter(" wide")
        XCTAssertEqual(draft.value as? String, "outer wide")
        XCTAssertTrue(item("newTask").exists, "Two columns expected")
        XCTAssertLessThan(item("newTask").frame.maxX, draft.frame.minX)
        capture("fold-wide-keyboard")
        XCUIDevice.shared.orientation = .landscapeRight
        draft.enter(" tall")
        XCTAssertEqual(draft.value as? String, "outer wide tall")
        capture("fold-tall-keyboard")
        XCUIDevice.shared.orientation = .portrait
        fold(open: false)
        XCTAssertTrue(wait("dismissKeyboard").exists, "Focus was lost")
        draft.enter(" back")
        XCTAssertEqual(draft.value as? String, "outer wide tall back")
    }

    /// The outer screen has its buttons beside the content, like the system apps.
    func testRailOnTheOuterScreen() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        launch()
        let task = wait("newTask"), more = item("inboxMore"), usage = item("usage")
        let edge = app.frame.width - 84
        for button in [task, more, usage] {
            XCTAssertGreaterThanOrEqual(button.frame.minX, edge)
            XCTAssertGreaterThanOrEqual(min(button.frame.width, button.frame.height), 48)
        }
        XCTAssertGreaterThan(usage.frame.minY, 165, "The clock stands above")
        XCTAssertLessThan(more.frame.maxY, task.frame.minY)
        let before = task.frame
        app.swipeUp()
        XCTAssertEqual(task.frame, before, "The rail does not scroll")
        capture("rail-scrolled")
        find("session-term_done")
        let draft = wait("draft")
        XCTAssertGreaterThan(wait("back").frame.minX, edge)
        XCTAssertEqual(item("openTerminal").frame.midY, item("send").frame.midY, accuracy: 2)
        draft.tap()
        gone("openTerminal")
        XCTAssertTrue(item("back").isHittable)
        capture("rail-keyboard")
        tap("dismissKeyboard")
        wait("openTerminal")
        tap("back")
        reachable("newTask")
    }

    func testTwoColumns() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        fold(open: true)
        launch()
        // The second column is never empty, and its request has its buttons only there.
        wait("approve-term_p1")
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "approve-term_p1").count, 1)
        capture("two-columns")
        app.swipeUp()
        tap("openTerminal")
        wait("terminalReady", 12)
        reachable("draft")
        XCTAssertFalse(item("newTask").isHittable)
        capture("two-columns-terminal")
        tap("terminalBack")
        reachable("newTask")
    }

    /// Leaves the simulator in one pose for screenshots. HL_HOLD: wide, tall or outer.
    func testHoldPose() throws {
        guard let pose = ProcessInfo.processInfo.environment["HL_HOLD"] else { throw XCTSkip("Only for screenshots") }
        launch()
        fold(open: pose != "outer")
        if pose == "tall" { XCUIDevice.shared.orientation = .landscapeRight }
        Thread.sleep(forTimeInterval: 1)
    }
}

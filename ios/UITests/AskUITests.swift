import XCTest

/// Requests on the demo, with real fingers and a slow Mac.
final class AskUITests: XCTestCase {
    private let app = XCUIApplication()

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
    private func wait(_ id: String, _ seconds: TimeInterval = 6, line: UInt = #line) -> XCUIElement {
        XCTAssertTrue(item(id).waitForExistence(timeout: seconds), "\(id) is missing", line: line)
        return item(id)
    }

    private func isIt(_ id: String, _ condition: String, _ seconds: TimeInterval = 4, line: UInt = #line) {
        let match = XCTNSPredicateExpectation(predicate: NSPredicate(format: condition), object: item(id))
        XCTAssertEqual(XCTWaiter.wait(for: [match], timeout: seconds), .completed, "\(id): \(condition), \(item(id).exists ? item(id).label : "missing")", line: line)
    }

    private func find(_ id: String, line: UInt = #line) {
        wait("inboxTitle", line: line)
        for _ in 0..<40 where !(item(id).exists && item(id).isHittable) {
            nudge()
        }
        if !(item(id).exists && item(id).isHittable) { capture("unreachable-\(id)"); print(app.debugDescription) }
        XCTAssertTrue(item(id).exists && item(id).isHittable, "\(id) cannot be reached", line: line)
        // Scrolling has come to rest.
        Thread.sleep(forTimeInterval: 0.6)
    }

    /// A short pull that does not run on.
    private func nudge() {
        let from = app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: 0.5)), to = app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: 0.24))
        from.press(forDuration: 0.02, thenDragTo: to, withVelocity: 500, thenHoldForDuration: 0.12)
    }

    private func capture(_ name: String) {
        guard let folder = ProcessInfo.processInfo.environment["HL_SHOTS"] else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: name + ".png"))
    }

    /// Two quick taps are one answer, and the card below does not move under the finger.
    func testDoubleTapAnswersOnce() {
        launch(latency: 1200)
        let approve = wait("approve-term_p1")
        let below = wait("option-term_p2-auto").frame, place = approve.frame
        approve.doubleTap()
        XCTAssertTrue(item("answered-term_p1").waitForExistence(timeout: 1))
        XCTAssertEqual(item("option-term_p2-auto").frame, below)
        // A finger that goes on tapping there hits nothing else, and holds the card in place.
        let spot = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: place.midX, dy: place.midY))
        for _ in 0..<4 { spot.tap(); Thread.sleep(forTimeInterval: 0.3) }
        XCTAssertTrue(item("answered-term_p1").exists)
        XCTAssertEqual(item("option-term_p2-auto").frame, below)
        XCTAssertFalse(item("answered-term_p2").exists)
        XCTAssertTrue(item("card-term_p1").waitForNonExistence(timeout: 12))
        XCTAssertFalse(item("answered-term_p2").exists)
        XCTAssertEqual(item("inboxTitle").label, "3 件事等你")
    }

    /// The list follows the finger, also when long cards come up for the first time.
    func testListNeverRunsBack() {
        launch("--state", "full")
        wait("approve-term_p1")
        let ids = ["p1", "p2", "p3", "p4", "command", "diff", "multi", "plan"].map { "card-term_\($0)" }
        func tops() -> [String: CGFloat] {
            var result: [String: CGFloat] = [:]
            for id in ids where item(id).exists { result[id] = item(id).frame.minY }
            return result
        }
        var before = tops()
        for step in 0..<14 {
            nudge()
            Thread.sleep(forTimeInterval: 0.5)
            let after = tops()
            let moves = after.compactMap { id, top in before[id].map { (id, Int($0 - top)) } }
            print("MOVE", step, moves.map { "\($0.0.dropFirst(10)) \($0.1)" }.sorted())
            for (id, move) in moves { XCTAssertGreaterThanOrEqual(move, -2, id) }
            XCTAssertLessThan((moves.map(\.1).max() ?? 0) - (moves.map(\.1).min() ?? 0), 24, "Something between them has changed its height")
            before = after
        }
    }

    func testLongCommandInTheInbox() {
        launch("--state", "full")
        find("unfold-term_command")
        XCTAssertFalse(item("approve-term_command").exists, "Nothing to approve before it was read")
        capture("inbox-long-cut")
        item("unfold-term_command").tap()
        XCTAssertTrue(item("unfold-term_command").waitForNonExistence(timeout: 2))
        capture("inbox-long-open")
        find("approve-term_command")
        isIt("approve-term_command", "enabled == true AND label == '批准'")
        capture("inbox-long-end")
        item("approve-term_command").tap()
        XCTAssertTrue(item("answered-term_command").waitForExistence(timeout: 1))
    }

    func testSeveralChoices() {
        launch("--state", "full", latency: 4000)
        find("submit-term_multi")
        // The bar at the bottom can still cover it, or the pull was too fast to read the question.
        for turn in 0..<8 where !item("submit-term_multi").isEnabled {
            let from = turn < 4 ? 0.5 : 0.38, to = turn < 4 ? 0.4 : 0.48
            app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: from)).press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: to)), withVelocity: 200, thenHoldForDuration: 0.3)
        }
        XCTAssertEqual(item("submit-term_multi").label, "提交 1 项")
        item("option-term_multi-2").tap()
        isIt("submit-term_multi", "label == '至少选一项' AND enabled == false", 4)
        item("option-term_multi-1").tap()
        item("option-term_multi-4").tap()
        isIt("submit-term_multi", "label == '提交 2 项'", 4)
        XCTAssertTrue(item("option-term_multi-4").isSelected)
        Thread.sleep(forTimeInterval: 0.4)
        capture("inbox-choices")
        item("submit-term_multi").tap()
        XCTAssertTrue(item("answered-term_multi").waitForExistence(timeout: 1))
        XCTAssertTrue(item("answered-term_multi").label.hasPrefix("已选 2 项：代码格式、"), item("answered-term_multi").label)
        capture("inbox-choices-sent")
    }

    /// The start button is always there, but only counts once the plan was read.
    func testPlanInTheSession() {
        launch("--state", "full", "--screen", "session", "--session", "term_plan")
        let start = wait("approve-term_plan")
        isIt("approve-term_plan", "hittable == true")
        XCTAssertFalse(start.isEnabled)
        XCTAssertEqual(start.label, "看完才能批准")
        capture("session-plan-top")
        let rest = start.frame
        app.swipeUp(velocity: .slow)
        XCTAssertTrue(start.isHittable)
        XCTAssertEqual(start.frame.minY, rest.minY, accuracy: 1, "It stands still while the text moves")
        capture("session-plan-middle")
        for _ in 0..<10 where !start.isEnabled { app.swipeUp(velocity: .slow) }
        isIt("approve-term_plan", "enabled == true")
        capture("session-plan-end")
        Thread.sleep(forTimeInterval: 0.5)
        start.tap()
        XCTAssertTrue(item("answered-term_plan").waitForExistence(timeout: 1))
    }

    func testChangesToAPlanAreOneTapAway() {
        launch("--state", "full", "--screen", "session", "--session", "term_plan", latency: 2500)
        wait("write-term_plan")
        for _ in 0..<40 where !(item("approve-term_plan").isEnabled && item("write-term_plan").isHittable) { nudge() }
        capture("session-plan-read")
        XCTAssertTrue(item("approve-term_plan").isEnabled)
        item("write-term_plan").tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 3))
        let draft = wait("draft")
        draft.enter("keep the old index")
        Thread.sleep(forTimeInterval: 0.6)
        capture("session-plan-words-end")
        item("send").tap()
        let isSent = item("answered-term_plan").waitForExistence(timeout: 1)
        capture("session-plan-words-sent")
        XCTAssertTrue(isSent)
        XCTAssertEqual(draft.value as? String ?? "", "")
    }

    /// The keyboard still moves the card when the send key is tapped. The tap is not lost.
    func testSendWhileTheKeyboardComes() {
        launch("--state", "full", "--screen", "session", "--session", "term_plan", latency: 2500)
        wait("write-term_plan")
        for _ in 0..<40 where !(item("approve-term_plan").isEnabled && item("write-term_plan").isHittable) { nudge() }
        item("write-term_plan").tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 3))
        wait("draft").enter("keep the old index")
        for _ in 0..<3 {
            item("dismissKeyboard").tap()
            Thread.sleep(forTimeInterval: 0.8)
            item("draft").tap()
        }
        item("send").tap()
        XCTAssertTrue(item("answered-term_plan").waitForExistence(timeout: 3))
        XCTAssertEqual(item("draft").value as? String ?? "", "")
    }

    func testOfflineAnswersNothing() {
        launch("--screen", "session", "--session", "term_p1")
        wait("approve-term_p1")
        item("sessionMore").tap()
        app.buttons["模拟断线"].firstMatch.tap()
        isIt("approve-term_p1", "label == '连上后才能批准' AND enabled == false", 4)
        capture("session-offline")
        isIt("approve-term_p1", "label == '批准' AND enabled == true", 9)
    }

    func testConfirmationSurvivesAFold() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        launch("--screen", "session", "--session", "term_p1", latency: 4000)
        wait("wider-term_p1-always").tap()
        wait("widerConfirm")
        capture("outer-confirm")
        fold(open: true)
        Thread.sleep(forTimeInterval: 1.2)
        XCTAssertTrue(item("widerConfirm").isHittable)
        capture("wide-confirm")
        XCUIDevice.shared.orientation = .landscapeRight
        Thread.sleep(forTimeInterval: 1.2)
        capture("tall-confirm")
        item("widerConfirm").tap()
        XCTAssertTrue(item("answered-term_p1").waitForExistence(timeout: 1))
    }

    /// Answers the next request of a real agent through mac/qa/simhost.zsh.
    /// HL_PORT, HL_TITLE, HL_DO: approve, reject, pick:<label>, tick:<label>,<label> or write:<text>. HL_SESSION: in the session.
    func testRealAgent() throws {
        let values = ProcessInfo.processInfo.environment
        guard let port = values["HL_PORT"], let title = values["HL_TITLE"], let deed = values["HL_DO"] else { throw XCTSkip("Needs the test host") }
        app.launchArguments = ["--fixture-port", port, "--appearance", values["HL_LIGHT"] == nil ? "dark" : "light"]
        app.launch()
        let name = "real-" + deed.prefix { $0.isLetter }
        let card = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'card-' AND label BEGINSWITH %@", title)).firstMatch
        wait("inboxTitle")
        for turn in 0..<40 where !card.waitForExistence(timeout: 1.5) { if turn % 14 < 7 { nudge() } else { app.swipeDown() } }
        XCTAssertTrue(card.exists, "No request of \(title)")
        let id = String(card.identifier.dropFirst("card-".count))
        if values["HL_SESSION"] != nil {
            find("card-\(id)")
            item("card-\(id)").tap()
            wait("sessionTitle")
            Thread.sleep(forTimeInterval: 1.5)
        }
        func press(_ button: String) {
            for _ in 0..<40 where !(item(button).exists && item(button).isHittable && item(button).isEnabled) { nudge() }
            Thread.sleep(forTimeInterval: 0.5)
            capture(name + "-asked")
            item(button).tap()
        }
        let parts = deed.split(separator: ":", maxSplits: 1).map(String.init)
        let started: Date
        switch parts[0] {
        case "approve", "reject":
            press("\(parts[0])-\(id)")
            started = Date()
        case "pick", "tick":
            let options = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "option-\(id)"))
            XCTAssertTrue(options.firstMatch.waitForExistence(timeout: 5))
            for label in parts[1].split(separator: ",") {
                let option = options.matching(NSPredicate(format: "label CONTAINS[c] %@", String(label))).firstMatch
                XCTAssertTrue(option.waitForExistence(timeout: 3), String(label))
                press(option.identifier)
            }
            if parts[0] == "tick" { press("submit-\(id)") }
            started = Date()
        default:
            let draft = wait("draft")
            draft.tap()
            draft.enter(parts[1])
            Thread.sleep(forTimeInterval: 0.8)
            capture(name + "-asked")
            item("send").tap()
            started = Date()
        }
        XCTAssertTrue(item("answered-\(id)").waitForExistence(timeout: 2), "Nothing happened")
        print("REAL", deed, item("answered-\(id)").exists ? item("answered-\(id)").label : "")
        capture(name + "-sending")
        let done = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label CONTAINS '已送达'"), object: item("answered-\(id)"))
        let result = XCTWaiter.wait(for: [done], timeout: 12)
        print("REAL", deed, result == .completed ? item("answered-\(id)").label : "gone or changed", Int(Date().timeIntervalSince(started) * 1000), "ms")
        capture(name + "-delivered")
        XCTAssertFalse(item("remark-\(id)").exists, item("remark-\(id)").exists ? item("remark-\(id)").label : "")
        Thread.sleep(forTimeInterval: 4)
        capture(name + "-after")
    }

    /// Pictures of the demo in every pose. HL_POSE: outer, wide or tall.
    func testPoses() throws {
        guard let pose = ProcessInfo.processInfo.environment["HL_POSE"] else { throw XCTSkip("Only for pictures") }
        for look in ["dark", "light"] {
            for session in [nil, "term_p1", "term_multi", "term_command", "term_diff", "term_plan"] {
                app.launchArguments = ["--demo", "--latency", "100", "--state", "full", "--appearance", look] + (session.map { ["--screen", "session", "--session", $0] } ?? [])
                app.launch()
                if hasHinge {
                    fold(open: pose != "outer")
                    if pose == "tall" { XCUIDevice.shared.orientation = .landscapeRight }
                }
                Thread.sleep(forTimeInterval: 2.2)
                capture("\(pose)-\(session ?? "inbox")-\(look)")
                // None of these fits on a phone.
                if let session, ["term_diff", "term_plan"].contains(session) { XCTAssertFalse(item("approve-\(session)").isEnabled, "\(session) in \(pose), \(look)") }
            }
        }
    }
}

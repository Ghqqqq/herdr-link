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
        XCTAssertTrue(item(id).appears(within: seconds), "\(id) is missing", line: line)
        return item(id)
    }

    private func isIt(_ id: String, _ condition: String, _ seconds: TimeInterval = 4, line: UInt = #line) {
        XCTAssertTrue(item(id).matches(NSPredicate(format: condition), within: seconds), "\(id): \(condition), \(item(id).exists ? item(id).label : "missing")", line: line)
    }

    private func find(_ id: String, reading: Bool = false, line: UInt = #line) {
        wait("inboxTitle", line: line)
        let target = item(id)
        for _ in 0..<40 {
            if target.exists && target.isHittable { break }
            if reading { read(from: 0.52, to: 0.32) } else { nudge() }
        }
        if !(target.exists && target.isHittable) { capture("unreachable-\(id)"); print(app.debugDescription) }
        XCTAssertTrue(target.exists && target.isHittable, "\(id) cannot be reached", line: line)
        XCTAssertTrue(target.stands(), "\(id) is still moving", line: line)
    }

    /// Let each part of the text stay in view, including what the keys covered.
    private func read(from: CGFloat, to: CGFloat) {
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: from))
        start.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: to)), withVelocity: 200, thenHoldForDuration: 0.3)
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
        XCTAssertTrue(approve.stands())
        let below = wait("option-term_p2-auto").frame, place = approve.frame
        approve.doubleTap()
        XCTAssertTrue(item("answered-term_p1").appears(within: 1))
        XCTAssertEqual(item("option-term_p2-auto").frame, below)
        // A finger that goes on tapping there hits nothing else, and holds the card in place.
        let spot = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: place.midX, dy: place.midY))
        for _ in 0..<4 { spot.tap(); Thread.sleep(forTimeInterval: 0.3) }
        XCTAssertTrue(item("answered-term_p1").exists)
        XCTAssertEqual(item("option-term_p2-auto").frame, below)
        XCTAssertFalse(item("answered-term_p2").exists)
        XCTAssertTrue(item("card-term_p1").disappears(within: 12))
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

    /// A tap that comes too early is not lost in silence: the key says so in its own place, nothing
    /// moves, nothing is sent, and the next tap counts, once.
    func testATapThatIsTooEarlyIsAnsweredByTheKey() {
        launch("-stand", "6", latency: 300)
        for (key, card) in [("approve-term_p1", "term_p1"), ("option-term_p2-auto", "term_p2")] {
            wait(key)
            Thread.sleep(forTimeInterval: 0.5)
            let before = item(key).frame, below = item("card-term_p2").frame
            item(key).tap()
            // It says so for two seconds, so nothing may wait here.
            let said = item(key).value as? String
            capture("nudge-\(card)")
            XCTAssertEqual(said, "停稳后再点一下")
            XCTAssertEqual(item(key).frame, before, "The card stands still")
            XCTAssertEqual(item("card-term_p2").frame, below)
            XCTAssertFalse(item("answered-\(card)").exists)
            Thread.sleep(forTimeInterval: 6)
            XCTAssertEqual(item(key).value as? String ?? "", "")
            XCTAssertFalse(item("answered-\(card)").exists, "It does not go out by itself")
            item(key).tap()
            XCTAssertTrue(item("answered-\(card)").appears(within: 1))
            XCTAssertTrue(item("card-\(card)").disappears(within: 12))
        }
    }

    func testLongCommandInTheInbox() {
        launch("--state", "full")
        find("unfold-term_command")
        XCTAssertFalse(item("approve-term_command").exists, "Nothing to approve before it was read")
        capture("inbox-long-cut")
        item("unfold-term_command").tap()
        XCTAssertTrue(item("unfold-term_command").disappears(within: 2))
        capture("inbox-long-open")
        find("approve-term_command", reading: true)
        let approve = item("approve-term_command")
        if !approve.isEnabled {
            read(from: 0.38, to: 0.5)
            read(from: 0.5, to: 0.26)
        }
        isIt("approve-term_command", "enabled == true AND label == '批准'")
        XCTAssertTrue(approve.stands())
        capture("inbox-long-end")
        approve.tap()
        XCTAssertTrue(item("answered-term_command").appears(within: 1))
    }

    func testSeveralChoices() {
        launch("--state", "full", latency: 4000)
        find("submit-term_multi")
        // The bar at the bottom can still cover it, or the pull was too fast to read the question.
        for turn in 0..<8 {
            if item("submit-term_multi").isEnabled { break }
            let from = turn < 4 ? 0.5 : 0.38, to = turn < 4 ? 0.4 : 0.48
            read(from: from, to: to)
        }
        XCTAssertEqual(item("submit-term_multi").label, "提交 1 项")
        item("option-term_multi-2").tap()
        isIt("submit-term_multi", "label == '至少选一项' AND enabled == false", 4)
        item("option-term_multi-1").tap()
        item("option-term_multi-4").tap()
        isIt("submit-term_multi", "label == '提交 2 项'", 4)
        XCTAssertTrue(item("option-term_multi-4").isSelected)
        XCTAssertTrue(item("submit-term_multi").stands())
        capture("inbox-choices")
        item("submit-term_multi").tap()
        XCTAssertTrue(item("answered-term_multi").appears(within: 1))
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
        for _ in 0..<10 {
            if start.isEnabled { break }
            app.swipeUp(velocity: .slow)
        }
        isIt("approve-term_plan", "enabled == true")
        capture("session-plan-end")
        XCTAssertTrue(start.stands())
        start.tap()
        XCTAssertTrue(item("answered-term_plan").appears(within: 1))
    }

    private func writeAboutPlan() {
        let write = wait("write-term_plan")
        for _ in 0..<40 {
            if item("approve-term_plan").isEnabled && write.isHittable { break }
            nudge()
        }
        capture("session-plan-read")
        XCTAssertTrue(item("approve-term_plan").isEnabled)
        XCTAssertTrue(write.stands() && write.isEnabled, "The write key is not ready")
        write.tap()
        let focus = item("dismissKeyboard"), keyboard = app.keyboards.firstMatch
        let ready = eventually(3) { focus.exists && keyboard.exists }
        if !ready { capture("plan-focus") }
        XCTAssertTrue(ready, "After one tap: editor focused \(focus.exists), keyboard \(keyboard.exists)")
    }

    func testChangesToAPlanAreOneTapAway() {
        launch("--state", "full", "--screen", "session", "--session", "term_plan", latency: 2500)
        writeAboutPlan()
        let draft = wait("draft")
        draft.enter("keep the old index")
        XCTAssertTrue(item("send").stands())
        capture("session-plan-words-end")
        item("send").tap()
        let isSent = item("answered-term_plan").appears(within: 1)
        capture("session-plan-words-sent")
        XCTAssertTrue(isSent)
        XCTAssertEqual(draft.value as? String ?? "", "")
    }

    /// The keyboard still moves the card when the send key is tapped. The tap is not lost.
    func testSendWhileTheKeyboardComes() {
        launch("--state", "full", "--screen", "session", "--session", "term_plan", latency: 2500)
        writeAboutPlan()
        wait("draft").enter("keep the old index")
        for _ in 0..<3 {
            item("dismissKeyboard").tap()
            Thread.sleep(forTimeInterval: 0.8)
            item("draft").tap()
        }
        item("send").tap()
        XCTAssertTrue(item("answered-term_plan").appears(within: 3))
        XCTAssertEqual(item("draft").value as? String ?? "", "")
    }

    func testOfflineAnswersNothing() {
        launch("--screen", "session", "--session", "term_p1")
        wait("approve-term_p1")
        item("sessionMore").tap()
        app.buttons["模拟断线"].firstMatch.tapAtRest()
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
        XCTAssertTrue(item("answered-term_p1").appears(within: 1))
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
        for turn in 0..<40 {
            if card.appears(within: 1.5) { break }
            if turn % 14 < 7 { nudge() } else { app.swipeDown() }
        }
        XCTAssertTrue(card.exists, "No request of \(title)")
        let id = String(card.identifier.dropFirst("card-".count))
        if values["HL_SESSION"] != nil {
            find("card-\(id)")
            item("card-\(id)").tap()
            wait("sessionTitle")
            Thread.sleep(forTimeInterval: 1.5)
        }
        func press(_ button: String) {
            for _ in 0..<40 {
                if item(button).exists && item(button).isHittable && item(button).isEnabled { break }
                nudge()
            }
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
            XCTAssertTrue(options.firstMatch.appears(within: 5))
            for label in parts[1].split(separator: ",") {
                let option = options.matching(NSPredicate(format: "label CONTAINS[c] %@", String(label))).firstMatch
                XCTAssertTrue(option.appears(within: 3), String(label))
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
        XCTAssertTrue(item("answered-\(id)").appears(within: 2), "Nothing happened")
        print("REAL", deed, item("answered-\(id)").exists ? item("answered-\(id)").label : "")
        capture(name + "-sending")
        let delivered = item("answered-\(id)").matches(NSPredicate(format: "label CONTAINS '已送达'"), within: 12)
        print("REAL", deed, delivered ? item("answered-\(id)").label : "gone or changed", Int(Date().timeIntervalSince(started) * 1000), "ms")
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

import XCTest

/// Closing a session, from every place that offers it.
final class CloseUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6), b = "term_b" + UUID().uuidString.prefix(6)
    private var look = "dark"

    override func setUpWithError() throws {
        try super.setUpWithError()
        // HL_POSE wide: the same on the open Duo.
        if hasHinge, ProcessInfo.processInfo.environment["HL_POSE"] == "wide" { pose(.wide) }
        host = try TalkHost()
        look = ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark"
        host.add(a, title: "Atlas site", items: [TalkHost.item("x", "assistant", ["text": "Done with the site."])])
        host.add(b, title: "Harbor", items: [TalkHost.item("y", "assistant", ["text": "Done with the harbor."])])
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ more: String...) {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look] + more
        app.launch()
    }

    private func says(_ text: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item("closeNote").matches(NSPredicate(format: "label CONTAINS %@", text), within: 5), "“\(text)” is not said, but “\(item("closeNote").exists ? item("closeNote").label : "nothing")”", file: file, line: line)
    }

    private func menu(_ id: String) {
        find("session-\(id)")
        item("session-\(id)").press(forDuration: 1.1)
        let entry = app.buttons["关闭会话"].firstMatch
        XCTAssertTrue(entry.appears(within: 4))
        capture("close-menu-\(look)")
        entry.tap()
    }

    func testFromTheRow() {
        start()
        menu(a)
        says("对话记录会留在 Mac 上")
        XCTAssertFalse(item("closeNote").label.contains("停下"))
        XCTAssertTrue(labelled("Atlas site").exists)
        settle()
        capture("close-resting-\(look)")
        tap("closeCancel")
        gone("closeNote")
        XCTAssertTrue(host.closes.isEmpty)
        menu(a)
        tap("closeConfirm")
        gone("closeNote")
        gone("session-\(a)")
        XCTAssertTrue(item("session-\(b)").exists)
        XCTAssertFalse(item("toast").exists, "What the user has done is no news")
        XCTAssertEqual(host.closes.count, 1)
        XCTAssertEqual(host.closes[0]["working"] as? Bool, false)
        XCTAssertEqual(host.closes[0]["agent"] as? String, "claude")
        XCTAssertEqual(host.closes[0]["key"] as? String, "k-" + a)
    }

    /// News comes twenty times a second while the menu of the row is open.
    func testTheMenuOfTheRowWhileNewsComes() {
        start()
        find("session-\(a)")
        host.murmur(400)
        item("session-\(a)").press(forDuration: 1)
        let choice = app.buttons["关闭会话"]
        XCTAssertTrue(choice.appears(within: 3))
        settle()
        choice.tap()
        XCTAssertTrue(labelled("Atlas site").appears(within: 3))
        wait("closeConfirm", 4)
    }

    func testTheSwipeOnlyOffersIt() {
        start()
        find("session-\(a)")
        let row = item("session-\(a)")
        // All the way across, and fast.
        row.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.5)).press(forDuration: 0.02, thenDragTo: row.coordinate(withNormalizedOffset: CGVector(dx: 0.02, dy: 0.5)), withVelocity: .fast, thenHoldForDuration: 0)
        settle()
        XCTAssertFalse(item("closeNote").exists)
        XCTAssertTrue(host.closes.isEmpty)
        let button = app.buttons["关闭"].firstMatch
        // The row may still be springing back.
        settle()
        for _ in 0..<3 {
            if button.exists && button.isHittable { break }
            row.swipeLeft(); settle()
        }
        XCTAssertTrue(button.appears(within: 4))
        capture("close-swipe-\(look)")
        button.tap()
        says("对话记录会留在 Mac 上")
        tap("closeConfirm")
        gone("session-\(a)")
    }

    /// The session begins to work while the question is on the screen.
    func testTheWordsFollowTheSession() {
        start()
        menu(a)
        says("对话记录会留在 Mac 上")
        host.change(a, ["state": "working", "turn": "working", "crew": ["running": 2, "waiting": 0, "done": 0, "failed": 0]])
        says("它还在工作，关闭后会马上停下。后台的 2 个 worker 也会停下。")
        settle()
        capture("close-working-\(look)")
        tap("closeConfirm")
        gone("session-\(a)")
        XCTAssertEqual(host.closes.first?["working"] as? Bool, true)
    }

    func testFromTheConversation() {
        start("--screen", "session", "--session", a)
        wait("draft", 12)
        tap("sessionMore")
        let entry = app.buttons["关闭会话"].firstMatch
        XCTAssertTrue(entry.appears(within: 4))
        entry.tap()
        says("对话记录会留在 Mac 上")
        tap("closeConfirm")
        let toast = item("toast")
        XCTAssertTrue(toast.appears(within: 4))
        XCTAssertTrue(toast.label.contains("已关闭") || labelled("已关闭").exists)
        XCTAssertFalse(labelled("在 Mac 上关闭").exists)
        gone("session-\(a)")
        find("session-\(b)")
    }

    func testRefusedAndClosedOnTheMac() {
        start()
        find("session-\(a)")
        host.refuse("rejected", "busy", "它刚刚又开始工作了，没有关闭。")
        menu(a)
        tap("closeConfirm")
        XCTAssertTrue(labelled("没有关闭。").appears(within: 4))
        capture("close-refused-\(look)")
        reachable("session-\(a)")
        tap("session-\(a)")
        wait("draft")
        // Now somebody closes it on the Mac.
        host.remove(a)
        XCTAssertTrue(labelled("这个会话已经在 Mac 上关闭").appears(within: 4))
        XCTAssertFalse(labelled("已关闭").exists)
    }

    func testAShellFromItsTerminal() {
        let shell = "term_s" + UUID().uuidString.prefix(6)
        host.addWithoutRecord(String(shell), title: "Shell", ["agent": "shell", "state": "shell"])
        host.screen = "$ top"
        start("--screen", "terminal", "--session", String(shell))
        wait("terminalReady", 15)
        tap("terminalMore")
        app.buttons["关闭会话"].firstMatch.tapAtRest()
        says("这个终端里还在运行的东西会一起停下。")
        XCTAssertFalse(item("closeNote").label.contains("恢复"))
        settle()
        capture("close-shell-\(look)")
        tap("closeConfirm")
        gone("session-\(shell)")
        XCTAssertEqual(host.closes.first?["working"] as? Bool, true)
        XCTAssertEqual(host.closes.first?["agent"] as? String, "shell")
    }

    func testLargestText() {
        host.change(a, ["state": "working", "turn": "working", "crew": ["running": 2, "waiting": 1, "done": 0, "failed": 0]])
        start("-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL")
        menu(a)
        says("它还在工作")
        settle()
        capture("close-large-\(look)")
        if !item("closeConfirm").isHittable { item("closeNote").swipeUp(); settle(); capture("close-large-scrolled-\(look)") }
        XCTAssertTrue(item("closeConfirm").isHittable)
        tap("closeConfirm")
        gone("session-\(a)")
    }
}

/// How a new assistant starts, and the question that comes when it is not let through.
final class AccessUITests: WalkCase {
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }

    private func says(_ value: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(wait("access").label.contains(value), "It says “\(item("access").label)”", file: file, line: line)
    }

    private func setBack() { if item("access").label.contains("按需询问") { tap("access") } }

    func testOneTapChangesItAndItIsKept() {
        launch("--appearance", look, latency: 200)
        tap("newTask")
        wait("taskDraft")
        settle()
        setBack()
        says("完全放行")
        XCTAssertEqual(item("access").value as? String, item("agent-codex").isSelected ? "不再询问权限，不用沙盒，也信任这个文件夹" : "不再询问权限，也信任这个文件夹")
        // The start key stays above the keyboard on every screen.
        XCTAssertTrue(item("startTask").isHittable)
        if app.keyboards.firstMatch.exists { XCTAssertLessThanOrEqual(item("startTask").frame.maxY, app.keyboards.firstMatch.frame.minY + 1) }
        capture("access-full-\(look)")
        let place = item("startTask").frame
        tap("access")
        says("按需询问")
        XCTAssertEqual(item("access").value as? String, "按 Mac 上的设置，需要时来问你")
        XCTAssertEqual(item("startTask").frame, place, "Nothing has moved")
        capture("access-ask-\(look)")
        tap("agent-shell")
        settle()
        XCTAssertFalse(item("access").exists, "A terminal has no such choice")
        capture("access-shell-\(look)")
        app.terminate()
        launch("--appearance", look, latency: 200)
        tap("newTask")
        says2()
        setBack()
    }

    /// After a new start the last assistant may still be the terminal.
    private func says2() {
        tap("agent-claude")
        settle()
        says("按需询问")
    }

    func testTheQuestionAboutTheFolder() {
        launch("--appearance", look, latency: 200)
        tap("newTask")
        tap("agent-claude")
        settle()
        if item("access").label.contains("完全放行") { tap("access") }
        wait("taskDraft").enter("tidy up")
        tap("startTask")
        XCTAssertTrue(labelled("信任这个文件夹吗？").appears(within: 8))
        XCTAssertTrue(labelled("web-frontend").exists)
        XCTAssertTrue(labelled("这里的文件可以直接运行代码").exists)
        settle(1.2)
        capture("access-question-\(look)")
        let accept = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'approve-term_'")).firstMatch
        XCTAssertTrue(accept.appears(within: 4))
        accept.tap()
        // “批准已送达” stays for only a second.
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS '批准' OR label CONTAINS '信任' OR label CONTAINS '正在处理你的回答'")).firstMatch.appears(within: 4))
        app.terminate()
        launch("--appearance", look, latency: 200)
        tap("newTask")
        tap("agent-claude")
        settle()
        setBack()
    }

    func testLargestText() {
        launch("--appearance", look, "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL", latency: 200)
        tap("newTask")
        wait("access")
        settle()
        capture("access-large-\(look)")
        XCTAssertTrue(item("access").isHittable)
        reach("startTask")
        capture("access-large-scrolled-\(look)")
    }

    /// A phone on its side has room for little more than the text above the keyboard.
    func testOnItsSide() throws {
        try XCTSkipIf(hasHinge, "A Duo has more room")
        launch("--appearance", look, latency: 200)
        XCUIDevice.shared.orientation = .landscapeLeft
        settle()
        tap("newTask")
        wait("taskDraft")
        settle()
        capture("access-side-\(look)")
        for id in ["agent-codex", "access", "startTask"] { reach(id) }
        capture("access-side-scrolled-\(look)")
        XCUIDevice.shared.orientation = .portrait
    }
}

/// Clearing settled workers out of the list of a conversation.
final class ClearCrewUITests: WalkCase {
    private var host: TalkHost!
    private let session = "term_w" + UUID().uuidString.prefix(6)
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func worker(_ id: String, _ state: String, round: Int = 1) -> TalkHost.Message {
        var worker: TalkHost.Message = ["id": id, "name": id.capitalized, "task": "Part \(id)", "backend": "codex", "state": state, "round": round, "startedAt": 1_790_000_000_000, "roundAt": 1_790_000_000_000]
        if !["running", "waiting"].contains(state) { worker["endedAt"] = 1_790_000_100_000 + round; worker["summary"] = "Handed back \(id)." }
        return worker
    }

    func testTheListGetsShorter() {
        let done = ["ada", "bohr", "curie", "dirac", "euler", "fermi", "gauss"].map { worker($0, "done") }
        let rest = [worker("hertz", "failed"), worker("ito", "running"), worker("joule", "waiting")]
        host.add(session, title: "Atlas", items: [TalkHost.item("w", "worker", ["label": "Ada", "sub": "Part ada", "text": "Handed back ada.", "state": "ok", "worker": ["id": "ada", "name": "Ada", "event": "finished"]]),
                                                  TalkHost.item("x", "assistant", ["text": "They are at work."])], crew: ["workers": done + rest])
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look, "--screen", "session", "--session", session]
        app.launch()
        wait("crewBar", 12)
        tap("crewBar")
        settle()
        capture("crew-before-\(look)")
        // In groups the key stands at the first of those that it hides.
        reachable("crewClear")
        XCTAssertTrue(item("crewClear").label.contains("含 1 个没做完"))
        capture("crew-key-\(look)")
        // One by itself first.
        item("worker-ada").press(forDuration: 1.1)
        let remove = app.buttons["从列表移除"].firstMatch
        XCTAssertTrue(remove.appears(within: 4))
        remove.tap()
        gone("worker-ada")
        XCTAssertTrue(item("worker-bohr").exists)
        settle()
        tap("crewClear")
        gone("worker-bohr")
        gone("worker-hertz")
        XCTAssertTrue(item("worker-ito").exists)
        XCTAssertTrue(item("worker-joule").exists)
        XCTAssertFalse(item("crewClear").exists)
        XCTAssertTrue(item("crewUndo").label.contains("含 1 个没做完"))
        settle()
        capture("crew-after-\(look)")
        XCTAssertEqual(item("crewBar").label, "1 个在跑，1 个在等")
        tap("crewBar")
        settle()
        // Its message leads to what it handed back then, and from there to its page.
        labelled("Ada 交回").tap()
        XCTAssertTrue(labelled("Handed back ada.").appears(within: 5))
        tap("currentWorker")
        XCTAssertTrue(labelled("Part ada").appears(within: 5))
        tap("panelDone")
        // One works again and is back. Then everybody is done, and the strip goes with them.
        host.crew(session, done + [worker("hertz", "running", round: 2), worker("ito", "done"), worker("joule", "done")])
        settle()
        tap("crewBar")
        wait("worker-hertz")
        XCTAssertFalse(item("worker-bohr").exists)
        host.crew(session, done + [worker("hertz", "done", round: 2), worker("ito", "done"), worker("joule", "done")])
        settle()
        tap("crewClear")
        gone("crewBar")
        capture("crew-gone-\(look)")
        app.terminate()
        app.launch()
        wait("draft", 12)
        settle(2)
        XCTAssertFalse(item("crewBar").exists, "Also after a new start")
        XCTAssertFalse(item("crewUndo").exists, "Nothing is left of them but a line in the menu")
        tap("sessionMore")
        app.buttons["显示已隐藏的 worker"].firstMatch.tap()
        tap("crewBar")
        wait("worker-ada")
        XCTAssertFalse(item("crewUndo").exists)
    }
}

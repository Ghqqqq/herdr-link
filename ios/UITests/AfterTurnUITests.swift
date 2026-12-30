import XCTest

/// Where a message went, one for after the turn, a question that can wait, and what an update has taken away.
final class AfterTurnUITests: WalkCase {
    private var host: TalkHost!
    private let id = "t-" + UUID().uuidString.prefix(8)
    /// What was read is remembered by version, so every run has its own.
    private let version = "0.181." + UUID().uuidString.prefix(6)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.keepsForLater = true
        host.into = "turn"
        host.add(id, agent: "codex", title: "缩短搜索响应时间", state: "working", items: [
            TalkHost.item("u", "user", ["text": "把搜索缓存改成 60 秒，再跑一遍测试。"]),
            TalkHost.item("a", "assistant", ["text": "我先看现在的缓存怎么失效，再改时间。\n\n- 读过 `CachePolicy.swift`\n- 旧值写在两处，正在合成一处"])])
        host.change(id, ["turn": "working", "activity": "运行回归测试"])
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ more: String..., screen: String = "session") {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", "dark"] + (screen == "session" ? ["--screen", "session", "--session", id] : ["--screen", screen]) + more
        app.launch()
    }

    private func write(_ text: String) {
        focus()
        item("draft").enter(text)
    }

    /// On the open Duo the first tap can come while the column still moves.
    private func focus() {
        wait("draft", 12)
        for _ in 0..<4 where !item("dismissKeyboard").exists { item("draft").tap(); _ = item("dismissKeyboard").appears(within: 2) }
    }

    private func line(_ text: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier == 'delivery' AND label == %@", text)).firstMatch
    }

    private func says(_ text: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line number: UInt = #line) {
        XCTAssertTrue(line(text).appears(within: seconds), "No “\(text)”", file: file, line: number)
    }

    /// With very large text a held key shows its symbol instead of its menu, and the menu of the session has the same.
    private func hold(_ title: String, large: Bool = false) {
        let send = wait("send"), choice = app.buttons[title]
        XCTAssertTrue(eventually(5) { send.isEnabled })
        if large {
            item("dismissKeyboard").tap()
            settle()
            tap("sessionMore")
            // The menu is longer than the outer screen.
            if !choice.appears(within: 2) { app.buttons["重命名"].swipeDown(); settle() }
            return choice.tapAtRest()
        }
        for _ in 0..<3 where !choice.exists { send.press(forDuration: 1); _ = choice.appears(within: 2) }
        choice.tapAtRest()
    }

    private func draft(_ text: String, file: StaticString = #filePath, line: UInt = #line) {
        let rule = text.isEmpty ? NSPredicate(format: "value == nil OR value == ''") : NSPredicate(format: "value == %@", text)
        XCTAssertTrue(item("draft").matches(rule, within: 4), "The draft is “\(item("draft").value ?? "")”", file: file, line: line)
    }

    /// The menu of the send key, the message at the end, the rest going past it, and its way out by itself.
    func testAMessageForAfterTheTurn() {
        start()
        write("then the notes")
        let key = item("send").frame
        hold("等这轮结束再发")
        says("已排队，等这轮结束")
        XCTAssertEqual(host.sends.last?["when"] as? String, "next")
        wait("withdraw")
        wait("sendNow")
        XCTAssertEqual(item("send").frame, key, "The key stays under the finger")
        item("draft").enter("use one place")
        item("send").tap()
        says("已补充到本轮")
        XCTAssertNil(host.sends.last?["when"])
        XCTAssertLessThan(labelled("use one place").frame.maxY, labelled("then the notes").frame.minY, "What waits stays at the end")
        host.endTurn(id)
        says("已送达")
        XCTAssertFalse(item("withdraw").exists)
        XCTAssertEqual(host.sends.count, 2)
    }

    func testItComesBackIntoTheDraft() {
        start()
        write("first")
        hold("等这轮结束再发")
        wait("sendNow")
        item("draft").enter("second")
        item("withdraw").tap()
        draft("first\nsecond")
        XCTAssertFalse(line("已排队，等这轮结束").exists)
        XCTAssertEqual(host.cancels.count, 1)
        host.endTurn(id)
        settle(1)
        XCTAssertEqual(host.sent, [], "The Mac has let go of it")
    }

    /// The same keys at the same place as for one that the Mac keeps. What has begun stays.
    func testCodexGivesBackWhatLiesInItsQueue() {
        host.queuesItself = true
        host.recallsQueued = true
        start()
        write("first")
        hold("等这轮结束再发")
        says("已排队，等这轮结束")
        wait("sendNow")
        item("draft").enter("second")
        wait("withdraw").tap()
        draft("first\nsecond")
        XCTAssertFalse(line("已排队，等这轮结束").exists)
        XCTAssertEqual(host.cancels.count, 1)
        hold("等这轮结束再发")
        wait("withdraw")
        host.letsGo = false
        item("withdraw").tap()
        XCTAssertTrue(labelled("没撤回来").appears(within: 4))
        says("已排队，等这轮结束")
        // It can still lie there, so another tap is offered until a turn has taken it.
        wait("withdraw")
        host.endTurn(id)
        says("已送达")
        gone("withdraw")
        XCTAssertEqual(host.sent.count, 2)
    }

    /// An older Mac cannot get anything out of the queue of Codex, so nothing offers it.
    func testTheQueueOfCodexKeepsWhatItHas() {
        host.queuesItself = true
        start()
        write("then the notes")
        hold("等这轮结束再发")
        says("已排队，等这轮结束")
        settle(1.5)
        says("已排队，等这轮结束")
        XCTAssertFalse(item("withdraw").exists)
        XCTAssertFalse(item("sendNow").exists)
        item("draft").enter("use one place")
        item("send").tap()
        says("已补充到本轮")
        XCTAssertLessThan(labelled("use one place").frame.maxY, labelled("then the notes").frame.minY)
    }

    /// From the menu of the session as well, and sent at once instead. After a new start it still waits.
    func testItGoesNowInstead() {
        start()
        write("first")
        item("dismissKeyboard").tap()
        tap("sessionMore")
        app.buttons["等这轮结束再发"].tapAtRest()
        says("已排队，等这轮结束")
        app.terminate()
        start()
        says("已排队，等这轮结束", 12)
        wait("sendNow").tap()
        says("已补充到本轮")
        XCTAssertEqual(host.sent, ["first"])
        XCTAssertFalse(item("sendNow").exists)
    }

    /// A Mac that cannot keep it, and a turn that is over: the menus are as they were.
    func testItIsNotOfferedElsewhere() {
        host.change(id, ["turn": "idle", "state": "done"])
        start()
        write("first")
        item("send").press(forDuration: 1)
        XCTAssertTrue(app.buttons["只填入，不提交"].appears(within: 4))
        XCTAssertFalse(app.buttons["等这轮结束再发"].exists)
    }

    func testFillingSaysThatNothingWasSent() {
        host.change(id, ["turn": "idle", "state": "done"])
        start()
        write("make index")
        hold("只填入，不提交")
        says("已填入 Mac，未提交")
        app.terminate()
        start()
        says("已填入 Mac，未提交", 12)
    }

    func testALostAbilityIsSaidOnceAndNeverWhileSomebodyWrites() {
        start()
        write("first")
        let bar = item("draft").frame
        host.change(id, ["health": ["version": version, "lost": ["send"]]])
        settle(1.2)
        XCTAssertFalse(item("health").exists)
        XCTAssertEqual(item("draft").frame, bar)
        item("dismissKeyboard").tap()
        XCTAssertEqual(wait("health").label, "Codex 更新后，发送改走终端；历史正常。")
        item("draft").tap()
        settle(1)
        XCTAssertTrue(item("health").exists, "What is there stays")
        XCTAssertGreaterThan(item("draft").frame.minY, item("health").frame.maxY + 40)
        // It is back, then lost again.
        host.change(id, ["health": NSNull()])
        gone("health")
        item("dismissKeyboard").tap()
        host.change(id, ["health": ["version": version, "lost": ["send"]]])
        wait("health")
        item("healthRead").tapAtRest()
        gone("health")
        app.terminate()
        start()
        wait("draft", 12)
        settle(1)
        XCTAssertFalse(item("health").exists, "Once for this version")
        host.change(id, ["health": ["version": version + "b", "lost": ["send"]]])
        wait("health")
    }

    /// The header grows by a line. Whoever is at the newest message stays there, and the bar does not move.
    func testTheLineTakesNothingFromTheEnd() {
        host.push(id, (1...12).flatMap { [TalkHost.item("u\($0)", "user", ["text": "Question \($0)"]), TalkHost.item("a\($0)", "assistant", ["text": "Answer \($0). " + String(repeating: "The cache keeps the newest pages. ", count: 4)])] }, turn: "working")
        start()
        let last = labelled("Answer 12")
        XCTAssertTrue(last.appears(within: 12))
        settle(1.5)
        let words = last.frame, bar = item("draft").frame
        for lost in [["send"], nil] as [[String]?] {
            host.change(id, ["health": lost.map { ["version": version, "lost": $0] as [String: Any] } ?? NSNull()])
            if lost == nil { gone("health") } else { wait("health") }
            settle(1.5)
            XCTAssertEqual(last.frame.minY, words.minY, accuracy: 1, "\(lost ?? [])")
            XCTAssertEqual(item("draft").frame, bar)
        }
    }

    func testTheInboxSaysItForHerdr() {
        host.loss = "events"
        start("-healthRead", "()", screen: "inbox")
        XCTAssertTrue(wait("health", 12).label.hasPrefix("Herdr 更新后"))
        item("healthRead").tapAtRest()
        gone("health")
        find("session-" + id)
    }

    private let calm: TalkHost.Message = ["id": "p", "fp": "f", "kind": "choice", "title": "旧的缓存文件要一起清掉吗？", "optional": true, "assurance": "bound", "freeText": true,
                                          "options": [["id": "1", "label": "清掉", "role": "neutral"], ["id": "2", "label": "先留着", "hint": "占 40 MB，不影响这次改动", "role": "neutral"]]]

    func testAQuestionThatCanWait() {
        host.change(id, ["state": "needs_you", "prompt": calm])
        start()
        XCTAssertTrue(labelled("它先继续做，不等这个回答").appears(within: 12))
        XCTAssertTrue(item("stop").exists, "It still works")
        XCTAssertTrue(item("option-\(id)-2").stands())
        settle(0.5)
        item("option-\(id)-2").tap()
        XCTAssertTrue(eventually(5) { host.answers.last?["option"] as? String == "2" })
    }

    // MARK: For the eye

    /// `TEST_RUNNER_HL_TALK=dark|light|large`, with `TEST_RUNNER_HL_SHOTS`: every new state on both screens.
    func testLook() throws {
        guard let look = ProcessInfo.processInfo.environment["HL_TALK"] else { throw XCTSkip("Only for a look") }
        let large = look == "large"
        host.recallsQueued = true
        let more = ["--appearance", look == "light" ? "light" : "dark", "-UIPreferredContentSizeCategoryName", large ? "UICTContentSizeCategoryAccessibilityXL" : "UICTContentSizeCategoryL"]
        func open(_ screen: String = "session", _ extra: [String] = []) {
            app.terminate()
            app.launchArguments = ["--fixture-port", String(host.port)] + (screen == "session" ? ["--screen", "session", "--session", id] : ["--screen", screen]) + more + extra
            app.launch()
            settle(2.5)
        }
        let poses = ProcessInfo.processInfo.environment["HL_POSE"].flatMap(Pose.init(rawValue:)).map { [$0] } ?? (hasHinge ? [Pose.outer, .wide] : [.outer])
        for pose in poses {
            if hasHinge { self.pose(pose) }
            let name = "talk-\(hasHinge ? pose == .outer ? "folded" : "open" : "17")-\(look)-"
            host.change(id, ["state": "working", "turn": "working", "prompt": NSNull(), "health": NSNull()])
            open()
            write("再把发布说明里的数字也改掉")
            if large { item("dismissKeyboard").tap(); settle(); tap("sessionMore") } else { item("send").press(forDuration: 1) }
            _ = app.buttons["等这轮结束再发"].appears(within: 3)
            settle()
            capture(name + "menu")
            app.buttons["等这轮结束再发"].tapAtRest()
            wait("sendNow")
            write("两处旧值合成一处就行")
            item("send").tap()
            says("已补充到本轮")
            settle()
            capture(name + "writing")
            item("dismissKeyboard").tap()
            settle(1)
            capture(name + "waits")
            tap("sessionMore")
            settle()
            capture(name + "session-menu")
            // Under the menu nothing can be touched. The message still waits after a new start.
            open()
            wait("withdraw").tap()
            settle(1)
            clear()
            for (into, word) in [("queue", "已排队，等这轮结束"), (nil, "已交给 Mac")] as [(String?, String)] {
                host.into = into
                // Without a record of it the line stands as the Mac has said it.
                host.keepsRecord = false
                write(into == nil ? "测试也补一条" : "跑完再看一遍日志")
                item("send").tap()
                says(word)
            }
            host.keepsRecord = true
            host.into = "turn"
            write("make index")
            hold("只填入，不提交", large: large)
            says("已填入 Mac，未提交")
            if item("dismissKeyboard").exists { item("dismissKeyboard").tap() }
            settle(1)
            capture(name + "lines")
            host.change(id, ["health": ["version": version + pose.rawValue, "lost": ["send"]]])
            settle(1)
            capture(name + "health")
            host.change(id, ["state": "needs_you", "prompt": calm])
            settle(1.5)
            capture(name + "optional")
            host.loss = pose == .outer ? "events" : "sessions"
            open("inbox", ["-healthRead", "()"])
            capture(name + "inbox")
            host.loss = nil
            var blocks = calm
            blocks["optional"] = nil
            blocks["id"] = "q"
            host.change(id, ["prompt": blocks, "health": NSNull()])
            open()
            capture(name + "blocking")
            host.change(id, ["state": "working", "turn": "working", "prompt": NSNull()])
            open("preferences")
            capture(name + "settings")
            tap("setting-notices")
            settle()
            capture(name + "settings-menu")
        }
    }

    private func clear() {
        let text = item("draft").value as? String ?? ""
        focus()
        item("draft").enter(String(repeating: XCUIKeyboardKey.delete.rawValue, count: text.count + 2))
    }
}

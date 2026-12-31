import XCTest

/// Commands, lists on the Mac's screen, and messages that the Mac refused, against `TalkHost`.
final class DailyUITests: WalkCase {
    private var host: TalkHost!
    private let session = "term_d" + UUID().uuidString.prefix(8)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.commands = [
            ["name": "/resume", "about": "选一个以前的会话接着聊", "asks": true], ["name": "/model", "about": "换一个模型", "asks": true],
            ["name": "/compact", "hint": "[要点]", "about": "把前面的对话压缩成摘要"], ["name": "/permissions", "about": "查看和调整助手能做的事"],
            ["name": "/status", "about": "查看版本、账号和连接状态", "asks": true], ["name": "/clear", "about": "清空当前对话，重新开始", "careful": true],
            ["name": "/atlas-notes", "hint": "<版本>", "about": "Write release notes in the format of the team, with one line for every change that users can see"],
            ["name": "/code-review", "hint": "[范围]", "about": "检查代码，找出值得修正的问题"], ["name": "/context", "about": "看看哪些内容占用了上下文"]
        ]
        host.pages = [
            "/model": ["menu": true, "prompt": Self.models],
            "/status": ["menu": true, "page": "pg1", "screen": ["Status   Config   Usage", "Version: 2.1", "Session name: Cache", "cwd: ~/work/atlas", "Model: Default (Opus)", "Esc to cancel"]]
        ]
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private static func row(_ id: Int, _ label: String, _ note: String, _ current: Bool = false) -> TalkHost.Message {
        ["id": String(id), "label": label, "note": note, "current": current, "role": "neutral"]
    }
    private static let models: TalkHost.Message = [
        "id": "m1", "fp": "f1", "kind": "menu", "title": "Select model", "note": "Applies to this session.", "keys": ["←/→"], "more": false, "freeText": false, "assurance": "checked",
        "options": [row(1, "Default (recommended)", "Opus, most capable for complex work", true), row(2, "Sonnet", "Best for everyday tasks"), row(3, "Haiku", "Fastest for quick answers")]
    ]

    private func open(_ more: String..., state: String = "done") {
        host.add(session, title: "Cache", state: state, items: [
            TalkHost.item("u1", "user", ["text": "Why is the search slow?"]),
            TalkHost.item("a1", "assistant", ["text": "The cache was read twice. Every search went through the whole index first, and then once more through the part in memory. It is read once now, and the tests pass."])
        ])
        launch(more)
    }

    private func launch(_ more: [String] = []) {
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", session] + (more.contains("--appearance") ? [] : ["--appearance", "dark"]) + more
        app.launch()
        wait("draft", 10)
    }

    private func type(_ text: String) { item("draft").tap(); item("draft").enter(text) }
    private var draft: String { let value = item("draft").value as? String ?? ""; return value }
    private func command(_ name: String) -> XCUIElement { item("command-\(name)") }

    private func until(_ what: String, _ seconds: TimeInterval = 5, file: StaticString = #filePath, line: UInt = #line, _ holds: () -> Bool) {
        let end = Date().addingTimeInterval(seconds)
        while !holds(), Date() < end { Thread.sleep(forTimeInterval: 0.05) }
        XCTAssertTrue(holds(), what, file: file, line: line)
    }

    // MARK: Old conversations, and lists that are longer than their page

    /// “/resume” never reaches the assistant: the phone has the whole list, with a search. Only one
    /// that names a conversation goes there.
    func testResumeOpensOurOwnList() {
        host.past = [["ref": "r1", "agent": "agy", "title": "Move the index", "at": 1_790_000_000_000, "folder": "atlas", "last": "Moved."],
                     ["ref": "r2", "agent": "claude", "title": "Release notes", "at": 1_790_000_000_000, "folder": "atlas", "last": "Written."]]
        host.add(session, agent: "agy", title: "Cache", items: [TalkHost.item("a1", "assistant", ["text": "Done."])])
        launch()
        type("/res")
        command("/resume").tap()
        XCTAssertTrue(app.staticTexts["只列 Antigravity 的对话"].appears(within: 4))
        wait("chat-Move the index")
        settle()
        capture("resume-list")
        XCTAssertFalse(item("chat-Release notes").exists)
        tap("historyAll")
        wait("chat-Release notes")
        XCTAssertFalse(item("historyOnly").exists)
        tap("panelDone")
        gone("historySearch")
        XCTAssertEqual(draft, "")
        XCTAssertTrue(item("draft").stands())
        type("/resume")
        tap("send")
        wait("historyOnly")
        tap("panelDone")
        gone("historySearch")
        XCTAssertEqual(host.sent, [])
        XCTAssertTrue(item("draft").stands())
        type("/resume Move")
        tap("send")
        until("With a name it goes to the assistant") { self.host.sent == ["/resume Move"] }
        XCTAssertFalse(item("historyOnly").exists)
    }

    private static func leaf(_ page: Int, of all: Int) -> TalkHost.Message {
        let first = page * 10, last = min(all, first + 10)
        return ["id": "s\(page)", "fp": "s\(page)", "kind": "menu", "title": "Skills", "keys": [String](), "more": true, "freeText": false, "assurance": "checked",
                "flip": [first > 0 ? "prev" : nil, last < all ? "next" : nil].compactMap { $0 }, "range": "\(first + 1)-\(last) / \(all)",
                "options": (first..<last).map { row($0 - first + 1, "Skill \($0 + 1)", "of this project") }]
    }

    func testALongListIsTurnedPageByPage() {
        host.book = (0..<3).map { Self.leaf($0, of: 24) }
        host.pages["/skills"] = ["menu": true, "prompt": host.book[0]]
        host.commands?.append(["name": "/skills", "about": "看看有哪些技能", "asks": true])
        host.turnTakes = 1.2
        open()
        type("/skills")
        tap("send")
        wait("page-\(session)")
        XCTAssertEqual(wait("pageRange").label, "1-10 / 24")
        XCTAssertTrue(item("row-10").exists, "All of the page, not folded")
        XCTAssertFalse(labelled("这里没有列全").exists)
        XCTAssertFalse(item("page-prev").isHittable)
        // On a low screen the end of the list is further down.
        if !item("page-next").isHittable { app.swipeUp(velocity: .slow) }
        reachable("page-next")
        settle(1)
        capture("list-first")
        let place = item("page-next").frame, head = item("page-\(session)").frame.minY
        item("page-next").tap()
        capture("list-turning")
        XCTAssertTrue(app.staticTexts["Skill 1"].exists || labelled("Skill 1").exists, "The rows stay until the others are there")
        until("The next page") { self.item("pageRange").label == "11-20 / 24" }
        // At once again, the same key at the same place.
        XCTAssertEqual(item("page-next").frame.minY, place.minY, accuracy: 1)
        item("page-next").tap()
        until("The last page") { self.item("pageRange").label == "21-24 / 24" }
        settle(1)
        capture("list-last")
        XCTAssertEqual(item("page-prev").frame.minY, place.minY, accuracy: 1, "It has fewer rows, and nothing moves")
        XCTAssertEqual(item("page-\(session)").frame.minY, head, accuracy: 1)
        tap("page-prev")
        until("Back") { self.item("pageRange").label == "11-20 / 24" }
        XCTAssertEqual(host.answers.compactMap { $0["option"] as? String }, ["next", "next", "prev"])
        XCTAssertEqual(host.answers.compactMap { $0["prompt"] as? String }, ["s0", "s1", "s2"])
        settle(0.6)
        tap("row-3")
        until("A row is chosen as ever") { self.host.answers.last?["option"] as? String == "3" }
    }

    // MARK: A question and the keyboard

    private static let question: TalkHost.Message = [
        "id": "q1", "fp": "q1", "kind": "choice", "title": String(repeating: "旧的服务和新的服务现在都在线上，两边的结果偶尔会差几条。", count: 5) + "你希望怎样切换？", "step": "1/2",
        "freeText": true, "assurance": "checked",
        "options": [["id": "1", "label": "慢慢放大", "hint": "先让一小部分请求过去", "role": "neutral"], ["id": "2", "label": "一次切完", "hint": "最快", "role": "neutral"]]
    ]

    /// The options would stand behind it, and the question would look as if it had none.
    func testAQuestionPutsTheKeyboardAway() {
        open()
        item("draft").tap()
        XCTAssertTrue(item("dismissKeyboard").appears(within: 3))
        host.change(session, ["state": "needs_you", "prompt": Self.question])
        gone("dismissKeyboard", 4)
        settle()
        reachable("option-\(session)-1", 3)
        capture("question-came")
        // Own words still work, and the same question doesn't take the keyboard twice.
        item("draft").tap()
        XCTAssertTrue(item("dismissKeyboard").appears(within: 3))
        host.change(session, ["prompt": Self.question.merging(["id": "q2", "fp": "q2", "step": "1/1"]) { $1 }])
        settle(1.5)
        XCTAssertTrue(item("dismissKeyboard").exists)
    }

    func testWhoIsWritingKeepsTheKeyboard() {
        open()
        type("half a thought")
        host.change(session, ["state": "needs_you", "prompt": Self.question])
        settle(1.5)
        XCTAssertTrue(item("dismissKeyboard").exists)
        XCTAssertEqual(draft, "half a thought")
    }

    // MARK: Commands

    func testSearchAndSendACommand() {
        open()
        tap("slash")
        XCTAssertTrue(command("/resume").appears(within: 3))
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3) || hasHinge)
        let editor = item("draft").frame, answer = labelled("The cache was read").frame
        item("draft").enter("mo")
        XCTAssertTrue(command("/model").isHittable)
        XCTAssertFalse(command("/resume").exists)
        XCTAssertEqual(item("draft").frame.minY, editor.minY, accuracy: 1)
        XCTAssertEqual(labelled("The cache was read").frame.minY, answer.minY, accuracy: 1)
        command("/model").tap()
        until("One tap sends") { self.host.sent == ["/model"] }
        XCTAssertFalse(command("/model").exists)
        XCTAssertEqual(draft, "")
        wait("row-2")
        XCTAssertTrue(app.keyboards.firstMatch.disappears(within: 3), "The card needs the room")
    }

    func testSkillWithNoHintWaitsInTheEditor() {
        host.commands = [["name": "/check", "source": "skill", "hint": ""]]
        open()
        type("/ch")
        XCTAssertTrue(command("/check").appears(within: 3))
        command("/check").tap()
        until("Room for the task") { self.draft == "/check " }
        XCTAssertEqual(host.sent, [])
        item("draft").enter("docs")
        tap("send")
        until("Sent with the task") { self.host.sent == ["/check docs"] }
    }

    func testSearchInTheExplanationAndAnArgument() {
        open()
        type("/")
        XCTAssertTrue(command("/resume").appears(within: 3))
        item("draft").enter("release")
        XCTAssertTrue(command("/atlas-notes").appears(within: 3))
        command("/atlas-notes").tap()
        until("It waits for its words") { self.draft == "/atlas-notes " }
        XCTAssertEqual(host.sent, [])
        XCTAssertFalse(command("/atlas-notes").exists)
        item("draft").enter("2.0")
        tap("send")
        until("Sent with its words") { self.host.sent == ["/atlas-notes 2.0"] }
    }

    func testACarefulCommandAsksOnce() {
        open()
        type("/cl")
        XCTAssertTrue(command("/clear").appears(within: 3))
        command("/clear").tap()
        wait("commandQuestion")
        XCTAssertEqual(host.sent, [])
        tap("commandNo")
        gone("commandQuestion")
        XCTAssertEqual(draft, "")
        // Written by hand it asks as well.
        item("draft").enter("/clear")
        tap("send")
        wait("commandQuestion")
        XCTAssertEqual(host.sent, [])
        tap("commandYes")
        until("The second tap sends") { self.host.sent == ["/clear"] }
        gone("commandQuestion")
    }

    func testAPathIsOrdinaryText() {
        open()
        type("/Users/")
        XCTAssertFalse(app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'command-'")).firstMatch.exists)
        item("draft").enter("x is broken")
        tap("send")
        until("Sent as it is") { self.host.sent == ["/Users/x is broken"] }
    }

    func testAMacWithoutCommands() {
        host.commands = nil
        open()
        type("/mo")
        XCTAssertFalse(command("/model").exists || item("slash").exists)
        tap("send")
        until("Sent as it is") { self.host.sent == ["/mo"] }
    }

    // MARK: Lists and pages

    func testChooseFromAList() {
        open()
        type("/model")
        tap("send")
        wait("row-1")
        XCTAssertEqual(item("row-1").value as? String, "现在用的")
        XCTAssertTrue(item("sessionTitle").label.contains("已完成"), "It is no request")
        settle(0.5)
        tap("row-2")
        until("The row was chosen") { self.host.answers.last?["option"] as? String == "2" }
        gone("row-1")
    }

    func testCloseAListAndAPage() {
        open()
        type("/model")
        tap("send")
        wait("row-1")
        settle(0.5)
        tap("pageClose")
        until("Closed") { self.host.answers.last?["option"] as? String == "esc" }
        gone("row-1")
        type("/status")
        tap("send")
        wait("screenLines")
        settle(0.5)
        host.refuse("rejected", "prompt_changed", "页面已经变了")
        tap("pageClose")
        wait("pageRefused")
        tap("pageClose")
        until("Closed by its id") { self.host.answers.last?["prompt"] as? String == "pg1" && self.host.answers.last?["fp"] as? String == "pg1" }
        gone("screenLines")
        // Whoever writes on is done with the page.
        type("/status")
        tap("send")
        wait("screenLines")
        type("go on")
        tap("send")
        until("Sent and closed") { self.host.sends.last?["close"] as? Bool == true }
        gone("screenLines")
    }

    func testAPageThatNothingCloses() {
        host.pages["/status"]?["page"] = nil
        open()
        type("/status")
        tap("send")
        wait("screenLines")
        XCTAssertFalse(item("pageClose").exists)
        settle(0.5)
        tap("pageTerminal")
        wait("terminalReady", 12)
    }

    func testAListThatWaitsForTheUser() {
        open(state: "needs_you")
        host.change(session, ["prompt": Self.models])
        wait("row-3")
        XCTAssertTrue(item("sessionTitle").label.contains("问你"))
        settle(0.5)
        tap("row-3")
        until("The row was chosen") { self.host.answers.last?["option"] as? String == "3" }
        gone("row-3")
    }

    // MARK: Refused messages

    private func refuse(_ code: String, _ more: TalkHost.Message) {
        host.refuse("rejected", code, "x", showing: more)
        type("mine")
        tap("send")
        wait("delivery")
    }

    func testSendAnyway() {
        open()
        refuse("unavailable", ["screen": ["What's new", "Press any key to go on"]])
        wait("screenLines")
        XCTAssertFalse(item("send-close").exists || item("send-join").exists)
        tap("send-sure")
        until("Sent anyway") { self.host.sends.count == 2 && self.host.sends[1]["sure"] as? Bool == true }
        gone("send-sure")
        XCTAssertEqual(host.sent, ["mine", "mine"])
    }

    func testCloseItAndSend() {
        open()
        refuse("prompt_pending", ["screen": ["Select model", "1. Default"], "canClose": true])
        XCTAssertFalse(item("send-sure").exists)
        tap("send-close")
        until("Closed and sent") { self.host.sends.count == 2 && self.host.sends[1]["close"] as? Bool == true }
    }

    func testSendBothTexts() {
        open()
        refuse("draft", ["draft": "half a thought"])
        XCTAssertEqual(wait("macDraft").label, "half a thought")
        tap("send-join")
        until("Both") { (self.host.sends.last?["mac"] as? TalkHost.Message)?["do"] as? String == "join" }
        XCTAssertEqual(draft, "")
    }

    /// The app is closed between the refusal and the answer, and again after it.
    func testPutTheTextAsideAfterARestart() {
        open()
        refuse("draft", ["draft": "half a thought"])
        settle(1)
        app.terminate()
        launch()
        XCTAssertEqual(wait("macDraft").label, "half a thought")
        tap("send-aside")
        until("Mine alone") { (self.host.sends.last?["mac"] as? TalkHost.Message)?["do"] as? String == "aside" && self.host.sent.last == "mine" }
        until("The other text is here") { self.draft == "half a thought" }
        settle(1)
        app.terminate()
        launch()
        until("And stays") { self.draft == "half a thought" }
    }

    // MARK: Stop first, then send

    private func working() {
        open(state: "working")
        host.push(session, [], turn: "working")
        wait("stop")
    }

    private func interrupt(_ text: String) {
        type(text)
        item("send").press(forDuration: 1)
        let choice = app.buttons["打断并发送"]
        XCTAssertTrue(choice.appears(within: 3))
        choice.tap()
    }

    /// The session goes on with news while the menu under the send key is open. The tap counts all the same.
    func testInterruptWhileNewsComes() {
        working()
        type("the other way")
        host.murmur(400)
        item("send").press(forDuration: 1)
        let choice = app.buttons["打断并发送"]
        XCTAssertTrue(choice.appears(within: 3))
        settle()
        choice.tap()
        until("Stopped", 4) { self.host.stops == 1 }
        until("Then it goes", 8) { self.host.sent == ["the other way"] }
    }

    func testStopFirstThenSend() {
        // Longer than a busy Mac needs to put the menu away.
        host.stopTakes = 6
        working()
        interrupt("the other way")
        XCTAssertTrue(labelled("正在打断").appears(within: 2))
        XCTAssertEqual(host.stops, 1)
        XCTAssertEqual(host.sent, [], "Not before it stands")
        XCTAssertEqual(draft, "")
        until("Then it goes", 12) { self.host.sent == ["the other way"] }
        XCTAssertTrue(labelled("正在打断").disappears(within: 3))
        XCTAssertEqual(host.stops, 1)
    }

    /// With the largest text the held key shows its symbol, so the menu above has it too.
    func testStopFirstFromTheMenu() {
        open("-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXL", state: "working")
        host.push(session, [], turn: "working")
        wait("stop")
        type("the other way")
        // The side strip of the Duo has no room for it above the keyboard.
        tap("dismissKeyboard")
        tap("sessionMore")
        let choice = app.buttons["打断并发送"]
        XCTAssertTrue(choice.appears(within: 3))
        choice.tap()
        until("Stopped and sent") { self.host.sent == ["the other way"] && self.host.stops == 1 }
    }

    func testAMessageStaysWhenNothingStopped() {
        working()
        host.refuse("unknown", "unavailable", "x")
        interrupt("the other way")
        XCTAssertTrue(labelled("不确定有没有停下").appears(within: 4))
        XCTAssertEqual(host.sent, [])
        tap("retry")
        until("It goes on its own") { self.host.sent == ["the other way"] }
        // An ordinary tap goes on as before.
        type("and this")
        tap("send")
        until("Added while it works") { self.host.sent.last == "and this" }
        XCTAssertEqual(host.stops, 1)
    }

    /// Claude gives the text of a stopped turn back. That is no reason to ask.
    func testTheStoppedTextIsNoDraft() {
        host.givesBack = true
        working()
        interrupt("the other way")
        until("Past it, by itself") { self.host.sends.count == 2 && (self.host.sends[1]["mac"] as? TalkHost.Message)?["do"] as? String == "aside" }
        XCTAssertEqual((host.sends[1]["mac"] as? TalkHost.Message)?["text"] as? String, "Why is the search slow?")
        XCTAssertFalse(item("macDraft").exists)
        XCTAssertEqual(draft, "")
        settle(1)
        XCTAssertEqual(host.sent, ["the other way", "the other way"], "Once")
        // The same after the stop key and an ordinary tap.
        host.change(session, ["state": "working"])
        host.push(session, [], turn: "working")
        tap("stop")
        XCTAssertTrue(item("stop").disappears(within: 4))
        type("and now this")
        tap("send")
        until("Past it again") { self.host.sends.count == 4 && (self.host.sends[3]["mac"] as? TalkHost.Message)?["text"] as? String == "the other way" }
        XCTAssertFalse(item("macDraft").exists)
        XCTAssertEqual(draft, "")
    }

    // MARK: 常用语

    private static let phrases = ["-phrases", "(\"继续\",\"跑一遍测试\")"]

    func testHoldAPhraseToKeepWriting() {
        open(Self.phrases[0], Self.phrases[1])
        wait("phrase-继续").press(forDuration: 1)
        let insert = app.buttons["放进输入框"]
        XCTAssertTrue(insert.appears(within: 3))
        insert.tap()
        until("The phrase stays editable") { self.draft == "继续" }
        wait("dismissKeyboard")
        item("draft").enter(" A")
        XCTAssertEqual(draft, "继续 A")
        XCTAssertEqual(host.sent, [])
    }

    func testOneTapSaysTheUsual() {
        open(Self.phrases[0], Self.phrases[1])
        wait("phrase-继续")
        let answer = labelled("The cache was read").frame
        tap("phrase-跑一遍测试")
        until("One tap sends") { self.host.sent == ["跑一遍测试"] }
        // The first letter takes the row away, and nothing moves for it.
        item("draft").tap()
        settle()
        wait("phrase-继续")
        let place = labelled("The cache was read").frame.minY
        item("draft").enter("x")
        gone("phrase-继续")
        XCTAssertEqual(labelled("The cache was read").frame.minY, place, accuracy: 1)
        XCTAssertEqual(labelled("The cache was read").frame.height, answer.height, accuracy: 1)
    }

    func testAddAndRemoveASentence() {
        open(Self.phrases[0], Self.phrases[1])
        tap("editPhrases")
        tap("addPhrase")
        wait("phraseText-2").enter("looks good")
        tap("panelDone")
        gone("addPhrase")
        tap("editPhrases")
        wait("phraseText-2")
        // The minus of the system, then its button.
        app.images["minus.circle.fill"].firstMatch.tapAtRest()
        let delete = app.buttons.matching(NSPredicate(format: "label IN {'Delete', '删除'}")).firstMatch
        XCTAssertTrue(delete.appears(within: 3))
        delete.tap()
        gone("phraseText-2")
        tap("panelDone")
        gone("addPhrase")
        XCTAssertFalse(item("phrase-继续").exists)
        for _ in 0..<3 {
            if item("phrase-looks good").isHittable { break }
            item("phrase-跑一遍测试").swipeLeft()
        }
        tap("phrase-looks good")
        until("The new one sends") { self.host.sent == ["looks good"] }
    }

    func testNoRowWhileItWorks() {
        open(Self.phrases[0], Self.phrases[1], state: "working")
        host.push(session, [], turn: "working")
        wait("stop")
        gone("phrase-继续")
        item("draft").tap()
        wait("phrase-继续")
    }

    func testPhraseLook() throws {
        guard let look = ProcessInfo.processInfo.environment["HL_LOOK"] else { throw XCTSkip("Only for a look") }
        let large = look == "large"
        open("--appearance", look == "light" ? "light" : "dark", "-UIPreferredContentSizeCategoryName", large ? "UICTContentSizeCategoryAccessibilityXXL" : "UICTContentSizeCategoryL",
             Self.phrases[0], Self.phrases[1])
        for pose in hasHinge ? [Pose.outer, .wide] : [.outer] {
            if hasHinge { self.pose(pose) }
            let name = "\(hasHinge ? pose.rawValue : "17")-\(look)-8-"
            wait("phrase-继续")
            capture(name + "row")
            item("draft").tap()
            settle()
            capture(name + "writing")
            tap("editPhrases")
            settle()
            capture(name + "editor")
            tap("panelDone")
            gone("addPhrase")
        }
        if hasHinge { self.pose(.outer) }
        host.change(session, ["state": "working"])
        host.push(session, [], turn: "working")
        type("the other way")
        host.stopTakes = 3
        item("send").press(forDuration: 1)
        settle()
        capture("\(hasHinge ? "outer" : "17")-\(look)-9-hold")
        if !app.buttons["打断并发送"].exists { tap("dismissKeyboard"); tap("sessionMore") }
        app.buttons["打断并发送"].tap()
        settle()
        capture("\(hasHinge ? "outer" : "17")-\(look)-9-stopping")
        settle(3)
        app.launchArguments = app.launchArguments.filter { !["--screen", "session", "--session", session].contains($0) } + ["--screen", "settings"]
        app.launch()
        settle(2)
        capture("\(hasHinge ? "outer" : "17")-\(look)-8-settings")
    }

    // MARK: The real thing

    /// `.lab/realdaily.zsh`: a real assistant behind the real host in the lab. The commands are its own.
    func testARealAssistant() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let id = given["HL_SESSION"], let agent = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--appearance", "dark"]
        app.launch()
        wait("draft", 20)
        wait("slash", 20)
        tap("slash")
        wait("command-/resume")
        settle()
        capture("real-\(agent)-1-commands")
        // Not /status: that page names the account, and pictures are kept.
        let page = agent == "claude" ? "/help" : "/skills"
        item("draft").enter(String(page.dropFirst().prefix(4)))
        wait("command-\(page)")
        capture("real-\(agent)-2-search")
        command(page).tap()
        settle(5)
        capture("real-\(agent)-3-page")
        if item("pageClose").exists { item("pageClose").tap(); gone("pageClose", 10) }
        // Writing on closes a page that has no way to be closed from here.
        item("draft").tap()
        item("draft").enter("/model")
        tap("send")
        wait("row-1", 15)
        settle(1.5)
        capture("real-\(agent)-4-model")
        tap("pageClose")
        gone("row-1", 10)
        settle(1.5)
        capture("real-\(agent)-5-closed")
        item("draft").tap()
        item("draft").enter("Reply with one word: the capital of France")
        tap("send")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Paris'")).firstMatch.appears(within: 60), "No answer")
        settle(1.5)
        capture("real-\(agent)-6-answer")
    }

    // MARK: For the eye

    func testLook() throws {
        guard let look = ProcessInfo.processInfo.environment["HL_LOOK"] else { throw XCTSkip("Only for a look") }
        let large = look == "large"
        open("--appearance", look == "light" ? "light" : "dark", "-UIPreferredContentSizeCategoryName", large ? "UICTContentSizeCategoryAccessibilityXXL" : "UICTContentSizeCategoryL")
        for pose in hasHinge ? [Pose.outer, .wide, .tall] : [.outer] {
            if hasHinge { self.pose(pose) }
            let name = "\(hasHinge ? pose.rawValue : "17")-\(look)-"
            capture(name + "1-editor")
            tap("slash")
            settle()
            capture(name + "2-commands")
            item("draft").enter("co")
            capture(name + "3-search")
            command("/compact").tap()
            settle()
            clear()
            item("draft").enter("/clear")
            tap("send")
            settle()
            capture(name + "4-question")
            tap("commandNo")
            item("draft").enter("/model")
            tap("send")
            wait("row-1")
            settle()
            capture(name + "5-list")
            press("pageClose")
            gone("row-1")
            type("/status")
            tap("send")
            wait("screenLines")
            settle()
            capture(name + "6-page")
            press("pageClose")
            gone("screenLines")
            for (code, more) in [("unavailable", ["screen": ["What's new in this version", "• Faster search", "Press any key to go on"]]),
                                 ("draft", ["draft": "把缓存那一段也写进说明里，但先不要改代码"])] as [(String, TalkHost.Message)] {
                refuse(code, more)
                item("dismissKeyboard").tap()
                settle()
                capture(name + "7-\(code)")
                press(code == "draft" ? "send-join" : "send-sure")
                gone("macDraft")
                gone("screenLines")
            }
        }
    }

    /// Large text pushes it below the edge.
    private func press(_ id: String) {
        for _ in 0..<6 {
            if item(id).isHittable { break }
            app.swipeUp(velocity: .slow)
        }
        tap(id)
    }

    private func clear() {
        let text = draft
        item("draft").typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: text.count))
    }
}

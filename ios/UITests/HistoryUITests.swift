import XCTest

/// Old conversations, and starting the last assistant with one touch. Everything
/// in them is invented.
final class HistoryUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }

    private static func chat(_ n: Int, _ title: String, _ agent: String = "claude", folder: String = "atlas", last: String = "All done.", _ more: TalkHost.Message = [:]) -> TalkHost.Message {
        ["ref": "h_\(n)", "agent": agent, "title": title, "folder": folder, "path": "~/work/" + folder, "last": last,
         "at": Int(Date().timeIntervalSince1970 * 1000) - 60_000 - n * 3_600_000].merging(more) { $1 }
    }

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.add(a, title: "Atlas site", items: [TalkHost.item("x", "assistant", ["text": "Done with the site."])])
        host.past = [Self.chat(0, "Atlas site", last: "Done with the site.", ["open": a]), Self.chat(1, "Sort the invoices", "codex", folder: "ledger"),
                     Self.chat(2, "Poster for the harbor", "agy", folder: "print")]
            + (3..<60).map { Self.chat($0, "Older \($0)", $0 % 2 == 0 ? "claude" : "codex") }
            + [Self.chat(60, "Lost place", folder: "gone-away", ["gone": true])]
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ more: String..., offline: Bool = false) {
        let before = host.visits
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look] + more
        app.launch()
        if !offline {
            XCTAssertTrue(eventually(6) {
                let progress = host.startup
                return progress.hello > before && progress.welcome > before && progress.inbox > before
            }, "No new inbox after connection \(before): \(host.startup)")
        }
        XCTAssertTrue(item("session-\(a)").appears(within: 6), "No \(offline ? "saved" : "online") row: \(host.startup)")
    }

    private func openList() {
        tap("history")
        reachable("historySearch")
    }

    private func search(_ text: String) {
        tap("historySearch")
        item("historySearch").enter(text)
    }

    private func says(_ text: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(wait("historyIssue", file: file, line: line).label.contains(text), "It says “\(item("historyIssue").label)”", file: file, line: line)
    }

    func testListSearchAndSecondPage() {
        start()
        openList()
        wait("chat-Sort the invoices")
        XCTAssertTrue(item("chat-Atlas site").label.contains("开着"))
        XCTAssertFalse(item("chat-Lost place").exists)
        capture("history-\(look)")
        // The next page is there before its place comes into sight.
        for _ in 0..<14 {
            if item("chat-Older 59").exists { break }
            app.scrollViews.firstMatch.swipeUp(velocity: .fast)
        }
        wait("chat-Older 59")
        XCTAssertEqual(host.asked.map { $0["after"] as? String ?? "" }, ["", "40"])
        tap("only-agy")
        gone("chat-Older 59")
        wait("chat-Poster for the harbor")
        XCTAssertFalse(item("chat-Sort the invoices").exists)
        XCTAssertTrue(item("chat-Poster for the harbor").isHittable)
        tap("only-agy")
        wait("chat-Sort the invoices")
        search("LEDGER sort")
        gone("chat-Poster for the harbor")
        XCTAssertTrue(item("chat-Sort the invoices").isHittable, "Not below the keyboard")
        capture("history-search-\(look)")
        item("historySearch").enter("xx")
        wait("historyEmpty")
        tap("panelDone")
        gone("historySearch")
        XCTAssertTrue(host.launches.isEmpty)
    }

    func testOpenOneLeadsToItsSession() {
        start()
        openList()
        tap("chat-Atlas site")
        XCTAssertTrue(labelled("Done with the site.").appears(within: 5))
        gone("historySearch")
        XCTAssertTrue(host.launches.isEmpty, "Nothing starts for it")
    }

    func testOldOneStarts() {
        start()
        openList()
        // Slow, but not so slow that the line counts as lost.
        host.roundTrip = 2.5
        tap("chat-Sort the invoices")
        XCTAssertTrue(labelled("正在打开").appears(within: 3))
        capture("history-opening-\(look)")
        gone("historySearch", 10)
        host.roundTrip = 0
        wait("draft")
        XCTAssertTrue(labelled("All done.").appears(within: 8))
        XCTAssertEqual(host.launches.count, 1)
        XCTAssertEqual(host.launches[0]["resume"] as? String, "h_1")
        XCTAssertEqual(host.launches[0]["kind"] as? String, "codex")
        XCTAssertNotNil(host.launches[0]["access"])
        XCTAssertNil(host.launches[0]["ref"])
        XCTAssertNil(host.launches[0]["path"])
    }

    /// The Mac opens a terminal first and the assistant in it a moment later. It is a conversation from the start.
    func testItIsATerminalOnlyForAMoment() {
        start()
        host.birth = 1.5
        openList()
        tap("chat-Sort the invoices")
        gone("historySearch", 10)
        wait("draft")
        XCTAssertTrue(labelled("All done.").appears(within: 8))
        XCTAssertFalse(item("terminalReady").exists)
        tap("back")
        reachable("newTask")
        hold(0.9)
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 8), "The first words follow in the session")
        wait("draft")
        XCTAssertFalse(item("terminalReady").exists)
    }

    func testRefusalsHaveAWayOn() {
        start()
        openList()
        host.refuse("rejected", "unavailable", "助手没有启动。")
        tap("chat-Sort the invoices")
        says("助手没有启动")
        settle()
        capture("history-refused-\(look)")
        tap("historyWay")
        XCTAssertTrue(labelled("All done.").appears(within: 6), "The second try works")
        XCTAssertFalse(item("launchProblem").exists)
        app.terminate()
        start()
        openList()
        search("lost")
        wait("chat-Lost place")
        XCTAssertTrue(item("chat-Lost place").label.contains("目录已经不在了"))
        tap("chat-Lost place")
        says("目录已经不在")
        settle()
        capture("history-gone-\(look)")
        tap("historyWay")
        wait("taskDraft")
        XCTAssertTrue(item("agent-claude").isSelected)
        gone("historySearch")
        XCTAssertEqual(host.launches.count, 2, "Nobody asks the Mac for what cannot work")
    }

    /// The Mac has started anew: it calls the conversation otherwise, and nothing has begun.
    func testTheMacHasNewNames() {
        start()
        openList()
        host.past?[1]["ref"] = "h_new"
        host.refuse("rejected", "gone", "会话或操作记录已不存在，请返回列表查看。")
        tap("chat-Sort the invoices")
        // The list says “All done.” as well, so what counts is what has reached the Mac.
        XCTAssertTrue(eventually(6) { host.launches.count == 2 }, "\(host.launches.count) launches")
        XCTAssertEqual(host.launches.map { $0["resume"] as? String }, ["h_1", "h_new"])
        gone("historySearch")
        XCTAssertTrue(labelled("All done.").appears(within: 6))
    }

    func testKeptWithoutTheMac() {
        start()
        openList()
        wait("chat-Sort the invoices")
        // The cache batches writes while the app is in front and flushes when it leaves.
        backgroundApp()
        app.terminate()
        host.close(true)
        start(offline: true)
        openList()
        wait("historyOffline", 8)
        XCTAssertTrue(item("chat-Sort the invoices").isHittable)
        capture("history-offline-\(look)")
        tap("chat-Sort the invoices")
        says("连上 Mac 后才能接着聊")
        host.close(false)
        gone("historyOffline", 20)
        tap("historyWay")
        XCTAssertTrue(labelled("All done.").appears(within: 6))
    }

    func testFromTheNewTask() {
        start()
        tap("newTask")
        tap("taskHistory")
        wait("chat-Sort the invoices")
        gone("taskDraft")
        tap("panelDone")
        tap("newTask")
        wait("taskDraft").enter("tidy up")
        XCTAssertFalse(item("taskHistory").exists, "Something new has begun")
        // The text is kept, and the next test on this simulator would find it.
        app.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 7))
        wait("taskHistory")
    }

    /// The list rises where it was asked for, and gives way to the session in the same column.
    func testFromASession() {
        start()
        find("session-\(a)")
        tap("session-\(a)")
        tap("sessionMore")
        app.buttons["在这里开新任务"].firstMatch.tapAtRest()
        tap("taskHistory")
        tap("chat-Sort the invoices")
        gone("historySearch")
        XCTAssertTrue(labelled("All done.").appears(within: 6))
        XCTAssertEqual(host.launches.count, 1)
    }

    func testNotForAMacThatCannot() {
        host.past = nil
        start()
        settle()
        XCTAssertFalse(item("history").exists)
        tap("newTask")
        wait("taskDraft")
        XCTAssertFalse(item("taskHistory").exists)
    }

    // MARK: One touch

    private func hold(_ seconds: TimeInterval, thenTo offset: CGVector? = nil) {
        let key = item("newTask").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        if let offset { key.press(forDuration: seconds, thenDragTo: key.withOffset(offset)) } else { key.press(forDuration: seconds) }
    }

    func testHoldStarts() {
        start()
        reachable("newTask")
        hold(0.9)
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 8), "The first words follow in the session")
        XCTAssertFalse(item("taskDraft").exists)
        XCTAssertEqual(host.launches.count, 1)
        XCTAssertNil(host.launches[0]["text"])
        XCTAssertNil(host.launches[0]["resume"])
    }

    func testSlidingOffDoesNot() {
        start()
        reachable("newTask")
        hold(0.9, thenTo: CGVector(dx: -60, dy: -260))
        settle(1.5)
        XCTAssertTrue(host.launches.isEmpty)
        XCTAssertFalse(item("taskDraft").exists)
        XCTAssertFalse(item("quickNote").exists)
        // A tap is still a tap.
        tap("newTask")
        wait("taskDraft")
        XCTAssertTrue(host.launches.isEmpty)
    }

    // MARK: Pictures

    /// The screen while the finger is down, which a test cannot photograph from the same thread.
    private func captureLater(_ name: String, _ delay: TimeInterval) {
        DispatchQueue.global().asyncAfter(deadline: .now() + delay) {
            guard let folder = ProcessInfo.processInfo.environment["HL_SHOTS"] else { return }
            try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: name + ".png"))
        }
    }

    func testPictures() throws {
        try XCTSkipIf(ProcessInfo.processInfo.environment["HL_SHOTS"] == nil, "Only for a look by eye")
        for look in ["dark", "light"] {
            for (size, type) in [("", nil), ("-large", "UICTContentSizeCategoryAccessibilityXXXL")] {
                for pose in hasHinge ? [Pose.outer, .wide] : [Pose.outer] {
                    if hasHinge { self.pose(pose) }
                    app.launchArguments = ["--demo", "--latency", "100", "--appearance", look] + (type.map { ["-UIPreferredContentSizeCategoryName", $0] } ?? [])
                    app.launch()
                    let name = "\(hasHinge ? "duo-\(pose)" : "phone")-\(look)\(size)"
                    reachable("newTask")
                    settle()
                    capture("first-\(name)")
                    if type == nil {
                        app.terminate()
                        app.launchArguments += ["--state", "empty"]
                        app.launch()
                        wait("firstHistory")
                        settle()
                        capture("empty-\(name)")
                        app.terminate()
                        app.launchArguments.removeLast(2)
                        app.launch()
                        reachable("newTask")
                    }
                    captureLater("hold-\(name)", 1.6)
                    hold(2.4, thenTo: CGVector(dx: -60, dy: -260))
                    tap("history")
                    wait("historySearch")
                    settle(1.2)
                    capture("list-\(name)")
                    search("网站")
                    settle(1)
                    capture("search-\(name)")
                    tap("panelDone")
                    tap("newTask")
                    wait("taskHistory")
                    settle()
                    capture("task-\(name)")
                    app.terminate()
                }
            }
        }
    }
}

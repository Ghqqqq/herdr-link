import XCTest

/// Inbox, new task, connection, usage and pairing. The demo answers after 600
/// milliseconds, `Rehearsal` plays the Macs that are hard to get.
final class InboxUITests: XCTestCase {
    private let app = XCUIApplication()

    override func setUpWithError() throws {
        continueAfterFailure = false
        fold(pose == "wide" || pose == "tall")
        XCUIDevice.shared.orientation = pose == "tall" ? .landscapeRight : .portrait
    }

    override func tearDownWithError() throws {
        app.terminate()
        fold(false)
        XCUIDevice.shared.orientation = .portrait
    }

    // MARK: Helpers

    /// HL_POSE: outer (default), wide or tall. Only for pictures.
    private var pose: String { ProcessInfo.processInfo.environment["HL_POSE"] ?? "outer" }

    private func fold(_ open: Bool) {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { XCUIDevice.shared.hinge?.angle = open ? .pi : 0 }
        #endif
    }

    private func launch(_ arguments: String...) {
        let look = ProcessInfo.processInfo.environment["HL_LOOK"].map { ["--appearance", $0] } ?? []
        var size: [String] = []
        if let type = ProcessInfo.processInfo.environment["HL_TYPE"] { size = ["-UIPreferredContentSizeCategoryName", type] }
        app.launchArguments = arguments + look + size
        app.launch()
    }

    private func item(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }

    @discardableResult
    private func wait(_ id: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let element = item(id)
        XCTAssertTrue(element.appears(within: seconds), "\(id) is missing", file: file, line: line)
        return element
    }

    private func tap(_ id: String, file: StaticString = #filePath, line: UInt = #line) { wait(id, file: file, line: line).tapAtRest() }

    private func gone(_ id: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item(id).disappears(within: seconds), "\(id) is still there", file: file, line: line)
    }

    private func label(_ id: String, contains part: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (label CONTAINS %@ OR value CONTAINS %@)", id, part, part)).firstMatch
        XCTAssertTrue(match.appears(within: seconds), "\(id) does not say “\(part)”, but “\(item(id).label)”", file: file, line: line)
    }

    private func find(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        wait("inboxTitle", file: file, line: line)
        // With the rail nothing covers the end of the list. Elsewhere the bar does.
        // Rows outside of the screen have no valid place to tap, so only the frame is asked.
        let screen = app.frame
        for _ in 0..<18 {
            let place = place(id) ?? .zero
            if place.height > 0, place.minY > 60, place.maxY < screen.height - (item("inboxMore").frame.minY > 400 ? 40 : 90) { return }
            scroll()
        }
        XCTFail("\(id) cannot be reached", file: file, line: line)
    }

    /// In the list, which is the left column of an open Duo.
    private func scroll(fast: Bool = false) { app.collectionViews.firstMatch.swipeUp(velocity: fast ? .fast : .default) }

    /// A row can be recycled between two questions, so it is asked only once.
    private func place(_ id: String) -> CGRect? { (try? item(id).snapshot())?.frame }

    private func capture(_ name: String) {
        guard let folder = ProcessInfo.processInfo.environment["HL_SHOTS"] else { return }
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: "\(name).png"))
    }

    private func pause(_ seconds: TimeInterval) { Thread.sleep(forTimeInterval: seconds) }

    // MARK: Inbox

    /// Nothing moves under the finger while other requests wait below.
    func testAnsweredCardWaitsForTheFinger() {
        launch("--demo", "--latency", "100")
        XCTAssertTrue(item("approve-term_p1").stands())
        let next = wait("card-term_p2").frame
        tap("approve-term_p1")
        let start = Date()
        while Date().timeIntervalSince(start) < 2.6 {
            let place = item("card-term_p2").frame
            // The query itself takes a while.
            if Date().timeIntervalSince(start) < 3.6 { XCTAssertEqual(place.minY, next.minY, accuracy: 1, "The next request has moved") }
        }
        gone("card-term_p1")
        XCTAssertLessThan(item("card-term_p2").frame.minY, next.minY - 100)
        find("session-term_p1")
    }

    func testStopOnlyWhereSomethingRuns() {
        launch("--demo", "--latency", "300")
        find("session-term_crew")
        item("session-term_crew").swipeLeft()
        XCTAssertTrue(app.buttons["重命名"].firstMatch.appears(within: 2))
        XCTAssertFalse(app.buttons["停止"].firstMatch.exists, "Only workers are running")
        item("session-term_crew").swipeRight()
        find("session-term_work")
        item("session-term_work").swipeLeft()
        pause(0.5); capture("swipe")
        app.buttons["停止"].firstMatch.tapAtRest()
        label("session-term_work", contains: "已停止")
    }

    func testMenuStartsATaskInTheSameFolder() {
        launch("--demo", "--latency", "300")
        find("session-term_done")
        item("session-term_done").press(forDuration: 0.9)
        capture("menu")
        app.buttons["在这里开新任务"].firstMatch.tapAtRest()
        label("folder", contains: "Afterglow")
        wait("taskDraft")
    }

    func testNextResultStaysUnderTheThumbUntilBothAreRead() {
        launch("--rehearse", "crowd")
        let button = wait("nextResult")
        XCTAssertTrue(button.stands())
        XCTAssertEqual(button.label, "下一个新结果")
        label("nextResult", contains: "2 个未读")
        let place = button.frame
        let task = wait("newTask").frame
        XCTAssertGreaterThanOrEqual(place.height, 44)
        XCTAssertGreaterThan(place.midY, app.frame.midY)
        for id in ["session-crowd_11", "session-crowd_12"] {
            button.tapAtRest()
            let row = wait(id)
            XCTAssertTrue(row.stands())
            XCTAssertEqual(button.frame, place)
            row.press(forDuration: 0.9)
            app.buttons["标为已读"].firstMatch.tapAtRest()
            if id == "session-crowd_11" { label("nextResult", contains: "1 个未读") }
        }
        gone("nextResult")
        XCTAssertEqual(wait("newTask").frame, task)
    }

    func testMarkAsRead() {
        launch("--rehearse", "crowd")
        find("session-crowd_11")
        label("session-crowd_11", contains: "新结果")
        item("session-crowd_11").press(forDuration: 0.9)
        app.buttons["标为已读"].firstMatch.tapAtRest()
        let news = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == 'session-crowd_11' AND label CONTAINS '新结果'")).firstMatch
        XCTAssertTrue(news.disappears(within: 3))
    }

    func testPullingGivesAnAnswer() {
        launch("--demo", "--latency", "600", "--state", "calm")
        wait("inboxTitle")
        pause(1.5)
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.35))
        start.press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.95)))
        var said: [String] = []
        for _ in 0..<12 where said.last?.contains("核对过") != true { said.append(item("inboxSubtitle").label) }
        XCTAssertTrue(said.last?.contains("核对过") == true, "\(said)")
        capture("refreshed")
    }

    func testEmpty() {
        launch("--demo", "--state", "empty")
        label("inboxTitle", contains: "还没有会话")
        capture("empty")
        tap("newTask")
        label("folder", contains: "主目录")
    }

    // MARK: New task

    func testTaskQuotaStaysQuietWithoutMovingTheChoices() {
        launch("--demo", "--latency", "100")
        tap("newTask")
        tap("agent-claude")
        gone("taskUsage")
        let gap = wait("access").frame.minY - item("agent-claude").frame.maxY
        tap("agent-codex")
        label("taskUsage", contains: "48%")
        XCTAssertEqual(item("access").frame.minY - item("agent-claude").frame.maxY, gap, accuracy: 1)
        tap("agent-shell")
        gone("taskUsage")
    }

    /// The place that a finger touches, whatever accessibility says about it.
    func testTheLastRowTakesTheFinger() {
        launch("--rehearse", "crowd")
        tap("newTask")
        wait("taskDraft").enter("tidy up")
        let place = item("folder").frame
        app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: place.midX, dy: place.midY)).tap()
        wait("folderText")
        XCTAssertTrue(item("folderText").isHittable)
    }

    func testVeryLargeTextReachesTheStart() {
        launch("--demo", "--latency", "100", "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityL")
        tap("newTask")
        wait("taskDraft").enter("tidy up")
        capture("large-task")
        let keys = app.keyboards.firstMatch.frame.minY
        if item("startTask").frame.maxY > keys {
            let from = item("taskDraft").frame
            let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: from.midX, dy: keys - 20))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -200)))
        }
        capture("large-task-end")
        XCTAssertLessThanOrEqual(item("startTask").frame.maxY, keys)
        let place = item("startTask").frame
        app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: place.midX, dy: place.midY)).tap()
        gone("taskDraft")
    }

    func testDraftOfATaskIsKept() {
        launch("--demo", "--latency", "300")
        tap("newTask")
        let draft = wait("taskDraft")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        draft.enter("tidy up")
        tap("panelDone")
        gone("taskDraft")
        tap("newTask")
        XCTAssertEqual(wait("taskDraft").value as? String, "tidy up")
    }

    func testATerminalNeedsNoText() {
        launch("--demo", "--latency", "300")
        tap("newTask")
        wait("taskDraft").enter("keep me")
        tap("agent-shell")
        XCTAssertTrue(app.keyboards.firstMatch.disappears(within: 3))
        XCTAssertTrue(item("startTask").isEnabled)
        capture("task-terminal")
        tap("agent-claude")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        XCTAssertEqual(wait("taskDraft").value as? String, "keep me")
    }

    /// Nobody has to know yet what it is to do.
    func testStartsWithoutAText() {
        launch("--demo", "--latency", "300")
        tap("newTask")
        wait("taskDraft")
        tap("agent-claude")
        // The start key stands above the keyboard, so this way is as short as the other.
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        label("startTask", contains: "直接打开")
        capture("task-empty")
        wait("taskDraft").enter("x")
        label("startTask", contains: "开始")
        app.enter(XCUIKeyboardKey.delete.rawValue)
        label("startTask", contains: "直接打开")
        tap("startTask")
        let draft = wait("draft", 8)
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4), "The first words can be written at once")
        XCTAssertTrue(eventually(1) { (draft.value(forKey: "hasKeyboardFocus") as? Bool) == true })
        capture("task-empty-open")
        draft.enter("tidy up")
        tap("send")
        XCTAssertTrue(app.staticTexts["tidy up"].firstMatch.appears(within: 5))
    }

    func testFailedTaskGivesItsTextBack() {
        launch("--rehearse", "crowd")
        tap("newTask")
        wait("taskDraft").enter("tidy up")
        tap("agent-codex")
        tap("startTask")
        capture("task-starting")
        wait("launchPutBack")
        pause(0.5)
        capture("task-failed")
        tap("launchPutBack")
        XCTAssertEqual(wait("taskDraft").value as? String, "tidy up")
        XCTAssertTrue(item("agent-codex").isSelected)
    }

    func testFindAFolder() {
        launch("--rehearse", "crowd")
        tap("newTask")
        wait("taskDraft")
        tap("folder")
        let field = wait("folderText")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        field.enter("ghos")
        capture("find-folder")
        tap("folder-ghostty")
        label("folder", contains: "ghostty")
        wait("taskDraft").enter("a")
        XCTAssertEqual(wait("taskDraft").value as? String, "a", "The keyboard went back to the task")
    }

    func testTaskFromASession() {
        launch("--demo", "--latency", "300", "--screen", "session", "--session", "term_done")
        tap("sessionMore")
        app.buttons["在这里开新任务"].firstMatch.tapAtRest()
        label("folder", contains: "Afterglow")
        wait("taskDraft").enter("look again")
        capture("task-from-session")
        tap("startTask")
        gone("taskDraft")
        label("sessionTitle", contains: "新会话")
    }

    /// Beside an open session on the unfolded Duo, where the panel is highest.
    func testThePanelIsReachableBesideASession() throws {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        guard #available(iOS 27.1, *), XCUIDevice.shared.hinge != nil else { throw XCTSkip("Needs the Duo simulator") }
        #endif
        fold(true)
        launch("--demo", "--latency", "300", "--screen", "session", "--session", "term_done")
        wait("draft")
        tap("newTask")
        wait("taskDraft")
        pause(1)
        let ids = ["panelDone", "taskDraft", "agent-claude", "agent-codex", "agent-agy", "agent-shell", "folder", "startTask"]
        let covered = ids.filter { !item($0).isHittable }
        for id in ids { print("PLACE", id, item(id).frame, item(id).isHittable) }
        XCTAssertEqual(covered, [])
    }

    /// Two sessions in folders with the same name, and news while the panel is open.
    func testEqualFoldersAreToldApart() {
        launch("--rehearse", "crowd")
        tap("newTask")
        wait("taskDraft")
        let place = wait("folder").label
        pause(2.5)
        XCTAssertEqual(item("folder").label, place, "The Mac reports something every 0.4 s")
        tap("folder")
        wait("folderText").enter("api")
        let choices = app.descendants(matching: .any).matching(identifier: "folder-api")
        XCTAssertTrue(choices.element(boundBy: 1).appears(within: 3), "One line for each folder")
        capture("folders-equal")
        app.buttons.matching(NSPredicate(format: "identifier == 'folder-api' AND label CONTAINS 'atlas'")).firstMatch.tapAtRest()
        label("folder", contains: "在 atlas 里")
        capture("folder-parent")
    }

    /// From a Mac that sends only the name: the session says which folder is meant.
    func testFoldersWithoutAPathNameTheSession() {
        launch("--rehearse", "leftover")
        wait("inboxTitle")
        find("session-crowd_10")
        item("session-crowd_10").press(forDuration: 0.9)
        app.buttons["在这里开新任务"].firstMatch.tapAtRest()
        label("folder", contains: "api")
        label("folder", contains: "同目录 · ")
        tap("folder")
        capture("folder-menu")
        app.buttons["api"].firstMatch.tapAtRest()
        capture("folder-submenu")
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH '同目录 · Codex'")).firstMatch.tapAtRest()
        label("folder", contains: "同目录 · Codex")
    }

    /// The folder of the session has changed on the Mac while the task was on its way.
    func testAMovedFolderHasToBeChosenAgain() {
        launch("--rehearse", "few")
        tap("newTask")
        wait("taskDraft").enter("tidy up")
        XCTAssertFalse(wait("folder").label.contains("还没有选"))
        tap("startTask")
        // Nobody taps anything here.
        label("taskIssue", contains: "这个会话换了目录，请重新选", 10)
        XCTAssertEqual(wait("taskDraft").value as? String, "tidy up")
        label("folder", contains: "还没有选")
        XCTAssertFalse(item("startTask").isEnabled)
        pause(0.6); capture("folder-moved")
        tap("folder")
        app.buttons["主目录"].firstMatch.tapAtRest()
        label("folder", contains: "主目录")
        gone("taskIssue")
        XCTAssertTrue(item("startTask").isEnabled)
    }

    // MARK: Unsent text without a session

    func testTextThatMayHaveArrivedCannotBeMoved() {
        launch("--rehearse", "leftover")
        label("leftover-unsure", contains: "可能已经送到了")
        capture("leftover-unsure-row")
        tap("leftover-unsure")
        wait("leftoverCopy")
        XCTAssertFalse(item("leftoverMove").exists)
        pause(0.6); capture("leftover-unsure")
        tap("leftoverDiscard")
        tap("leftoverDiscardConfirm")
        gone("leftover-unsure")
    }

    func testUnsentTextCanBeReadMovedAndDiscarded() {
        launch("--rehearse", "leftover")
        wait("leftover-gone")
        XCTAssertFalse((item("session-crowd_4").value as? String ?? "").contains("草稿"), "A terminal offers no draft")
        capture("leftovers")
        tap("leftover-gone")
        wait("leftoverMove")
        pause(0.6); capture("leftover-panel")
        tap("leftoverMove")
        pause(0.5); capture("leftover-move")
        app.buttons.matching(NSPredicate(format: "label CONTAINS 'release notes'")).firstMatch.tapAtRest()
        XCTAssertTrue((wait("draft").value as? String ?? "").contains("CachePolicy"))
        pause(0.6); capture("leftover-moved")
        tap("back")
        gone("leftover-gone")
        tap("leftover-crowd_4")
        tap("leftoverDiscard")
        pause(0.4); capture("leftover-discard")
        XCTAssertTrue(item("leftover-crowd_4").exists, "Asked first")
        tap("leftoverDiscardConfirm")
        gone("leftover-crowd_4")
        gone("leftoverDiscard")
    }

    // MARK: Connection and pairing

    /// A message is refused, more is said after it, and the user leaves. The inbox names the session,
    /// and one tap leads to that message, not to the end of the conversation.
    func testAMessageThatDidNotArriveIsOneTapAway() throws {
        // The Mac goes on where the phone was, or sends its whole record: then the message stands at the end.
        for resumes in [true, false] { try stuck(resumes) }
    }

    private func stuck(_ resumes: Bool) throws {
        let host = try TalkHost()
        defer { host.stop() }
        host.resumes = resumes
        host.add("term_a", title: "Cache", items: [TalkHost.item("u1", "user", ["text": "Why is the search slow?"]), TalkHost.item("a1", "assistant", ["text": "It is read once now."])])
        host.add("term_b", title: "Docs", items: [TalkHost.item("b1", "assistant", ["text": "Done."])])
        host.add("term_c", agent: "codex", title: "Release", items: [TalkHost.item("c1", "assistant", ["text": "Tagged."])])
        launch("--fixture-port", String(host.port))
        tap("session-term_a")
        func say(_ text: String) { tap("draft"); item("draft").enter(text); tap("send") }
        host.refuse("rejected", "unavailable", "Mac 上的窗口正忙，这一条没有写进去")
        say("run the offline tests")
        label("delivery", contains: "没有写进去")
        say("and then the docs")
        XCTAssertTrue(app.staticTexts["已送达"].appears(within: 5))
        for number in 0..<24 { host.push("term_a", [TalkHost.item("p\(number)", "assistant", ["text": "Step \(number) is done. The tests of this part are green again, and nothing else had to be changed for it."])]) }
        pause(1)
        XCTAssertFalse(app.staticTexts["run the offline tests"].exists && app.staticTexts["run the offline tests"].isHittable, "It has to be far away for this test")
        tap("back")
        label("session-term_a", contains: "有消息没发出去")
        pause(0.6); capture("stuck-inbox-\(resumes)")
        tap("session-term_a")
        let message = app.staticTexts["run the offline tests"].firstMatch
        XCTAssertTrue(message.appears(within: 4))
        pause(1); capture("stuck-message-\(resumes)")
        XCTAssertTrue(message.isHittable, "The tap leads to the message")
        XCTAssertTrue(app.buttons["再发一次"].firstMatch.isHittable)
        app.buttons["再发一次"].firstMatch.tapAtRest()
        pause(1)
        tap("back")
        gone("delivery")
        XCTAssertTrue(item("session-term_a").appears(within: 4))
        XCTAssertFalse(item("session-term_a").label.contains("没发出去"), item("session-term_a").label)
        XCTAssertEqual(host.sent, ["run the offline tests", "and then the docs", "run the offline tests"])
    }

    private static let approval: TalkHost.Message = [
        "id": "p1", "fp": "p1", "kind": "approval", "title": "Bash command", "detail": "git push origin main", "freeText": false, "assurance": "checked",
        "options": [["id": "1", "label": "Yes", "role": "accept"], ["id": "2", "label": "No", "role": "reject"]]
    ]

    /// The usual reason for a refusal: a question came first. Its card says both, and answering goes on as ever.
    func testARequestSaysThatAMessageIsMissing() throws {
        let host = try TalkHost()
        defer { host.stop() }
        host.add("term_a", title: "Cache", items: [TalkHost.item("a1", "assistant", ["text": "It is read once now."])])
        host.add("term_b", agent: "agy", title: "Docs", items: [TalkHost.item("b1", "assistant", ["text": "Done."])])
        host.add("term_c", agent: "codex", title: "Release", items: [TalkHost.item("c1", "assistant", ["text": "Tagged."])])
        launch("--fixture-port", String(host.port))
        func say(_ text: String, in id: String) {
            tap("session-\(id)")
            wait("draft")
            pause(0.8)
            tap("draft"); item("draft").enter(text); tap("send")
            label("delivery", contains: "没有写进去")
            if item("back").exists { tap("back") } else if item("dismissKeyboard").exists { item("dismissKeyboard").tap() }
        }
        host.refuse("rejected", "unavailable", "Mac 上的窗口正忙，这一条没有写进去")
        say("write the changelog", in: "term_c")
        host.refuse("rejected", "prompt_pending", "先处理提问，这一条没有写进去", change: ["state": "needs_you", "prompt": Self.approval])
        say("run the tests", in: "term_a")
        label("card-term_a", contains: "有消息没发出去")
        label("inboxTitle", contains: "1 件事等你")
        label("inboxSubtitle", contains: "2 条消息没发出去")
        pause(1.2); capture("stuck-request-\(pose)")
        if pose == "outer" {
            tap("approve-term_a")
            label("session-term_a", contains: "有消息没发出去")
        }
    }

    /// The Mac takes 64 characters. That is said while the name can still be changed.
    func testALongNameIsSaidInTheEditor() throws {
        let host = try TalkHost()
        defer { host.stop() }
        host.add("term_a", title: "Cache", items: [TalkHost.item("a1", "assistant", ["text": "Done."])])
        launch("--fixture-port", String(host.port))
        wait("session-term_a").press(forDuration: 0.9)
        app.buttons["重命名"].firstMatch.tapAtRest()
        wait("renameField")
        pause(0.6)
        item("renameField").enter(String(repeating: "abcdefgh", count: 8))
        label("renameIssue", contains: "还要去掉 5 个字")
        XCTAssertFalse(item("renameSave").isEnabled)
        capture("rename-long")
        for _ in 0..<5 { item("renameField").typeText(XCUIKeyboardKey.delete.rawValue) }
        gone("renameIssue")
        XCTAssertTrue(item("renameSave").isEnabled)
    }

    /// The folder of the last task has no session any more. Holding the key asks instead of starting in
    /// another one, and a folder where nobody is can still be reached from the phone.
    func testAFolderThatIsNotOpenHasAWayOn() throws {
        let host = try TalkHost()
        defer { host.stop() }
        host.past = [["ref": "r1", "agent": "claude", "title": "Tidy lumen", "at": 1_790_000_000_000, "folder": "lumen", "last": "Tidy."]]
        host.models = ["claude": [["model": "comet", "label": "Comet 3", "note": "Slow and thorough", "efforts": ["low", "medium", "high", "xhigh", "max"], "effort": "high"],
                                  ["model": "pebble", "label": "Pebble 1", "note": "Quick", "efforts": ["low", "medium"], "effort": "medium"]]]
        for (index, name) in ["harbor", "atlas", "ledger", "notes", "garden", "kites", "maps", "tides", "shop/api", "blog/api"].enumerated() {
            host.add("term_\(index)", title: "Task \(index)", items: [TalkHost.item("a\(index)", "assistant", ["text": "Done."])])
            host.change("term_\(index)", ["folder": name.split(separator: "/").last.map(String.init) ?? name, "path": "~/work/\(name)", "lastAt": 1_790_000_000_000 - index])
        }
        launch("--fixture-port", String(host.port))
        tap("newTask")
        tap("folder")
        wait("folderText").enter("kites")
        tap("folder-kites")
        label("folder", contains: "kites")
        pause(0.5)
        tap("startTask")
        wait("draft", 10)
        tap("back")
        wait("newTask")
        host.remove("term_5")
        pause(0.6)
        item("newTask").press(forDuration: 0.9)
        label("folder", contains: "上次的 kites 没开着")
        XCTAssertEqual(host.launches.count, 1, "Nothing has started elsewhere")
        pause(0.8); capture("folder-lost")
        tap("folder")
        wait("folderText").enter("lumen")
        wait("folderHistory")
        pause(0.8); capture("folder-nowhere")
        tap("folderHistory")
        wait("chat-Tidy lumen")
        XCTAssertEqual(wait("historySearch").value as? String, "lumen")
        tap("panelDone")
        // The levels of thinking have names, and both words stand there once.
        tap("newTask")
        tap("engine")
        tap("model-comet")
        tap("effort-xhigh")
        XCTAssertTrue(app.staticTexts["更深 xhigh"].exists || item("effort-xhigh").isSelected)
        pause(0.6); capture("efforts")
        tap("engineBack")
        tap("folder")
        wait("folderText").enter("api")
        pause(0.4); capture("folder-equal")
        XCTAssertEqual(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'api' AND (label CONTAINS 'shop' OR label CONTAINS 'blog')")).count >= 2, true)
        item("folderText").enter("nowhere")
        tap("folderTerminal")
        gone("folderText")
        XCTAssertEqual(host.launches.last?["kind"] as? String, "shell")
    }

    func testPairingExplainsARefusalAndGoesOnByItself() {
        launch("--rehearse", "allowed-later")
        let field = wait("address")
        field.tap()
        field.enter("192.168.1.4")
        wait("invalidAddress")
        capture("pair-wrong")
        tap("清空")
        field.enter("100.88.12.34")
        tap("connect")
        label("linkTitle", contains: "等 Mac 允许")
        capture("pair-refused")
        // Nobody taps anything here. The Mac allows it, the phone notices.
        wait("inboxTitle", 14)
    }

    /// Somebody who updates from 1.2 never sees the address field.
    func testVersion12GoesOnWithoutPairing() {
        launch("--rehearse", "new", "-privateMac", "100.88.12.34")
        label("inboxTitle", contains: "还没有会话", 10)
        XCTAssertFalse(item("address").exists)
        launch("--rehearse", "allowed-later", "-privateMac", "100.88.12.34")
        label("linkTitle", contains: "等 Mac 允许", 10)
        label("inboxTitle", contains: "件事等你", 14)
        label("inboxSubtitle", contains: "连上了", 3)
        capture("after-pairing")
    }

    func testPasteFillsTheAddress() {
        UIPasteboard.general.string = "主机地址 100.88.12.34:80"
        launch("--rehearse", "crowd-lost")
        // Forget the prepared Mac first.
        wait("inboxTitle")
        tap("inboxMore")
        app.buttons["连接"].firstMatch.tapAtRest()
        tap("forget")
        tap("forgetConfirm")
        tap("pasteAddress")
        XCTAssertEqual(wait("address").value as? String, "100.88.12.34")
        XCTAssertTrue(item("connect").isEnabled)
    }

    func testPairingSaysWhatIsMissing() {
        launch("--rehearse", "asleep,paired")
        label("linkTitle", contains: "找不到 Mac")
        capture("pair-asleep")
        tap("changeAddress")
        XCTAssertEqual(wait("address").value as? String, "100.88.12.34")
        launch("--rehearse", "asleep,paired,no-tailscale")
        label("linkTitle", contains: "Tailscale 没有连接")
        capture("pair-tailscale")
        launch("--rehearse", "silent,paired")
        label("linkTitle", contains: "Herdr 没有回应")
        capture("pair-silent")
    }

    func testForgetSaysWhatIsLost() {
        launch("--rehearse", "crowd-lost", "--screen", "settings")
        label("linkTitle", contains: "找不到 Mac", 12)
        capture("link-lost")
        tap("forget")
        wait("forgetConfirm")
        capture("link-forget")
        tap("forgetBack")
        tap("forget")
        tap("forgetConfirm")
        wait("address")
    }

    /// For a film of the way from a card to its row.
    func testCardBecomesARow() {
        launch("--rehearse", "few")
        // A card that has only just come up does not count a tap yet.
        XCTAssertTrue(wait("approve-crowd_1").stands())
        tap("approve-crowd_1")
        gone("card-crowd_1")
        wait("session-crowd_1")
        pause(1)
        tap("newTask")
        wait("taskDraft")
        pause(1)
        tap("panelDone")
        pause(0.6)
    }

    /// A short outage must not move anything in the list. A long one says what helps.
    func testShortOutageMovesNothing() {
        launch("--rehearse", "crowd-lost")
        wait("inboxTitle")
        let first = item("card-crowd_2")
        XCTAssertTrue(first.appears(within: 4))
        let top = first.frame.minY
        var said = ""
        let start = Date()
        while !said.contains("重新连接"), Date().timeIntervalSince(start) < 9 {
            // The caption takes the place of the subtitle, see LinkCaption.
            said = item("linkStrip").exists ? item("linkStrip").label : ""
            XCTAssertEqual(first.frame.minY, top, accuracy: 1)
        }
        XCTAssertTrue(said.contains("重新连接"), said)
        XCTAssertEqual(first.frame.minY, top, accuracy: 1)
        capture("outage-short")
        wait("linkProblem", 12)
        capture("outage-long")
        app.buttons["怎么办"].firstMatch.tapAtRest()
        label("linkTitle", contains: "找不到 Mac")
    }

    /// Sixty sessions that change all the time. “FRAMES” lines in the log of the app.
    func testFastScroll() throws {
        guard ProcessInfo.processInfo.environment["HL_METER"] != nil else { throw XCTSkip("Only for measuring") }
        launch("--rehearse", "crowd", "--meter")
        wait("inboxTitle")
        for _ in 0..<5 { app.swipeUp(velocity: .fast) }
        for _ in 0..<5 { app.swipeDown(velocity: .fast) }
    }

    /// Rows and a new task through mac/qa/simhost.zsh. HL_PORT. Starts one Claude
    /// Code session with a tiny question. Answers no request of anybody.
    func testRealInboxAndTask() throws {
        guard let port = ProcessInfo.processInfo.environment["HL_PORT"] else { throw XCTSkip("Needs the test host") }
        launch("--fixture-port", port)
        wait("inboxTitle", 20); pause(2); capture("real-inbox")
        scroll(); pause(1); capture("real-rows")
        tap("newTask")
        wait("taskDraft").enter("Reply with the single word ok.")
        tap("agent-claude")
        capture("real-task")
        tap("startTask")
        gone("taskDraft", 2)
        capture("real-starting")
        wait("sessionTitle", 20); capture("real-session")
        pause(12); capture("real-session-later")
        tap("back"); pause(1); capture("real-back")
    }

    // MARK: Pictures

    /// All screens of this area in one pose. HL_SHOTS, HL_POSE, HL_LOOK, HL_TYPE.
    func testPictures() throws {
        guard ProcessInfo.processInfo.environment["HL_SHOTS"] != nil else { throw XCTSkip("Only for pictures") }
        continueAfterFailure = true
        launch("--demo", "--latency", "100")
        wait("inboxTitle"); pause(1.5); capture("01-inbox")
        scroll(); pause(0.8); capture("02-inbox-rows")
        launch("--demo", "--latency", "100", "--state", "full")
        find("session-term_slow"); pause(0.8); capture("02-draft")
        launch("--rehearse", "crowd")
        wait("inboxTitle"); pause(2); capture("03-crowd")
        scroll(); scroll(); pause(0.8); capture("04-crowd-middle")
        scroll(fast: true); scroll(fast: true); scroll(fast: true); scroll(fast: true); pause(1); capture("05-crowd-end")
        launch("--demo", "--latency", "100", "--state", "calm")
        wait("inboxTitle"); pause(1.5); capture("06-calm")
        launch("--demo", "--state", "empty")
        wait("inboxTitle"); pause(1.5); capture("07-empty")
        launch("--demo", "--latency", "100", "--screen", "newtask")
        wait("taskDraft"); pause(1.2); capture("08-newtask")
        launch("--demo", "--latency", "100", "--screen", "usage")
        wait("inboxTitle"); pause(1.5); capture("09-usage")
        launch("--rehearse", "crowd", "--screen", "usage")
        wait("inboxTitle"); pause(1.5); capture("10-usage-tight")
        launch("--rehearse", "crowd", "--screen", "settings")
        wait("inboxTitle"); pause(1.5); capture("11-connection")
        launch("--rehearse", "crowd-lost", "--screen", "settings")
        label("linkTitle", contains: "找不到 Mac", 12); pause(0.6); capture("12-connection-lost")
        tap("forget"); pause(0.8); capture("13-forget")
        UIPasteboard.general.string = "100.88.12.34"
        launch("--rehearse", "asleep")
        wait("address"); pause(1); capture("14-pairing")
        launch("--rehearse", "refused,paired")
        label("linkTitle", contains: "等 Mac 允许"); pause(0.6); capture("15-pairing-refused")
        launch("--rehearse", "asleep,paired")
        label("linkTitle", contains: "找不到 Mac"); pause(0.6); capture("16-pairing-asleep")
    }
}

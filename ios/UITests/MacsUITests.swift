import XCTest

/// Several Macs at once. Two test hosts whose sessions have the same ids, and for the way to
/// a new one a `Rehearsal` Mac that allows the phone at the third try.
final class MacsUITests: WalkCase {
    private var hosts: [TalkHost] = []
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        hosts.forEach { $0.stop() }
    }

    private func two(_ more: String...) throws {
        hosts = [try TalkHost(), try TalkHost()]
        (hosts[0].name, hosts[1].name) = ("Studio-Mac", "Reise-MacBook")
        hosts[0].add(a, title: "Studio site", items: [TalkHost.item("x", "assistant", ["text": "Written on the first one."])])
        hosts[1].add(a, title: "Travel notes", items: [TalkHost.item("x", "assistant", ["text": "Written on the second one."])])
        app.launchArguments = ["--fixture-port", String(hosts[0].port), "--second-port", String(hosts[1].port), "--appearance", look] + more
        app.launch()
        XCTAssertTrue(row("Studio site").appears(within: 12))
        XCTAssertTrue(row("Travel notes").appears(within: 12))
    }

    private func rehearse(_ name: String) {
        app.launchArguments = ["--rehearse", name, "--appearance", look]
        app.launch()
        wait("inboxTitle", 12)
    }

    private func row(_ title: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'session-' AND label CONTAINS %@", title)).firstMatch
    }

    private func says(_ id: String, _ text: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (label CONTAINS %@ OR value CONTAINS %@)", id, text, text)).firstMatch
        XCTAssertTrue(match.appears(within: seconds), "\(id) does not say “\(text)”", file: file, line: line)
    }

    private func settings() {
        tap("inboxMore")
        app.buttons["设置"].firstMatch.tapAtRest()
        wait("setting-look")
        settle()
    }

    private func waits(_ seconds: TimeInterval = 6, _ isTrue: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end { if isTrue() { return true }; Thread.sleep(forTimeInterval: 0.1) }
        return isTrue()
    }

    func testClaudeLimitOnTheSecondMacShowsWhereToLook() throws {
        try two()
        row("Travel notes").tap()
        wait("draft")
        hosts[1].usage = [["label": "Travel account", "active": true, "week": 50, "stale": false]]
        hosts[1].record(a, [TalkHost.item("n", "notice", ["notice": "error", "reason": "limit"])])
        let button = app.buttons["查看额度"]
        XCTAssertTrue(button.appears(within: 5))
        button.tap()
        let help = labelled("输入 /usage 查看"), account = labelled("Travel account")
        XCTAssertTrue(help.appears(within: 4))
        XCTAssertTrue(account.exists)
        XCTAssertLessThan(help.frame.maxY, account.frame.minY)
    }

    /// The same id on both: what is written goes to the Mac of the session that is open.
    func testEachMessageGoesToItsMac() throws {
        try two()
        capture("macs-list")
        row("Travel notes").tap()
        XCTAssertTrue(labelled("Written on the second one.").appears(within: 8))
        let editor = wait("draft")
        editor.tap()
        editor.enter("Only for the second")
        tap("send")
        XCTAssertTrue(waits { hosts[1].sent == ["Only for the second"] }, "\(hosts[1].sent)")
        XCTAssertEqual(hosts[1].sends.first?["id"] as? String, a, "Without the prefix of the phone")
        XCTAssertTrue(hosts[0].sent.isEmpty)
        capture("macs-second")
        if item("back").exists { tap("back") }
        XCTAssertTrue(row("Studio site").appears(within: 6))
        row("Studio site").tap()
        XCTAssertTrue(labelled("Written on the first one.").appears(within: 8))
        XCTAssertFalse(labelled("Only for the second").exists)
        let other = wait("draft")
        other.tap()
        other.enter("Only for the first")
        tap("send")
        XCTAssertTrue(waits { hosts[0].sent == ["Only for the first"] }, "\(hosts[0].sent)")
        XCTAssertEqual(hosts[1].sent.count, 1)
    }

    /// One goes away: its line says so, the other one goes on, and nothing is lost.
    func testOneThatGoesAwayDoesNotStopTheOther() throws {
        try two()
        hosts[1].close(true)
        let line = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'macProblem-'")).firstMatch
        XCTAssertTrue(line.appears(within: 16))
        XCTAssertTrue(labelled("连不上").exists)
        XCTAssertTrue(row("Travel notes").exists, "What was known stays")
        capture("macs-away")
        row("Studio site").tap()
        let editor = wait("draft")
        editor.tap()
        editor.enter("Still here")
        tap("send")
        XCTAssertTrue(waits { hosts[0].sent == ["Still here"] })
        if item("back").exists { tap("back") }
        hosts[1].close(false)
        XCTAssertTrue(line.disappears(within: 40), "It comes back by itself")
    }

    func testANewTaskOnTheOtherMac() throws {
        try two()
        tap("newTask")
        settle()
        // A low screen has a menu instead of the row.
        let isLow = item("onMac").exists
        if !isLow { XCTAssertTrue(wait("onMac-0").isSelected) }
        capture("macs-task")
        let draft = wait("taskDraft")
        draft.tap()
        draft.enter("Sort the photos")
        if isLow {
            tap("onMac")
            app.buttons["Reise MacBook"].firstMatch.tapAtRest()
            settle()
            says("folder", "Reise MacBook")
            capture("macs-task-low")
        } else {
            tap("onMac-1")
            XCTAssertTrue(waits { item("onMac-1").isSelected })
        }
        XCTAssertEqual(item("taskDraft").value as? String, "Sort the photos", "What was written goes along")
        tap("startTask")
        XCTAssertTrue(waits { hosts[1].launches.count == 1 })
        XCTAssertEqual(hosts[1].launches.first?["text"] as? String, "Sort the photos")
        XCTAssertEqual(hosts[1].launches.first?["ref"] as? String, a)
        XCTAssertTrue(hosts[0].launches.isEmpty)
    }

    /// From the settings to the first answer, a name for it, and out again. The first Mac goes on.
    func testAddingNamingAndForgetting() throws {
        rehearse("few")
        settings()
        reach("settingsAdd")
        tap("settingsAdd")
        let field = wait("address")
        field.tapAtRest()
        field.enter("100.88.12.36")
        capture("macs-add")
        tap("addMac")
        XCTAssertTrue(labelled("等 Mac 允许").appears(within: 8))
        capture("macs-asks")
        wait("addDone", 25)
        XCTAssertTrue(labelled("已连接").exists)
        let name = wait("macName")
        name.tap()
        name.enter("Kitchen\n")
        capture("macs-added")
        tap("addDone")
        XCTAssertTrue(app.staticTexts["Backup prüfen"].appears(within: 8) || labelled("Backup prüfen").exists)
        XCTAssertTrue(labelled("在 Kitchen 上").exists)
        capture("macs-both")
        settings()
        reach("settingsMac-1")
        says("settingsMac-1", "Kitchen")
        capture("macs-settings")
        tap("settingsMac-1")
        wait("macLink")
        capture("macs-page")
        tap("macForget")
        wait("forgetConfirm")
        settle()
        XCTAssertTrue(labelled("别的 Mac 不受影响").exists)
        tap("forgetConfirm")
        gone("forgetConfirm")
        wait("inboxTitle")
        XCTAssertTrue(waits { !labelled("Backup prüfen").exists })
        XCTAssertFalse(labelled("在 Kitchen 上").exists, "With one Mac nothing says where it is")
        XCTAssertTrue(labelled("release notes").exists)
    }

    /// The cards of both Macs, answered from one list.
    func testAnswersFromOneList() throws {
        rehearse("few,second")
        let cards = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'card-'"))
        XCTAssertTrue(waits(10) { cards.count == 2 }, "\(cards.count)")
        let approve = app.buttons.matching(NSPredicate(format: "label == '批准'"))
        XCTAssertTrue(approve.element(boundBy: 0).stands())
        approve.element(boundBy: 0).tap()
        XCTAssertTrue(waits(8) { cards.count == 1 })
        XCTAssertTrue(labelled("Backup prüfen").exists, "Only the one that was meant")
    }

    /// Unfolded: the list of both, and a session of the second beside it.
    func testUnfolded() throws {
        try needsHinge()
        try two()
        pose(.wide)
        wait("inboxTitle")
        row("Travel notes").tap()
        XCTAssertTrue(labelled("Written on the second one.").appears(within: 8))
        capture("macs-wide")
        row("Studio site").tap()
        XCTAssertTrue(labelled("Written on the first one.").appears(within: 8))
        let editor = wait("draft")
        editor.tap()
        editor.enter("Wide")
        tap("send")
        XCTAssertTrue(waits { hosts[0].sent == ["Wide"] })
        XCTAssertTrue(hosts[1].sent.isEmpty)
    }
}

import XCTest

/// Somewhere else while Claude works. Only the system can say whether the app goes on there.
final class AwakeUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var board: XCUIApplication { XCUIApplication(bundleIdentifier: "com.apple.springboard") }

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.add(a, title: "Atlas site", state: "working", items: [TalkHost.item("x", "assistant", ["text": "On it."])])
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ more: String...) {
        app.launchArguments = ["--fixture-port", String(host.port), "--awake", "--appearance", "dark"] + more
        app.launch()
        // Asked once for each installation.
        for name in ["允许", "Allow"] where board.buttons[name].waitForExistence(timeout: 3) { board.buttons[name].tap(); break }
        wait("session-\(a)", 12)
    }

    /// Into another app. The home key of the Duo simulator can end in the list of apps, which is not away.
    private func leave() {
        let other = XCUIApplication(bundleIdentifier: "com.apple.Preferences")
        other.launch()
        XCTAssertTrue(other.wait(for: .runningForeground, timeout: 8))
        XCTAssertTrue(waits(6) { app.state != .runningForeground })
    }

    private func waits(_ seconds: TimeInterval, _ isTrue: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end { if isTrue() { return true }; Thread.sleep(forTimeInterval: 0.1) }
        return isTrue()
    }

    func testItGoesOnBehindOtherApps() {
        start()
        item("session-\(a)").tap()
        XCTAssertTrue(labelled("On it.").waitForExistence(timeout: 8))
        XCTAssertEqual(host.visits, 1)
        leave()
        // More than the system gives to everybody.
        Thread.sleep(forTimeInterval: 62)
        XCTAssertLessThan(Date().timeIntervalSince(host.heard), 34, "It still knocks twice a minute")
        XCTAssertEqual(host.visits, 1, "The same line")
        XCTAssertEqual(app.state, .runningBackground, "It runs, it is not only kept in memory")
        host.push(a, [TalkHost.item("y", "assistant", ["text": "Written while nobody looked."])], turn: "working")
        Thread.sleep(forTimeInterval: 1)
        // Without the Mac: what is there now came while the app was away.
        host.close(true)
        app.activate()
        XCTAssertTrue(labelled("Written while nobody looked.").waitForExistence(timeout: 3))
        capture("awake-back")
    }

    func testSomebodyWaitsAndTheNoticeLeadsThere() {
        start()
        leave()
        Thread.sleep(forTimeInterval: 40)
        host.change(a, ["state": "needs_you", "prompt": ["id": "p1", "fp": "f", "kind": "approval", "title": "Bash command", "detail": "git push origin main",
                                                         "options": [["id": "1", "label": "Yes", "role": "accept"], ["id": "2", "label": "No", "role": "reject"]], "freeText": false, "assurance": "checked"]])
        let notice = board.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'Atlas site' AND label CONTAINS 'git push'")).firstMatch
        XCTAssertTrue(notice.waitForExistence(timeout: 12), "No notice")
        capture("awake-notice")
        notice.tap()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 6))
        wait("draft", 6)
        XCTAssertTrue(labelled("Atlas site").exists)
        capture("awake-opened")
    }

    /// Switched off it is as it was: the line ends, and coming back makes a new one.
    func testSwitchedOffItLetsGo() {
        start("-staysAwake", "NO")
        leave()
        Thread.sleep(forTimeInterval: 45)
        XCTAssertGreaterThan(Date().timeIntervalSince(host.heard), 12)
        app.activate()
        XCTAssertTrue(waits(6) { host.visits == 2 }, "\(host.visits)")
    }
}

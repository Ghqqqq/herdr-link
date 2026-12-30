import XCTest

/// The real host, the real worker and a Claude Code that was started without the module.
/// .lab/polish.zsh starts them. HL_PORT, HL_SESSION.
final class PolishUITests: WalkCase {
    private var board: XCUIApplication { XCUIApplication(bundleIdentifier: "com.apple.springboard") }
    private var step = 0

    private func did(_ what: String) { step += 1; print("POLISH", step, what); capture("polish-\(step)") }

    private func say(_ text: String, twice: Bool = false) {
        reachable("draft", 20)
        item("draft").tap()
        item("draft").enter(text)
        reachable("send", 10)
        item("send").tap()
        if twice { settle(0.6); item("send").tap() }
    }

    private func answered(_ answer: String, within seconds: TimeInterval = 90) {
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", answer)).firstMatch.appears(within: seconds), "No \(answer)")
    }

    func testAWindowWithoutALinkAndWhatFollows() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let id = given["HL_SESSION"] else { throw XCTSkip("Only with the real host") }
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--awake", "--snags", "--appearance", "dark", "-notices", "all"]
        app.launch()
        for name in ["允许", "Allow"] where board.buttons[name].appears(within: 3) { board.buttons[name].tap(); break }
        wait("draft", 20)
        say("Remember the word PEARTREE. Reply with exactly one line: PONG-ONE")
        answered("PONG-ONE")
        did("a message by the keys")

        // The Mac says so after half a minute.
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        let entry = app.buttons["换成直接连接"]
        let end = Date().addingTimeInterval(80)
        while Date() < end {
            tap("sessionMore")
            if entry.appears(within: 1.5) { break }
            app.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.35)).tap()
            settle(4)
        }
        XCTAssertTrue(entry.exists, "No entry for the direct link")
        did("the entry")
        entry.tap()
        wait("reopenConfirm")
        settle()
        did("asked")
        item("reopenConfirm").tap()
        XCTAssertTrue(labelled("正在重新打开").appears(within: 4), "No word about it")
        did("on its way")
        XCTAssertTrue(labelled("现在是直接连接").appears(within: 60), "It doesn't come back")
        did("back")
        say("Which word did I ask you to remember? Reply with exactly one line: WORD, a colon and the word")
        answered("WORD: PEARTREE")
        did("remembers")

        // Right after /clear, without waiting for the new page.
        say("/clear", twice: true)
        say("Reply with exactly one line: PONG-CLEAR")
        did("right after /clear")
        answered("PONG-CLEAR")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'PONG-ONE'")).firstMatch.exists, "Still the old conversation")
        XCTAssertFalse(labelled("放回输入框").exists, "It had to be sent again")
        did("in the new conversation")

        // A question while the app is away.
        say("Run exactly this shell command first and wait for it: python3 -c 'import time; time.sleep(15)'. Then call your question tool exactly once: ask 先做哪一件？ with the two options 归档旧数据 and 调整告警, short descriptions. Then reply with one line that begins with GOT and names my answer.")
        settle(2)
        let other = XCUIApplication(bundleIdentifier: "com.apple.Preferences")
        other.launch()
        let question = board.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS '先做哪一件' AND label CONTAINS '调整告警'")).firstMatch
        XCTAssertTrue(question.appears(within: 90), "No notice")
        question.press(forDuration: 1.4)
        let choice = board.buttons.matching(NSPredicate(format: "label BEGINSWITH '调整告警'")).firstMatch
        XCTAssertTrue(choice.appears(within: 6), "No buttons")
        settle(1)
        did("the notice")
        choice.tap()
        let done = board.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'GOT'")).firstMatch
        XCTAssertTrue(done.appears(within: 60), "No notice of the end")
        XCTAssertNotEqual(app.state, .runningForeground)
        did("the end")
        app.activate()
        answered("GOT", within: 10)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'GOT' AND label CONTAINS '调整告警'")).firstMatch.exists, "Another answer")
        did("answered")
        settle(8)
    }
}

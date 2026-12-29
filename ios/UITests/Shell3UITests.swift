import XCTest

/// What only a real keyboard, a real fold and the real app switcher can show.
final class Shell3UITests: WalkCase {
    /// Editing at the left, the terminal at the right, then the Duo is folded.
    func testAFoldTakesTheKeyboardFromTheHiddenColumn() throws {
        try needsHinge()
        launch("--screen", "terminal", "--session", "term_done", latency: 100)
        // Above a drawer the editor would stay in sight.
        tap("terminalHandle")
        gone("terminalHandle")
        pose(.wide)
        tap("draft")
        item("draft").enter("kept")
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        capture("fold-before")
        pose(.outer)
        XCTAssertTrue(app.keyboards.firstMatch.disappears(within: 3), "Nobody sees the editor any more")
        capture("fold-after")
        tap("terminalBack")
        XCTAssertEqual(wait("draft").value as? String, "kept")
        // The column that stays keeps it.
        pose(.wide)
        tap("draft")
        item("draft").enter("!")
        pose(.outer)
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        app.enter("?")
        // A tap may put the cursor before the word.
        XCTAssertEqual((item("draft").value as? String)?.sorted(), "kept!?".sorted())
    }

    func testTheAppSwitcherShowsNothingOfAShareSheet() {
        launch("--screen", "session", "--session", "term_done", latency: 100)
        wait("draft")
        let answer = labelled("减少重复读取")
        XCTAssertTrue(answer.appears(within: 6))
        answer.press(forDuration: 1.1)
        let share = app.buttons["分享"]
        XCTAssertTrue(share.appears(within: 3))
        share.tap()
        settle(2)
        capture("share-open")
        toAppSwitcher("switcher-share")
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 5))
        gone("privacyCover")
        capture("share-returned")
    }

    func testTheAppSwitcherShowsNothingOfTheKeyboard() {
        launch("--screen", "session", "--session", "term_done", latency: 100)
        tap("draft")
        item("draft").enter("private words")
        toAppSwitcher("switcher-keyboard")
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 5))
        gone("privacyCover")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        capture("switcher-returned")
    }

    /// Candidates of an unfinished word are part of the keyboard, not of the app.
    func testTheAppSwitcherWithPinyinInProgress() throws {
        launch("--screen", "session", "--session", "term_done", latency: 100)
        tap("draft")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4))
        for _ in 0..<4 {
            for key in ["m", "i"] { app.keyboards.keys[key].firstMatch.tap() }
            settle(0.4)
            if !item("send").isEnabled { break }
            app.keyboards.buttons.matching(NSPredicate(format: "identifier == 'Next keyboard'")).firstMatch.tap()
            settle(0.4)
        }
        if item("send").isEnabled { throw XCTSkip("This simulator has no Pinyin keyboard") }
        capture("pinyin-before")
        toAppSwitcher("pinyin-switcher")
    }

    /// The cover never takes the keyboard from the editor.
    func testTypingGoesOnAfterAShortBreak() {
        launch("--screen", "session", "--session", "term_done", latency: 100)
        tap("draft")
        item("draft").enter("private words")
        XCUIDevice.shared.press(.home)
        settle(1.5)
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 5))
        gone("privacyCover")
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 3))
        settle(1)
        app.enter("!")
        XCTAssertEqual(item("draft").value as? String, "private words!")
    }

    private func toAppSwitcher(_ name: String) {
        let board = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let bottom = board.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.998))
        // Straight from the app: it is only inactive then.
        bottom.press(forDuration: 0.05, thenDragTo: board.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.55)), withVelocity: .slow, thenHoldForDuration: 0.8)
        settle(1)
        capture(name + "-inactive")
        XCUIDevice.shared.press(.home)
        settle(1.5)
        bottom.press(forDuration: 0.05, thenDragTo: board.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.55)), withVelocity: .slow, thenHoldForDuration: 0.8)
        settle(1)
        capture(name + "-background")
    }
}

import XCTest

/// Fold, unfold, leave and return in every state that a user can be in.
final class ShellUITests: WalkCase {
    // MARK: Fold

    func testFoldWithAPanelAndItsText() throws {
        try needsHinge()
        launch()
        tap("newTask")
        let draft = wait("taskDraft")
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 3))
        draft.enter("one")
        for (pose, word) in [(Pose.wide, " two"), (.tall, " three"), (.wide, " four"), (.outer, " five")] {
            self.pose(pose)
            XCTAssertTrue(app.keyboards.firstMatch.exists, "The keyboard left in \(pose)")
            draft.enter(word)
            capture("fold-panel-\(pose)")
        }
        XCTAssertEqual(draft.value as? String, "one two three four five")
        XCTAssertTrue(item("startTask").isHittable)
        tap("panelDone")
        gone("taskDraft")
    }

    func testFoldWithPinyinInProgress() throws {
        try needsHinge()
        launch("--screen", "session", "--session", "term_done", latency: 100)
        let draft = wait("draft")
        draft.tap()
        try switchToPinyin()
        for key in ["n", "i"] { app.keyboards.keys[key].firstMatch.tap() }
        settle(0.4)
        XCTAssertFalse(item("send").isEnabled, "Unfinished Pinyin must not be sent")
        for pose in [Pose.wide, .tall, .outer] {
            self.pose(pose)
            XCTAssertFalse(item("send").isEnabled, "The composition ended in \(pose)")
            capture("fold-pinyin-\(pose)")
        }
        app.keyboards.keys["h"].firstMatch.tap()
        app.keyboards.keys["a"].firstMatch.tap()
        app.keyboards.keys["o"].firstMatch.tap()
        let word = app.descendants(matching: .any).matching(NSPredicate(format: "label == '你好'")).firstMatch
        XCTAssertTrue(word.waitForExistence(timeout: 3), "No candidates")
        word.tap()
        settle(0.4)
        XCTAssertEqual(draft.value as? String, "你好")
        XCTAssertTrue(item("send").isEnabled)
    }

    private func switchToPinyin() throws {
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 4))
        for _ in 0..<4 {
            app.keyboards.keys["n"].firstMatch.tap()
            settle(0.3)
            let composing = !item("send").isEnabled
            app.keyboards.keys.matching(NSPredicate(format: "identifier == 'delete'")).firstMatch.tap()
            settle(0.2)
            if composing { return }
            app.keyboards.buttons.matching(NSPredicate(format: "identifier == 'Next keyboard'")).firstMatch.tap()
            settle(0.4)
        }
        throw XCTSkip("This simulator has no Pinyin keyboard")
    }

    func testFoldWithTheTerminalOpen() throws {
        try needsHinge()
        launch("--screen", "terminal", latency: 100)
        wait("terminalReady", 12)
        tap("terminalKeyboard")
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 3))
        app.enter("l")
        for pose in [Pose.wide, .tall, .outer] {
            self.pose(pose)
            XCTAssertTrue(app.keyboards.firstMatch.exists, "The keyboard left in \(pose)")
            XCTAssertTrue(wait("terminalReady").exists)
            app.enter("s")
            capture("fold-terminal-\(pose)")
        }
        tap("key-enter")
        XCTAssertTrue(labelled("lsss").waitForExistence(timeout: 3), "Something typed was lost")
        tap("cancelExecution")
    }

    func testFoldWithAMenuAndWithTheCrewOpen() throws {
        try needsHinge()
        launch("--screen", "session", "--session", "term_crew", latency: 100)
        tap("sessionMore")
        XCTAssertTrue(app.buttons["重命名"].firstMatch.waitForExistence(timeout: 3))
        pose(.wide)
        capture("fold-menu-wide")
        // The system may close the menu. The app must react either way.
        if app.buttons["重命名"].firstMatch.exists { app.coordinate(withNormalizedOffset: CGVector(dx: 0.25, dy: 0.9)).tap() }
        settle(0.5)
        tap("crewBar")
        wait("worker-scope")
        for pose in [Pose.tall, .outer, .wide] {
            self.pose(pose)
            // It scrolls where there is little room.
            reachable("worker-index")
            capture("fold-crew-\(pose)")
        }
        tap("worker-index")
        pose(.outer)
        XCTAssertTrue(wait("panelDone").isHittable)
        capture("fold-worker-outer")
        tap("panelDone")
    }

    // MARK: A session that opened by itself

    func testAutomaticSessionIsNotReadUntilTouched() throws {
        try needsHinge()
        pose(.wide)
        launch(latency: 100)
        wait("approve-term_p1")
        settle()
        pose(.outer)
        reachable("newTask")
        XCTAssertFalse(item("back").exists, "Folding must show the inbox again")
        pose(.wide)
        wait("approve-term_p1")
        item("sessionTitle").tap()
        pose(.outer)
        reachable("back")
        XCTAssertTrue(item("approve-term_p1").exists, "A touched session stays")
    }

    // MARK: Accessibility

    /// Writes the order of VoiceOver for every screen into the log of the app.
    func testReadingOrder() throws {
        guard ProcessInfo.processInfo.environment["HL_ORDER"] != nil else { throw XCTSkip("Only for reading") }
        for screen in ["inbox", "session", "crew", "terminal", "newtask", "settings"] {
            launch("--screen", screen, "--reading-order", latency: 50)
            NSLog("ORDER screen %@", screen)
            _ = app.staticTexts.count
            settle(5)
        }
    }

    // MARK: Leave and return

    func testLeaveAndReturn() {
        launch("--screen", "session", "--session", "term_done", latency: 300)
        let draft = wait("draft")
        draft.tap()
        draft.enter("kept")
        XCUIDevice.shared.press(.home)
        settle(2)
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 5))
        XCTAssertTrue(item("draft").isHittable)
        XCTAssertEqual(draft.value as? String, "kept")
        XCTAssertFalse(item("privacyCover").exists)
        // Longer than the grace period: the connection is new, the screen is not.
        XCUIDevice.shared.press(.home)
        settle(6)
        app.activate()
        XCTAssertEqual(wait("draft", 1).value as? String, "kept")
        capture("returned")
    }

    /// The system ends the app in the background. The next start shows the same
    /// session from the cache. Needs mac/qa/simhost.zsh, HL_PORT. Only reads.
    func testRestoreAfterTheAppWasEnded() throws {
        guard let port = ProcessInfo.processInfo.environment["HL_PORT"] else { throw XCTSkip("Needs the test host") }
        app.launchArguments = ["--fixture-port", port]
        app.launch()
        let row = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'session-' AND label CONTAINS 'Claude'")).firstMatch
        let any = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'session-term_'")).firstMatch
        XCTAssertTrue(any.waitForExistence(timeout: 15))
        (row.exists ? row : any).tap()
        reachable("back")
        let title = item("sessionTitle").label
        settle(3)
        XCUIDevice.shared.press(.home)
        settle(2)
        app.terminate()
        app.launch()
        XCTAssertTrue(item("sessionTitle").waitForExistence(timeout: 2))
        XCTAssertTrue(item("back").isHittable, "The inbox came first")
        XCTAssertEqual(item("sessionTitle").label.prefix(6), title.prefix(6))
        capture("restored")
        tap("back")
        reachable("newTask")
    }

    // MARK: iPad

    /// Three columns on a wide window, one in a narrow one, and the draft stays.
    func testPadWindows() throws {
        guard UIDevice.current.userInterfaceIdiom == .pad else { throw XCTSkip("iPad only") }
        launch("--screen", "session", "--session", "term_done", latency: 100)
        // The system remembers the size of the last run.
        pull(to: CGVector(dx: 1, dy: 1))
        defer { pull(to: CGVector(dx: 1, dy: 1)) }
        let draft = wait("draft")
        draft.tap()
        draft.enter("pad")
        capture("pad-portrait")
        XCUIDevice.shared.orientation = .landscapeLeft
        settle(1.5)
        XCTAssertEqual(draft.value as? String, "pad")
        XCTAssertTrue(item("newTask").exists)
        tap("dismissKeyboard")
        tap("openTerminal")
        wait("terminalReady", 12)
        settle()
        XCTAssertTrue(item("newTask").isHittable, "The inbox stays beside two other columns")
        XCTAssertTrue(item("draft").isHittable)
        capture("pad-three")
        tap("terminalBack")
        // As narrow as a phone.
        pull(to: CGVector(dx: 0.36, dy: 0.95))
        XCTAssertLessThan(app.windows.firstMatch.frame.width, 720)
        XCTAssertGreaterThan(wait("back").frame.minY, app.windows.firstMatch.frame.minY + 30, "The buttons of the window need their place")
        capture("pad-narrow")
        XCTAssertEqual(draft.value as? String, "pad")
    }

    /// Drags the lower right corner of the window to a place on the screen.
    private func pull(to place: CGVector) {
        let screen = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let window = app.windows.firstMatch
        let corner = window.coordinate(withNormalizedOffset: CGVector(dx: 1, dy: 1)).withOffset(CGVector(dx: -4, dy: -4))
        corner.press(forDuration: 0.4, thenDragTo: screen.coordinate(withNormalizedOffset: place), withVelocity: .slow, thenHoldForDuration: 0.3)
        settle(1.2)
    }

    func testAppSwitcherShowsTheCover() {
        launch("--screen", "session", "--session", "term_done", latency: 100)
        wait("draft")
        let board = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        XCUIDevice.shared.press(.home)
        settle(1.5)
        let bottom = board.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.998))
        bottom.press(forDuration: 0.05, thenDragTo: board.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.55)), withVelocity: .slow, thenHoldForDuration: 0.8)
        settle(1)
        capture("app-switcher")
    }
}

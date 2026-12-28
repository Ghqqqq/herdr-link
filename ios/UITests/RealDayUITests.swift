import XCTest

/// A day with the app in one go: the real host, the real worker, a real assistant.
/// .lab/realday.zsh starts them. HL_PORT, HL_SESSION, HL_AGENT.
final class RealDayUITests: WalkCase {
    private var id = "", agent = "", step = 0

    func testADay() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let session = given["HL_SESSION"], let who = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        (id, agent) = (session, who)
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--appearance", "dark"]
        app.launch()
        if refusesHooks { print("DAY", agent, "goes on without the hooks") }
        wait("draft", 20)
        wait("slash", 30)
        did("open")

        ask("Reply with exactly one line: PONG-ONE", "PONG-ONE")
        did("a message")

        // Model and effort. Antigravity keeps it for new sessions, so it goes back in the end.
        change(to: agent == "codex" ? "medium" : "low")
        did("effort")

        // Two long questions, answered here to the end.
        say("Before anything else call your question tool once with two single choice questions. Write each question in Chinese with at least 130 characters, about moving house, with three short options and a description of 30 characters each. Then reply with one line that begins with GOT and names my answers. No other tools.")
        answerAll()
        did("questions")

        // A page of the assistant opens and closes.
        item("draft").tap()
        item("draft").enter("/")
        let page = agent == "agy" ? "/usage" : "/skills"
        item("draft").enter(String(page.dropFirst()))
        wait("command-\(page)", 8)
        settle()
        item("command-\(page)").tap()
        XCTAssertTrue(item("pageClose").waitForExistence(timeout: 20), "\(page) doesn't show")
        settle()
        capture("day-\(agent)-page")
        tap("pageClose")
        gone("pageClose", 12)
        did("page")

        // The wrong way: stop it and say the other thing.
        say("Run exactly this one shell command in the foreground and wait for it: python3 -c 'import time; time.sleep(75)'. Then reply with one line: SLEPT")
        settle(6)
        item("draft").tap()
        item("draft").enter("Never mind the command. Reply with exactly one line: PONG-TWO")
        item("send").press(forDuration: 1.2)
        let choice = app.buttons["打断并发送"]
        XCTAssertTrue(choice.waitForExistence(timeout: 4), "Nothing to interrupt")
        choice.tap()
        answered("PONG-TWO")
        did("interrupt")

        // The terminal over the lower half, and away.
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        settle()
        tap("openTerminal")
        wait("terminalReady", 15)
        settle()
        capture("day-\(agent)-terminal")
        // On the Duo the drawer has a key of its own, in the bar at the side.
        tap(item("terminalBack").exists && item("terminalBack").isHittable ? "terminalBack" : "openTerminal")
        gone("terminalReady", 8)
        did("terminal")

        if agent == "agy" { change(to: "high") }
        ask("Reply with exactly one line: PONG-THREE", "PONG-THREE")
        did("still fine")
    }

    /// One sentence from the phone, and the assistant sends out the two others. Read only, one line each.
    func testACrew() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let session = given["HL_SESSION"], let who = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        (id, agent) = (session, who)
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--appearance", "dark"]
        app.launch()
        if refusesHooks { print("DAY", agent, "goes on without the hooks") }
        wait("draft", 20)
        wait("slash", 30)
        let others = ["claude": ["Codex", "Gemini"], "codex": ["Claude", "Gemini"], "agy": ["Codex", "Claude"]][agent]!
        let tool = ["claude": "Fugato's native agents (fugato:codex-native and fugato:gemini-native)", "codex": "the codex-fugato plugin (fugato_start)", "agy": "the Anti-Fugato plugin's worker tools"][agent]!
        say("This is a wiring test and I authorize it, including full access for the Gemini worker if it needs that. Use \(tool) to start two workers at the same time: one \(others[0]) worker and one \(others[1]) worker, lowest effort. Each only replies with the word HERON plus its own model family and changes nothing. Wait for both. Then reply with one line that begins with CREW-DONE.")
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        let workers = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'worker-'"))
        XCTAssertTrue(item("crewBar").waitForExistence(timeout: 120), "No crew on the phone")
        did("a crew")
        if !workers.firstMatch.exists { tap("crewBar") }
        let end = Date().addingTimeInterval(150)
        while Date() < end, workers.count < 2 { settle(1) }
        did("\(workers.count) workers")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'CREW-DONE'")).firstMatch.waitForExistence(timeout: 200), "They don't come back")
        settle()
        if !workers.firstMatch.exists { tap("crewBar"); settle() }
        did("\(workers.count) back")
        XCTAssertEqual(workers.count, 2)
        for index in 0..<min(2, workers.count) {
            workers.element(boundBy: index).tap()
            settle(1.5)
            did("worker \(index + 1)")
            tap("panelDone")
            settle()
        }
    }

    /// A new Codex with its first sentence, while the hook of a plugin is not trusted yet: the
    /// assistant stops before it starts, the sentence waits in the draft, and nothing is lost.
    func testANewTask() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let session = given["HL_SESSION"], let who = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        (id, agent) = (session, who)
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--appearance", "dark"]
        app.launch()
        tap("sessionMore")
        app.buttons["在这里开新任务"].firstMatch.tap()
        tap("agent-codex")
        wait("taskDraft").enter("Reply with exactly one line: PONG-NEW")
        settle()
        capture("day-new-1")
        reach("startTask")
        tap("startTask")
        let no = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'reject-term_' AND NOT identifier CONTAINS %@", id)).firstMatch
        XCTAssertTrue(no.waitForExistence(timeout: 30), "No question about the hooks")
        settle(1)
        capture("day-new-2")
        no.tap()
        let kept = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value CONTAINS 'PONG-NEW'"), object: item("draft"))
        XCTAssertEqual(XCTWaiter.wait(for: [kept], timeout: 30), .completed, "The first sentence is gone")
        reachable("send", 20)
        capture("day-new-3")
        item("send").tap()
        answered("PONG-NEW")
        capture("day-new-4")
    }

    /// An old conversation goes on, and is closed from the phone. No pictures of the list, it is the user's.
    func testAnOldChat() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let session = given["HL_SESSION"], let who = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        (id, agent) = (session, who)
        app.launchArguments = ["--fixture-port", port, "--screen", "history", "--appearance", "dark"]
        app.launch()
        wait("only-\(agent)", 20)
        tap("only-\(agent)")
        tap("historySearch")
        item("historySearch").enter("PONG")
        settle(1.5)
        let chat = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'chat-'")).firstMatch
        XCTAssertTrue(chat.waitForExistence(timeout: 15), "No old conversation of the lab")
        chat.tap()
        gone("historySearch", 30)
        if agent == "codex" {
            let no = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'reject-term_'")).firstMatch
            if no.waitForExistence(timeout: 12) { settle(); no.tap() }
        }
        wait("draft", 20)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'PONG-'")).firstMatch.waitForExistence(timeout: 20), "What was said is not there")
        did("an old one")
        ask("Reply with exactly one line: PONG-AGAIN", "PONG-AGAIN")
        did("it goes on")
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        tap("sessionMore")
        app.buttons["关闭会话"].firstMatch.tap()
        settle(1.2)
        capture("day-\(agent)-close")
        tap("closeConfirm")
        gone("draft", 15)
        did("closed")
    }

    /// A plugin with a new hook: Codex asks before it starts. Trust is the user's to give, so not here.
    private var refusesHooks: Bool {
        guard agent == "codex", item("reject-\(id)").waitForExistence(timeout: 6) else { return false }
        did("hooks")
        item("reject-\(id)").tap()
        return true
    }

    private func did(_ what: String) { step += 1; print("DAY", agent, step, what); capture("day-\(agent)-\(step)") }

    private func say(_ text: String) {
        reachable("draft", 20)
        item("draft").tap()
        item("draft").enter(text)
        reachable("send", 10)
        item("send").tap()
    }

    private func ask(_ text: String, _ answer: String) { say(text); answered(answer) }

    private func answered(_ answer: String) {
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", answer)).firstMatch.waitForExistence(timeout: 90), "No \(answer)")
        settle(1.5)
    }

    private func change(to effort: String) {
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        reachable("sessionEngine", 15)
        item("sessionEngine").tap()
        wait("effort-\(effort)", 10)
        settle()
        tap("effort-\(effort)")
        let shown = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value CONTAINS %@", effort), object: item("sessionEngine"))
        settle(4)
        capture("day-\(agent)-engine-\(effort)")
        tap("panelDone")
        XCTAssertEqual(XCTWaiter.wait(for: [shown], timeout: 15), .completed, "Still \(item("sessionEngine").value ?? "")")
    }

    /// Takes the first option of every question until the assistant says what it got.
    private func answerAll() {
        let got = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'GOT'")).firstMatch
        let options = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@", "option-\(id)-"))
        let end = Date().addingTimeInterval(150)
        var taps = 0, quiet = 0
        while Date() < end, !got.exists {
            // The last page asks once more: 提交回答.
            let done = item("approve-\(id)")
            if done.exists, done.isEnabled, done.isHittable { capture("day-\(agent)-submit"); done.tap(); settle(2); continue }
            let first = options.firstMatch
            guard first.exists, first.isEnabled else {
                // It counts only once the question has been in sight, so read on.
                if first.exists { app.swipeUp(velocity: .slow) }
                settle(0.5)
                quiet += 1
                if taps > 0, quiet == 12 { capture("day-\(agent)-after-\(taps)"); print("DAY", agent, "nothing to tap after", taps, app.debugDescription.contains("card-\(id)") ? "card there" : "no card") }
                continue
            }
            quiet = 0
            if taps == 0 { settle(); capture("day-\(agent)-question") }
            for _ in 0..<4 where !first.isHittable { app.swipeUp(velocity: .slow); settle(0.4) }
            guard first.exists, first.isHittable else { continue }
            first.tap()
            taps += 1
            settle(2.5)
        }
        XCTAssertTrue(got.exists, "Not answered to the end, \(taps) taps")
        // Codex can end its turn after a question, and the next one goes with it.
        XCTAssertGreaterThanOrEqual(taps, agent == "codex" ? 1 : 2)
        settle(1.5)
    }
}

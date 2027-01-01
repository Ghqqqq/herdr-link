import XCTest

/// Reading, writing and workers in one session, against `TalkHost`.
final class TalkUITests: XCTestCase {
    private let app = XCUIApplication()
    private var host: TalkHost!
    /// Drafts and unsent messages are kept on the phone, so every test has its own session.
    private let session = "t-" + UUID().uuidString.prefix(8)

    override func setUpWithError() throws {
        continueAfterFailure = false
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
        host = try TalkHost()
    }

    override func tearDownWithError() throws {
        app.terminate()
        host.stop()
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
    }

    // MARK: Helpers

    private func fold(open: Bool) {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { XCUIDevice.shared.hinge?.angle = open ? .pi : 0 }
        #endif
    }

    private var hasHinge: Bool {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { return XCUIDevice.shared.hinge != nil }
        #endif
        return false
    }

    private func open(_ session: String, _ more: String...) {
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", session, "--appearance", "dark"] + more
        app.launch()
        wait("draft", 10)
    }

    private func item(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }
    private func saying(_ part: String) -> XCUIElement { app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", part)).firstMatch }

    @discardableResult
    private func wait(_ id: String, _ seconds: TimeInterval = 5, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let element = item(id)
        XCTAssertTrue(element.appears(within: seconds), "\(id) is missing", file: file, line: line)
        return element
    }

    private func see(_ part: String, _ seconds: TimeInterval = 5, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(saying(part).appears(within: seconds), "No “\(part)”", file: file, line: line)
    }

    /// The value of the editor arrives a moment after the keys.
    private func draft(_ text: String, _ seconds: TimeInterval = 3, file: StaticString = #filePath, line: UInt = #line) {
        let rule = text.isEmpty ? NSPredicate(format: "value == nil OR value == ''") : NSPredicate(format: "value == %@", text)
        XCTAssertTrue(item("draft").matches(rule, within: seconds), "The draft is “\(item("draft").value ?? "")”", file: file, line: line)
    }

    private func write(_ text: String) {
        let draft = wait("draft")
        draft.tap()
        draft.enter(text)
    }

    private func send(_ text: String) { write(text); wait("send").tap() }

    /// Thirty questions with tools, changes and answers.
    private func long(_ count: Int = 30) -> [TalkHost.Message] {
        (1...count).flatMap { n -> [TalkHost.Message] in
            [TalkHost.item("u\(n)", "user", ["text": "Question \(n)"]),
             TalkHost.item("r\(n)", "tool", ["tool": "read", "label": "读取 Cache\(n).swift", "sub": "/Users/anna/work/Cache\(n).swift", "state": "ok"]),
             TalkHost.item("c\(n)", "tool", ["tool": "run", "label": "Run test \(n)", "sub": "swift test --filter T\(n)", "state": "ok", "more": true]),
             TalkHost.item("e\(n)", "edit", ["label": "Cache\(n).swift", "files": [["path": "/Users/anna/work/Cache\(n).swift", "add": 2, "del": 1, "op": "update"]], "state": "ok", "more": true]),
             TalkHost.item("a\(n)", "assistant", ["text": "Answer \(n)\n\n" + String(repeating: "The cache keeps the newest pages on disk. ", count: 6) + "\n\n```swift\nlet page = \(n)\n```"])]
        }
    }

    // MARK: Reading

    func testNewItemsDoNotMoveThePage() {
        host.add(session, title: "Reading", state: "working", items: long())
        open(session)
        see("Answer 30")
        for _ in 0..<5 {
            if saying("Answer 27").exists && saying("Answer 27").isHittable { break }
            app.swipeDown(velocity: .slow)
        }
        let mark = saying("Answer 27")
        XCTAssertTrue(mark.isHittable)
        Thread.sleep(forTimeInterval: 1)
        let place = mark.frame.minY
        for n in 1...3 { host.push(session, [TalkHost.item("n\(n)", "assistant", ["text": "News \(n)"])], turn: "working") }
        let latest = wait("latest")
        XCTAssertTrue(saying("3 条新内容").appears(within: 4), latest.label)
        XCTAssertEqual(mark.frame.minY, place, accuracy: 1)
        latest.tap()
        XCTAssertTrue(latest.disappears(within: 4))
        XCTAssertTrue(saying("News 3").isHittable)
        // At the end the page follows.
        host.push(session, [TalkHost.item("n4", "assistant", ["text": "News 4 " + String(repeating: "and more ", count: 60)])], turn: "working")
        see("News 4")
        Thread.sleep(forTimeInterval: 0.8)
        XCTAssertFalse(item("latest").exists)
    }

    /// Slowly up to this text, and its place there.
    private func read(_ text: String) -> CGFloat {
        for _ in 0..<9 {
            if saying(text).exists && saying(text).isHittable { break }
            app.swipeDown(velocity: .slow)
        }
        XCTAssertTrue(saying(text).isHittable)
        Thread.sleep(forTimeInterval: 1)
        return saying(text).frame.minY
    }

    private func row(_ id: String) -> XCUIElement { wait("session-" + id, 6) }

    private func row(_ id: String, says part: String, file: StaticString = #filePath, line: UInt = #line) {
        let rule = NSPredicate(format: "label CONTAINS %@", part)
        XCTAssertTrue(row(id).matches(rule, within: 4), "“\(row(id).label)” without “\(part)”", file: file, line: line)
    }

    /// UX01. Another conversation, and back: the same words. A result further down stays new until somebody has seen it.
    func testThePlaceToReadIsKept() {
        let other = session + "-b"
        host.resumes = true
        host.add(session, title: "Reading", state: "working", items: long())
        host.add(other, title: "Other", state: "working", items: [TalkHost.item("1", "user", ["text": "Hello"]), TalkHost.item("2", "assistant", ["text": "The second conversation."])])
        open(session)
        see("Answer 30")
        let place = read("Answer 27")
        item("back").tap()
        row(other).tap()
        see("The second conversation.")
        item("back").tap()
        row(session).tap()
        XCTAssertTrue(saying("Answer 27").appears(within: 4))
        XCTAssertEqual(saying("Answer 27").frame.minY, place, accuracy: 2)
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(saying("Answer 27").frame.minY, place, accuracy: 2, "Also after more was laid out above")
        host.finish(session, TalkHost.item("n1", "assistant", ["text": "The result"]))
        XCTAssertTrue(saying("1 条新内容").appears(within: 4))
        host.change(other, ["lastItem": "3"])
        item("back").tap()
        row(session, says: "新结果")
        row(other, says: "进行中")
        row(session).tap()
        XCTAssertTrue(saying("1 条新内容").appears(within: 4), "It says how much has come since")
        XCTAssertEqual(saying("Answer 27").frame.minY, place, accuracy: 2)
        item("latest").tap()
        XCTAssertTrue(item("latest").disappears(within: 4))
        XCTAssertTrue(saying("The result").isHittable)
        item("back").tap()
        row(session, says: "已完成")
        row(other).tap()
        see("The second conversation.")
        item("back").tap()
        row(session).tap()
        XCTAssertTrue(saying("The result").appears(within: 4))
        XCTAssertFalse(item("latest").waitForExistence(timeout: 1), "It was left at the newest message")
    }

    func testBackAndReopenShowsWhatWasSaidWhileAway() {
        host.resumes = true
        host.add(session, title: "Reading", state: "working", items: long())
        open(session)
        see("Answer 30")
        _ = read("Answer 27")
        wait("latest")
        item("back").tap()
        _ = row(session)
        host.finish(session, TalkHost.item("result", "assistant", ["text": "The new answer while away"]))
        row(session, says: "新结果")
        row(session).tap()
        let answer = saying("The new answer while away")
        XCTAssertTrue(eventually(5) { answer.exists && answer.isHittable && !item("latest").exists })
        host.push(session, [TalkHost.item("next", "assistant", ["text": "Following again"])])
        let next = saying("Following again")
        XCTAssertTrue(eventually(5) { next.exists && next.isHittable })
    }

    /// UX01. A page that a link opens lies over the words, and gives them back.
    func testAPageGivesThePlaceBack() {
        var items = long()
        items[26 * 5 + 4]["text"] = "Answer 27 stands at [the page](http://127.0.0.1:9/a)."
        host.add(session, title: "Reading", state: "working", items: items)
        open(session)
        see("Answer 30")
        let place = read("Answer 27")
        let link = app.links["the page"].firstMatch
        if link.exists { link.tap() } else { saying("Answer 27").coordinate(withNormalizedOffset: CGVector(dx: 0.55, dy: 0.5)).tap() }
        wait("pageClose", 8)
        host.finish(session, TalkHost.item("n1", "assistant", ["text": "The result"]))
        Thread.sleep(forTimeInterval: 1)
        item("pageClose").tap()
        XCTAssertTrue(saying("1 条新内容").appears(within: 4))
        XCTAssertEqual(saying("Answer 27").frame.minY, place, accuracy: 2)
        item("back").tap()
        row(session, says: "新结果")
    }

    /// UX01. Beside the list: what comes below a panel is new until the panel has gone.
    func testAResultBelowAPanelStaysNew() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        fold(open: true)
        host.add(session, title: "Reading", state: "working", items: [TalkHost.item("1", "user", ["text": "Hello"]), TalkHost.item("2", "assistant", ["text": "A sentence."])])
        open(session)
        saying("A sentence").press(forDuration: 1.1)
        app.buttons["选择文字"].firstMatch.tapAtRest()
        wait("readerText")
        host.finish(session, TalkHost.item("n1", "assistant", ["text": "The result"]))
        row(session, says: "新结果")
        item("panelDone").tapAtRest()
        row(session, says: "已完成")
        XCTAssertTrue(saying("The result").isHittable)
    }

    /// Unfolding makes every line shorter or longer. What was at the top stays there.
    func testAFoldKeepsTheWords() throws {
        guard hasHinge else { throw XCTSkip("Needs the Duo simulator") }
        host.add(session, title: "Reading", items: (1...30).flatMap { n in
            [TalkHost.item("u\(n)", "user", ["text": "Question \(n)"]),
             TalkHost.item("a\(n)", "assistant", ["text": "Answer \(n). " + String(repeating: "The cache was read twice, and every search went through the whole index first. ", count: 6)])]
        })
        open(session)
        let place = read("Answer 22.")
        let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.5))
        start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 150 - place)), withVelocity: .slow, thenHoldForDuration: 0.3)
        Thread.sleep(forTimeInterval: 0.6)
        let before = saying("Answer 22.").frame.minY
        XCTAssertLessThan(before, 260)
        fold(open: true)
        XCUIDevice.shared.orientation = .landscapeRight
        Thread.sleep(forTimeInterval: 2)
        XCTAssertTrue(saying("Answer 22.").isHittable)
        // The header is higher there.
        XCTAssertEqual(saying("Answer 22.").frame.minY, before, accuracy: 120)
        fold(open: false)
        XCUIDevice.shared.orientation = .portrait
        Thread.sleep(forTimeInterval: 2)
        XCTAssertEqual(saying("Answer 22.").frame.minY, before, accuracy: 30)
    }

    /// UX07. It says so, and one tap asks once more.
    func testOlderMessagesThatDoNotCome() {
        host.add(session, title: "Reading", items: long())
        host.losesPages = true
        open(session)
        see("Answer 30")
        for _ in 0..<30 {
            if item("olderRetry").exists { break }
            app.swipeDown(velocity: .fast)
        }
        let retry = wait("olderRetry", 16)
        XCTAssertEqual(retry.label, "没能取到更早的内容，点一下重试")
        for _ in 0..<4 {
            if retry.isHittable { break }
            app.swipeDown(velocity: .fast)
        }
        XCTAssertGreaterThan(retry.frame.height, 43.9)
        let asked = host.pageAsks
        host.losesPages = false
        retry.tap()
        XCTAssertTrue(retry.disappears(within: 4))
        XCTAssertEqual(host.pageAsks, asked + 1)
        let older = saying("Question 17")
        for _ in 0..<6 {
            if older.exists && older.isHittable { break }
            app.swipeDown(velocity: .slow)
        }
        XCTAssertTrue(older.isHittable)
    }

    /// A message that has gone behind the header must not lie in front of its keys. And
    /// when the header grows, what is being read stays where it is.
    func testTheHeaderAndTheMessagesBehindIt() {
        host.add(session, title: "Cache", items: (1...14).flatMap { n in
            [TalkHost.item("u\(n)", "user", ["text": "Question \(n)"]),
             TalkHost.item("a\(n)", "assistant", ["text": "Answer \(n). The cache was read twice. Every search went through the whole index first, and then once more through the part in memory. It is read once now."])]
        })
        open(session)
        Thread.sleep(forTimeInterval: 1)
        for step in 0..<7 {
            for key in ["back", "sessionTitle", "openTerminal", "sessionMore"] { XCTAssertTrue(item(key).isHittable, "\(key) in step \(step)") }
            let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.5))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 40)), withVelocity: .slow, thenHoldForDuration: 0.2)
            Thread.sleep(forTimeInterval: 0.4)
        }
        let row = saying("Answer 12."), place = row.frame.minY
        host.crew(session, [["id": "hertz", "name": "Hertz", "task": "Part one", "backend": "codex", "state": "running", "round": 1, "startedAt": 1_790_000_000_000, "roundAt": 1_790_000_000_000]])
        wait("crewBar")
        Thread.sleep(forTimeInterval: 1)
        XCTAssertEqual(row.frame.minY, place, accuracy: 1)
    }

    func testFromTheEndToTheBeginningOfTheAnswer() {
        var items = long()
        items += [TalkHost.item("ask", "user", ["text": "The last question"])]
        items += (1...14).map { TalkHost.item("p\($0)", "assistant", ["text": "Part \($0) " + String(repeating: "of a long answer ", count: 12)]) }
        host.add(session, title: "Reading", items: items)
        open(session)
        let button = wait("toStart")
        XCTAssertFalse(saying("The last question").exists && saying("The last question").isHittable)
        button.tap()
        Thread.sleep(forTimeInterval: 1.2)
        XCTAssertTrue(saying("The last question").isHittable)
        XCTAssertLessThan(saying("The last question").frame.minY, 260)
        XCTAssertTrue(item("latest").exists)
    }

    func testAllOfALongConversationCanBeReached() {
        host.add(session, title: "Reading", items: long(15))
        open(session)
        let first = app.staticTexts["Question 1"]
        for _ in 0..<40 {
            if first.exists && first.isHittable { break }
            app.swipeDown(velocity: .fast)
        }
        XCTAssertTrue(first.isHittable)
    }

    func testOutputAndChanges() {
        var items = long()
        items.append(TalkHost.item("run", "tool", ["tool": "run", "label": "Run everything", "sub": "cd /Users/anna/work && make", "state": "failed", "more": true]))
        items.append(TalkHost.item("say", "assistant", ["text": "Now the change."]))
        items.append(TalkHost.item("edit", "edit", ["label": "Search.swift", "files": [["path": "/Users/anna/work/Sources/Search.swift", "add": 1, "del": 1, "op": "update"]], "state": "ok", "more": true]))
        host.add(session, title: "Tools", items: items)
        host.body("run", "\u{1b}[31mstart\u{1b}[0m\n" + (1...200).map { "line \($0)" }.joined(separator: "\n") + "\nfinished badly")
        host.body("edit", "--- a/Search.swift\n+++ b/Search.swift\n@@ -1,2 +1,2 @@\n let a = 1\n-let b = 2\n+let b = 3\n", diff: true)
        open(session)
        wait("edit-edit").tap()
        see("新增：let b = 3")
        item("edit-edit").tap()
        wait("activity-group-run").tap()
        let output = wait("output-run")
        XCTAssertTrue(output.label.contains("202 行"), output.label)
        see("~/work && make".replacingOccurrences(of: "~", with: "/Users/anna"))
        output.tap()
        let text = wait("readerText")
        XCTAssertTrue((text.value as? String ?? "").hasPrefix("start\nline 1\n"), "\(text.value ?? "")")
        item("readerWrap").tap()
        item("panelDone").tapAtRest()
        XCTAssertTrue(text.disappears(within: 4))
        XCTAssertTrue(output.exists, "The line stays open")
    }

    private func edit(_ id: String, _ path: String, add: Int = 2, more: Bool = true) -> TalkHost.Message {
        TalkHost.item(id, "edit", ["label": path.components(separatedBy: "/").last ?? "", "files": [["path": path, "add": add, "del": 0, "op": "update"]], "state": "ok", "more": more])
    }

    /// UX06. A line that opens has something behind it, a part says that it is one, and equal names are told apart.
    func testChangesSayWhatTheyAre() {
        func say(_ id: String) -> TalkHost.Message { TalkHost.item(id, "assistant", ["text": "Next."]) }
        host.add(session, title: "Changes", items: [
            TalkHost.item("u", "user", ["text": "Go"]), edit("none", "/Users/anna/work/Empty.swift", add: 0, more: false), say("s1"),
            edit("e1", "/Users/anna/work/one/index.ts"), edit("e2", "/Users/anna/work/two/index.ts"), edit("e3", "/Users/anna/work/three/index.ts", more: false), say("s2"),
            edit("part", "/Users/anna/work/Part.swift", add: 20)
        ])
        host.body("part", "--- a/Part.swift\n+++ b/Part.swift\n@@ -0,0 +1,20 @@\n" + (1...20).map { "+line \($0)\n" }.joined(), diff: true, isPart: true)
        open(session)
        XCTAssertFalse(app.buttons["edit-none"].exists, "There is nothing to open")
        XCTAssertTrue(app.buttons["edit-e1"].exists)
        app.buttons["edit-e1"].tap()
        wait("step-e1")
        for id in ["step-e1", "step-e2", "step-e3"] {
            XCTAssertGreaterThan(item(id).frame.height, 43.9, id)
            XCTAssertTrue(item(id).label.contains("在 "), item(id).label)
        }
        XCTAssertNotEqual(item("step-e1").label, item("step-e2").label)
        app.buttons["edit-e1"].tap()
        wait("edit-part").tap()
        see("新增：line 20")
        see("这里只收到部分改动")
    }

    /// UX06. What is wider than the column opens with a tap, breaks there, and does so the next time.
    func testWideLinesCanBeRead() {
        let command = "docker run --rm --volume /Users/anna/work/atlas:/work --workdir /work atlas-index --verify --all --report last"
        host.add(session, title: "Wide", items: [
            TalkHost.item("u", "user", ["text": "Go"]), edit("wide", "/Users/anna/work/data.json", add: 1),
            TalkHost.item("a", "assistant", ["text": "```sh\n\(command)\n```\n\nShort:\n\n```sh\nmake\n```\n\n| a | b | c | d | e |\n|---|---|---|---|---|\n| `atlas-index --verify` | 1,840 ms | a rather long explanation | 410 ms | another long explanation |"])
        ])
        host.body("wide", "--- a/data.json\n+++ b/data.json\n@@ -0,0 +1 @@\n+" + String(repeating: "word ", count: 400) + "THE-END\n", diff: true)
        open(session)
        saying("docker run").tap()
        XCTAssertEqual(wait("readerText").value as? String, command)
        // The phone may remember an earlier run.
        let before = item("readerWrap").label
        item("readerWrap").tapAtRest()
        _ = eventually(2) { item("readerWrap").label != before }
        let after = item("readerWrap").label
        XCTAssertEqual(Set([before, after]), ["换行", "不换行"])
        item("panelDone").tapAtRest()
        XCTAssertTrue(item("readerText").disappears(within: 4))
        saying("docker run").tap()
        wait("readerText")
        XCTAssertEqual(item("readerWrap").label, after, "As it was left")
        item("panelDone").tapAtRest()
        XCTAssertTrue(item("readerText").disappears(within: 4))
        app.staticTexts["make"].firstMatch.tapAtRest()
        XCTAssertFalse(item("readerText").waitForExistence(timeout: 1), "All of it is there already")
        saying("a rather long explanation").tap()
        XCTAssertTrue((wait("readerText").value as? String ?? "").contains("another long explanation"))
        XCTAssertEqual(item("readerWrap").label, "换行", "A table has columns")
        item("panelDone").tapAtRest()
        XCTAssertTrue(item("readerText").disappears(within: 4))
        app.swipeDown(velocity: .slow)
        wait("edit-wide").tap()
        let line = saying("新增：word")
        XCTAssertTrue(line.appears(within: 4))
        line.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 120, dy: 8)).tap()
        wait("diffPage")
        if item("readerWrap").label == "换行" { item("readerWrap").tapAtRest() }
        let ends = item("diffPage").descendants(matching: .any).matching(NSPredicate(format: "label ENDSWITH 'THE-END' AND label BEGINSWITH '新增：'"))
        XCTAssertTrue(eventually(4) { (ends.allElementsBoundByIndex.last?.label.count ?? .max) < 700 }, "The last piece of the line")
        XCTAssertLessThan(ends.allElementsBoundByIndex.last?.frame.maxX ?? .infinity, app.frame.width + 1)
    }

    /// The answer in which formulas were only signs. Now they can be read, also aloud, and copied.
    func testFormulasInAnAnswer() {
        host.add(session, title: "PPO", items: [TalkHost.item("u", "user", ["text": "讲讲 PPO"]), TalkHost.item("a", "assistant", ["text": #"""
        在 PPO 或 GRPO 里，每个 Token $t$ 都有一个新旧策略的概率比（重要性采样比）：
        $$r_t(\theta) = \frac{\pi_\theta(o_t \mid q, o_{<t})}{\pi_{\text{old}}(o_t \mid q, o_{<t})}$$

        传统 PPO/GRPO 的损失函数是把 $r_t(\theta)$ 放进 `min-clip` 里直接对整体求导：
        $$L_{\text{PPO/GRPO}} = -\min\Big(r_t(\theta)A_t,\ \text{clip}(r_t(\theta), 1-\epsilon, 1+\epsilon)A_t\Big)$$

        - **致命缺陷（梯度直接归零）**：一旦某个 Token 的概率比 $r_t(\theta)$ 飘出了 $[1-\epsilon, 1+\epsilon]$ 边界，`clip` 分支对模型参数 $\theta$ 的导数直接变成 **0**。
        """#])])
        open(session)
        let formulas = app.descendants(matching: .any).matching(identifier: "formula")
        XCTAssertTrue(formulas.firstMatch.appears(within: 5))
        XCTAssertEqual(formulas.count, 2)
        for formula in formulas.allElementsBoundByIndex {
            XCTAssertGreaterThan(formula.frame.height, 20)
            XCTAssertLessThanOrEqual(formula.frame.maxX, app.frame.width)
        }
        XCTAssertTrue(formulas.element(boundBy: 0).label.hasPrefix("rₜ(θ) = "))
        XCTAssertFalse(saying("\\theta").exists || saying("$").exists, "Signs are left")
        see("飘出了")
        XCTAssertTrue(saying("飘出了").label.contains("rₜ(θ)"), saying("飘出了").label)
        formulas.element(boundBy: 0).press(forDuration: 1)
        XCTAssertTrue(saying("复制公式").appears(within: 3))
    }

    /// A tap on a link in a wide table is for the link.
    func testALinkInAWideTableOpens() {
        host.add(session, title: "Wide", items: [TalkHost.item("u", "user", ["text": "Go"]), TalkHost.item("a", "assistant", ["text":
            "| a | b | c | d | e |\n|---|---|---|---|---|\n| [the site](http://127.0.0.1:9/a) | 1,840 ms | a rather long explanation | 410 ms | another long explanation |"])])
        open(session)
        let link = saying("the site")
        XCTAssertTrue(link.appears(within: 4))
        link.coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.5)).tap()
        wait("pageClose", 8)
        XCTAssertFalse(item("readerText").exists)
    }

    func testClippedMessagesExplainWhatCanBeCopied() {
        host.add(session, title: "Words", items: [
            TalkHost.item("1", "user", ["text": "Question in part", "clipped": true]),
            TalkHost.item("2", "assistant", ["text": "Answer in part", "clipped": true])
        ])
        open(session)
        let note = "其余内容在 Mac 上"
        XCTAssertTrue(eventually(4) { app.staticTexts.matching(NSPredicate(format: "label == %@", note)).count == 2 })
        for text in ["Question in part", "Answer in part"] {
            saying(text).press(forDuration: 1.1)
            app.buttons["选择文字"].firstMatch.tapAtRest()
            XCTAssertEqual(wait("readerText").value as? String, text + "\n\n（" + note + "）")
            item("panelDone").tapAtRest()
            XCTAssertTrue(item("readerText").disappears(within: 4))
        }
    }

    func testQuoteAndSelect() {
        host.add(session, title: "Words", items: [TalkHost.item("1", "user", ["text": "Hello"]), TalkHost.item("2", "assistant", ["text": "A sentence worth quoting."])])
        open(session)
        saying("A sentence").press(forDuration: 1.1)
        app.buttons["引用"].firstMatch.tapAtRest()
        XCTAssertTrue(item("dismissKeyboard").appears(within: 4), "The keyboard is ready for the reply")
        draft("> A sentence worth quoting.\n")
        item("dismissKeyboard").tap()
        saying("A sentence").press(forDuration: 1.1)
        app.buttons["选择文字"].firstMatch.tapAtRest()
        XCTAssertEqual(wait("readerText").value as? String, "A sentence worth quoting.")
    }

    func testSelectOnlyTheThirdBlockAndTheRawDiff() {
        let third = "begin\n\tlet a = 1\n\t\tprint(a)\nend"
        let message = ["one", "two", third].map { "```swift\n\($0)\n```" }.joined(separator: "\n\n")
        let diff = "@@ -1 +1 @@\n-\tlet a = 1\n+\tlet a = 2\n"
        host.add(session, title: "Select", items: [TalkHost.item("a", "assistant", ["text": message]), edit("change", "a.swift")])
        host.body("change", diff, diff: true)
        open(session)
        saying("print(a)").press(forDuration: 1.1)
        app.buttons["选择文字"].firstMatch.tapAtRest()
        XCTAssertEqual(wait("readerText").value as? String, third)
        item("panelDone").tapAtRest()
        XCTAssertTrue(item("readerText").disappears(within: 4))
        wait("edit-change").tap()
        see("新增：")
        saying("新增：").press(forDuration: 1.1)
        app.buttons["选择文字"].firstMatch.tapAtRest()
        XCTAssertEqual(wait("readerText").value as? String, diff)
        item("diffMode").tapAtRest()
        wait("diffPage")
    }

    /// Wide tables, code and paths stay inside of the column.
    func testNothingPushesThePageAside() {
        let wide = "| a | b | c | d | e |\n|---|---|---|---|---|\n" + (1...3).map { "| `atlas-index --verify --all` | 1,840 ms | a rather long explanation \($0) | 410 ms | another long explanation |" }.joined(separator: "\n")
        var items = [TalkHost.item("0", "user", ["text": String(repeating: "Unbroken", count: 20)]), TalkHost.item("1", "assistant", ["text": wide]),
                     TalkHost.item("2", "assistant", ["text": "```\n" + String(repeating: "x", count: 400) + "\n```\n\n`" + String(repeating: "/folder", count: 20) + "/a.swift`"])]
        items.append(TalkHost.item("3", "tool", ["tool": "run", "label": String(repeating: "Label", count: 30), "sub": String(repeating: "word", count: 50), "state": "ok", "more": true]))
        host.add(session, title: String(repeating: "Title", count: 20), items: items)
        host.body("3", String(repeating: "wide output ", count: 60))
        open(session)
        let before = item("send").frame
        wait("activity-group-3").tap()
        wait("output-3")
        XCTAssertEqual(item("send").frame, before)
        for id in ["send", "output-3", "activity-group-3"] {
            XCTAssertLessThanOrEqual(item(id).frame.maxX, app.frame.width - 10, id)
            XCTAssertGreaterThanOrEqual(item(id).frame.minX, 10, id)
        }
    }

    // MARK: Writing

    func testALongDraftGetsRoom() throws {
        host.add(session, title: "Draft", items: long())
        open(session)
        let text = (1...8).map { "line \($0)" }.joined(separator: "\n")
        write(text)
        let small = item("draft").frame.height
        wait("expandEditor").tap()
        Thread.sleep(forTimeInterval: 0.6)
        XCTAssertGreaterThan(item("draft").frame.height, small + 40)
        XCTAssertTrue(app.keyboards.firstMatch.exists, "The keyboard stays")
        item("draft").enter(" end")
        draft(text + " end")
        if hasHinge {
            fold(open: true)
            Thread.sleep(forTimeInterval: 1)
            item("draft").enter("!")
            draft(text + " end!")
            XCTAssertLessThan(item("draft").frame.maxY, app.keyboards.firstMatch.frame.minY + 1)
            fold(open: false)
            Thread.sleep(forTimeInterval: 1)
        }
        wait("send").tap()
        draft("")
        XCTAssertLessThan(item("draft").frame.height, small)
    }

    /// Many lines of very large text do not push the keys behind the keyboard.
    func testVeryLargeTextKeepsTheKeys() {
        host.add(session, title: "Draft", items: long(3))
        host.change(session, ["state": "needs_you", "prompt": ["id": "p", "fp": "f", "kind": "text", "title": "Which one?", "freeText": true, "assurance": "checked", "options": [[String: Any]]()]])
        open(session, "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXL")
        write((1...7).map { "line \($0)" }.joined(separator: "\n"))
        // With a line above it that says why this cannot be sent. The words for the next key
        // lie on the keyboard and do not count as a part of it here.
        wait("draftIssue")
        XCTAssertLessThanOrEqual(wait("send").frame.maxY, app.keyboards.firstMatch.frame.minY - 40)
    }

    func testReturnOnTheScreenBeginsALine() {
        host.add(session, title: "Keys", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        write("one\ntwo")
        draft("one\ntwo")
        XCTAssertTrue(host.sent.isEmpty)
        wait("send").tap()
        see("已送达")
        draft("")
        XCTAssertEqual(host.sent, ["one\ntwo"])
    }

    /// A fresh session has nothing to read, but everything to write.
    func testWritingWithoutARecord() {
        host.addWithoutRecord(session, title: "Fresh", ["key": "provisional"])
        open(session)
        see("还没有内容")
        XCTAssertTrue(item("openTerminalInstead").exists)
        write("half a")
        XCTAssertTrue(item("dismissKeyboard").exists)
        // The record appears in the middle of a word. Nothing is lost.
        host.record(session, [TalkHost.item("1", "assistant", ["text": "I am ready now."])], key: "k1")
        see("I am ready now.")
        XCTAssertFalse(item("noRecord").exists)
        XCTAssertTrue(item("dismissKeyboard").exists, "Focus was lost")
        item("draft").enter(" word")
        draft("half a word")
        wait("send").tap()
        see("已送达")
    }

    func testSendingStoppingAndAskingWithoutARecord() {
        host.addWithoutRecord(session, title: "Old", ["state": "done", "lastItem": "x"])
        open(session)
        see("消息照样能发")
        send("still there?")
        see("已送达")
        XCTAssertTrue(saying("still there?").exists)
        host.change(session, ["state": "working", "activity": "Thinking about it"])
        see("Thinking about it")
        wait("stop")
        host.change(session, ["state": "needs_you", "prompt": ["id": "p", "fp": "f", "kind": "approval", "title": "Run it?", "detail": "make all", "freeText": false, "assurance": "checked",
                                                              "options": [["id": "1", "label": "Yes", "role": "accept"], ["id": "2", "label": "No", "role": "reject"]]]])
        see("make all")
        wait("approve-\(session)")
    }

    // MARK: For whom a draft is

    /// Review 3: write for Claude, Claude ends, the same terminal is a shell now.
    func testADraftNeverReachesAShell() {
        host.add(session, title: "Files", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        write("delete the old files")
        XCTAssertTrue(wait("send").isEnabled)
        host.change(session, ["agent": "shell", "state": "shell", "feed": "none", "key": "shell-1", "title": "zsh"])
        see("这里只剩终端")
        XCTAssertFalse(item("send").isEnabled)
        XCTAssertEqual(item("draftAdopt").label, "复制", "There is no way to send it from here")
        // Return of a hardware keyboard and the menu are closed as well.
        item("draftLeave").tap()
        wait("draftLeft")
        XCTAssertFalse(item("send").isEnabled)
        draft("delete the old files")
        Thread.sleep(forTimeInterval: 1)
        XCTAssertTrue(host.sent.isEmpty)
        // Claude is back in the same conversation: an ordinary draft again.
        host.change(session, ["agent": "claude", "state": "idle", "feed": "ready", "key": "k-" + session, "title": "Files"])
        XCTAssertTrue(item("draftLeft").disappears(within: 4))
        wait("send").tap()
        see("已送达")
        XCTAssertEqual(host.sent, ["delete the old files"])
    }

    func testAnotherAssistantGetsADraftOnlyAfterAChoice() {
        host.add(session, title: "Files", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        write("tidy up")
        host.change(session, ["agent": "codex", "key": "codex-1"])
        see("这段话是写给 Claude Code 的，现在这里是 Codex。")
        XCTAssertFalse(item("send").isEnabled)
        item("draftLeave").tap()
        wait("draftLeft").tap()
        XCTAssertEqual(wait("draftAdopt").label, "发给现在的助手")
        XCTAssertTrue(host.sent.isEmpty)
        item("draftAdopt").tap()
        see("已送达")
        draft("")
        XCTAssertEqual(host.sent, ["tidy up"])
    }

    func testANewConversationIsAnotherRecipient() {
        host.add(session, title: "Files", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        write("go on with that")
        host.change(session, ["key": "k-after-clear"])
        see("已经开始新的对话")
        XCTAssertFalse(item("send").isEnabled)
        // Emptied by hand, it is a new draft for the present conversation.
        item("draft").tap()
        item("draft").enter(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 20))
        draft("")
        item("draft").enter("new")
        XCTAssertFalse(item("draftOwner").exists)
        wait("send").tap()
        see("已送达")
        XCTAssertEqual(host.sent, ["new"])
    }

    // MARK: Nothing is lost

    /// Review 18: back into the draft, in front of what is written there.
    func testWithdrawPutsTheMessageBack() {
        host.add(session, title: "Queue", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.close(true)
        see("连上后送出", 8)
        send("first")
        see("等待发送")
        write("second")
        wait("withdraw").tap()
        draft("first\nsecond")
        XCTAssertFalse(item("withdraw").exists)
        // It survives the end of the app.
        app.terminate()
        host.close(false)
        app.launch()
        wait("draft", 10)
        draft("first\nsecond", 6)
        XCTAssertTrue(host.sent.isEmpty)
    }

    /// UX08. Taken back to be corrected, so the keyboard comes along.
    func testAWithdrawnMessageIsReadyToCorrect() {
        host.add(session, title: "Queue", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.close(true)
        see("连上后送出", 8)
        send("first")
        see("等待发送")
        item("dismissKeyboard").tap()
        XCTAssertTrue(item("dismissKeyboard").disappears(within: 4))
        XCTAssertGreaterThan(wait("withdraw").frame.height, 43.9)
        // At its edge, where a thumb lands as well.
        item("withdraw").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.12)).tap()
        wait("dismissKeyboard")
        draft("first")
        app.typeText(" again")
        draft("first again")
        host.close(false)
    }

    /// Its second line says what happens to the message.
    private func entry(_ title: String) -> XCUIElement { app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", title)).firstMatch }

    /// UX08. The menu says what becomes of the message, and the limit is counted in characters.
    func testAMessageIsUsedAgain() {
        let long = String(repeating: "字", count: 5_000)
        host.add(session, title: "Again", items: [TalkHost.item("1", "user", ["text": "Look at the cache"]), TalkHost.item("2", "assistant", ["text": "Done."]),
                                                  TalkHost.item("3", "user", ["text": long]), TalkHost.item("4", "assistant", ["text": "Done as well."])])
        open(session)
        saying("Look at the cache").press(forDuration: 1.1)
        entry("修改后重新发送").tap()
        draft("Look at the cache")
        wait("dismissKeyboard").tap()
        app.swipeUp()
        saying("字字字字字字").press(forDuration: 1.1)
        entry("追加到草稿").tap()
        XCTAssertEqual(wait("draftIssue").label.prefix(4), "还能写约")
        XCTAssertTrue(host.sent.isEmpty)
        XCTAssertTrue(wait("send").isEnabled)
    }

    /// Review 17: the same id, another tool.
    func testDetailsBelongToTheirRecord() {
        func run(_ label: String) -> [TalkHost.Message] {
            [TalkHost.item("0", "user", ["text": "Go"]), TalkHost.item("x", "tool", ["tool": "run", "label": label, "sub": "make " + label, "state": "ok", "more": true])]
        }
        host.add(session, title: "Records", items: run("one"))
        host.body("x", "one line")
        open(session)
        wait("activity-group-x").tap()
        see("输出，1 行")
        host.body("x", "two\nlines")
        host.renew(session, run("two"))
        see("make two")
        // It fetches again by itself, and the old output is gone.
        see("输出，2 行")
        XCTAssertFalse(saying("输出，1 行").exists)
    }

    /// Review 2, on the screen: the app stays alive and answers.
    func testAnEnormousTableOpens() {
        let table = String(repeating: "|a", count: 4_000) + "|\n" + String(repeating: "|-", count: 4_000) + "|\n" + String(repeating: "|b\n", count: 15_000)
        host.add(session, title: "Table", items: [TalkHost.item("1", "user", ["text": "Hello"]), TalkHost.item("2", "assistant", ["text": table]),
                                                  TalkHost.item("3", "assistant", ["text": String(repeating: "- a\n", count: 15_000)]), TalkHost.item("4", "assistant", ["text": "The end."])])
        open(session)
        see("The end.", 15)
        write("still here")
        draft("still here")
    }

    /// The terminal runs a shell now. The text must not get there with one tap.
    func testAChangedTerminalNeverGetsTheText() {
        host.add(session, title: "Changed", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.refuse("rejected", "changed", "这个终端里已经换成别的程序，没有发送", change: ["key": "other", "agent": "codex"])
        send("delete it")
        see("没有发送")
        XCTAssertFalse(item("retry").exists)
        XCTAssertFalse(item("retryAnyway").exists)
        XCTAssertTrue(item("discard").exists)
        item("putBack").tap()
        draft("delete it")
        XCTAssertTrue(saying("没有发送").disappears(within: 3))
        XCTAssertEqual(host.sent.count, 1)
    }

    func testANewConversationAsksFirst() {
        host.add(session, title: "New", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.refuse("rejected", "changed", "这个助手已经开始新的对话，没有发送", change: ["key": "other"])
        send("go on")
        wait("retryAnyway").tap()
        see("已送达")
        XCTAssertEqual(host.sent, ["go on", "go on"])
    }

    func testTextOnTheMacIsRespected() {
        host.add(session, title: "Draft", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.refuse("rejected", "draft", "Mac 上的输入框里还有没发出的文字")
        send("mine")
        see("还有没发出的文字")
        XCTAssertTrue(item("putBack").exists)
        XCTAssertTrue(item("retryLook").exists)
        XCTAssertEqual(item("retry").label, "再试一次")
        item("retry").tap()
        see("已送达")
    }

    func testAnUncertainMessageAsksTwice() {
        host.add(session, title: "Unsure", items: [TalkHost.item("1", "user", ["text": "Hello"])])
        open(session)
        host.refuse("unknown", "", "文字可能还在输入框里，请在终端里核对")
        send("maybe")
        see("请在终端里核对")
        item("retry").tap()
        see("可能已经有这一条")
        item("retryCancel").tap()
        XCTAssertTrue(wait("retry").exists)
        XCTAssertEqual(host.sent.count, 1)
        item("retry").tap()
        wait("retryConfirm").tap()
        see("已送达")
        XCTAssertEqual(host.sent.count, 2)
    }

    // MARK: Workers

    func testSixtyWorkers() {
        let states = Array(repeating: "running", count: 5) + ["waiting", "failed"] + Array(repeating: "done", count: 53)
        let workers = states.enumerated().map { n, state -> TalkHost.Message in
            ["id": "w\(n)", "name": "Worker \(n)", "backend": "codex", "task": "Task \(n)", "state": state, "startedAt": 1_790_000_000_000, "roundAt": 1_790_000_000_000,
             "round": 1, "activity": "Running", "summary": "Result \(n)"]
        }
        host.add(session, title: "Crew", state: "working", items: long(), crew: ["workers": workers])
        open(session)
        wait("crewBar").tap()
        see("在跑")
        wait("worker-w0")
        for _ in 0..<6 {
            if item("crewAll").exists && item("crewAll").isHittable { break }
            app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.7)).press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.4)))
        }
        XCTAssertTrue(item("crewAll").label.contains("47"), item("crewAll").label)
        item("worker-w7").tap()
        see("跑了 4 条命令")
        see("One.swift")
        item("panelDone").tapAtRest()
    }

    // MARK: Measuring

    /// Writes SCROLL and METER lines into the log of the app. HL_METER.
    func testMeter() throws {
        guard ProcessInfo.processInfo.environment["HL_METER"] != nil else { throw XCTSkip("Only for measuring") }
        host.add(session, title: "Reading", items: long() + long().map { $0.merging(["id": "2" + ($0["id"] as? String ?? "")]) { $1 } })
        open(session, "--meter")
        item("back").tap()
        Thread.sleep(forTimeInterval: 1)
        NSLog("METER open")
        saying("Reading").tap()
        Thread.sleep(forTimeInterval: 1.5)
        for _ in 0..<12 { app.swipeDown(velocity: .fast) }
        item("latest").tap()
        Thread.sleep(forTimeInterval: 1)
        for _ in 0..<4 { app.swipeDown(velocity: .slow) }
        Thread.sleep(forTimeInterval: 1)
    }
}

import XCTest

/// Reading after a long turn: how it ended, what it changed, what was said, and long texts to their end.
final class ReadUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_r" + UUID().uuidString.prefix(6)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ items: [TalkHost.Message], state: String = "done", _ more: String...) {
        host.add(a, title: "缩短搜索响应时间", state: state, items: items)
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", a] + (more.contains("--appearance") ? more : ["--appearance", "dark"] + more)
        app.launch()
        wait("draft", 12)
        settle()
    }

    /// The line of a long turn. Its name changes when an older page brings its first steps.
    private var line: XCUIElement { app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'work-'")).firstMatch }

    /// Moves the conversation until this stands between header and editor.
    private func bring(_ id: String, file: StaticString = #filePath, line place: UInt = #line) { bring(item(id), file: file, line: place) }

    private func bring(_ element: XCUIElement, file: StaticString = #filePath, line place: UInt = #line) {
        for _ in 0..<30 {
            let frame = element.frame, top = item("sessionTitle").frame.maxY + 20, end = item("draft").frame.minY - 60
            // The sky above two columns covers more than the title.
            if frame.midY > top, frame.midY < end, element.isHittable { break }
            // From an element: a place in the whole app is somewhere else on an open Duo.
            let from = item("draft").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0)).withOffset(CGVector(dx: 0, dy: (top + end) / 2 - item("draft").frame.minY))
            from.press(forDuration: 0.05, thenDragTo: from.withOffset(CGVector(dx: 0, dy: frame.midY <= (top + end) / 2 ? 140 : -140)), withVelocity: .slow, thenHoldForDuration: 0.2)
            settle(0.4)
        }
        if !element.isHittable { capture("unreachable") }
        XCTAssertTrue(element.isHittable, "\(element) cannot be reached", file: file, line: place)
    }

    /// The list of what was found moves in its own column.
    private func scrollFound(to id: String) {
        for _ in 0..<14 where !(item(id).exists && item(id).isHittable && item(id).frame.maxY < item("findField").frame.minY) {
            let from = item("findField").coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0)).withOffset(CGVector(dx: 0, dy: -60))
            from.press(forDuration: 0.05, thenDragTo: from.withOffset(CGVector(dx: 0, dy: -300)), withVelocity: .fast, thenHoldForDuration: 0.1)
            settle(0.4)
        }
        if !(item(id).exists && item(id).isHittable) { capture("unreachable-\(id)") }
        XCTAssertTrue(item(id).exists && item(id).isHittable, id)
    }

    // MARK: What the test Mac tells

    private static let now = Int(Date().timeIntervalSince1970 * 1000)

    private static func said(_ id: String, _ text: String, minutesAgo: Int = 1) -> TalkHost.Message {
        TalkHost.item(id, "assistant", ["text": text, "at": now - minutesAgo * 60_000])
    }

    private static func asked(_ id: String, _ text: String, minutesAgo: Int = 30) -> TalkHost.Message {
        TalkHost.item(id, "user", ["text": text, "at": now - minutesAgo * 60_000])
    }

    private static func file(_ path: String, _ add: Int = 2, _ del: Int = 1, op: String = "update") -> [String: Any] {
        ["path": "~/work/atlas/" + path, "add": add, "del": del, "op": op]
    }

    private static func edit(_ id: String, _ files: [[String: Any]], state: String = "ok", more: Bool = true, minutesAgo: Int = 5) -> TalkHost.Message {
        TalkHost.item(id, "edit", ["label": ((files[0]["path"] as? String ?? "") as NSString).lastPathComponent, "files": files, "state": state, "more": more, "at": now - minutesAgo * 60_000])
    }

    private static func run(_ id: String, _ command: String, state: String = "ok", purpose: String? = nil) -> TalkHost.Message {
        TalkHost.item(id, "tool", ["tool": "run", "label": purpose ?? "运行 " + command.prefix { $0 != " " }, "sub": command, "state": state, "more": true])
    }

    private static let files = ["Sources/Search/Index.swift", "Sources/Search/Cache.swift", "Sources/App/SearchView.swift", "Tests/SearchTests.swift"]
    private static let commands = ["swift build", "rg \"ttl\" Sources", "swift test --filter SearchTests", "swift-format lint -r Sources", "git diff --stat"]

    /// A command, a change, a command, … with an early failure that was made good and one that was not.
    private static func turn(_ count: Int = 60) -> [TalkHost.Message] {
        (0..<count).map { n in
            if n % 2 == 1 { return edit("s\(n)", [file(files[n / 2 % 4], 3 + n % 7, n % 4, op: n == 7 ? "create" : "update")], minutesAgo: 30 - n / 3) }
            switch n {
            case 4: return run("s4", "swift test --filter CacheTests", state: "failed")
            case 12: return run("s12", "swift test --filter CacheTests")
            case 26: return run("s26", "swiftlint --strict", state: "failed")
            default: return run("s\(n)", commands[n / 2 % 5])
            }
        }
    }

    private static let reply = "搜索现在先看缓存，再读索引。\n\n- 常用的词 **40 ms** 内有结果\n- 清空缓存后会重新读一次\n\n`SearchTests` 全部通过。"

    // MARK: How it ended

    func testWorkerReportsHaveSeparateTargets() {
        let reports = (1...3).map { n in
            TalkHost.item("w\(n)", "worker", ["label": "Worker \(n)", "state": "ok", "text": "Report \(n)",
                                               "worker": ["id": "worker\(n)", "name": "Worker \(n)", "event": "finished"]])
        }
        start(reports + [Self.said("r", "完成了。")])
        let group = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "3 个 worker 交回了结果")).firstMatch
        XCTAssertTrue(group.appears(within: 3))
        group.tap()
        XCTAssertTrue(labelled("Report 3").appears(within: 3))
        settle()
        var bottom = group.frame.maxY
        for number in 1...3 {
            let button = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Report \(number)")).firstMatch
            XCTAssertTrue(button.isHittable)
            XCTAssertGreaterThanOrEqual(button.frame.height, 43.5)
            XCTAssertGreaterThanOrEqual(button.frame.minY, bottom - 0.5)
            bottom = button.frame.maxY
        }
    }

    /// Sixty mixed steps are one line. Opened, it has what went wrong, the last steps and a key for the others.
    func testALongTurnInOneLine() {
        // Otherwise the page before can come at any moment, with one more step.
        host.losesPages = true
        start([Self.asked("u", "搜索太慢了，看看能不能快一点。")] + Self.turn() + [Self.said("r", Self.reply)])
        // The first page of the Mac has the last sixty items. What came before them is not hidden.
        XCTAssertTrue(line.appears(within: 6))
        XCTAssertTrue(line.label.contains("至少 59 步") && line.label.contains("4 个文件") && line.label.contains("1 个失败"), line.label)
        XCTAssertEqual(app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'edit-'")).count, 0)
        capture("read-outcome-outer-dark")
        line.tap()
        XCTAssertTrue(item("step-s4").appears(within: 3), "The failure that was made good")
        XCTAssertTrue(item("step-s26").exists)
        for id in ["step-s57", "step-s58", "step-s59", "earlierSteps"] { XCTAssertTrue(item(id).exists, id) }
        XCTAssertFalse(item("step-s56").exists)
        settle()
        let place = line.frame.minY
        capture("read-outcome-open-outer-dark")
        item("earlierSteps").tap()
        XCTAssertTrue(item("step-s2").appears(within: 3))
        XCTAssertTrue(item("step-s30").exists)
        settle()
        XCTAssertEqual(line.frame.minY, place, accuracy: 1, "The line stays under the finger")
        capture("read-outcome-all")
    }

    /// While it runs the newest steps can be seen, and nothing above them moves.
    func testNothingMovesWhileItRuns() {
        start([Self.asked("u", "搜索太慢了，看看能不能快一点。"), Self.said("i", "先看看现在的实现。")] + Self.turn(5), state: "working")
        host.push(a, [], turn: "working")
        settle()
        let above = labelled("先看看现在的实现。"), place = above.frame.minY
        for (n, step) in Self.turn(13).enumerated().dropFirst(5) {
            host.push(a, [step], turn: "working")
            XCTAssertTrue(labelled("\(n + 1) 步").appears(within: 3), "\(n + 1)")
            XCTAssertEqual(above.frame.minY, place, accuracy: 0.5, "Step \(n) has moved the page")
        }
        capture("read-running-outer-dark")
        // Open it stands still as well.
        item("work-group-s0").tap()
        settle()
        let step = item("step-s12").frame.minY
        host.push(a, [Self.edit("late", [Self.file(Self.files[0])])], turn: "working")
        XCTAssertTrue(item("step-late").appears(within: 3))
        settle()
        XCTAssertEqual(item("step-s12").frame.minY, step, accuracy: 1)
        XCTAssertTrue(item("step-s10").exists)
        item("work-group-s0").tap()
        host.finish(a, Self.said("r", Self.reply))
        XCTAssertTrue(item("turnChanges").appears(within: 4))
        XCTAssertTrue(labelled("14 步").exists)
    }

    /// A diff that somebody reads does not fold away when more steps come.
    func testAnOpenDiffStaysOpen() {
        host.body("s1", "--- a/Index.swift\n+++ b/Index.swift\n@@ -1 +1 @@\n-let ttl = 30\n+let ttl = 60", diff: true)
        start([Self.asked("u", "搜索太慢了。")] + Self.turn(3), state: "working")
        tap("edit-s1")
        XCTAssertTrue(labelled("let ttl = 60").appears(within: 3))
        settle()
        for step in Self.turn(9).dropFirst(3) { host.push(a, [step], turn: "working") }
        XCTAssertTrue(item("edit-s7").appears(within: 3), "As many lines as there are")
        settle()
        XCTAssertTrue(labelled("let ttl = 60").exists && labelled("let ttl = 60").isHittable)
        XCTAssertFalse(item("work-group-s0").exists)
    }

    /// The output of one command, or the diff of one change, and then a second one comes. What somebody reads stays.
    func testWhatIsReadStaysWhenASecondOneComes() {
        host.body("c1", "42 tests passed")
        host.body("d1", "--- a/Index.swift\n+++ b/Index.swift\n@@ -1 +1 @@\n-let ttl = 30\n+let ttl = 60", diff: true)
        start([Self.asked("u", "搜索太慢了。"), Self.run("c1", "swift test")], state: "working")
        tap("activity-group-c1")
        // VoiceOver hears how long an output is, not all of it.
        XCTAssertTrue(item("output-c1").appears(within: 3))
        settle()
        host.push(a, [Self.run("c2", "swift build")], turn: "working")
        XCTAssertTrue(item("step-c2").appears(within: 3))
        settle()
        XCTAssertTrue(item("output-c1").exists && item("output-c1").isHittable, "The output has closed")
        host.push(a, [Self.said("i", "现在改缓存。"), Self.edit("d1", [Self.file(Self.files[0])])], turn: "working")
        tap("edit-d1")
        XCTAssertTrue(labelled("let ttl = 60").appears(within: 3))
        settle()
        host.push(a, [Self.edit("d2", [Self.file(Self.files[0])])], turn: "working")
        XCTAssertTrue(item("step-d2").appears(within: 3))
        settle()
        XCTAssertTrue(labelled("let ttl = 60").exists && labelled("let ttl = 60").isHittable, "The diff has closed")
        capture("read-second-one")
    }

    /// A step that changed several files and has no diff still says which.
    func testAGroupedStepNamesItsFiles() {
        start([Self.asked("u", "到处都改个名字。"), Self.edit("e1", [Self.file("One.swift"), Self.file("Two.swift"), Self.file("Three.swift")], more: false),
               Self.edit("e2", [Self.file("Four.swift")]), Self.edit("e3", [Self.file("Five.swift")]), Self.said("r", "改好了。")])
        tap("edit-e1")
        XCTAssertTrue(item("step-e1").appears(within: 3))
        XCTAssertTrue(item("step-e1").isEnabled, "Nothing says which three files")
        tap("step-e1")
        for name in ["One.swift", "Two.swift", "Three.swift"] { XCTAssertTrue(labelled(name).appears(within: 3), name) }
        capture("read-step-files")
    }

    // MARK: Changed files

    func testFilesOfATurn() throws {
        let lab = try WebLab()
        defer { lab.stop() }
        host.lab = lab
        let token = lab.share { _ in .html("<title>Cache.swift</title><meta name=viewport content='width=device-width'><pre>struct Cache { let ttl = 60 }</pre>") }
        host.share = { $0 == "~/work/atlas/Sources/Search/Cache.swift" ? .page(token: token, path: "/Cache.swift", name: "Cache.swift") : .no("missing") }
        host.body("s3", "--- a/Sources/Search/Cache.swift\n+++ b/Sources/Search/Cache.swift\n@@ -12,3 +12,4 @@ struct Cache {\n     private var pages: [Key: Page] = [:]\n-    let ttl = 30\n+    let ttl = 60\n+    let most = 400\n     let clock: Clock", diff: true)
        start([Self.asked("u0", "先整理一下。", minutesAgo: 90), Self.edit("old", [Self.file("Package.swift", 1, 1)], minutesAgo: 85), Self.said("r0", "整理好了。", minutesAgo: 84),
               Self.asked("u", "搜索太慢了，看看能不能快一点。")] + Self.turn(16) + [Self.said("r", Self.reply)])
        // The turn before has its own.
        XCTAssertEqual(app.buttons.matching(identifier: "turnChanges").count, 2)
        let key = app.buttons.matching(identifier: "turnChanges").allElementsBoundByIndex.last!
        XCTAssertTrue(key.label.contains("改了 4 个文件"), key.label)
        key.tap()
        XCTAssertTrue(item("changesFacts").appears(within: 3))
        XCTAssertTrue(item("changesFacts").label.hasPrefix("4 个文件"), item("changesFacts").label)
        XCTAssertFalse(item("change-Package.swift").exists)
        XCTAssertFalse(item("changesMissing").exists)
        settle()
        capture("read-files-outer-dark")
        tap("change-Cache.swift-1")
        XCTAssertTrue(labelled("let ttl = 60").appears(within: 4))
        settle()
        capture("read-files-diff-outer-dark")
        // Back to the list, not to the conversation.
        app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
        XCTAssertTrue(item("changesFacts").appears(within: 3))
        // The file as it is now, where the app has a page for its kind.
        tap("openFile-Cache.swift")
        XCTAssertTrue(labelled("struct Cache").appears(within: 12), "\(host.askedFiles)")
        tap("pageClose")
        XCTAssertTrue(item("changesFacts").appears(within: 4), "The list is where it was")
    }

    /// The turn began before what is on the phone. It says so, and the rest comes with a tap.
    func testEarlierStepsAreMissing() {
        start([Self.asked("u", "搜索太慢了。"), Self.edit("first", [Self.file("README.md")])] + Self.turn(70) + [Self.said("r", Self.reply)])
        XCTAssertTrue(wait("turnChanges").label.contains("至少改了 4 个文件"), item("turnChanges").label)
        item("turnChanges").tap()
        XCTAssertTrue(item("changesMissing").appears(within: 3))
        settle()
        capture("read-files-missing")
        tap("changesEarlier")
        XCTAssertTrue(item("changesMissing").disappears(within: 4))
        XCTAssertTrue(labelled("README.md").appears(within: 3))
        XCTAssertTrue(labelled("5 个文件").exists)
    }

    /// An older Mac has cut the diff of two files. It says that the second one did not come, and shows no other one.
    func testAFileThatDidNotCome() {
        host.body("e", "--- a/Sources/Search/Index.swift\n+++ b/Sources/Search/Index.swift\n@@ -1 +1 @@\n-let ttl = 30\n+let ttl = 60", diff: true, isPart: true)
        start([Self.asked("u", "搜索太慢了。"), Self.edit("e", [Self.file(Self.files[0]), Self.file(Self.files[1])]), Self.said("r", Self.reply)])
        tap("turnChanges")
        tap("change-Cache.swift")
        XCTAssertTrue(item("pagesMissing").appears(within: 4))
        XCTAssertFalse(labelled("let ttl = 60").exists, "That is another file")
        settle()
        capture("read-files-notcome")
        app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
        tap("change-Index.swift")
        XCTAssertTrue(labelled("let ttl = 60").appears(within: 4))
    }

    // MARK: Finding

    /// Two hundred messages, only the last sixty are on the phone.
    private func talk() -> [TalkHost.Message] {
        (0..<100).flatMap { n -> [TalkHost.Message] in
            let age = (100 - n) * 7
            let about = n % 9 == 4 ? "断桥附近的结果排在太后面了，能不能往前放？" : "第 \(n) 组样例看过了吗？"
            let answer = n % 9 == 4 ? "可以。标题里有「断桥」的现在排在最前面，其余按时间。\n\n第 \(n) 组样例也对过了。" : "第 \(n) 组没有问题，结果和上次一样。"
            return [Self.asked("u\(n)", about, minutesAgo: age), Self.said("a\(n)", answer, minutesAgo: age - 1)]
        }
    }

    private func openFind() {
        tap("sessionMore")
        let entry = app.buttons["在对话里找"]
        XCTAssertTrue(entry.appears(within: 3))
        entry.tap()
        wait("findField")
    }

    func testFindAndJump() {
        host.finds = true
        start(talk())
        openFind()
        XCTAssertTrue(app.keyboards.firstMatch.appears(within: 4))
        settle()
        capture("read-find-empty")
        item("findField").typeText("断桥")
        XCTAssertTrue(item("found-a94").appears(within: 5))
        item("findField").typeText("\n")
        XCTAssertTrue(item("found-u4").exists || item("findMore").exists || item("findDone").exists || item("found-u85").exists)
        settle()
        capture("read-find-outer-dark")
        XCTAssertLessThan(item("found-a94").frame.minY, item("found-u94").frame.minY, "Newest first")
        // On the phone already: the conversation goes there.
        tap("found-a85")
        XCTAssertTrue(item("findField").disappears(within: 3))
        XCTAssertTrue(eventually(4) { labelled("第 85 组样例也对过了").exists && labelled("第 85 组样例也对过了").isHittable })
        settle()
        capture("read-find-jump-outer-dark")
        // The list is still there.
        openFind()
        XCTAssertTrue(item("found-a94").appears(within: 2))
        // From long ago: it opens with what was said around it, and the conversation stays.
        scrollFound(to: "found-a13")
        tap("found-a13")
        XCTAssertTrue(labelled("第 13 组样例也对过了").appears(within: 4))
        XCTAssertTrue(labelled("第 14 组样例看过了吗").exists)
        settle()
        capture("read-find-around-outer-dark")
    }

    /// Hundreds of short lines, the words, and then a long thick part. The words are on the screen, also in code that is not all here.
    func testFindInsideALongMessage() {
        host.finds = true
        let dense = String(repeating: "这一段很长，没有换行。", count: 300)
        let code = "```swift\n" + (1...120).map { $0 == 90 ? "let 断桥 = Landmark(rank: 1)" : "let landmark\($0) = Landmark(rank: \($0))" }.joined(separator: "\n") + "\n```"
        start([Self.said("code", code), Self.said("long", (1...200).map { "\($0)" }.joined(separator: "\n\n") + "\n\n断桥在这里\n\n" + dense)] + (0..<4).map { Self.said("a\($0)", "回复 \($0)") })
        openFind()
        item("findField").typeText("断桥\n")
        tap("found-long")
        XCTAssertTrue(item("findField").disappears(within: 3))
        XCTAssertTrue(eventually(4) { labelled("断桥在这里").exists && labelled("断桥在这里").isHittable })
        settle()
        capture("read-find-deep")
        openFind()
        tap("found-code")
        XCTAssertTrue(item("readerText").appears(within: 4))
        settle()
        capture("read-find-code")
    }

    func testFindTakesLongAndIsStopped() {
        host.finds = true
        host.findTime = 0.6
        host.findRests = 50
        start(talk())
        openFind()
        item("findField").typeText("断桥")
        XCTAssertTrue(item("findStop").appears(within: 5))
        XCTAssertTrue(eventually(3) { item("findStop").isHittable })
        XCTAssertTrue(labelled("还在找更早的").appears(within: 3))
        capture("read-find-searching")
        item("findStop").tap()
        XCTAssertTrue(item("findMore").appears(within: 3))
        settle()
        capture("read-find-stopped")
        let count = host.searches.count
        settle(1.5)
        XCTAssertEqual(host.searches.count, count, "Nobody asks any more")
        // From here on there is something.
        host.findRests = count
        item("findMore").tap()
        XCTAssertTrue(item("found-a94").appears(within: 6))
    }

    func testFindNothing() {
        host.finds = true
        start(talk())
        openFind()
        item("findField").typeText("雷峰塔")
        XCTAssertTrue(item("findEmpty").appears(within: 5))
        settle()
        capture("read-find-nothing")
    }

    /// An older Mac, and no Mac: what is on the phone can be found.
    func testFindOnThePhone() {
        start(talk())
        openFind()
        item("findField").typeText("断桥")
        XCTAssertTrue(item("found-a94").appears(within: 5))
        XCTAssertTrue(item("findNote").label.contains("更新"), item("findNote").label)
        settle()
        capture("read-find-older-mac")
        app.terminate()
        host.finds = true
        app.launch()
        wait("draft", 12)
        settle()
        host.close(true)
        openFind()
        item("findField").typeText("断桥")
        XCTAssertTrue(item("found-a94").appears(within: 5))
        XCTAssertTrue(item("findNote").appears(within: 3))
        XCTAssertTrue(item("findNote").label.contains("没有连上"), item("findNote").label)
        settle()
        capture("read-find-offline")
        // It goes on by itself.
        host.close(false)
        XCTAssertTrue(item("findNote").disappears(within: 20))
        XCTAssertTrue(item("found-a94").exists)
    }

    // MARK: Pages

    func testLimitBeforeASuccessOpensUsage() {
        host.usage = [["label": "Build account", "active": true, "week": 0, "stale": false]]
        start([TalkHost.item("n", "notice", ["notice": "error", "reason": "limit", "text": "执行出错，请在终端里查看"]),
               Self.asked("u", "再试一次。"), Self.said("r", "完成了。")])
        XCTAssertTrue(labelled("已达到使用限额").appears(within: 3))
        app.buttons["查看额度"].tap()
        XCTAssertTrue(labelled("Build account").appears(within: 3))
        XCTAssertTrue(labelled("输入 /usage 查看").exists)
    }

    func testClaudeWithoutUsageReadingsStillHasDirections() {
        start([TalkHost.item("n", "notice", ["notice": "error", "reason": "limit"])])
        let button = app.buttons["查看额度"]
        XCTAssertTrue(button.appears(within: 3))
        button.tap()
        XCTAssertTrue(labelled("输入 /usage 查看").appears(within: 3))
    }

    func testLiveProgressUsesThreeFixedLines() {
        start([Self.asked("u", "构建一下。")], state: "working")
        host.change(a, ["activity": "正在构建", "turn": "working"])
        host.push(a, [], turn: "working")
        let line = wait("liveRow")
        XCTAssertTrue(eventually(3) { line.label.contains("正在构建") })
        let compact = line.frame.height
        host.live(a, ["first line", "continued", "last line"])
        XCTAssertTrue(eventually(3) { line.label.contains("last line") && !line.label.contains("first line") })
        line.tap()
        XCTAssertTrue(eventually(3) { line.label.contains("first line") && line.label.contains("continued") })
        settle()
        let expanded = line.frame.height
        XCTAssertGreaterThan(expanded, compact)
        for i in 0..<10 { host.live(a, ["compiling \(i)"]) }
        XCTAssertTrue(eventually(3) { line.label.contains("compiling 9") })
        XCTAssertEqual(line.frame.height, expanded, accuracy: 1)
        host.live(a, [])
        XCTAssertTrue(eventually(3) { line.label.contains("正在构建") })
        XCTAssertEqual(line.frame.height, expanded, accuracy: 1)
        line.tap()
        XCTAssertTrue(eventually(3) { abs(line.frame.height - compact) < 1 })
    }

    func testOpenAnEntireTableWithAnAddressAndPath() {
        let path = "/tmp/build/fixture/Modules/Search/VeryLongFileName.swift", url = "https://example.org/guide"
        let rows = (1...120).map { "| row \($0) | \($0 == 120 ? "[参考](\(url))" : "`\(path)`") |" }
        start([Self.said("r", "| 名称 | 位置 |\n|---|---|\n" + rows.joined(separator: "\n"))])
        XCTAssertFalse(app.staticTexts["row 9"].exists)
        app.buttons["看全部 120 行"].firstMatch.tap()
        let text = wait("readerText")
        let changed = item("readerWrap").label == "换行"
        if changed { item("readerWrap").tapAtRest() }
        defer { if changed { item("readerWrap").tapAtRest() } }
        XCTAssertTrue(eventually(3) { (text.value as? String)?.contains("名称：row 120\n位置：参考") == true })
        let value = text.value as? String ?? ""
        XCTAssertTrue(value.contains(path) && value.contains(url))
        XCTAssertFalse(value.contains("\u{2060}"))
    }

    func testAClippedOutputOnlyCopiesTheOpening() {
        host.body("b", "Compiling module 1", isPart: true)
        start([Self.run("b", "swift build"), Self.said("r", "收到。")])
        tap("activity-group-b")
        tap("output-b")
        XCTAssertEqual(wait("readerText").value as? String, "Compiling module 1")
        XCTAssertTrue(app.buttons["复制收到的部分"].exists)
        XCTAssertFalse(app.buttons["全部复制"].exists)
    }

    private static let log: String = (1...2_400).map { n in
        n % 40 == 0 ? "Compiling module \(n / 40) of 60" : "[\(n)/2400] swiftc -module-name Atlas -O Sources/Atlas/Part\(n).swift"
    }.joined(separator: "\n") + "\nerror: cannot find 'ttl' in scope\nBuild failed, 1 error"

    func testALongOutputInPages() {
        host.pageSize = 64 * 1024
        host.body("b", Self.log)
        start([Self.asked("u", "构建一下。"), Self.run("b", "swift build -c release", state: "failed"), Self.said("r", "少了一个常量，我补上。")])
        tap("activity-group-b")
        XCTAssertTrue(item("output-b").appears(within: 4))
        XCTAssertTrue(labelled("很长的输出").exists)
        settle()
        capture("read-output-row")
        XCTAssertEqual(host.pageRequests.count, 1, "Only the first page is fetched for the row")
        item("output-b").tap()
        XCTAssertTrue(item("pagesNext").appears(within: 4))
        XCTAssertFalse(item("pagesBack").isEnabled)
        settle()
        capture("read-pages-outer-dark")
        item("pagesNext").tap()
        XCTAssertTrue(item("pagesPlace").matches(NSPredicate(format: "label BEGINSWITH '第 2 页'"), within: 4), item("pagesPlace").label)
        item("pagesEnd").tap()
        XCTAssertTrue(eventually(3) { (item("readerText").value as? String)?.contains("Build failed, 1 error") == true })
        XCTAssertTrue(app.buttons["复制结尾"].exists)
        settle()
        capture("read-pages-end")
        item("pagesEnd").tap()
        for _ in 0..<6 where item("pagesNext").isEnabled { item("pagesNext").tap(); settle(0.5) }
        XCTAssertTrue(item("pagesPlace").label.contains("共"), item("pagesPlace").label)
        XCTAssertTrue((item("readerText").value as? String)?.hasSuffix("Build failed, 1 error") == true)
        item("pagesBack").tap()
        XCTAssertTrue(item("pagesNext").matches(NSPredicate(format: "enabled == true"), within: 3))
    }

    private static let patch: String = {
        var lines = ["--- a/Sources/Search/Synonyms.swift", "+++ b/Sources/Search/Synonyms.swift", "@@ -1,3000 +1,4000 @@"]
        for n in 1...1_000 { lines += ["     // 第 \(n) 组", "-    add(\"west lake \(n)\")", "+    add(\"west lake \(n)\", \"西湖 \(n)\")", "+    add(\"断桥 \(n)\")", "     flush()"] }
        return (lines + ["--- a/Tests/SynonymTests.swift", "+++ b/Tests/SynonymTests.swift", "@@ -1 +1 @@", "-let count = 1000", "+let count = 2000"]).joined(separator: "\n")
    }()

    func testALongDiffInPages() {
        host.pageSize = 64 * 1024
        host.body("e", Self.patch, diff: true)
        start([Self.asked("u", "把同义词补齐。"), Self.edit("e", [Self.file("Sources/Search/Synonyms.swift", 2_000, 1_000)]), Self.said("r", "补齐了。")])
        tap("edit-e")
        XCTAssertTrue(item("diffAll").appears(within: 4))
        app.swipeUp(velocity: .slow)
        tap("diffAll")
        XCTAssertTrue(item("pagesNext").appears(within: 4))
        XCTAssertTrue(labelled("Synonyms.swift，第 1–").exists)
        item("pagesNext").tap()
        XCTAssertTrue(item("pagesPlace").matches(NSPredicate(format: "label BEGINSWITH '第 2 页'"), within: 4))
        settle()
        XCTAssertFalse(labelled("Synonyms.swift，第 1–").exists)
        capture("read-pages-diff-outer-dark")
        for _ in 0..<6 where item("pagesNext").isEnabled { item("pagesNext").tap(); settle(0.6) }
        XCTAssertTrue(labelled("还有 1 个文件").exists || labelled("SynonymTests.swift").exists)
        tap("diffMode")
        XCTAssertTrue((wait("readerText").value as? String)?.contains("+let count = 2000") == true)
        XCTAssertTrue(app.buttons["复制这一页"].exists)
    }

    /// With very large text every key can still be seen and touched.
    func testVeryLargeText() {
        host.finds = true
        host.pageSize = 64 * 1024
        host.body("b", Self.log)
        start([Self.asked("u", "搜索太慢了。")] + Self.turn(16) + [Self.run("b", "swift build"), Self.said("r", "好了。")], "--appearance", "light",
              "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityL")
        reachable("work-group-s0")
        reachable("turnChanges")
        capture("read-large-line")
        tap("turnChanges")
        XCTAssertTrue(item("changesFacts").appears(within: 3))
        settle()
        capture("read-large-files")
        app.buttons.matching(identifier: "panelDone").firstMatch.tap()
        settle()
        tap("work-group-s0")
        XCTAssertTrue(item("step-b").appears(within: 3))
        settle()
        capture("read-large-open")
        bring("step-b")
        tap("step-b")
        XCTAssertTrue(item("output-b").appears(within: 4))
        settle()
        bring("output-b")
        capture("read-large-output")
        item("output-b").tap()
        settle(2)
        capture("read-large-pages")
        XCTAssertTrue(item("pagesNext").appears(within: 4))
        for id in ["pagesNext", "pagesEnd", "readerWrap"] { XCTAssertTrue(item(id).isHittable, id) }
        app.buttons.matching(identifier: "panelDone").firstMatch.tap()
        settle()
        openFind()
        item("findField").typeText("搜索\n")
        XCTAssertTrue(item("found-u").appears(within: 5))
        settle()
        capture("read-large-find")
    }

    // MARK: Pictures of every state, on both screens

    /// Folded and open, light and dark. For looking at, so it only runs when somebody wants the pictures.
    func testLook() throws {
        guard ProcessInfo.processInfo.environment["HL_SHOTS"] != nil else { throw XCTSkip("Only for pictures") }
        host.finds = true
        host.pageSize = 64 * 1024
        host.body("s58", Self.log)
        host.body("s59", Self.patch, diff: true)
        for index in 0..<58 { host.body("s\(index)", "ok") }
        host.body("s26", "Sources/Search/Cache.swift:14:5: warning: Line is too long (152 > 120)\nSources/Search/Index.swift:88:1: error: Trailing whitespace\nDone linting! Found 2 violations, 1 serious in 41 files.")
        for look in ["light", "dark"] {
            if look == "light" { start(talk() + [Self.asked("u", "搜索太慢了，看看能不能快一点。")] + Self.turn() + [Self.said("r", Self.reply)], "--appearance", look) } else {
                app.launchArguments = app.launchArguments.map { $0 == "light" ? "dark" : $0 }
                app.launch()
                wait("draft", 12)
            }
            for pose in [Pose.outer, .wide] {
                self.pose(pose)
                let name = (pose == .outer ? "outer-" : "open-") + look
                settle()
                if item("latest").exists { item("latest").tap() }
                settle()
                capture("read-look-\(name)-1-line")
                line.tap()
                settle()
                bring("step-s26")
                item("step-s26").tap()
                settle()
                bring(line)
                capture("read-look-\(name)-2-open")
                bring("step-s26")
                item("step-s26").tap()
                settle()
                bring("step-s58")
                item("step-s58").tap()
                XCTAssertTrue(item("output-s58").appears(within: 4))
                settle()
                bring("output-s58")
                item("output-s58").tap()
                XCTAssertTrue(item("pagesNext").appears(within: 4))
                item("pagesNext").tap()
                settle()
                capture("read-look-\(name)-6-pages")
                app.buttons.matching(identifier: "panelDone").firstMatch.tap()
                settle()
                bring("step-s58")
                item("step-s58").tap()
                settle()
                bring(line)
                line.tap()
                settle()
                bring("turnChanges")
                item("turnChanges").tap()
                settle()
                capture("read-look-\(name)-3-files")
                tap("change-Index.swift-8")
                settle()
                app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
                settle()
                app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
                settle()
                openFind()
                if !item("found-a94").appears(within: 1) { item("findField").typeText("断桥\n") }
                XCTAssertTrue(item("found-a94").appears(within: 5))
                settle()
                capture("read-look-\(name)-4-find")
                scrollFound(to: "found-a4")
                tap("found-a4")
                settle(1.2)
                capture("read-look-\(name)-5-around")
                app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
                settle()
                app.buttons.matching(identifier: "panelDone").allElementsBoundByIndex.last!.tap()
                settle()
            }
            self.pose(.outer)
        }
    }
}

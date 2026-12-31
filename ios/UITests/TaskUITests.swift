import XCTest

/// Starting and ending work: a draft that keeps its place, a project where nobody is any more, several
/// sessions closed at once, and a task that another assistant goes on with.
/// Pictures: HL_LOOK light or dark, HL_POSE outer or wide, HL_TYPE a size of text.
final class TaskUITests: WalkCase {
    private var host: TalkHost!
    private var lab: WebLab?
    private let tail = String(UUID().uuidString.prefix(6))
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }
    private var place: String { ProcessInfo.processInfo.environment["HL_POSE"] ?? "outer" }
    private var a: String { "term_a" + tail }
    private var b: String { "term_b" + tail }

    override func setUpWithError() throws {
        try super.setUpWithError()
        if hasHinge, place == "wide" { pose(.wide) }
        host = try TalkHost()
        host.models = ["claude": [["model": "comet", "label": "Comet 3", "efforts": ["low", "medium", "high"], "effort": "high"],
                                  ["model": "pebble", "label": "Pebble 1", "efforts": ["low", "medium"], "effort": "medium"]],
                       "codex": [["model": "quill", "label": "Quill 2", "efforts": ["low", "high"], "effort": "high"]]]
        host.past = []
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
        lab?.stop()
    }

    // MARK: Helpers

    private func add(_ id: String, _ title: String, in folder: String, _ more: TalkHost.Message = [:], agent: String = "claude", on other: TalkHost? = nil) {
        let host = other ?? self.host!
        host.add(id, agent: agent, title: title, items: [
            TalkHost.item("u" + id, "user", ["text": "请把 \(title) 做完，最后跑一遍测试。"]),
            TalkHost.item("a" + id, "assistant", ["text": "已经改好了，测试也都通过。"])])
        let name = folder.split(separator: "/").last.map(String.init) ?? folder
        host.change(id, (["folder": name, "path": folder] as TalkHost.Message).merging(more) { $1 })
    }

    private func start(_ more: String...) {
        let size = ProcessInfo.processInfo.environment["HL_TYPE"].map { ["-UIPreferredContentSizeCategoryName", $0] } ?? []
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look] + size + more
        app.launch()
        wait("inboxTitle", 12)
    }

    private func shot(_ name: String, after pause: TimeInterval = 1) {
        guard ProcessInfo.processInfo.environment["HL_SHOTS"] != nil else { return }
        settle(pause)
        let type = ProcessInfo.processInfo.environment["HL_TYPE"] == nil ? "" : "-large"
        capture("tasks-\(name)-\(place)-\(look)\(type)")
    }

    private func says(_ id: String, _ text: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (label CONTAINS %@ OR value CONTAINS %@)", id, text, text)).firstMatch
        XCTAssertTrue(match.appears(within: seconds), "\(id) does not say “\(text)”, but “\(item(id).exists ? item(id).label : "nothing")”", file: file, line: line)
    }

    private func choose(_ entry: String, file: StaticString = #filePath, line: UInt = #line) {
        let button = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", entry)).firstMatch
        XCTAssertTrue(button.appears(within: 4), "“\(entry)” is not offered", file: file, line: line)
        button.tapAtRest()
    }

    private func newTask(in id: String) {
        find("session-\(id)")
        item("session-\(id)").press(forDuration: 1.1)
        choose("在这里开新任务")
        wait("taskDraft")
    }

    private var text: String? { item("taskDraft").value as? String }

    // MARK: Drafts

    func testADraftKeepsWhatItWasMeantFor() {
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Lumen", in: "~/work/lumen")
        start()
        newTask(in: b)
        tap("agent-codex")
        item("taskDraft").tap()
        item("taskDraft").enter("tidy up")
        says("folder", "lumen")
        tap("panelDone")
        gone("taskDraft")
        newTask(in: a)
        XCTAssertEqual(text, "tidy up")
        says("folder", "lumen")
        XCTAssertTrue(item("agent-codex").isSelected)
        shot("draft-elsewhere")
        // One way to where the finger was.
        tap("otherDrafts")
        settle()
        shot("draft-menu")
        choose("改到 atlas")
        says("folder", "atlas")
        XCTAssertEqual(text, "tidy up")
        tap("panelDone")
        gone("taskDraft")
        app.terminate()
        start()
        tap("newTask")
        XCTAssertEqual(wait("taskDraft").value as? String, "tidy up")
        says("folder", "atlas")
        tap("panelDone")
        gone("taskDraft")
        // Its session is closed on the Mac, which cannot say more.
        host.remove(a)
        settle()
        tap("newTask")
        says("taskIssue", "atlas")
        XCTAssertEqual(text, "tidy up")
        says("folder", "还没有选")
        XCTAssertFalse(item("startTask").isEnabled)
        shot("draft-gone")
        tap("folder")
        choose("lumen")
        gone("taskIssue")
        XCTAssertTrue(item("startTask").isEnabled)
    }

    func testAFailedStartIsNotJoinedToTheNextText() {
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Lumen", in: "~/work/lumen")
        start()
        host.refuse("rejected", "unavailable", "Codex 没有启动。")
        newTask(in: b)
        tap("agent-codex")
        item("taskDraft").tap()
        item("taskDraft").enter("the first one")
        tap("startTask")
        wait("launchPutBack")
        newTask(in: a)
        tap("agent-claude")
        item("taskDraft").tap()
        item("taskDraft").enter("the second one")
        tap("panelDone")
        gone("taskDraft")
        shot("failed")
        app.swipeDown()
        tap("launchPutBack")
        wait("taskDraft")
        XCTAssertEqual(text, "the first one", "Alone")
        says("folder", "lumen")
        XCTAssertTrue(item("agent-codex").isSelected)
        says("otherDrafts", "另有 1 份草稿")
        shot("two-drafts")
        tap("otherDrafts")
        settle()
        shot("two-drafts-menu")
        choose("the second one")
        XCTAssertTrue(eventually(4) { self.text == "the second one" })
        says("folder", "atlas")
        XCTAssertTrue(item("agent-claude").isSelected)
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 2 })
        XCTAssertEqual(host.launches.last?["text"] as? String, "the second one")
        XCTAssertEqual(host.launches.last?["ref"] as? String, a)
    }

    // MARK: Folders

    private func folders() {
        host.folders = [["ref": "f_1", "name": "api", "path": "~/work/shop/api", "at": 1_790_000_300_000],
                        ["ref": "f_2", "name": "api", "path": "~/work/atlas/api", "at": 1_790_000_200_000],
                        ["ref": "f_3", "name": "lumen", "path": "~/work/lumen", "at": 1_790_000_100_000, "open": true],
                        ["ref": "f_4", "name": "kites", "path": "~/work/kites", "at": 1_790_000_000_000]]
    }

    func testATaskStartsWhereNobodyIs() {
        folders()
        add(b, "Lumen", in: "~/work/lumen")
        start()
        newTask(in: b)
        item("taskDraft").enter("go on there")
        tap("folder")
        wait("folderText")
        XCTAssertTrue(labelled("最近用过").appears(within: 4))
        let equal = app.descendants(matching: .any).matching(identifier: "folder-api")
        XCTAssertTrue(equal.element(boundBy: 1).appears(within: 4), "Both are offered")
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "folder-lumen").count, 1, "Open and used before: once")
        shot("folders")
        // A path that is not there selects no namesake.
        item("folderText").enter("~/nowhere/api\n")
        settle()
        XCTAssertTrue(item("folderText").exists)
        XCTAssertTrue(labelled("没有这个路径").exists)
        shot("folders-no-path")
        item("folderText").enter(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 13))
        item("folderText").enter("~/work/kites\n")
        gone("folderText")
        says("folder", "kites")
        tap("folder")
        wait("folderText").enter("api")
        app.buttons.matching(NSPredicate(format: "identifier == 'folder-api' AND label CONTAINS 'atlas'")).firstMatch.tapAtRest()
        says("folder", "在 atlas 里")
        shot("folder-recent")
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        let launch = host.launches[0]
        XCTAssertEqual(launch["folder"] as? String, "f_2")
        XCTAssertEqual(launch["text"] as? String, "go on there")
        XCTAssertNil(launch["ref"])
        XCTAssertNil(launch["path"])
        XCTAssertNil(launch["folderKey"])
    }

    /// Everything is closed. The task goes on where the last one was, with no more taps than ever.
    func testTheLastProjectIsStillThereWhenAllIsClosed() {
        folders()
        add(b, "Lumen", in: "~/work/lumen")
        start()
        newTask(in: b)
        tap("agent-claude")
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        host.remove(b)
        host.remove("term_new1")
        app.terminate()
        start()
        tap("newTask")
        wait("taskDraft")
        says("folder", "lumen")
        XCTAssertTrue(eventually(4) { self.item("startTask").isEnabled })
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 2 })
        XCTAssertEqual(host.launches.last?["folder"] as? String, "f_3")
    }

    /// The Mac is still reading its conversations when the panel opens.
    func testAFolderIsNotSaidToBeGoneTooEarly() {
        folders()
        add(b, "Lumen", in: "~/work/lumen")
        start()
        newTask(in: b)
        item("taskDraft").enter("go on there")
        tap("panelDone")
        gone("taskDraft")
        host.remove(b)
        let asked = host.folderAsks
        host.firstFolders = [[]]
        tap("newTask")
        XCTAssertEqual(wait("taskDraft").value as? String, "go on there")
        XCTAssertFalse(item("taskIssue").exists)
        shot("folder-checking", after: 0.3)
        says("folder", "lumen")
        XCTAssertTrue(eventually(6) { self.item("startTask").isEnabled })
        XCTAssertFalse(item("taskIssue").exists)
        XCTAssertEqual(host.folderAsks, asked + 2)
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        XCTAssertEqual(host.launches[0]["folder"] as? String, "f_3")
        XCTAssertEqual(host.launches[0]["text"] as? String, "go on there")
    }

    /// As in the Finder: in, back, by the way above, a new one, and a task where nobody has ever been.
    func testWalkThroughTheFoldersOfTheMac() {
        folders()
        add(a, "Atlas site", in: "~/work/atlas")
        host.tree = ["~": ["Desktop", "Documents", "Downloads", "Music", "work"], "~/work": ["atlas", "kites", "lumen", "notes 2026"],
                     "~/work/atlas": ["docs", "src"], "~/work/atlas/src": (1...16).map { "part \($0)" }, "~/work/kites": [], "~/Documents": ["Papers"]]
        host.closed = ["~/Desktop": "waiting", "~/Downloads": "denied"]
        start()
        newTask(in: a)
        item("taskDraft").enter("begin here")
        tap("folder")
        tap("folderBrowse")
        // It opens where the task would start now.
        wait("spot-src")
        shot("walk-atlas", after: 0.5)
        tap("spot-src")
        wait("folderFilter").tapAtRest()
        item("folderFilter").enter("part 1")
        XCTAssertTrue(eventually(3) { !self.item("spot-part 2").exists && self.item("spot-part 10").exists })
        shot("walk-found", after: 0.5)
        tap("folderUp")
        wait("spot-docs")
        app.buttons["work"].firstMatch.tapAtRest()
        wait("spot-kites")
        shot("walk-work", after: 0.5)
        tap("spot-kites")
        XCTAssertTrue(app.staticTexts["里面没有文件夹"].appears(within: 4))
        tap("folderNew")
        wait("folderName").enter("spring")
        shot("walk-new", after: 0.5)
        tap("folderMake")
        XCTAssertTrue(eventually(4) { self.item("folderChoose").label.contains("spring") })
        XCTAssertEqual(host.madeFolders, ["spring"])
        tap("folderChoose")
        gone("folderChoose")
        says("folder", "spring")
        XCTAssertEqual(text, "begin here")
        shot("walk-chosen", after: 0.5)
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        XCTAssertEqual(host.launches[0]["folder"] as? String, "f_w~/work/kites/spring")
        XCTAssertEqual(host.launches[0]["text"] as? String, "begin here")
    }

    /// macOS keeps some folders closed, and asks for them on its own screen.
    func testFoldersThatTheMacKeepsClosed() {
        folders()
        add(a, "Atlas site", in: "…/a/long/way/atlas")
        host.tree = ["~": ["Desktop", "Documents", "Downloads", "work"], "~/Desktop": ["Pictures"]]
        host.closed = ["~/Desktop": "waiting", "~/Downloads": "denied"]
        start()
        tap("newTask")
        tap("folder")
        tap("folderBrowse")
        wait("spot-Desktop")
        shot("walk-places", after: 0.5)
        tap("spot-Desktop")
        XCTAssertTrue(item("folderRetry").appears(within: 4))
        shot("walk-waiting", after: 0.5)
        host.closed["~/Desktop"] = nil
        tap("folderRetry")
        wait("spot-Pictures")
        tap("folderPlaces")
        tap("spot-Downloads")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS '隐私与安全性'")).firstMatch.appears(within: 4))
        XCTAssertFalse(item("folderChoose").exists)
        tap("folderUp")
        wait("folderText")
    }

    /// The folder on the screen is meant from the first letter on, whatever the Mac says about it later.
    func testAFolderDoesNotChangeUnderTheWords() {
        folders()
        add(b, "Lumen", in: "~/work/lumen")
        add(a, "Atlas site", in: "~/work/atlas")
        start()
        newTask(in: b)
        tap("agent-claude")
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        host.remove(b)
        host.remove("term_new1")
        app.terminate()
        host.folders = [["ref": "f_4", "name": "kites", "path": "~/work/kites", "at": 1_790_000_000_000]]
        host.folderTakes = 5
        start()
        tap("newTask")
        wait("taskDraft")
        says("folder", "lumen")
        item("taskDraft").enter("go on there")
        XCTAssertTrue(item("taskIssue").appears(within: 14), "It says that it has not found it")
        says("taskIssue", "lumen")
        XCTAssertFalse(item("folder").label.contains("atlas"))
        XCTAssertFalse(item("startTask").isEnabled)
        XCTAssertEqual(text, "go on there")
        host.folderTakes = 0
        tap("panelDone")
        gone("taskDraft")
        tap("newTask")
        XCTAssertTrue(item("taskIssue").appears(within: 8))
        says("taskIssue", "lumen")
        XCTAssertEqual(host.launches.count, 1)
    }

    /// Two folders of one name whose ways are too long to be said: the sessions are the choice.
    func testTheRowsStandStillWhileNewsComes() {
        host.folders = []
        add(a, "First one", in: "…/a/very/long/way/api", ["lastAt": 1_790_000_300_000])
        add(b, "Second one", in: "…/another/long/way/api", ["lastAt": 1_790_000_200_000])
        add("term_c" + tail, "Lumen", in: "~/work/lumen", ["lastAt": 1_790_000_100_000])
        start()
        tap("newTask")
        wait("taskDraft")
        tap("folder")
        wait("folderText")
        let names = ["First one", "Second one"].map { name in app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'folder-' AND label CONTAINS %@", "同目录 · \(name)")).firstMatch }
        for name in names { XCTAssertTrue(name.appears(within: 4)) }
        settle()
        let before = names.map(\.frame.minY), lumen = item("folder-lumen").frame.minY
        XCTAssertLessThan(before[0], before[1])
        host.change("term_c" + tail, ["lastAt": 1_790_000_900_000])
        host.change(b, ["lastAt": 1_790_000_800_000])
        settle(1.5)
        XCTAssertEqual(names.map(\.frame.minY), before, "Nothing moves under the finger")
        XCTAssertEqual(item("folder-lumen").frame.minY, lumen)
    }

    // MARK: Closing several

    /// Another conversation goes on in the terminal of one that was chosen.
    func testWhatWasNamedIsWhatIsClosed() {
        several()
        start()
        tap("inboxMore")
        choose("关闭几个会话")
        tap("sweepAll")
        tap("sweepNext")
        says("sweepName", "Atlas site")
        host.change(a, ["key": "somebody-else", "title": "Invoices"])
        XCTAssertTrue(labelled("另一个对话").appears(within: 4) || app.descendants(matching: .any).matching(NSPredicate(format: "value CONTAINS '另一个对话'")).firstMatch.appears(within: 2))
        XCTAssertTrue(labelled("Atlas site").exists, "By the name that was chosen")
        shot("close-replaced")
        tap("sweepConfirm")
        XCTAssertTrue(eventually(8) { self.host.closes.count == 2 })
        says("sweepLeft", "另一个对话", 8)
        XCTAssertEqual(Set(host.closes.compactMap { $0["id"] as? String }), [b, c])
        tap("panelDone")
        find("session-\(a)")
    }

    func testTheOneThatWasNamedIsClosed() {
        add(a, "Atlas site", in: "~/work/atlas")
        start()
        find("session-\(a)")
        item("session-\(a)").press(forDuration: 1.1)
        choose("关闭会话")
        says("closeNote", "对话记录会留在 Mac 上")
        host.change(a, ["key": "somebody-else", "title": "Invoices"])
        says("closeNote", "另一个对话")
        XCTAssertFalse(item("closeConfirm").exists)
        shot("close-one-replaced")
        tap("closeCancel")
        XCTAssertTrue(host.closes.isEmpty)
        // Chosen anew it can go.
        item("session-\(a)").press(forDuration: 1.1)
        choose("关闭会话")
        tap("closeConfirm")
        XCTAssertTrue(eventually(6) { self.host.closes.count == 1 })
        XCTAssertEqual(host.closes.first?["key"] as? String, "somebody-else")
    }

    private var c: String { "term_c" + tail }
    private var d: String { "term_d" + tail }

    private func several() {
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Lumen", in: "~/work/lumen", agent: "codex")
        add(c, "Harbor notes", in: "~/work/harbor", ["state": "idle"], agent: "agy")
        add(d, "Night build", in: "~/work/kites", ["background": 2])
        add("term_e" + tail, "Search index", in: "~/work/kites", ["state": "working", "turn": "working"])
        host.addWithoutRecord("term_s" + tail, title: "Shell", ["agent": "shell", "state": "shell"])
    }

    func testSeveralAreClosedWithOneReview() {
        several()
        host.keeps = [b: ("busy", "它刚刚又开始工作了，没有关闭。")]
        start()
        tap("inboxMore")
        choose("关闭几个会话")
        for id in [a, b, c] { wait("sweep-\(id)") }
        for id in [d, "term_e" + tail, "term_s" + tail] { XCTAssertFalse(item("sweep-\(id)").exists, id) }
        XCTAssertFalse(item("sweepNext").isEnabled, "Nothing is chosen by itself")
        shot("close-choose")
        tap("sweepAll")
        tap("sweep-\(c)")
        tap("sweepNext")
        says("sweepName", "Atlas site")
        XCTAssertTrue(labelled("在 lumen").exists)
        XCTAssertFalse(item("sweep-\(c)").exists)
        XCTAssertTrue(host.closes.isEmpty)
        shot("close-review")
        host.closeTakes = 0.6
        tap("sweepConfirm")
        shot("close-under-way")
        says("sweepLeft", "又开始工作了", 8)
        shot("close-result")
        XCTAssertEqual(Set(host.closes.compactMap { $0["id"] as? String }), [a, b])
        XCTAssertEqual(host.closes.compactMap { $0["working"] as? Bool }, [false, false])
        tap("panelDone")
        gone("session-\(a)")
        find("session-\(b)")
        find("session-\(c)")
        // What was said is not said again.
        tap("inboxMore")
        choose("关闭几个会话")
        wait("sweepAll")
        XCTAssertFalse(item("sweepLeft").exists)
    }

    /// Nobody can say what became of the first one. The next list does.
    func testAnUnansweredCloseIsSettledByTheNextList() {
        several()
        start()
        tap("inboxMore")
        choose("关闭几个会话")
        tap("sweepAll")
        tap("sweepNext")
        host.closesSilently = true
        tap("sweepConfirm")
        says("sweepState", "1 个不确定", 30)
        says("sweepState", "留下 2 个")
        shot("close-unsure")
        host.close(false)
        says("sweepState", "关闭了 1 个，留下 2 个", 30)
        XCTAssertEqual(host.closes.count, 1, "Nothing is closed again by itself")
        tap("panelDone")
        gone("sweepState")
    }

    /// Text that somebody has written at the Mac and not sent.
    func testUnsentTextOnTheMacIsKept() {
        several()
        host.keeps = [a: ("draft", "Mac 的输入框里还有没发的字，没有关闭。")]
        start()
        tap("inboxMore")
        choose("关闭几个会话")
        tap("sweepAll")
        tap("sweepNext")
        tap("sweepConfirm")
        says("sweepLeft", "还有没发的字", 10)
        XCTAssertEqual(host.closes.compactMap { $0["clean"] as? Bool }, [true, true, true])
        shot("close-mac-draft")
        tap("panelDone")
        find("session-\(a)")
        // Alone it is asked about as ever.
        item("session-\(a)").press(forDuration: 1.1)
        choose("关闭会话")
        tap("closeConfirm")
        XCTAssertTrue(eventually(6) { self.host.closes.count == 4 })
        XCTAssertNil(host.closes.last?["clean"])
    }

    func testOneThatWorksAgainIsLeftOut() {
        several()
        start()
        tap("inboxMore")
        choose("关闭几个会话")
        tap("sweepAll")
        tap("sweepNext")
        wait("sweepConfirm")
        host.change(a, ["state": "working", "turn": "working"])
        XCTAssertTrue(labelled("又开始工作了").appears(within: 4))
        tap("sweepConfirm")
        XCTAssertTrue(eventually(8) { self.host.closes.count == 2 })
        settle()
        XCTAssertEqual(Set(host.closes.compactMap { $0["id"] as? String }), [b, c])
        says("sweepLeft", "Atlas site")
    }

    func testTheTasksInTheBackgroundAreNamed() {
        several()
        start()
        find("session-\(d)")
        item("session-\(d)").press(forDuration: 1.1)
        choose("关闭会话")
        says("closeNote", "2 个任务")
        XCTAssertTrue(labelled("Claude Code 在 kites").exists)
        shot("close-background")
        tap("closeConfirm")
        XCTAssertTrue(eventually(6) { self.host.closes.count == 1 })
        XCTAssertEqual(host.closes.first?["working"] as? Bool, false, "A turn that begins now is no part of what was said")
    }

    // MARK: Two Macs

    private func row(_ title: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'session-' AND label CONTAINS %@", title)).firstMatch
    }

    func testWithTwoMacsEachThingStaysWithItsOwn() throws {
        let other = try TalkHost()
        defer { other.stop() }
        (host.name, other.name) = ("Studio-Mac", "Reise-MacBook")
        for one in [host!, other] { one.folders = [] }
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Travel notes", in: "~/notes/travel", on: other)
        start("--second-port", String(other.port))
        XCTAssertTrue(row("Travel notes").appears(within: 12))
        row("Travel notes").press(forDuration: 1.1)
        choose("在这里开新任务")
        wait("taskDraft").enter("sort them")
        tap("panelDone")
        gone("taskDraft")
        // The session of the other one is named, and the text stays where it belongs.
        row("Atlas site").press(forDuration: 1.1)
        choose("在这里开新任务")
        wait("taskDraft")
        XCTAssertEqual(text, "sort them")
        says("folder", "travel")
        shot("two-macs-draft")
        tap("otherDrafts")
        choose("改到 atlas")
        says("folder", "atlas")
        XCTAssertEqual(text, "sort them")
        tap("panelDone")
        gone("taskDraft")
        tap("inboxMore")
        choose("关闭几个会话")
        tap("sweepAll")
        tap("sweepNext")
        XCTAssertTrue(app.descendants(matching: .any).matching(NSPredicate(format: "identifier == 'sweepName' AND value CONTAINS 'travel，Reise MacBook'")).firstMatch.appears(within: 4))
        shot("two-macs-review")
        tap("sweepConfirm")
        XCTAssertTrue(eventually(8) { self.host.closes.count == 1 && other.closes.count == 1 })
        gone("sweepState", 8)
        XCTAssertFalse(row("Atlas site").exists)
        XCTAssertFalse(row("Travel notes").exists)
    }

    // MARK: Handing on

    func testAnotherAssistantGoesOn() {
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Lumen", in: "~/work/lumen")
        start()
        newTask(in: b)
        item("taskDraft").enter("my own words")
        tap("panelDone")
        gone("taskDraft")
        find("session-\(a)")
        tap("session-\(a)")
        wait("draft", 10)
        tap("sessionMore")
        settle()
        shot("hand-menu")
        choose("交给另一个助手")
        wait("taskDraft")
        XCTAssertTrue(text?.contains("请把 Atlas site 做完，最后跑一遍测试。") == true, text ?? "")
        XCTAssertTrue(text?.contains("已经改好了，测试也都通过。") == true)
        XCTAssertFalse(text?.contains("my own words") == true)
        XCTAssertFalse(item("agent-claude").isSelected, "Somebody else")
        XCTAssertTrue(host.launches.isEmpty, "Nothing starts by itself")
        says("folder", "atlas")
        shot("hand")
        // Left without a change it leaves nothing behind.
        tap("panelDone")
        gone("taskDraft")
        tap("sessionMore")
        choose("在这里开新任务")
        wait("taskDraft")
        XCTAssertEqual(text, "my own words")
        says("folder", "lumen")
        tap("panelDone")
        gone("taskDraft")
        tap("sessionMore")
        choose("交给另一个助手")
        wait("taskDraft")
        tap("agent-codex")
        tap("startTask")
        XCTAssertTrue(eventually(6) { self.host.launches.count == 1 })
        XCTAssertEqual(host.launches[0]["kind"] as? String, "codex")
        XCTAssertEqual(host.launches[0]["ref"] as? String, a)
        XCTAssertTrue(host.sends.isEmpty, "The old session hears nothing of it")
        wait("draft", 10)
        if item("back").exists { tap("back") }
        find("session-\(a)")
        tap("newTask")
        wait("taskDraft")
        XCTAssertEqual(text, "my own words")
    }

    // MARK: A draft of files

    func testADraftWithOnlyFilesIsShown() throws {
        let lab = try WebLab()
        self.lab = lab
        host.lab = lab
        host.takesFiles = true
        add(a, "Atlas site", in: "~/work/atlas")
        add(b, "Lumen", in: "~/work/lumen")
        start("--choose", "picture,document")
        find("session-\(a)")
        tap("session-\(a)")
        wait("draft", 10)
        tap("addFiles")
        choose("照片")
        wait("file-2")
        if item("back").exists { tap("back") }
        find("session-\(a)")
        says("session-\(a)", "草稿，2 个文件")
        XCTAssertFalse((item("session-\(b)").value as? String ?? "").contains("文件"))
        shot("files-draft")
    }
}

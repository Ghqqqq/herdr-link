import SwiftUI
import XCTest
@testable import HerdrLink

final class InboxTests: XCTestCase {
    private let hour: Int64 = 3_600_000
    /// 10:00 on some day, in the calendar of the test machine.
    private let morning = Calendar.current.date(bySettingHour: 10, minute: 0, second: 0, of: Date(timeIntervalSince1970: 1_790_000_000))!

    private func card(_ id: String, _ state: SessionCard.State, agent: AgentKind = .claude, title: String? = nil, folder: String = "atlas",
                      at: Int64 = 0, last: Int64? = nil, activity: String? = nil, preview: String? = nil, prompt: Prompt? = nil) -> SessionCard {
        SessionCard(id: id, agent: agent, title: title ?? id, folder: folder, state: state, stateAt: at, activity: activity, preview: preview,
                    lastItem: "i", lastAt: last, feed: agent == .shell ? .none : .ready, prompt: prompt)
    }

    // MARK: Groups

    func testALongListIsDividedByDays() {
        let now = morning.linkMilliseconds
        let ages: [Int64] = [1, 2, 11, 13, 20, 40, 60, 90, 200]
        let cards = ages.map { card("h\($0)", .done, last: now - $0 * hour) } + [card("run", .working, at: now)]
        let digest = InboxDigest(cards, now: morning)
        XCTAssertEqual(digest.groups.map(\.title), ["进行中", "最近", "昨天", "更早"])
        XCTAssertEqual(digest.groups[1].cards.map(\.id), ["h1", "h2", "h11"], "23:00 is recent at ten in the morning")
        XCTAssertEqual(digest.groups[2].cards.map(\.id), ["h13", "h20"])
        XCTAssertEqual(digest.groups.map(\.count), [1, nil, nil, nil])
        XCTAssertEqual(digest.recent.count, 9)
        XCTAssertEqual(InboxDigest(Array(cards.prefix(8)), now: morning).groups.map(\.title), ["最近"], "A short list stays whole")
    }

    func testAnsweredCardKeepsItsIdentityAsARow() {
        let ask = card("a", .needsYou, at: 1), other = card("b", .needsYou, at: 2)
        let before = InboxEntry.list(InboxDigest([ask, other]))
        let during = InboxEntry.list(InboxDigest([card("a", .working, at: 9), other], held: ["a": ask]))
        let after = InboxEntry.list(InboxDigest([card("a", .working, at: 9), other]))
        XCTAssertEqual(before.map(\.id), ["link", "a", "b"])
        XCTAssertEqual(during, before, "Nothing moves while the card says what happened")
        XCTAssertEqual(after.map(\.id), ["link", "b", "title-进行中", "a"])
        XCTAssertEqual(InboxEntry.list(InboxDigest([])).map(\.id), ["link", "empty"])
        XCTAssertEqual(Set(after.map(\.id)).count, after.count)
    }

    func testTheHeadOfAGroupDoesNotChangeWithItsRows() {
        let one = InboxEntry.list(InboxDigest([card("a", .working, activity: "one")]))
        let two = InboxEntry.list(InboxDigest([card("a", .working, activity: "two")]))
        XCTAssertEqual(one[1], two[1])
        XCTAssertNotEqual(one[2], two[2])
    }

    // MARK: Answered cards

    func testCardsWaitForTheFinger() {
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 0, sinceTouch: 0.6, others: true), 3.4, accuracy: 0.001)
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 3.4, sinceTouch: 4, others: true), 0)
        // A finger that scrolls starts again, for all of them.
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 9, sinceTouch: 0, others: true), 4)
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 0.2, sinceTouch: 0.8, others: false), 0.8, accuracy: 0.001)
        // Nobody looks at the list, or the same session asks again.
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 0, sinceTouch: 0, others: true, shown: false), 1)
        XCTAssertEqual(InboxCalm.wait(sinceDelivered: 0.4, sinceTouch: 0, others: true, asksAgain: true), 0.6, accuracy: 0.001)
    }

    // MARK: Rows

    func testResultJumpOnlyForMoreThanEightRowsOfWork() {
        let rows = (0..<9).map { card("r\($0)", $0 == 1 ? .working : .done) }
        func shows(_ count: Int, waiting: Int = 0) -> Bool {
            let asks = (0..<waiting).map { card("q\($0)", .needsYou) }
            return InboxDigest(asks + rows.prefix(count), unread: ["r0"]).showsResultJump
        }
        XCTAssertFalse(shows(3))
        XCTAssertFalse(shows(8))
        XCTAssertTrue(shows(9))
        XCTAssertFalse(shows(4, waiting: 2))
        XCTAssertTrue(shows(5, waiting: 2))
        XCTAssertFalse(InboxDigest(rows, unread: ["r1"]).showsResultJump)
        XCTAssertFalse(InboxDigest(rows).showsResultJump)
    }

    func testNextResultFollowsTheFifteenRowsAcrossTwoMacs() {
        let cards: [SessionCard] = (1...15).map { n in
            let state: SessionCard.State = n < 4 ? .needsYou : n < 8 ? .working : .done
            var session = card("s\(n)", state, at: Int64(n), last: Int64(16 - n), preview: "结果 \(n)")
            session.mac = n.isMultiple(of: 2) ? "A" : "B"
            return session
        }
        let stuck = ["s11": Stuck(first: "n", failed: 1)]
        let unread: Set<String> = ["s2", "s4", "s14", "s15"]
        var digest = InboxDigest(Array(cards.reversed()), unread: unread, stuck: stuck)
        XCTAssertEqual(digest.waiting.map(\.id), ["s1", "s2", "s3"])
        XCTAssertEqual(digest.recent.first?.id, "s11")
        XCTAssertEqual(digest.results, ["s14", "s15"])
        XCTAssertEqual(digest.nextResult(after: nil), "s14")
        XCTAssertEqual(digest.nextResult(after: "s14"), "s15")
        XCTAssertEqual(digest.nextResult(after: "s15"), "s14")
        let row = RowText(cards[13], title: "s14", unread: true, draft: "继续", files: 1)
        XCTAssertEqual(row.preview, "结果 14")
        XCTAssertEqual(row.line, "继续")
        XCTAssertTrue(row.isDraft)
        XCTAssertEqual(row.files, 1)
        let failed = RowText(cards[10], title: "s11", unread: true, draft: "留着", stuck: stuck["s11"])
        XCTAssertEqual(failed.preview, "结果 11")
        XCTAssertEqual(failed.alert, "有消息没发出去")
        digest = InboxDigest(cards, unread: ["s10", "s15"], stuck: stuck)
        XCTAssertEqual(digest.nextResult(after: "s14"), "s15")
        digest = InboxDigest(cards, unread: ["s2", "s4"], stuck: stuck)
        XCTAssertTrue(digest.results.isEmpty)
        XCTAssertNil(digest.nextResult(after: "s15"))
    }

    func testFailedWorkersComeFirstEvenWithALongDraft() {
        var working = card("a", .working)
        working.crew = CrewCounts(running: 14, waiting: 11, done: 20, failed: 12)
        let row = RowText(working, title: "a", unread: false, draft: String(repeating: "等一等", count: 30))
        XCTAssertEqual(row.line, "12 个没做完，14 个在跑，11 个等主会话")
        XCTAssertTrue(row.footer.contains("有草稿"))
    }

    @MainActor func testSendingTheOnlyFileClearsTheInboxCount() {
        let rig = Rig(), card = rig.card()
        let file = Attachment(id: "f", name: "file.txt", kind: "text/plain", size: 1, at: rig.clock.now.linkMilliseconds)
        var record = PhoneRecord(address: rig.address)
        record.attach([file], to: card.id, for: DraftRecipient(card))
        rig.disk.record = record
        let store = rig.make(), chat = store.conversation(card.id)
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "files"]))
        rig.current.inbox([card])
        chat.open()
        store.brought(file.id, as: "f_" + String(repeating: "a", count: 32))
        XCTAssertEqual(store.draftFiles[card.id], 1)
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertNil(store.draftFiles[card.id])
    }

    func testRowUsesWhatIsKnown() {
        let now = morning.linkMilliseconds
        let bare = RowText(card("a", .done, agent: .agy, title: "agy", last: now, preview: "**Done.** Nothing left."), title: "agy", unread: false, now: morning)
        XCTAssertEqual(bare.title, "Antigravity")
        XCTAssertEqual(bare.line, "Done. Nothing left.")
        XCTAssertEqual(bare.footer, "已完成，在 atlas", "The assistant is not written twice")
        XCTAssertEqual(bare.time, Words.clock(morning))

        let read = RowText(card("a", .done, title: "Release", preview: "ok"), title: "Release", unread: false)
        XCTAssertNil(read.line, "What was read is not repeated")
        XCTAssertEqual(read.footer, "已完成，Claude Code 在 atlas")
        let new = RowText(card("a", .done, title: "Release", preview: "ok"), title: "Release", unread: true)
        XCTAssertEqual(new.line, "ok")
        XCTAssertTrue(new.isNew)
        XCTAssertTrue(new.footer.hasPrefix("新结果，"))

        let live = RowText(card("a", .working, title: "Release", activity: "Bash: swift test"), title: "Release", unread: false)
        XCTAssertEqual(live.line, "Bash: swift test")
        XCTAssertNil(live.time)
        XCTAssertEqual(RowText(card("s", .shell, agent: .shell, title: "zsh"), title: "zsh", unread: false).footer, "在 atlas")
        XCTAssertEqual(RowText(card("s", .shell, agent: .shell, title: "build", folder: ""), title: "build", unread: false).footer, "终端")
    }

    func testDraftStandsInTheRow() {
        let done = RowText(card("a", .done, title: "Release", preview: "ok"), title: "Release", unread: true, draft: "\n  再查一次\n然后")
        XCTAssertTrue(done.isDraft)
        XCTAssertEqual(done.line, "再查一次")
        let live = RowText(card("a", .working, title: "Release", activity: "test"), title: "Release", unread: false, draft: "later")
        XCTAssertEqual(live.line, "test", "What runs is more important")
        XCTAssertEqual(live.footer, "有草稿，Claude Code 在 atlas")
        XCTAssertFalse(RowText(card("a", .done), title: "x", unread: false, draft: " \n ").isDraft)
    }

    func testDaysInRows() {
        let at = morning.addingTimeInterval(-13 * 3600)
        let yesterday = card("a", .done, last: at.linkMilliseconds)
        XCTAssertEqual(RowText(yesterday, title: "a", unread: false, now: morning).time, "昨天")
        XCTAssertEqual(RowText(yesterday, title: "a", unread: false, day: .yesterday, now: morning).time, Words.clock(at))
    }

    func testFlatLines() {
        XCTAssertEqual(RowText.flat("\r\n \t\u{2028}\u{3000}\n  - **标题**  \r\n" + String(repeating: "余文\n", count: 3000)), "标题")
        XCTAssertEqual(RowText.flat("\r\n \t\n**\nnext"), "")
        XCTAssertEqual(RowText.flat("\n\n## Summary\ntext"), "Summary")
        XCTAssertEqual(RowText.flat("- `a` and **b**"), "a and b")
        XCTAssertEqual(RowText.flat("#42 is fixed"), "#42 is fixed")
        XCTAssertEqual(RowText.flat("__init__.py"), "__init__.py")
        XCTAssertEqual(RowText.flat("   "), "")
    }

    func testNamesThatSayNothing() {
        XCTAssertTrue(RowText.saysNothing("agy", .agy))
        XCTAssertTrue(RowText.saysNothing(" Claude Code ", .claude))
        XCTAssertTrue(RowText.saysNothing("", .codex))
        XCTAssertFalse(RowText.saysNothing("codex", .claude), "Somebody chose that name")
        XCTAssertFalse(RowText.saysNothing("codex plan", .codex))
    }

    // MARK: New task

    private func folder(_ name: String, _ like: SessionID?, path: String? = nil) -> Launches.Folder { .init(name: name, like: like, path: path) }

    func testTheTaskStartsWhereTheUserIs() {
        let cards = [card("a", .done, folder: "atlas", last: 1), card("b", .done, folder: "lumen", last: 9), card("c", .done, folder: "lumen", last: 3)]
        let folders = Launches.folders(cards)
        func start(_ here: SessionID?, _ last: Launches.Folder?) -> Launches.Folder { Launches.start(folders, sessions: cards, here: here, last: last) }
        XCTAssertEqual(start("c", folder("atlas", "a")), folder("lumen", "c"))
        XCTAssertEqual(start(nil, folder("atlas", "gone")).like, "a")
        XCTAssertEqual(start(nil, folder("lumen", "c")).like, "c", "Beside the same session as last time")
        XCTAssertEqual(start("gone", folder("gone", "gone")).like, "b")
        XCTAssertEqual(start(nil, .home).title, "主目录")
        XCTAssertEqual(Launches.start(Launches.folders([]), sessions: [], here: nil, last: folder("atlas", "a")), .home)
    }

    private func at(_ path: String?, _ id: String, last: Int64) -> SessionCard {
        var card = card(id, .done, folder: path.map { String($0.split(separator: "/").last ?? "") } ?? "api", last: last)
        card.path = path
        return card
    }

    /// The reviewer's sequence: two projects have a folder called api, the panel
    /// is open for A, then B reports something.
    func testTheChosenFolderDoesNotFollowTheNews() {
        var cards = [at("~/work/a/api", "A", last: 9), at("~/work/b/api", "B", last: 5)]
        let chosen = Launches.start(Launches.folders(cards), sessions: cards, here: nil, last: nil)
        XCTAssertEqual(chosen.like, "A")
        XCTAssertEqual(chosen.parent, "a")
        cards[1].lastAt = 20
        XCTAssertEqual(Launches.folders(cards).first?.like, "B", "The list has a new order")
        XCTAssertTrue(Launches.isThere(chosen, cards), "The choice is still good, and it is still A")
        XCTAssertFalse(Launches.isThere(chosen, [cards[1]]), "A was closed: choose again")
        cards[0].path = "~/work/c/api"
        XCTAssertFalse(Launches.isThere(chosen, cards), "A went to another folder of the same name")
        // The last task was in a: b is not a replacement for it.
        XCTAssertEqual(Launches.start(Launches.folders(cards), sessions: cards, here: nil, last: folder("api", "A", path: "~/work/b/api")).like, "B")
    }

    func testTheHomeFolderIsAWord() {
        var card = SessionCard(id: "a", agent: .claude, title: "t", folder: "~", state: .idle, stateAt: 0, feed: .ready)
        XCTAssertEqual(Words.place(card), "Claude Code 在主目录")
        XCTAssertEqual(RowText(card, title: "t", unread: false).footer, "空闲，Claude Code 在主目录")
        card.folder = "atlas"
        XCTAssertEqual(Words.place(card), "Claude Code 在 atlas")
    }

    func testEqualNamesAreToldApart() {
        let cards = [at("~/a/x/api", "1", last: 9), at("~/b/x/api", "2", last: 8), at("~/b/x/api", "3", last: 7), at("~/web", "4", last: 6)]
        let folders = Launches.folders(cards)
        XCTAssertEqual(folders.map(\.like), ["1", "2", "4", nil], "Two sessions in one folder are one folder")
        XCTAssertEqual(folders.map(\.parent), ["a/x", "b/x", nil, nil])
        XCTAssertTrue(folders.allSatisfy { Launches.unclear($0, cards).isEmpty })
        XCTAssertEqual(Launches.parent("~/api", besides: ["~/work/api"]), "~")
        XCTAssertEqual(Launches.parent("~/work/api", besides: ["~/api"]), "work")
        XCTAssertEqual(Launches.find("~/b/x/api", in: folders).map(\.like), ["2"])
        XCTAssertEqual(Launches.find("api", in: folders).map(\.like), ["1", "2"])
    }

    /// A Mac that sends only the name: then the session says which folder it is.
    func testWithoutAPathTheSessionIsNamed() {
        let cards = [at(nil, "1", last: 9), at(nil, "2", last: 8), at("…/very/long/api", "3", last: 7), card("4", .done, folder: "web", last: 1)]
        let folders = Launches.folders(cards)
        XCTAssertEqual(folders.map(\.name), ["api", "web", "默认目录"])
        XCTAssertEqual(Launches.unclear(folders[0], cards).map(\.id), ["1", "2", "3"], "A path that was cut is not certain either")
        XCTAssertTrue(Launches.unclear(folders[1], cards).isEmpty)
        XCTAssertTrue(Launches.unclear(.home, cards).isEmpty)
        // It goes back to the Mac as it came.
        let cut = Launches.Folder(cards[2])
        XCTAssertNil(cut.path)
        XCTAssertEqual(cut.sent, "…/very/long/api")
        XCTAssertTrue(Launches.isThere(cut, cards))
        XCTAssertFalse(Launches.isThere(cut, [at("…/other/long/api", "3", last: 7)]))
    }

    func testFoldersAreFoundByLetters() {
        let folders = ["herdr-link", "Link", "atlas"].map { Launches.Folder(name: $0, like: $0) } + [.home]
        XCTAssertEqual(Launches.find("link", in: folders).map(\.name), ["Link", "herdr-link"])
        XCTAssertEqual(Launches.find("~/work/ATLAS/", in: folders).map(\.name), ["atlas"])
        XCTAssertEqual(Launches.find("主", in: folders).map(\.title), ["主目录"])
        XCTAssertEqual(Launches.find("  ", in: folders).count, 4)
        XCTAssertTrue(Launches.find("nope", in: folders).isEmpty)
    }

    @MainActor func testChoicesAndDraftOfATaskAreRemembered() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "InboxTests-\(UUID().uuidString)"))
        let store = AppStore(disk: TestDisk())
        let first = Launches(store: store, defaults: defaults)
        XCTAssertEqual(first.agent, .claude)
        first.agent = .codex
        first.draft = "写了一半"
        let second = Launches(store: store, defaults: defaults)
        XCTAssertEqual(second.agent, .codex)
        XCTAssertEqual(second.draft, "写了一半")
        XCTAssertEqual(second.draftLine, "写了一半")
    }

    @MainActor private func settle() async throws { for _ in 0..<5 { try await Task.sleep(for: .milliseconds(10)) } }

    /// The reviewer's first sequence: start while the phone still checks whether
    /// the connection survived the background.
    @MainActor func testATaskThatIsRefusedAtOnceKeepsItsText() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        app.launches.draft = "把测试补上"
        app.store.scene(.background)
        app.store.scene(.active)
        XCTAssertFalse(app.store.accepts)
        XCTAssertFalse(app.canAct, "Buttons wait for the answer to the first question")
        XCTAssertFalse(app.isOffline, "But the screen does not say that the Mac is gone")
        XCTAssertNotNil(app.launches.start(.claude, in: .home, app: app))
        try await settle()
        XCTAssertEqual(app.launches.draft, "把测试补上")
        XCTAssertTrue(app.launches.running.isEmpty)
        XCTAssertTrue(app.launches.problems.isEmpty, "It is told in the panel, not a second time in the inbox")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
    }

    @MainActor func testATaskOnItsWayTakesItsTextAlong() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        app.launches.draft = "把测试补上"
        XCTAssertNil(app.launches.start(.claude, in: folder("Atlas", rig.id), app: app))
        XCTAssertEqual(app.launches.draft, "")
        XCTAssertEqual(rig.disk.record?.launches?.values.first?.text, "把测试补上", "One step: never in neither place")
        XCTAssertNil(rig.disk.record?.taskDraft)
        XCTAssertEqual(app.launches.running.map(\.text), ["把测试补上"])
        // The Mac refuses it later, while the next one is being written.
        app.launches.draft = "das Nächste"
        rig.current.result(try XCTUnwrap(rig.current.sent("launch").first), "rejected")
        try await settle()
        XCTAssertTrue(app.launches.running.isEmpty)
        let problem = try XCTUnwrap(app.launches.problems.first)
        app.launches.take(problem)
        XCTAssertEqual(app.launches.draft, "把测试补上")
        XCTAssertEqual(app.launches.others.map(\.line), ["das Nächste"], "Two texts are never made one")
        XCTAssertTrue(app.launches.problems.isEmpty)
        XCTAssertEqual(rig.disk.record?.taskDraft, "把测试补上")
        XCTAssertEqual(rig.disk.record?.otherTasks?.map(\.text), ["das Nächste"])
    }

    /// The reviewer's second sequence: forget the Mac while a task is on its way,
    /// then pair another one.
    @MainActor func testNothingOfAForgottenMacReachesTheNext() async throws {
        let before = UserDefaults.standard.data(forKey: Launches.placeKey)
        defer { UserDefaults.standard.set(before, forKey: Launches.placeKey) }
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        app.launches.draft = "geheim"
        XCTAssertNil(app.launches.start(.claude, in: folder("Atlas", rig.id), app: app))
        XCTAssertEqual(app.launches.lastFolder?.name, "Atlas")
        let order = try XCTUnwrap(rig.current.sent("launch").first), old = rig.current
        app.launches.draft = "auch geheim"
        app.forget()
        XCTAssertTrue(app.launches.running.isEmpty)
        try app.store.pair("100.95.9.9")
        rig.current.welcome()
        rig.current.inbox([rig.card("other")])
        // The answer of the old Mac comes late.
        old.result(order, "rejected")
        try await settle()
        XCTAssertEqual(app.launches.draft, "")
        XCTAssertTrue(app.launches.running.isEmpty)
        XCTAssertTrue(app.launches.problems.isEmpty)
        XCTAssertNil(app.launches.lastFolder)
        XCTAssertNil(UserDefaults.standard.data(forKey: Launches.placeKey), "Not even the name of the folder")
        XCTAssertNil(app.router.route.session)
    }

    @MainActor func testTheFolderOfOneMacIsNotOfferedOnAnother() throws {
        let before = UserDefaults.standard.data(forKey: Launches.placeKey)
        defer { UserDefaults.standard.set(before, forKey: Launches.placeKey) }
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        XCTAssertNil(app.launches.start(.shell, in: folder("Atlas", rig.id), app: app))
        // Paired over without forgetting first.
        try app.store.pair("100.95.9.9")
        XCTAssertNil(app.launches.lastFolder)
    }

    @MainActor func testATaskNeverStartsBesideASessionThatIsGone() throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        app.launches.draft = "x"
        rig.current.inbox([rig.card("other")])
        XCTAssertEqual(app.launches.start(.claude, in: folder("Atlas", rig.id), app: app), Launches.moved)
        XCTAssertEqual(app.launches.draft, "x")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
    }

    /// The reviewer's sequence: the order waits for the disk, the same session goes
    /// from A/api to B/api, then the disk is ready.
    @MainActor func testATaskIsNotSentWhenItsSessionMovesMeanwhile() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        var ref = rig.card()
        ref.folder = "api"
        ref.path = "~/A/api"
        rig.current.inbox([ref])
        app.launches.draft = "把测试补上"
        rig.disk.holdWrites = true
        XCTAssertNil(app.launches.start(.claude, in: Launches.Folder(ref), app: app))
        ref.path = "~/B/api"
        rig.current.inbox([ref])
        rig.disk.holdWrites = false
        let waiting = rig.disk.writes
        rig.disk.writes = []
        waiting.forEach { $0(true) }
        try await settle()
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        try expectEmptyChoice(app, ref)
    }

    /// The Mac finds the move first. The order names the folder that was on the screen.
    @MainActor func testTheMacRefusesAFolderThatIsNotTheOneOnTheScreen() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        var ref = rig.card()
        ref.folder = "api"
        ref.path = "~/A/api"
        rig.current.inbox([ref])
        app.launches.draft = "把测试补上"
        XCTAssertNil(app.launches.start(.claude, in: Launches.Folder(ref), from: .session, app: app))
        let order = try XCTUnwrap(rig.current.sent("launch").first)
        XCTAssertEqual(order.path, "~/A/api")
        rig.current.emit(HostMessage(type: "result", id: order.ref, nonce: order.nonce, status: "rejected", code: "changed", message: "变了"))
        for _ in 0..<20 where app.launches.comeback == nil { await Task.yield() }
        XCTAssertEqual(app.launches.comeback, .session, "The panel opens where it was")
        app.launches.resume()
        try await settle()
        try expectEmptyChoice(app, ref)
    }

    @MainActor private func expectEmptyChoice(_ app: AppModel, _ ref: SessionCard, line: UInt = #line) throws {
        XCTAssertEqual(app.launches.draft, "把测试补上", "The text stands in the panel again", line: line)
        XCTAssertTrue(app.launches.mustChoose, line: line)
        XCTAssertTrue(app.launches.running.isEmpty, line: line)
        XCTAssertTrue(app.launches.problems.isEmpty, line: line)
        XCTAssertNil(app.router.route.session, line: line)
        // Not even the right folder starts before it was chosen again.
        XCTAssertEqual(app.launches.start(.claude, in: .home, app: app), Launches.moved, line: line)
        app.launches.chose()
        XCTAssertNil(app.launches.start(.claude, in: .home, app: app), line: line)
        // Nothing of it reaches the next Mac.
        _ = app.launches.start(.claude, in: folder("gone", "gone"), app: app)
        XCTAssertTrue(app.launches.mustChoose, line: line)
        app.forget()
        XCTAssertFalse(app.launches.mustChoose, line: line)
    }

    // MARK: Unsent text without a session

    /// The reviewer's sequence: the message is in the record of the Mac, its outcome
    /// is unknown, then the pane is closed.
    @MainActor func testTextThatMayHaveArrivedIsNotCalledUnsent() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        rig.current.inbox([rig.card(), rig.card("other")])
        let chat = app.store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        chat.draft = "打包"
        chat.send(.submit)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2",
                                     items: [FeedItem(id: "u1", kind: .user, at: 1, text: "打包", nonce: sent.nonce)], turn: .working))
        rig.current.result(sent, "unknown")
        rig.current.inbox([rig.card("other")])
        try await settle()
        let left = try XCTUnwrap(app.store.leftovers.first)
        XCTAssertTrue(left.isUncertain)
        XCTAssertEqual(LeftoverWords.title(left), "有段文字可能已经送到了")
        XCTAssertTrue(LeftoverWords.explanation(left, isTerminal: false).contains("可能已经送到了"))
        XCTAssertFalse(LeftoverWords.explanation(left, isTerminal: false).contains("没有发出去"))
        XCTAssertFalse(app.store.moveLeftover(left, to: rig.card("other")))
        XCTAssertEqual(app.store.conversation("other").draft, "")
        XCTAssertTrue(app.store.discardLeftover(left.id))
        XCTAssertTrue(app.store.leftovers.isEmpty)
    }

    /// The reviewer's sequence: the menu shows Codex, then Claude runs there.
    @MainActor func testTextIsNotMovedToWhatReplacedTheShownSession() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        rig.current.inbox([rig.card(), rig.card("other")])
        app.store.conversation(rig.id).draft = "nur für Codex"
        var shown = rig.card("other")
        shown.key = "k1"
        rig.current.inbox([shown])
        try await settle()
        let left = try XCTUnwrap(app.store.leftovers.first)
        XCTAssertFalse(left.isUncertain)
        var now = shown
        now.agent = .claude
        now.key = "k2"
        rig.current.inbox([now])
        XCTAssertFalse(app.store.moveLeftover(left, to: shown))
        XCTAssertFalse(LeftoverWords.isSame(shown, now), "Then the panel says that the session has changed")
        XCTAssertEqual(app.store.conversation("other").draft, "")
        XCTAssertEqual(app.store.leftovers, [left], "The text is still there")
        XCTAssertTrue(app.store.moveLeftover(left, to: now))
    }

    /// The reviewer's sequence: a message queued offline and a draft, then the
    /// pane is closed on the Mac, then the link comes back.
    @MainActor func testUnsentTextOfAClosedSessionIsOffered() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        rig.current.inbox([rig.card(), rig.card("other"), card("sh", .shell, agent: .shell)])
        rig.current.closed?(nil)
        let chat = app.store.conversation(rig.id)
        chat.draft = "erstens"
        chat.send(.submit)
        chat.draft = "zweitens"
        XCTAssertTrue(app.store.leftovers.isEmpty, "Offline nobody knows")
        rig.current.welcome()
        rig.current.inbox([rig.card("other"), card("sh", .shell, agent: .shell)])
        // The queued message goes to the pane it was written for, and the Mac says that it is gone.
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(sent.id, rig.id)
        rig.current.emit(HostMessage(type: "result", id: sent.id, nonce: sent.nonce, status: "rejected", code: "gone", message: "会话已经不在了"))
        try await settle()
        let left = try XCTUnwrap(app.store.leftovers.first)
        XCTAssertEqual(left.id, rig.id)
        XCTAssertEqual(LeftoverWords.whole(left), "erstens\n\nzweitens")
        XCTAssertEqual(LeftoverWords.place(left, isTerminal: false), "「测试」已经关闭")
        let entries = InboxEntry.list(InboxDigest(app.store.sessions), leftovers: app.store.leftovers)
        XCTAssertTrue(entries.contains { $0.id == "leftover-\(rig.id)" })
        XCTAssertEqual(LeftoverWords.targets(app.store.sessions, for: left).map(\.id), ["other"], "Never into a terminal")
        XCTAssertFalse(app.store.front.moveLeftover(left.id, to: "sh"))
        XCTAssertTrue(app.store.front.moveLeftover(left.id, to: "other"))
        XCTAssertTrue(app.store.conversation("other").draft.contains("zweitens"))
        XCTAssertTrue(app.store.leftovers.isEmpty)
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }.map(\.id), [rig.id], "Moving is not sending")
    }

    func testLeftoverWords() {
        func words(_ title: String, _ terminal: Bool, _ agent: AgentKind = .codex) -> String {
            LeftoverWords.place(Leftover(id: "t", title: title, agent: agent, texts: ["a"]), isTerminal: terminal)
        }
        XCTAssertEqual(words("codex", true), "「Codex」里的助手已经退出")
        XCTAssertEqual(words("t", false), "原来的会话已经关闭", "Never a number")
    }

    // MARK: Messages of open sessions that did not arrive

    /// Sent, then the user goes on to something else. The inbox says it once, also after a new
    /// start, and stops when the message was sent again, recorded or taken back.
    @MainActor func testAMessageThatDidNotArriveIsSaidInTheInbox() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        rig.current.inbox([rig.card(), rig.card("other")])
        func title() -> String { InboxDigest(app.store.sessions, stuck: app.store.stuck).title }
        func send(_ text: String) throws -> PhoneMessage {
            let chat = app.store.conversation(rig.id), before = rig.current.sent("send").count
            chat.open()
            rig.current.snapshot(rig.id)
            chat.draft = text
            chat.send(.submit)
            chat.close()
            XCTAssertEqual(rig.current.sent("send").count, before + 1)
            return try XCTUnwrap(rig.current.sent("send").last)
        }
        let first = try send("打包")
        XCTAssertTrue(app.store.stuck.isEmpty, "On its way")
        rig.current.result(first, "rejected")
        XCTAssertEqual(app.store.stuck, [rig.id: Stuck(first: try XCTUnwrap(first.nonce), failed: 1)])
        XCTAssertEqual(title(), "1 条消息没发出去")
        let card = try XCTUnwrap(app.store.sessions.first { $0.id == rig.id })
        XCTAssertEqual(RowText(card, title: "测试", unread: true, stuck: app.store.stuck[rig.id]).footer, "有消息没发出去，Codex 在 Atlas")

        // Known before the Mac is there.
        let later = Rig()
        (later.disk.record, later.disk.snapshot) = (rig.disk.record, rig.disk.snapshot)
        XCTAssertEqual(later.make().stuck, app.store.stuck)

        XCTAssertTrue(app.store.conversation(rig.id).retry(try XCTUnwrap(first.nonce)))
        XCTAssertTrue(app.store.stuck.isEmpty, "Sent again")
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        XCTAssertTrue(app.store.stuck.isEmpty)
        XCTAssertEqual(title(), "都忙完了")

        let second = try send("再打包")
        rig.current.result(second, "unknown")
        XCTAssertEqual(app.store.stuck[rig.id]?.uncertain, 1)
        XCTAssertEqual(title(), "1 条消息待核对")
        // The record of the Mac names it: it is there.
        app.store.conversation(rig.id).open()
        rig.current.snapshot(rig.id, items: [FeedItem(id: "u1", kind: .user, at: 1, text: "再打包", nonce: second.nonce)])
        XCTAssertTrue(app.store.stuck.isEmpty, "Recorded")

        let third = try send("最后一次")
        rig.current.result(third, "rejected")
        XCTAssertFalse(app.store.stuck.isEmpty)
        XCTAssertTrue(app.store.conversation(rig.id).putBack(try XCTUnwrap(third.nonce)))
        XCTAssertTrue(app.store.stuck.isEmpty, "Taken back")
        // The session closes: from then on it is a text without a session.
        let fourth = try send("noch eins")
        rig.current.result(fourth, "rejected")
        XCTAssertFalse(app.store.stuck.isEmpty)
        rig.current.inbox([rig.card("other")])
        XCTAssertTrue(app.store.stuck.isEmpty)
        XCTAssertEqual(app.store.leftovers.map(\.id), [rig.id])
    }

    func testTheSentenceNeverSaysAllDoneAboveARefusal() {
        let lost = ["a": Stuck(first: "n", failed: 2)], unsure = ["a": Stuck(first: "n", uncertain: 1)]
        func said(_ cards: [SessionCard], unread: Set<SessionID> = [], _ stuck: [SessionID: Stuck], open: String? = nil) -> [String] {
            let digest = InboxDigest(cards, unread: unread, stuck: stuck, open: open)
            return [digest.title, digest.subtitle]
        }
        XCTAssertEqual(said([card("a", .done)], lost), ["2 条消息没发出去", "没有任务在跑"])
        XCTAssertEqual(said([card("a", .done)], unsure), ["1 条消息待核对", "没有任务在跑"])
        XCTAssertEqual(said([card("a", .done)], unread: ["a"], lost), ["1 个新结果", "另有 2 条消息没发出去"])
        XCTAssertEqual(said([card("a", .working)], lost), ["1 个进行中", "另有 2 条消息没发出去"])
        XCTAssertEqual(said([card("a", .needsYou)], ["a": Stuck(first: "n", failed: 1, uncertain: 1)]), ["1 件事等你", "另有 1 条消息没发出去"])
        XCTAssertEqual(said([card("a", .needsYou), card("b", .working), card("c", .done)], unread: ["c"], lost), ["1 件事等你", "另有 1 个进行中，2 条消息没发出去"], "On one line")
        XCTAssertEqual(said([card("a", .done)], [:], open: "有任务没开始").first, "有任务没开始")
        XCTAssertEqual(said([card("a", .done)], ["b": Stuck(first: "n", failed: 1)]).first, "都忙完了", "Of a session that is not in the list")
        // It stands where it is seen, however old its session is.
        let now = morning.linkMilliseconds
        let cards = (1...12).map { card("h\($0)", .done, last: now - Int64($0) * 20 * hour) }
        let digest = InboxDigest(cards, stuck: ["h12": Stuck(first: "n", failed: 1)], now: morning)
        XCTAssertEqual(digest.groups.first?.title, "最近")
        XCTAssertEqual(digest.groups.first?.cards.first?.id, "h12")
        XCTAssertEqual(digest.groups.flatMap(\.cards).count, 12)
        // Work that goes on keeps its word, and says the other one as well.
        let live = RowText(card("a", .working, activity: "swift test"), title: "a", unread: true, stuck: lost["a"])
        XCTAssertEqual([live.line, live.footer], ["swift test", "有消息没发出去，Claude Code 在 atlas"])
        XCTAssertFalse(live.isNew)
    }

    /// The Mac counts code points after trimming.
    func testANameThatIsTooLongIsSaidInTheEditor() {
        XCTAssertNil(RenamePanel.issue(String(repeating: "a", count: 64)))
        XCTAssertEqual(RenamePanel.issue(String(repeating: "a", count: 65)), "名称太长，还要去掉 1 个字")
        XCTAssertEqual(RenamePanel.issue(String(repeating: "👨‍👩‍👧", count: 13)), "名称太长，还要去掉 1 个字", "13 to see, 65 to count")
        XCTAssertNil(RenamePanel.issue(String(repeating: "👨‍👩‍👧", count: 12)))
        XCTAssertNil(RenamePanel.issue(String(repeating: "名", count: 64)))
    }

    func testWorkersThatFailedAreNamedWhileOthersRun() {
        XCTAssertEqual(Words.crew(CrewCounts(running: 2, waiting: 0, done: 3, failed: 1)), "2 个 worker 在跑，1 个没做完")
        XCTAssertEqual(Words.crew(CrewCounts(running: 1, waiting: 1, done: 0, failed: 2)), "1 个 worker 在跑，1 个在等主会话，2 个没做完")
        func worker(_ id: String, _ state: Worker.State) -> Worker { Worker(id: id, name: id, backend: .codex, task: "t", state: state, startedAt: 1, roundAt: 1, round: 1) }
        let crew = CrewState(run: nil, workers: [worker("a", .running), worker("b", .failed), worker("c", .done), worker("d", .stopped)], confirmedAt: Date())
        XCTAssertEqual(CrewWords.brief(crew), "1 个在跑，1 个没做完")
    }

    // MARK: Stop

    /// The reviewer's sequence: A is on the screen, A ends, B begins.
    @MainActor func testStopBelongsToTheTurnThatWasSeen() async throws {
        let rig = Rig()
        let app = AppModel(store: try rig.online())
        var seen = rig.card(at: 100)
        seen.state = .working
        seen.turn = .working
        rig.current.inbox([seen])
        var next = seen
        next.stateAt = 200
        rig.current.inbox([next])
        app.actions.stop(seen, from: .inbox)
        try await settle()
        XCTAssertTrue(rig.current.sent("stop").isEmpty)
        XCTAssertTrue(app.actions.stopping.isEmpty)
        XCTAssertNotNil(app.toaster.toast)
        app.actions.stop(next, from: .inbox)
        XCTAssertEqual(rig.current.sent("stop").map(\.turnAt), [200])
        XCTAssertEqual(app.actions.stopping, [rig.id])
        // The Mac is forgotten before it has answered: no message about it, and
        // the earlier one goes too.
        app.forget()
        try await settle()
        XCTAssertTrue(app.actions.stopping.isEmpty)
        XCTAssertNil(app.toaster.toast)
    }

    func testOnlyTheMainTurnIsStopped() {
        var run = card("a", .working, at: 5)
        XCTAssertTrue(Actions.isSameTurn(run, run), "A Mac that does not know turns")
        run.turn = .idle
        XCTAssertFalse(Actions.isSameTurn(run, run), "Only workers are running")
        XCTAssertFalse(Actions.isSameTurn(card("a", .idle, at: 5), card("a", .working, at: 9)))
        XCTAssertFalse(Actions.isSameTurn(card("a", .working, at: 5), nil))
    }

    // MARK: Connection

    private func story(_ link: AppStore.Link, reason: String? = nil, phone: PhoneNetwork = .ready("100.99.1.1"), first: Bool = false) -> LinkStory {
        LinkStory(link: link, waitingReason: reason, phone: phone, isFirst: first)
    }

    func testEveryTroubleHasItsOwnAdvice() {
        let lost = AppStore.Link.waiting(since: .now)
        XCTAssertEqual(story(lost).kind, .unreachable)
        XCTAssertEqual(story(lost, phone: .noTailscale).kind, .tailscaleOff)
        XCTAssertEqual(story(lost, phone: .offline).kind, .phoneOffline)
        XCTAssertEqual(story(lost, reason: "Herdr", phone: .offline).kind, .herdrSilent, "The Mac has answered")
        XCTAssertEqual(story(.refused("no")).kind, .notAllowed)
        XCTAssertFalse(story(.connecting).isTrouble)
        XCTAssertTrue(story(lost, first: true).steps.contains { $0.contains("地址") })
        XCTAssertFalse(story(lost).steps.contains { $0.contains("地址") }, "The address was right before")
    }

    func testAdviceDoesNotFlickerWhileItTriesAgain() {
        let refused = story(.refused("no"))
        XCTAssertEqual(LinkStory.next(refused, story(.connecting)), refused)
        XCTAssertEqual(LinkStory.next(refused, story(.online(.init(kind: .direct, rtt: 9)))).kind, .good)
        XCTAssertEqual(LinkStory.next(nil, story(.connecting)).kind, .connecting)
        XCTAssertEqual(LinkStory.next(refused, story(.waiting(since: .now))).kind, .unreachable)
    }

    func testSpeedInWords() {
        XCTAssertEqual(LinkStory.speed(.init(kind: .direct, rtt: 40)), "手机和 Mac 直接相连，很快。")
        XCTAssertEqual(LinkStory.speed(.init(kind: .relay, rtt: 600)), "经过中转站，有点慢，结果会晚一点到。")
        XCTAssertEqual(LinkStory.speed(.init(kind: .unknown, rtt: 0)), "一切正常。")
        XCTAssertEqual(LinkStory.seconds(38), "0.04 秒")
        XCTAssertEqual(LinkStory.seconds(620), "0.6 秒")
    }

    func testPhoneNetwork() {
        func network(_ list: [(String, String)]) -> PhoneNetwork { PhoneNetwork(list.map { .init(interface: $0.0, ip: $0.1) }) }
        XCTAssertEqual(network([]), .offline)
        XCTAssertEqual(network([("en0", "192.168.1.7")]), .noTailscale)
        XCTAssertEqual(network([("pdp_ip0", "100.70.1.2")]), .noTailscale, "Mobile networks use the same range")
        XCTAssertEqual(network([("en0", "192.168.1.7"), ("utun3", "10.8.0.2")]), .noTailscale, "Another VPN")
        XCTAssertEqual(network([("en0", "192.168.1.7"), ("utun4", "100.101.2.3")]), .ready("100.101.2.3"))
    }

    // MARK: Usage

    func testVerdict() {
        func verdict(_ week: Double?, _ hours: Double?) -> String? {
            UsageLevel.verdict(Usage(label: "a", active: true, week: week, fiveHour: hours, stale: false))
        }
        XCTAssertNil(verdict(72, 48))
        XCTAssertNil(verdict(nil, nil))
        XCTAssertTrue(verdict(0, 80)?.contains("一周") == true)
        XCTAssertTrue(verdict(60, 0)?.contains("5 小时") == true)
        XCTAssertTrue(verdict(12, 9)?.contains("一周") == true, "The longer wait is said first")
        XCTAssertTrue(verdict(50, 9)?.contains("快用完") == true)
    }

    // MARK: Pairing

    func testAddressIsFoundInWhatWasPasted() {
        for text in ["100.88.12.34", "  100.88.12.34\n", "100.88.12.34:80", "http://100.88.12.34:8080/app", "主机地址 100.88.12.34", "100，88。12．34", "１００.88.12.34"] {
            XCTAssertEqual(PairingInput(text).address, "100.88.12.34", text)
        }
        XCTAssertFalse(PairingInput(" 100.88.12.34 ").hasExtra)
        XCTAssertTrue(PairingInput("100.88.12.34:80").hasExtra)
        XCTAssertNil(PairingInput("100.88.12.345").address)
        XCTAssertNil(PairingInput("1100.88.12.34").address)
        XCTAssertNil(PairingInput("100.88.12.34.5").address)
        XCTAssertNil(PairingInput("100.88.12").address)
    }

    func testWrongAddressesAreExplained() {
        func remark(_ text: String, phone: String? = nil) -> String? { PairingInput(text, phone: phone).remark(for: text) }
        for typing in ["", "1", "10", "100", "100.", "100.88", "100.88.12."] { XCTAssertNil(remark(typing), typing) }
        XCTAssertNil(remark("100.88.12.34"))
        XCTAssertTrue(remark("192.168.1.4")?.contains("家里网络") == true)
        XCTAssertTrue(remark("172.20.10.2")?.contains("家里网络") == true)
        XCTAssertTrue(remark("100.12.1.4")?.contains("64 到 127") == true)
        XCTAssertTrue(remark("19")?.contains("100 开头") == true)
        XCTAssertTrue(remark("100.88.12.34", phone: "100.88.12.34")?.contains("手机自己") == true)
        XCTAssertNil(PairingInput("100.88.12.34", phone: "100.88.12.34").address)
        XCTAssertTrue(remark("100.88.12.34:22")?.contains("其余的不需要") == true)
    }

    func testAddressOfVersion12() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "InboxTests-\(UUID().uuidString)"))
        XCTAssertNil(EarlierPairing.address(defaults))
        // This is what 1.2 writes, see Workspace.swift.
        defaults.set("100.88.12.34", forKey: "privateMac")
        XCTAssertEqual(EarlierPairing.address(defaults), "100.88.12.34")
        defaults.set("example.com", forKey: "privateMac")
        XCTAssertNil(EarlierPairing.address(defaults))
        defaults.set("100.88.12.34", forKey: "privateMac")
        EarlierPairing.clear(defaults)
        XCTAssertNil(EarlierPairing.address(defaults))
    }

    @MainActor func testVersion12IsTakenOverOnceAndNeverAgainstTheUser() async throws {
        let key = EarlierPairing.key, before = UserDefaults.standard.string(forKey: key)
        defer { before.map { UserDefaults.standard.set($0, forKey: key) } ?? UserDefaults.standard.removeObject(forKey: key) }
        UserDefaults.standard.set("100.88.12.34", forKey: key)

        func model(_ disk: TestDisk) async throws -> AppModel {
            let app = AppModel(store: AppStore(disk: disk, factory: { _ in TestChannel() }))
            for _ in 0..<50 where app.store.isRestoring { try await Task.sleep(for: .milliseconds(10)) }
            XCTAssertFalse(app.store.isRestoring)
            app.takeOverEarlierMac()
            return app
        }
        let fresh = try await model(TestDisk())
        XCTAssertEqual(fresh.store.pairedAddress, "100.88.12.34")
        XCTAssertTrue(fresh.isFirstContact, "Nothing is known about its sessions yet")
        XCTAssertNil(fresh.earlierMac)

        // Forgetting it is final.
        fresh.forget()
        XCTAssertNil(fresh.store.pairedAddress)
        XCTAssertNil(UserDefaults.standard.string(forKey: key))
        let later = try await model(TestDisk())
        XCTAssertNil(later.store.pairedAddress)
    }
}

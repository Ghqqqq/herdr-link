import SwiftUI
import XCTest
@testable import HerdrLink

/// What an independent check of new tasks, handing on and closing several has found.
@MainActor final class TaskRepairTests: XCTestCase {
    private func turn() async { for _ in 0..<20 { await Task.yield() }; try? await Task.sleep(for: .milliseconds(30)) }

    private func card(_ id: String, _ folder: String = "atlas", _ change: (inout SessionCard) -> Void = { _ in }) -> SessionCard {
        var card = SessionCard(id: id, agent: .claude, title: "T " + id, folder: folder, state: .done, stateAt: 1, feed: .ready)
        card.path = "~/work/" + folder
        card.folderKey = "key-" + folder
        card.key = "k-" + id
        change(&card)
        return card
    }

    private func start(_ cards: [SessionCard], features: [String] = []) throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: features + ["close.clean"]))
        rig.current.inbox(cards)
        return (rig, AppModel(store: store))
    }

    private func clean() { for key in ["lastTaskMac", "lastAgent", "lastAssistant", Launches.placeKey, Engines.key] { UserDefaults.standard.removeObject(forKey: key) } }
    override func setUp() async throws { clean() }
    override func tearDown() async throws { clean() }

    private func fields(_ message: PhoneMessage) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: Data(try XCTUnwrap(message.encoded()).utf8)) as? [String: Any])
    }

    // MARK: Closing

    /// Text in the editor on the Mac is seen by the Mac alone.
    func testSeveralAreClosedOnlyWithACleanEditor() async throws {
        let (rig, app) = try start([card("a"), card("b")])
        app.actions.closeTogether(app.store.sessions, from: .inbox)
        await turn()
        let order = try XCTUnwrap(rig.current.sent("close").first)
        XCTAssertEqual(try fields(order)["clean"] as? Bool, true)
        rig.current.emit(HostMessage(type: "result", id: order.id, nonce: order.nonce, status: "rejected", code: "draft", message: "Mac 的输入框里还有没发的字，没有关闭。"))
        for _ in 0..<40 where rig.current.sent("close").count < 2 { await turn() }
        XCTAssertEqual(app.actions.sweep?.kept.compactMap(Sweep.reason), ["Mac 的输入框里还有没发的字，没有关闭。"])
        // The question about a single one stays as it is.
        let (other, one) = try start([card("a")])
        one.actions.close(one.store.sessions[0], stopsWork: false, from: .inbox)
        XCTAssertNil(try fields(try XCTUnwrap(other.current.sent("close").first))["clean"])
    }

    /// An older Mac would close it with the text in its editor.
    func testAnOlderMacClosesOneByOne() async throws {
        let (rig, app) = try start([card("a"), card("b")])
        XCTAssertTrue(app.actions.offersSweep)
        rig.current.emit(HostMessage(type: "welcome", features: []))
        XCTAssertFalse(app.actions.offersSweep)
        app.actions.closeTogether(app.store.sessions, from: .inbox)
        for _ in 0..<10 { await turn() }
        XCTAssertTrue(rig.current.sent("close").isEmpty)
        XCTAssertEqual(app.actions.sweep?.kept.map(\.id), ["a", "b"])
    }

    /// A conversation gets its lasting key a moment after it has begun. It is still the one that was named.
    func testALastingKeyIsTheSameConversation() async throws {
        let (rig, app) = try start([card("a"), card("b")])
        let seen = app.store.sessions
        rig.current.inbox([card("a") { $0.key = "lasting"; $0.was = "k-a" }, card("b") { $0.key = "another" }])
        app.actions.closeTogether(seen, from: .inbox)
        for _ in 0..<10 { await turn() }
        XCTAssertEqual(rig.current.sent("close").map(\.id), ["a"])
        XCTAssertEqual(rig.current.sent("close").first?.key, "lasting")
        rig.current.result(rig.current.sent("close")[0])
        rig.current.inbox([card("b") { $0.key = "another" }])
        for _ in 0..<40 where app.actions.sweep?.isOver == false { await turn() }
        XCTAssertEqual(app.actions.sweep?.kept.map(\.id), ["b"])
        XCTAssertEqual(app.actions.sweep?.kept.compactMap(Sweep.reason), ["已经换成另一个对话"])
        XCTAssertEqual(rig.current.sent("close").count, 1)
    }

    /// The Mac has closed one, and the line breaks before it can say so.
    func testAnUnansweredCloseIsNotCalledOpen() async throws {
        let (rig, app) = try start([card("a"), card("b")])
        app.actions.closeTogether(app.store.sessions, from: .inbox)
        await turn()
        XCTAssertEqual(rig.current.sent("close").map(\.id), ["a"])
        rig.current.closed?(nil)
        for _ in 0..<60 where app.actions.sweep?.isOver == false { rig.clock.advance(1000); await turn() }
        let sweep = try XCTUnwrap(app.actions.sweep)
        XCTAssertTrue(sweep.isOver)
        XCTAssertEqual(sweep.kept.map(\.id), ["b"], "Nobody knows about the other one")
        XCTAssertEqual(sweep.closed, 0)
        XCTAssertEqual(sweep.unsure.map(\.id), ["a"])
        XCTAssertEqual(sweep.words, "留下 1 个，1 个不确定")
        // The next list that the Mac confirms settles it.
        for _ in 0..<20 where !app.store.accepts { rig.clock.advance(2000); rig.current.emit(HostMessage(type: "welcome", features: ["close.clean"])); await turn() }
        rig.current.inbox([card("b")])
        for _ in 0..<40 where sweep.closed == 0 { await turn() }
        XCTAssertEqual(sweep.closed, 1)
        XCTAssertEqual(sweep.kept.map(\.id), ["b"])
        XCTAssertEqual(sweep.words, "关闭了 1 个，留下 1 个")
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("close") }.count, 1)
    }

    func testEveryKindIsCountedByItself() {
        func words(_ states: Sweep.State...) -> String {
            Sweep(states.enumerated().map { Sweep.Row(card: card("\($0)"), title: "T", state: $1) }).words
        }
        XCTAssertEqual(words(.closed, .closed), "都关闭了")
        XCTAssertEqual(words(.closed, .kept("x"), .unsure, .unsure), "关闭了 1 个，留下 1 个，2 个不确定")
        XCTAssertEqual(words(.unsure), "1 个不确定")
        XCTAssertEqual(words(.kept("x")), "一个也没有关闭")
        XCTAssertEqual(words(.closed, .closing, .waiting), "正在关闭，还剩 2 个")
    }

    // MARK: Handing on

    /// A message that was refused stays on the phone, also when another conversation goes on in that terminal.
    func testOnlyWhatIsRecordedIsHandedOn() {
        func item(_ kind: FeedItem.Kind, _ text: String, _ delivery: Delivery? = nil) -> FeedItem {
            var item = FeedItem(id: UUID().uuidString, kind: kind, text: text)
            item.delivery = delivery
            return item
        }
        let record = [item(.user, "Fix the search"), item(.assistant, "Fixed.")]
        for delivery in [Delivery.failed("x"), .unknown, .queued, .sending, .delivered] {
            let text = HandOn.text(record + [item(.user, "From somewhere else", delivery)], from: .claude)
            XCTAssertEqual(text?.contains("Fix the search"), true, "\(delivery)")
            XCTAssertEqual(text?.contains("From somewhere else"), false, "\(delivery)")
            XCTAssertEqual(text?.contains("Fixed."), true, "\(delivery)")
        }
        XCTAssertNil(HandOn.text([item(.user, "Only here", .failed("x"))], from: .claude))
    }

    // MARK: One order

    private func recent() -> RecentFolder { RecentFolder(ref: "f_1", name: "kites", path: "~/work/kites", at: 1, open: nil) }

    private func folders(_ rig: Rig, _ store: AppStore) async {
        let before = rig.current.sent("folders").count, asking = Task { await store.loadFolders() }
        for _ in 0..<40 where rig.current.sent("folders").count == before { await Task.yield() }
        rig.current.emit(HostMessage(type: "folders", folders: [recent()], nonce: rig.current.sent("folders").last?.nonce))
        _ = await asking.value
    }

    private func orders(_ rig: Rig) -> [PhoneMessage] { rig.sockets.flatMap { $0.sent("launch") } }

    /// The Mac never got the order. It is not given again by itself.
    func testNothingIsOrderedAgainAfterALostConnection() async throws {
        let (rig, app) = try start([], features: ["launch.folders"])
        await folders(rig, app.store.front)
        app.launches.draft = "go"
        XCTAssertNil(app.launches.start(.codex, in: Launches.Folder(recent()), app: app))
        let nonce = try XCTUnwrap(orders(rig).first?.nonce)
        rig.current.closed?(nil)
        rig.clock.advance(1500)
        rig.current.emit(HostMessage(type: "welcome", features: ["launch.folders"]))
        rig.current.inbox([])
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "gone", message: "会话或操作记录已不存在，请返回列表查看。"))
        for _ in 0..<10 { await turn() }
        // Whoever asks for the folders now gets them.
        for ask in rig.current.sent("folders") { rig.current.emit(HostMessage(type: "folders", folders: [recent()], nonce: ask.nonce)) }
        for _ in 0..<10 { await turn() }
        XCTAssertEqual(orders(rig).count, 1)
        let problem = try XCTUnwrap(app.launches.problems.first, "The person decides")
        XCTAssertEqual(problem.text, "go")
        XCTAssertEqual(problem.reason, "任务没有开始，请再试一次。")
        app.launches.take(problem)
        XCTAssertEqual(app.launches.draft, "go")
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/kites")
    }

    /// The same without a break: the answer is one to a question and not to the order.
    func testAnAnswerToAQuestionOrdersNothing() async throws {
        let (rig, app) = try start([], features: ["launch.folders"])
        await folders(rig, app.store.front)
        app.launches.draft = "go"
        XCTAssertNil(app.launches.start(.codex, in: Launches.Folder(recent()), app: app))
        let nonce = try XCTUnwrap(orders(rig).first?.nonce)
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "gone", message: "x"))
        for _ in 0..<10 { await turn() }
        XCTAssertEqual(rig.current.sent("folders").count, 1)
        XCTAssertEqual(orders(rig).count, 1)
        XCTAssertEqual(app.launches.problems.map(\.text), ["go"])
    }

    // MARK: Ways

    func testAWayIsComparedAsItWasWritten() {
        func sure(_ text: String, _ paths: String...) -> String? {
            let folders = Launches.folders([], recent: paths.enumerated().map { RecentFolder(ref: "f_\($0)", name: String($1.split(separator: "/").last ?? ""), path: $1, at: 1) })
            return Launches.certain(text, in: Launches.find(text, in: folders))?.path
        }
        XCTAssertEqual(sure("/Users/Shared/work/api", "~/work/api", "/Users/Shared/work/api"), "/Users/Shared/work/api")
        XCTAssertNil(sure("/Users/Shared/work/api", "~/work/api"), "Nobody's home")
        XCTAssertNil(sure("/users/shared/work/api/", "~/work/api"))
        XCTAssertEqual(sure("/Users/anna/work/api", "~/work/api", "/Users/anna/work/api"), "/Users/anna/work/api")
        XCTAssertEqual(sure("/Users/anna/work/api", "~/work/api"), "~/work/api")
    }

    // MARK: Drafts

    /// The same words for two folders are two drafts.
    func testTwoDraftsMaySayTheSame() async throws {
        let (rig, app) = try start([card("a"), card("b", "lumen")])
        let launches = app.launches, atlas = Launches.Folder(app.store.sessions[0]), lumen = Launches.Folder(app.store.sessions[1])
        launches.agent = .codex
        launches.draft = "run tests"
        launches.mean(atlas)
        launches.putAside()
        launches.agent = .claude
        launches.draft = "run tests"
        launches.mean(lumen)
        launches.bring(try XCTUnwrap(launches.others.first))
        XCTAssertEqual(launches.agent, .codex)
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/atlas")
        XCTAssertEqual(launches.others.map(\.note), ["Claude Code 在 lumen"])
        XCTAssertEqual(rig.disk.record?.otherTasks?.map(\.plan?.place?.path), ["~/work/lumen"], "Also on disk")
        // It comes back from a start while its twin is being written.
        XCTAssertNil(launches.start(.codex, in: atlas, app: app))
        launches.bring(try XCTUnwrap(launches.others.first))
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/lumen")
        rig.current.emit(HostMessage(type: "result", nonce: try XCTUnwrap(rig.current.sent("launch").first).nonce, status: "rejected", code: "changed", message: "x"))
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/lumen", "Nothing changes in the panel")
        XCTAssertEqual(launches.others.map(\.note), ["Codex 在 atlas"])
        for _ in 0..<40 where launches.comeback == nil { await Task.yield() }
        launches.resume()
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/atlas", "The panel comes back with the one that failed")
        XCTAssertEqual(launches.others.map(\.note), ["Claude Code 在 lumen"])
        XCTAssertEqual(rig.disk.record?.otherTasks?.count, 1)
    }

    /// What build 19 has left: a text, an order and a failed one, none of them with a name.
    func testRecordsWithoutNamesGetThem() async throws {
        let rig = Rig()
        var record = PhoneRecord(address: rig.address)
        record.taskDraft = "same"
        record.launches = ["n1": LaunchIntent(kind: .codex, ref: "gone", text: "same", madeAt: rig.clock.now.linkMilliseconds)]
        record.launchIssues = [LaunchIssue(id: "n2", kind: .agy, ref: nil, text: "same", delivery: .failed("x"))]
        rig.disk.record = record
        let store = rig.make(), id = try XCTUnwrap(store.task?.id)
        XCTAssertEqual(store.task?.id, id, "One name, and not another one each time")
        rig.current.welcome()
        rig.current.inbox([])
        rig.current.emit(HostMessage(type: "result", nonce: "n1", status: "rejected", code: "changed", message: "x"))
        XCTAssertEqual(store.otherTasks.map(\.id), ["n1"])
        XCTAssertTrue(store.recoverLaunchIssue("n2"))
        XCTAssertEqual(store.task?.id, "n2")
        XCTAssertEqual(store.otherTasks.map(\.id), [id, "n1"], "Three with the same words")
        XCTAssertEqual(rig.make().task?.id, "n2")
    }

    func testAnEditedDraftIsStillTheSame() throws {
        let (rig, app) = try start([card("a")])
        app.launches.draft = "one"
        let id = try XCTUnwrap(app.store.task?.id)
        app.launches.draft = "one more"
        XCTAssertEqual(app.store.task?.id, id)
        rig.clock.advance(400)
        XCTAssertEqual(rig.disk.record?.taskID, id)
        app.launches.draft = ""
        XCTAssertNil(app.store.task)
        app.launches.draft = "two"
        XCTAssertNotEqual(app.store.task?.id, id)
    }

    // MARK: The finder

    private func api(_ id: String, _ path: String?, last: Int64) -> SessionCard {
        card(id, "api") { $0.path = path; $0.folderKey = nil; $0.lastAt = last }
    }

    func testRowsKeepTheirPlaceWhoeverReports() {
        var cards = [api("a", "…/one/long/way/api", last: 9), api("b", "…/two/long/way/api", last: 8), api("c", "~/work/lumen", last: 7)]
        cards[2].folder = "lumen"
        let list = [RecentFolder(ref: "f_1", name: "kites", path: "~/work/kites", at: 2), RecentFolder(ref: "f_2", name: "harbor", path: "~/work/harbor", at: 1)]
        func now() -> [FolderRows.Row] { FolderRows.rows(Launches.folders(cards, recent: list), cards) }
        var rows = FolderRows(Launches.folders(cards, recent: list), cards)
        let before = ["a", "b", "~/work/lumen", "home", "~/work/kites", "~/work/harbor"]
        XCTAssertEqual(rows.all.map(\.id), before)
        XCTAssertEqual(rows.older, "~/work/kites")
        cards[2].lastAt = 20
        cards[1].lastAt = 19
        rows.take(now())
        XCTAssertEqual(rows.all.map(\.id), before, "The other session is the latest now")
        XCTAssertEqual(rows.found("api").map(\.id), ["a", "b"], "Also while somebody searches")
        // Somebody opens a folder from before, and one that is new.
        cards += [api("k", "~/work/kites", last: 30), api("n", "~/work/notes", last: 40)]
        cards[3].folder = "kites"
        cards[4].folder = "notes"
        rows.take(now())
        XCTAssertEqual(rows.all.map(\.id), before + ["~/work/notes"])
        XCTAssertEqual(rows.all[4].folder.like, "k", "It is told by its session now")
        XCTAssertEqual(rows.older, "~/work/kites", "And the line above it stays")
    }

    func testRowsOfTwoThatLookTheSame() {
        let list = [RecentFolder(ref: "f_1", name: "api", path: "…/way/api", at: 2), RecentFolder(ref: "f_2", name: "api", path: "…/way/api", at: 1)]
        let rows = FolderRows(Launches.folders([], recent: list), [])
        XCTAssertEqual(rows.all.map(\.id), ["home", "f_1", "f_2"])
        XCTAssertEqual(rows.found("api").map(\.folder.ref), ["f_1", "f_2"])
    }
}

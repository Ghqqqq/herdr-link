import SwiftUI
import XCTest
@testable import HerdrLink

/// Drafts of new tasks, what they are meant for, and what comes back from a start that failed.
@MainActor final class TaskDraftTests: XCTestCase {
    private func turn() async { for _ in 0..<12 { await Task.yield() }; try? await Task.sleep(for: .milliseconds(20)) }

    private func card(_ id: String = "term_a", _ folder: String = "atlas", _ change: (inout SessionCard) -> Void = { _ in }) -> SessionCard {
        var card = SessionCard(id: id, agent: .claude, title: id, folder: folder, state: .idle, stateAt: 1, feed: .ready)
        card.path = "~/work/" + folder
        card.folderKey = "key-" + folder
        card.key = "k-" + id
        change(&card)
        return card
    }

    func testAFailedStartIsNeverJoinedToANewerText() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.inbox([card()])
        store.taskDraft = "ORIG"
        _ = store.launch(.codex, like: "term_a", text: store.taskDraft)
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        store.taskDraft = "OTHER"
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "changed", message: "目录已改变"))
        XCTAssertEqual(store.taskDraft, "OTHER", "Nobody's words move under the finger")
        XCTAssertEqual(store.otherTasks.map(\.text), ["ORIG"], "And both are there")
        XCTAssertEqual(rig.make().otherTasks.map(\.text), ["ORIG"])
    }

    private func start(_ cards: [SessionCard], features: [String] = ["engine"]) throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: features))
        rig.current.inbox(cards)
        return (rig, AppModel(store: store))
    }

    private func clean() {
        for key in ["lastTaskMac", "lastAgent", "lastAssistant", Launches.placeKey, Engines.key, Launches.accessKey] { UserDefaults.standard.removeObject(forKey: key) }
    }
    override func setUp() async throws { clean() }
    override func tearDown() async throws { clean() }

    func testADraftKeepsItsFolderAssistantAndModel() throws {
        let (rig, app) = try start([card(), card("term_b", "lumen")])
        let lumen = Launches.Folder(app.store.sessions[1]), launches = app.launches
        launches.begin(on: nil, from: "term_b")
        launches.draft = "tidy up"
        launches.agent = .codex
        launches.choose(EngineChoice(model: "quill", label: "Quill 2", effort: "high"), for: .codex)
        launches.mean(lumen)
        // Another task goes on elsewhere, with other choices.
        launches.agent = .claude
        launches.engines.choose(EngineChoice(model: "other"), for: .codex)
        rig.clock.advance(400)
        let disk = try XCTUnwrap(rig.disk.record)
        XCTAssertEqual(disk.taskPlan, TaskPlan(kind: .codex, place: lumen.place, engine: EngineChoice(model: "quill", label: "Quill 2", effort: "high")))
        // From a session somewhere else, after a new start.
        let again = AppModel(store: rig.make())
        rig.current.emit(HostMessage(type: "welcome", features: ["engine"]))
        rig.current.inbox([card(), card("term_b", "lumen")])
        again.launches.begin(on: nil, from: "term_a", isNamed: true)
        XCTAssertEqual(again.launches.draft, "tidy up")
        XCTAssertEqual(again.launches.agent, .codex)
        XCTAssertEqual(again.launches.engine(for: .codex).model, "quill", "Its own, not the newer one of the phone")
        XCTAssertEqual(again.launches.engines.choice(for: .codex).model, "other", "Which stays as it is for the next one")
        let place = try XCTUnwrap(again.store.taskPlan?.place)
        XCTAssertTrue(Launches.Folder(place).isSame(as: lumen))
        // Without words there is nothing to keep.
        again.launches.draft = ""
        XCTAssertNil(again.store.taskPlan)
        XCTAssertEqual(again.launches.engine(for: .codex).model, "other")
    }

    func testOpeningATerminalLeavesTheAssistantDraftWhereItWas() throws {
        let (rig, app) = try start([card(), card("term_b", "lumen")])
        let launches = app.launches, atlas = Launches.Folder(app.store.sessions[0]), lumen = Launches.Folder(app.store.sessions[1])
        launches.agent = .claude
        launches.draft = "run tests"
        let model = EngineChoice(model: "quill", effort: "high")
        launches.choose(model, for: .claude)
        launches.mean(atlas)
        launches.engines.choose(EngineChoice(model: "other"), for: .claude)
        launches.agent = .shell
        launches.mean(atlas)
        launches.mean(lumen)
        XCTAssertNil(launches.start(.shell, in: lumen, app: app))
        let order = try XCTUnwrap(rig.current.sent("launch").first)
        XCTAssertNil(order.text)
        XCTAssertEqual(order.ref, lumen.like)
        rig.clock.advance(400)
        XCTAssertEqual(rig.disk.record?.taskPlan, TaskPlan(kind: .claude, place: atlas.place, engine: model))
        launches.begin(on: nil, from: "term_b")
        XCTAssertEqual(launches.agent, .claude)
        XCTAssertEqual(launches.draft, "run tests")
        XCTAssertEqual(launches.engine(for: .claude), model)
        XCTAssertEqual(app.store.taskPlan?.place, atlas.place)
    }

    func testAFolderThatIsNotChosenYetDoesNotLoseTheOldOne() throws {
        let (_, app) = try start([card()])
        app.launches.draft = "x"
        app.launches.mean(Launches.Folder(app.store.sessions[0]))
        app.launches.mean(nil)
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/atlas")
    }

    func testWhatCameBackStandsAloneAndTheOtherOneWaits() async throws {
        let (rig, app) = try start([card(), card("term_b", "lumen")])
        let launches = app.launches, atlas = Launches.Folder(app.store.sessions[0]), lumen = Launches.Folder(app.store.sessions[1])
        launches.agent = .codex
        launches.draft = "the first one"
        launches.mean(lumen)
        XCTAssertNil(launches.start(.codex, in: lumen, app: app))
        XCTAssertNil(app.store.taskPlan)
        launches.agent = .claude
        launches.draft = "the second one"
        launches.mean(atlas)
        rig.current.result(try XCTUnwrap(rig.current.sent("launch").first), "rejected")
        await turn()
        let problem = try XCTUnwrap(launches.problems.first)
        XCTAssertNotNil(launches.take(problem))
        XCTAssertEqual(launches.draft, "the first one")
        XCTAssertEqual(launches.agent, .codex)
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/lumen")
        XCTAssertEqual(launches.others.map(\.line), ["the second one"])
        XCTAssertEqual(launches.others.map(\.note), ["Claude Code 在 atlas"])
        XCTAssertEqual(rig.disk.record?.taskDraft, "the first one")
        XCTAssertEqual(rig.disk.record?.otherTasks?.map(\.text), ["the second one"])
        // There and back again, as often as somebody likes.
        for (line, kind, path) in [("the second one", AgentKind.claude, "~/work/atlas"), ("the first one", .codex, "~/work/lumen")] {
            launches.bring(try XCTUnwrap(launches.others.first))
            XCTAssertEqual(launches.draft, line)
            XCTAssertEqual(launches.agent, kind)
            XCTAssertEqual(app.store.taskPlan?.place?.path, path)
            XCTAssertEqual(launches.others.count, 1)
        }
        // One has started. The bar says the other one, and the panel opens with it.
        XCTAssertNil(launches.start(.codex, in: lumen, app: app))
        XCTAssertEqual(launches.draft, "")
        XCTAssertEqual(launches.draftLine, "the second one")
        launches.begin(on: nil, from: nil)
        XCTAssertEqual(launches.draft, "the second one")
        XCTAssertTrue(launches.others.isEmpty)
    }

    /// The panel comes back by itself for a folder that has moved, and with the right text.
    func testThePanelComesBackWithTheTextThatFailed() async throws {
        let (rig, app) = try start([card()])
        app.launches.draft = "the first one"
        XCTAssertNil(app.launches.start(.claude, in: Launches.Folder(app.store.sessions[0]), app: app))
        app.launches.draft = "the second one"
        let order = try XCTUnwrap(rig.current.sent("launch").first)
        rig.current.emit(HostMessage(type: "result", nonce: order.nonce, status: "rejected", code: "changed", message: "x"))
        for _ in 0..<40 where app.launches.comeback == nil { await Task.yield() }
        XCTAssertEqual(app.launches.comeback, .inbox)
        XCTAssertFalse(app.launches.mustChoose, "Nothing is wrong with the folder of the newer one")
        app.launches.resume()
        XCTAssertEqual(app.launches.draft, "the first one")
        XCTAssertEqual(app.launches.others.map(\.line), ["the second one"])
        XCTAssertTrue(app.launches.mustChoose)
    }

    func testAnEmptyPanelBesideATextThatWaits() throws {
        let (_, app) = try start([card(), card("term_b", "lumen")])
        app.launches.draft = "tidy up"
        app.launches.mean(Launches.Folder(app.store.sessions[0]))
        app.launches.putAside()
        XCTAssertEqual(app.launches.draft, "")
        XCTAssertEqual(app.launches.others.map(\.line), ["tidy up"])
        app.launches.begin(on: nil, from: "term_b", isNamed: true)
        XCTAssertEqual(app.launches.draft, "", "This session was named for something new")
        app.launches.begin(on: nil, from: nil)
        XCTAssertEqual(app.launches.draft, "tidy up")
    }

    func testRecordsFromBeforeCanBeRead() throws {
        let old = try JSONDecoder().decode(PhoneRecord.self, from: Data(#"{"address":"100.95.2.3","drafts":{},"outbox":[],"read":{},"taskDraft":"alt"}"#.utf8))
        XCTAssertEqual(old.taskDraft, "alt")
        XCTAssertNil(old.taskPlan)
        XCTAssertNil(old.otherTasks)
    }

    // MARK: Handing on

    func testHandingOnLeavesTheOwnDraftAlone() throws {
        let (rig, app) = try start([card(), card("term_b", "lumen")])
        let launches = app.launches
        launches.draft = "my own words"
        launches.mean(Launches.Folder(app.store.sessions[1]))
        let own = app.store.taskPlan
        XCTAssertNotNil(launches.handOn("go on", from: app.store.sessions[0]))
        launches.begin(on: app.store.front, from: "term_a")
        XCTAssertEqual(launches.draft, "go on")
        XCTAssertEqual(launches.agent, .codex, "Not the one that did it so far")
        XCTAssertEqual(launches.draftLine, "my own words", "The list still shows the own one")
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/atlas")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        // Nobody has touched it.
        launches.end()
        XCTAssertEqual(launches.draft, "my own words")
        XCTAssertEqual(app.store.taskPlan, own)
        XCTAssertTrue(launches.others.isEmpty)
        // Somebody has.
        _ = launches.handOn("go on", from: app.store.sessions[0])
        launches.draft = "go on, but slowly"
        launches.end()
        XCTAssertEqual(launches.draft, "go on, but slowly")
        XCTAssertEqual(launches.others.map(\.line), ["my own words"])
        XCTAssertNil(launches.start(.agy, in: Launches.Folder(app.store.sessions[0]), app: app))
        XCTAssertEqual(rig.current.sent("launch").first?.ref, "term_a")
        XCTAssertEqual(rig.current.sent("launch").first?.kind, .agy)
        launches.end()
        XCTAssertEqual(launches.draftLine, "my own words")
    }

    /// The start fails while the panel is still on its way out.
    func testTheWordsForAnotherAreNotDroppedAfterAStart() throws {
        let (rig, app) = try start([card()])
        _ = app.launches.handOn("go on", from: app.store.sessions[0])
        XCTAssertNil(app.launches.start(.codex, in: Launches.Folder(app.store.sessions[0]), app: app))
        rig.current.emit(HostMessage(type: "result", nonce: try XCTUnwrap(rig.current.sent("launch").first).nonce, status: "rejected", code: "changed", message: "x"))
        app.launches.end()
        XCTAssertEqual(app.launches.draft, "go on")
    }
}

final class HandOnTests: XCTestCase {
    private func item(_ kind: FeedItem.Kind, _ text: String?) -> FeedItem { FeedItem(id: UUID().uuidString, kind: kind, text: text) }

    func testItSaysWhatWasAskedAndWhatCameOfIt() {
        let items = [item(.user, "Earlier"), item(.assistant, "Done earlier."), item(.user, "Fix the search"), item(.assistant, "Looking."),
                     item(.tool, "x"), item(.assistant, "Two tests still fail."), item(.user, "/model")]
        XCTAssertEqual(HandOn.text(items, from: .claude), """
        接着做这件事。之前是 Claude Code 在这个目录里做的。

        【我最后的要求】
        Fix the search

        【Claude Code 最后的回答】
        Two tests still fail.
        """)
        XCTAssertEqual(HandOn.text(Array(items.prefix(4)), from: .codex)?.hasSuffix("【Codex 最后的回答】\nLooking."), true, "What there is while it was interrupted")
        XCTAssertTrue(HandOn.text([item(.assistant, "Old"), item(.user, "New")], from: .codex)?.hasSuffix("【Codex 还没有回答】") == true, "An older answer belongs to something else")
        XCTAssertNil(HandOn.text([item(.assistant, "Hello"), item(.user, "/clear")], from: .codex))
        XCTAssertNotNil(HandOn.text([item(.user, "/Users/anna/a.txt is empty, why?")], from: .codex), "A path is no command")
    }

    func testItStaysShortAndCanBeSent() throws {
        let long = String(repeating: "很长的要求。", count: 3000), text = try XCTUnwrap(HandOn.text([item(.user, "\u{9}" + long + "\u{7}ENDE"), item(.assistant, long)], from: .agy))
        XCTAssertLessThan(text.count, 2 * HandOn.most + 200)
        XCTAssertTrue(text.contains("（中间省略）"))
        XCTAssertTrue(text.contains("ENDE"), "The end says how it stands")
        XCTAssertNil(InputRule.issue(text, submit: true))
        XCTAssertEqual(HandOn.short("a\r\n\tb"), "a\n    b")
        XCTAssertEqual(HandOn.short(String(repeating: "x", count: 1200)).count, 1200)
    }
}

/// Folders of old conversations, and what Return may take.
@MainActor final class TaskFolderTests: XCTestCase {
    private func turn() async { for _ in 0..<20 { await Task.yield() }; try? await Task.sleep(for: .milliseconds(20)) }

    private func card(_ id: String, _ path: String?, last: Int64 = 1) -> SessionCard {
        var card = SessionCard(id: id, agent: .claude, title: id, folder: path?.split(separator: "/").last.map(String.init) ?? "api", state: .idle, stateAt: last, feed: .ready)
        card.path = path
        card.folderKey = path.map { "key " + $0 }
        card.lastAt = last
        return card
    }
    private func recent(_ ref: String, _ path: String, open: Bool? = nil) -> RecentFolder {
        RecentFolder(ref: ref, name: String(path.split(separator: "/").last ?? "~"), path: path, at: 1, open: open)
    }
    private func clean() { for key in ["lastTaskMac", "lastAgent", "lastAssistant", Launches.placeKey] { UserDefaults.standard.removeObject(forKey: key) } }
    override func setUp() async throws { clean() }
    override func tearDown() async throws { clean() }

    func testTheMessages() throws {
        let page = try XCTUnwrap(HostMessage.decode(#"{"type":"folders","nonce":"n","items":[{"ref":"f_1","name":"api","path":"~/work/api","at":1790000000000,"open":true},{"name":"broken"},{"ref":"f_2","name":"kites","path":"~/kites","at":1,"more":[1]}]}"#))
        XCTAssertEqual(page.type, "folders")
        XCTAssertEqual(page.nonce, "n")
        XCTAssertEqual(page.folders?.map(\.ref), ["f_1", "f_2"], "A line that cannot be read does not cost the others")
        XCTAssertEqual(page.folders?.map(\.open), [true, nil])
        XCTAssertEqual(HostMessage.decode(#"{"type":"folders","nonce":"n","items":[]}"#)?.folders, [])
        let text = try XCTUnwrap(PhoneMessage(type: "launch", nonce: "n", text: "go", kind: .codex, folder: "f_1").encoded())
        XCTAssertEqual(try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: String], ["type": "launch", "kind": "codex", "folder": "f_1", "text": "go", "nonce": "n"])
    }

    func testOpenFirstThenHomeThenThoseFromBefore() {
        let cards = [card("a", "~/work/lumen", last: 5), card("b", "~/work/shop/api", last: 9)]
        let list = [recent("f_1", "~/work/kites"), recent("f_2", "~/work/lumen", open: true), recent("f_3", "~/work/atlas/api"), recent("f_4", "~")]
        let folders = Launches.folders(cards, recent: list)
        XCTAssertEqual(folders.map(\.key), ["~/work/shop/api", "~/work/lumen", "home", "~/work/kites", "~/work/atlas/api"], "Each once, and home only as home")
        XCTAssertEqual(folders.map(\.parent), ["shop", nil, nil, nil, "atlas"], "Told apart also from one that is not open")
        XCTAssertEqual(folders.map(\.isRecent), [false, false, false, true, true])
        XCTAssertEqual(Launches.folders(cards), Launches.folders(cards, recent: []))
        // A card that says only the end of its way.
        let cut = Launches.folders([card("a", "…/long/way/api")], recent: [recent("f_1", "~/very/long/way/api", open: true), recent("f_2", "~/other/api")])
        XCTAssertEqual(cut.map(\.key), ["a", "home", "~/other/api"])
        XCTAssertEqual(Launches.find("shop", in: folders).map(\.key), ["~/work/shop/api"], "Also by the parent")
    }

    func testAFolderIsFoundAgain() {
        let cards = [card("a", "~/work/lumen"), card("b", "~/work/lumen", last: 9)], lumen = Launches.Folder(cards[0])
        XCTAssertEqual(Launches.now(lumen, cards)?.like, "a", "By the session that was meant")
        XCTAssertEqual(Launches.now(lumen, [cards[1]])?.like, "b", "By another one there")
        XCTAssertNil(Launches.now(lumen, []))
        let known = [recent("f_1", "~/work/lumen")]
        XCTAssertEqual(Launches.now(lumen, [], recent: known)?.isRecent, true, "By a conversation from before")
        XCTAssertEqual(Launches.now(Launches.Folder(known[0]), [cards[1]], recent: known)?.ref, "f_1", "The word of the Mac says more than a way")
        XCTAssertEqual(Launches.now(Launches.Folder(known[0]), [cards[1]])?.like, "b", "Without it the session there does")
        // The session went to another folder: the old one is what was meant.
        XCTAssertEqual(Launches.now(lumen, [card("a", "~/work/kites")], recent: known)?.path, "~/work/lumen")
        let bare = Launches.Folder(card("a", nil))
        XCTAssertNil(Launches.now(bare, [card("c", nil)], recent: [recent("f_1", "~/x/api")]), "Only a name is no place")
        XCTAssertEqual(Launches.now(.home, []), .home)
    }

    /// Two folders can look the same: a way over 200 characters is cut, and signs that cannot be shown are left out.
    func testTwoThatLookTheSameAreNotGuessedBetween() {
        let twins = [recent("f_1", "…/long/way/api"), recent("f_2", "…/long/way/api")], folders = Launches.folders([], recent: twins)
        XCTAssertEqual(folders.map(\.id), ["home", "f_1", "f_2"])
        XCTAssertEqual(Launches.now(folders[2], [], recent: twins)?.ref, "f_2")
        let kept = Launches.Folder(folders[2].place)
        XCTAssertNil(kept.ref, "Not beyond this connection")
        XCTAssertNil(Launches.now(kept, [], recent: twins))
        XCTAssertNil(Launches.now(kept, [], recent: [twins[0]]), "The other one may only have left the list")
        XCTAssertTrue(Launches.isLost(kept, folders))
        let whole = [recent("f_1", "~/work/api"), recent("f_2", "~/work/api")]
        XCTAssertNil(Launches.now(Launches.Folder(recent("old", "~/work/api")), [], recent: whole))
        XCTAssertEqual(Launches.now(Launches.Folder(whole[1]), [], recent: [whole[0]])?.path, "~/work/api", "A new word for the only one")
    }

    /// `~/nowhere/api` chose the only other api.
    func testReturnTakesAPathOnlyWhenItIsThere() {
        let folders = Launches.folders([card("a", "~/work/shop/api")], recent: [recent("f_1", "~/work/kites"), recent("f_2", "~/work/Harbor")])
        func sure(_ text: String) -> String? { Launches.certain(text, in: Launches.find(text, in: folders))?.key }
        for text in ["~/nowhere/api", "/Users/anna/api", "nowhere/api", "~/work/shop/api/src", "p/api", "/work/shop/api", "~/kites"] { XCTAssertNil(sure(text), text) }
        for text in ["~/work/shop/api", "~/work/shop/api/", " /Users/anna/work/shop/api\n", "shop/api", "~/WORK/shop/API", "api", "ap"] { XCTAssertEqual(sure(text), "~/work/shop/api", text) }
        XCTAssertEqual(sure("~/work/harbor"), "~/work/Harbor")
        XCTAssertEqual(Launches.find("~/nowhere/api", in: folders).map(\.key), ["~/work/shop/api"], "It is still offered to the finger")
        XCTAssertNil(sure(""), "Several")
    }

    private func start(_ cards: [SessionCard], _ list: [RecentFolder]? = nil) async throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: list == nil ? [] : ["launch.folders"]))
        rig.current.inbox(cards)
        if let list { await load(rig, store, list) }
        return (rig, AppModel(store: store))
    }

    private func load(_ rig: Rig, _ store: AppStore, _ list: [RecentFolder]) async {
        let before = rig.current.sent("folders").count
        let asking = Task { await store.loadFolders() }
        for _ in 0..<40 where rig.current.sent("folders").count == before { await Task.yield() }
        rig.current.emit(HostMessage(type: "folders", folders: list, nonce: rig.current.sent("folders").last?.nonce))
        _ = await asking.value
    }

    func testATaskStartsWhereNobodyIs() async throws {
        let (rig, app) = try await start([card("a", "~/work/lumen")], [recent("f_1", "~/work/kites"), recent("f_2", "~/work/api")])
        XCTAssertTrue(app.store.knowsFolders)
        app.launches.draft = "go"
        let kites = Launches.Folder(app.store.recentFolders[0])
        XCTAssertNil(app.launches.start(.codex, in: kites, app: app))
        let order = try XCTUnwrap(rig.current.sent("launch").first)
        XCTAssertEqual([order.folder, order.text, order.ref, order.path, order.folderKey], ["f_1", "go", nil, nil, nil])
        XCTAssertEqual(app.launches.running.map(\.folder), ["kites"])
        XCTAssertEqual(app.launches.lastFolder?.path, "~/work/kites")
        // It has gone meanwhile: nothing was created, the text is back, and it is not offered again.
        rig.current.emit(HostMessage(type: "result", nonce: order.nonce, status: "rejected", code: "folder_gone", message: "x"))
        await turn()
        XCTAssertEqual(app.launches.draft, "go")
        XCTAssertEqual(app.store.taskPlan?.place?.path, "~/work/kites")
        XCTAssertTrue(app.launches.mustChoose)
        XCTAssertEqual(app.launches.lostReason, "kites 这个目录不在了，请重新选")
        XCTAssertEqual(app.store.recentFolders.map(\.ref), ["f_2"])
        XCTAssertTrue(app.launches.problems.isEmpty)
        XCTAssertEqual(rig.current.sent("launch").count, 1)
    }

    /// The bridge has started anew: its names for the folders are other ones now.
    func testAnOldNameIsAskedForOnceMore() async throws {
        let (rig, app) = try await start([], [recent("f_1", "~/work/kites")])
        app.launches.draft = "go"
        XCTAssertNil(app.launches.start(.codex, in: Launches.Folder(app.store.recentFolders[0]), app: app))
        func refuse() throws {
            rig.current.emit(HostMessage(type: "result", nonce: try XCTUnwrap(rig.current.sent("launch").last).nonce, status: "rejected", code: "gone", message: "x"))
        }
        try refuse()
        for _ in 0..<200 where rig.current.sent("folders").count < 2 { await Task.yield() }
        XCTAssertFalse(app.store.knowsFolders)
        rig.current.emit(HostMessage(type: "folders", folders: [recent("f_9", "~/work/kites")], nonce: rig.current.sent("folders").last?.nonce))
        await turn()
        XCTAssertEqual(rig.current.sent("launch").map(\.folder), ["f_1", "f_9"])
        XCTAssertEqual(Set(rig.current.sent("launch").map(\.nonce)).count, 2)
        XCTAssertEqual(rig.current.sent("launch").last?.text, "go")
        XCTAssertEqual(app.launches.draft, "")
        // Never a third time.
        try refuse()
        await turn()
        XCTAssertEqual(rig.current.sent("launch").count, 2)
        XCTAssertEqual(app.launches.draft, "go")
        XCTAssertTrue(app.launches.mustChoose)
    }

    func testANameFromAnotherConnectionStartsNothing() async throws {
        let (rig, app) = try await start([], [recent("f_1", "~/work/kites")])
        rig.current.closed?(nil)
        rig.clock.advance(1500)
        rig.current.emit(HostMessage(type: "welcome", features: ["launch.folders"]))
        rig.current.inbox([])
        XCTAssertTrue(app.store.accepts)
        XCTAssertFalse(app.store.knowsFolders)
        app.launches.draft = "go"
        XCTAssertNotNil(app.launches.start(.codex, in: Launches.Folder(app.store.recentFolders[0]), app: app))
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertEqual(app.launches.draft, "go")
    }

    func testAnOlderMacIsNotAsked() async throws {
        let (rig, app) = try await start([card("a", "~/work/lumen")])
        let asked = await app.store.front.loadFolders()
        XCTAssertFalse(asked)
        XCTAssertTrue(rig.current.sent("folders").isEmpty)
    }

    /// Holding the key goes on in the last project, also when all of it is closed.
    func testTheKeyKnowsTheLastFolder() async throws {
        let (rig, app) = try await start([card("a", "~/work/lumen"), card("b", "~/work/kites")], [recent("f_1", "~/work/kites", open: true)])
        XCTAssertNil(app.launches.start(.claude, in: Launches.Folder(app.store.sessions[1]), app: app))
        rig.current.inbox([card("a", "~/work/lumen")])
        XCTAssertEqual(app.launches.quick?.folder.path, "~/work/kites")
        XCTAssertEqual(app.launches.quick?.folder.isRecent, true)
        rig.current.closed?(nil)
        XCTAssertNil(app.launches.quick)
    }
}

/// A row says that files wait, also without a word.
final class DraftFilesTests: XCTestCase {
    private func card(_ state: SessionCard.State = .idle) -> SessionCard {
        SessionCard(id: "a", agent: .codex, title: "t", folder: "f", state: state, stateAt: 0, activity: "runs", feed: .ready)
    }

    func testOnlyFilesAreADraft() {
        let text = RowText(card(), title: "t", unread: false, files: 2)
        XCTAssertTrue(text.isDraft)
        XCTAssertNil(text.line)
        XCTAssertEqual(text.files, 2)
        XCTAssertFalse(RowText(card(), title: "t", unread: false).isDraft)
        let both = RowText(card(), title: "t", unread: false, draft: "look", files: 1)
        XCTAssertEqual(both.line, "look")
        let live = RowText(card(.working), title: "t", unread: false, files: 1)
        XCTAssertEqual(live.line, "runs")
        XCTAssertEqual(live.footer, "有草稿，Codex 在 f")
        XCTAssertFalse(live.isDraft)
    }

    /// The list hears of another number, and not of every step of an upload.
    @MainActor func testTheListHearsOnlyOfTheNumber() throws {
        let rig = Rig(), now = rig.clock.now.linkMilliseconds
        var record = PhoneRecord(address: rig.address)
        record.attached = ["term_a": ["a", "b"].map { Attachment(id: $0, name: $0 + ".txt", kind: "text/plain", size: 1, at: now) }]
        rig.disk.record = record
        let store = rig.make()
        XCTAssertEqual(store.draftFiles, ["term_a": 2])
        final class Count { var number = 0 }
        let heard = Count()
        func listen() { withObservationTracking { _ = store.draftFiles } onChange: { heard.number += 1 } }
        listen()
        store.brought("a", as: "token")
        XCTAssertEqual(store.files(in: "term_a").first?.token, "token")
        XCTAssertEqual(heard.number, 0)
        store.detach("a", from: "term_a")
        XCTAssertEqual(heard.number, 1)
        XCTAssertEqual(store.draftFiles, ["term_a": 1])
        store.detach("b", from: "term_a")
        XCTAssertTrue(store.draftFiles.isEmpty)
    }
}

/// Several sessions, one confirmation.
@MainActor final class SweepTests: XCTestCase {
    private func turn() async { for _ in 0..<20 { await Task.yield() }; try? await Task.sleep(for: .milliseconds(30)) }

    private func card(_ id: String, _ change: (inout SessionCard) -> Void = { _ in }) -> SessionCard {
        var card = SessionCard(id: id, agent: .codex, title: "T " + id, folder: "f", state: .done, stateAt: 1, feed: .ready)
        card.key = "k-" + id
        change(&card)
        return card
    }

    private func start(_ cards: [SessionCard]) throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["close.clean"]))
        rig.current.inbox(cards)
        return (rig, AppModel(store: store))
    }

    func testOnlyThoseWithNothingToLose() {
        func why(_ change: @escaping (inout SessionCard) -> Void, draft: Bool = false, message: Bool = false) -> String? { Finished.obstacle(card("a", change), hasDraft: draft, hasMessage: message) }
        for state in [SessionCard.State.done, .idle, .stopped] { XCTAssertNil(why { $0.state = state }) }
        XCTAssertNil(why { $0.crew = CrewCounts(running: 0, waiting: 0, done: 4, failed: 1) })
        XCTAssertEqual(why { $0.agent = .shell; $0.state = .shell }, "只能单独关闭")
        XCTAssertEqual(why { $0.unsupportedAgent = true }, "只能单独关闭")
        XCTAssertEqual(why { $0.state = .needsYou }, "在等你回答")
        XCTAssertEqual(why { $0.state = .working }, "又开始工作了")
        XCTAssertEqual(why { $0.turn = .working }, "又开始工作了")
        XCTAssertEqual(why { $0.crew = CrewCounts(running: 1, waiting: 1, done: 0, failed: 0) }, "还有 2 个 worker 在跑")
        XCTAssertEqual(why { $0.background = 2 }, "后台还有 2 个任务")
        XCTAssertEqual(why({ _ in }, draft: true), "还有没发的草稿")
        XCTAssertEqual(why({ _ in }, message: true), "还有消息没送到")
    }

    func testDraftsAndMessagesAreSeen() throws {
        let (rig, app) = try start([card("a"), card("b"), card("c")])
        XCTAssertTrue(app.actions.offersSweep)
        app.store.conversation("a").draft = "wait"
        XCTAssertEqual(app.actions.obstacle(app.store.sessions[0]), "还有没发的草稿")
        let chat = app.store.conversation("b")
        chat.draft = "go"
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(app.actions.obstacle(app.store.sessions[1]), "还有消息没送到")
        XCTAssertFalse(app.actions.offersSweep, "One alone has its own way")
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
        XCTAssertNil(app.actions.obstacle(app.store.sessions[1]))
    }

    func testOneAfterTheOtherWithTheGuardOfASingleOne() async throws {
        let (rig, app) = try start([card("a"), card("b"), card("c"), card("d")])
        let seen = app.store.sessions
        // One works again before the finger comes down.
        rig.current.inbox([card("a"), card("b"), card("c") { $0.state = .working }, card("d")])
        app.actions.closeTogether(seen, from: .inbox)
        XCTAssertEqual(app.actions.closing, ["a", "b", "d"], "All of them answer the finger")
        await turn()
        XCTAssertEqual(rig.current.sent("close").map(\.id), ["a"], "The next one waits here and not on the Mac")
        XCTAssertEqual(rig.current.sent("close").first?.working, false)
        XCTAssertEqual(rig.current.sent("close").first?.key, "k-a")
        rig.current.result(rig.current.sent("close")[0])
        rig.current.inbox([card("b"), card("c") { $0.state = .working }, card("d")])
        for _ in 0..<40 where rig.current.sent("close").count < 2 { await turn() }
        rig.current.emit(HostMessage(type: "result", id: "b", nonce: rig.current.sent("close")[1].nonce, status: "rejected", code: "busy", message: "它又开始工作了。"))
        for _ in 0..<40 where rig.current.sent("close").count < 3 { await turn() }
        // Somebody at the Mac was faster.
        rig.current.inbox([card("b"), card("c") { $0.state = .working }])
        rig.current.emit(HostMessage(type: "result", id: "d", nonce: rig.current.sent("close")[2].nonce, status: "rejected", code: "gone", message: "x"))
        await turn()
        let sweep = try XCTUnwrap(app.actions.sweep)
        XCTAssertTrue(sweep.isOver)
        XCTAssertEqual(rig.current.sent("close").map(\.id), ["a", "b", "d"])
        XCTAssertEqual(rig.current.sent("close").map(\.working), [false, false, false])
        XCTAssertEqual(sweep.closed, 2)
        XCTAssertEqual(sweep.kept.map(\.id), ["b", "c"])
        XCTAssertEqual(sweep.kept.compactMap(Sweep.reason), ["它又开始工作了。", "又开始工作了"])
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertNil(app.toaster.toast, "The panel says it")
        XCTAssertFalse(app.actions.wasClosedHere("b"))
        app.actions.sweepSeen()
        XCTAssertNil(app.actions.sweep)
    }

    /// Between two of them the line breaks. The rest stays, and is told.
    func testWithoutAConnectionTheRestStays() async throws {
        let (rig, app) = try start([card("a"), card("b"), card("c")])
        app.actions.closeTogether(app.store.sessions, from: .inbox)
        await turn()
        app.actions.sweep?.isWatched = false
        rig.current.result(rig.current.sent("close")[0])
        rig.current.inbox([card("b"), card("c")])
        rig.current.closed?(nil)
        for _ in 0..<60 where app.actions.sweep?.isOver == false { await turn() }
        XCTAssertEqual(app.actions.sweep?.kept.map(\.id), ["b", "c"])
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("close") }.count, 1)
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertEqual(app.toaster.toast?.text.hasPrefix("关闭了 1 个，留下 2 个：T b"), true, app.toaster.toast?.text ?? "nothing")
    }
}

final class CloseBackgroundTests: XCTestCase {
    private func card(_ background: Int?, _ state: SessionCard.State = .done) -> SessionCard {
        var card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready)
        card.background = background
        return card
    }

    /// The Mac does not count them as work, so nothing else may be allowed along with these words.
    func testTasksInTheBackgroundAreNamed() {
        let note = CloseNote(card(2))
        XCTAssertEqual(note.sentences.first, "后台还有 2 个任务，关闭后可能会中断。")
        XCTAssertFalse(note.stopsWork)
        XCTAssertNotEqual(note, CloseNote(card(3)), "Another number has to be read again")
        XCTAssertEqual(CloseNote(card(nil)).sentences.count, 1)
        let working = CloseNote(card(1, .working))
        XCTAssertTrue(working.stopsWork)
        XCTAssertEqual(working.sentences.prefix(2), ["它还在工作，关闭后会马上停下。", "后台还有 1 个任务，关闭后可能会中断。"])
    }
}

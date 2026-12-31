import SwiftUI
import XCTest
@testable import HerdrLink

/// Commands, lists on the Mac's screen, and messages that the Mac refused. All texts are invented.
final class DailyTests: XCTestCase {
    private let list = [Command(name: "/resume", hint: "[会话]", about: "选一个以前的会话接着聊"), Command(name: "/model", about: "换一个模型"),
                        Command(name: "/compact", hint: "[要点]", about: "把前面的对话压缩成摘要"), Command(name: "/clear", about: "清空当前对话，重新开始", careful: true),
                        Command(name: "$atlas-model", about: "Draws maps for users"), Command(name: "/mode", about: "x")]

    // MARK: Search

    func testWhatIsTheNameOfACommand() {
        XCTAssertEqual(CommandSearch.word("/", for: .claude), "")
        XCTAssertEqual(CommandSearch.word("/Mo", for: .claude), "mo")
        XCTAssertEqual(CommandSearch.word("／mo", for: .claude), "mo")
        XCTAssertEqual(CommandSearch.word("$at", for: .codex), "at")
        // Pinyin that is still open: “mo de l”.
        XCTAssertEqual(CommandSearch.word("/mo\u{2006}de\u{2006}l", for: .claude), "model")
        for text in ["", "mo", " /mo", "$at", "/model x", "/model ", "/tmp\nx", "看看 /tmp"] { XCTAssertNil(CommandSearch.word(text, for: .claude), text) }
    }

    func testSearchKeepsTheOrderOfTheMac() {
        func names(_ word: String) -> [String] { CommandSearch.find(word, in: list).map(\.name) }
        XCTAssertEqual(names(""), list.map(\.name))
        XCTAssertEqual(names("mo"), ["/model", "/mode", "$atlas-model"])
        XCTAssertEqual(names("mode"), ["/mode", "/model", "$atlas-model"])
        XCTAssertEqual(names("对话"), ["/compact", "/clear"])
        XCTAssertEqual(names("co"), ["/compact"])
        // A path finds nothing, also where an explanation has the same word.
        XCTAssertEqual(names("users"), ["$atlas-model"])
        XCTAssertEqual(names("users/"), [])
        XCTAssertEqual(names("users/x"), [])
    }

    func testWhichCommandATextCalls() {
        XCTAssertEqual(CommandSearch.called("/clear", in: list)?.name, "/clear")
        XCTAssertEqual(CommandSearch.called("/clear now", in: list)?.name, "/clear")
        for text in ["/clearing", "clear", "/Users/x is broken", "see /clear", " /clear", ""] { XCTAssertNil(CommandSearch.called(text, in: list), text) }
    }

    func testOnlyAMessageCallsACommand() {
        func takes(_ agent: AgentKind = .claude, _ state: SessionCard.State = .idle, target: DraftTarget = .same, gone: Bool = false) -> Bool {
            let card = SessionCard(id: "a", agent: agent, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready)
            return ComposerRules(card: card, turn: .idle, draft: "/", online: true, marked: false, gone: gone, target: target).takesCommands
        }
        XCTAssertTrue(takes() && takes(.claude, .working))
        XCTAssertFalse(takes(.claude, .needsYou) || takes(.shell, .shell) || takes(target: .newConversation) || takes(gone: true))
    }

    // MARK: From the Mac

    private func card(_ more: String) throws -> SessionCard {
        try JSONDecoder().decode(SessionCard.self, from: Data(#"{"id":"term_a","agent":"claude","title":"t","folder":"f","stateAt":1,"feed":"ready","key":"k",\#(more)}"#.utf8))
    }

    private let menu = #""prompt":{"id":"m1","fp":"f1","kind":"menu","title":"Select model","keys":["←/→"],"more":true,"freeText":false,"assurance":"checked","options":[{"id":"1","label":"Opus","note":"most capable","current":true,"role":"neutral"},{"id":"2","label":"Sonnet","current":false,"role":"neutral"}]}"#

    func testAListOfTheUsersOwnCommandIsNoRequest() throws {
        let own = try card(#""state":"done","menu":true,"# + menu)
        XCTAssertTrue(own.isPage)
        XCTAssertEqual(own.list?.options.map(\.current), [true, false])
        XCTAssertEqual(own.list?.options.first?.note, "most capable")
        XCTAssertEqual(Words.state(own), "已完成")
        let other = try card(#""state":"needs_you","# + menu)
        XCTAssertFalse(other.isPage)
        XCTAssertEqual(other.list?.id, "m1")
        // Nothing else stands open without waiting for the user.
        XCTAssertNil(try card(#""state":"done","# + menu).prompt)
        XCTAssertNil(try card(#""state":"done","menu":true,"# + menu.replacingOccurrences(of: "\"menu\"", with: "\"approval\"")).prompt)
        XCTAssertEqual(try JSONDecoder().decode(SessionCard.self, from: JSONEncoder().encode(own)), own)
    }

    func testAPageWithoutRows() throws {
        let page = try card(#""state":"idle","menu":true,"screen":["Status","Version: 1"],"page":"pg1""#)
        XCTAssertTrue(page.isPage)
        XCTAssertEqual(page.list?.id, "pg1")
        XCTAssertEqual(page.list?.fp, "pg1")
        XCTAssertEqual(PageWords.title(page), "Mac 上打开了一个页面")
        let shut = try card(#""state":"idle","menu":true,"screen":["Status"]"#)
        XCTAssertTrue(shut.isPage)
        XCTAssertNil(shut.list, "Nothing says how it closes")
    }

    func testWhatOnlyTheTerminalCanDo() throws {
        XCTAssertEqual(PageWords.beyond(try card(#""state":"needs_you","# + menu).list), "这里没有列全。其余的，还有按键 ←/→，在终端里")
        XCTAssertNil(PageWords.beyond(nil))
        let options = (1...10).map { Prompt.Option(id: "\($0)", label: "x", role: .neutral) }
        XCTAssertEqual(PageWords.few(options).count, 7)
        XCTAssertEqual(PageWords.few(Array(options.prefix(9))).count, 9)
    }

    func testMessagesOfTheMac() throws {
        let text = #"{"type":"commands","nonce":"n","id":"term_a","rev":"r1","items":[{"name":"/compact","hint":"[要点]","about":"x","source":"builtin","asks":false,"careful":false},{"name":"/clear","careful":true}]}"#
        let commands = try XCTUnwrap(HostMessage.decode(text))
        XCTAssertEqual(commands.commands, [Command(name: "/compact", hint: "[要点]", about: "x"), Command(name: "/clear", careful: true)])
        XCTAssertEqual(commands.commandsRev, "r1")
        XCTAssertEqual(HostMessage.decode(#"{"type":"commands","nonce":"n","id":"term_a","rev":"r1","items":[]}"#)?.commands, [])
        // Its number is not the name of a list.
        XCTAssertEqual(HostMessage.decode(#"{"type":"inbox","rev":12,"sessions":[],"usage":[],"route":"direct","rtt":38}"#)?.sessions, [])
        let refused = HostMessage.decode(#"{"type":"result","nonce":"n","status":"rejected","code":"prompt_pending","screen":["a"],"canClose":true}"#)
        XCTAssertEqual(refused?.screen, ["a"])
        XCTAssertEqual(refused?.canClose, true)
    }

    // MARK: The list of a session

    /// A conversation does not keep its store alive.
    private var kept: [AppStore] = []

    @MainActor private func online(_ features: [String]? = ["commands"]) throws -> (Rig, AppStore, Conversation) {
        let rig = Rig(), store = rig.make()
        kept.append(store)
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: features))
        rig.current.inbox([rig.card()])
        let chat = store.conversation(rig.id)
        chat.open()
        return (rig, store, chat)
    }

    @MainActor private func tell(_ rig: Rig, _ items: [Command]? = nil) {
        var event = HostMessage(type: "commands", id: rig.id)
        event.commandsRev = "r"
        event.commands = items ?? list
        rig.current.emit(event)
    }

    @MainActor func testCommandsAreAskedForOnceAndKept() throws {
        let (rig, store, _) = try online()
        XCTAssertEqual(rig.current.sent("commands.list").map(\.id), [rig.id])
        XCTAssertNil(store.commands(in: rig.id))
        tell(rig, list + [list[0], Command(name: "no"), Command(name: "/two words"), Command(name: "/")])
        XCTAssertEqual(store.commands(in: rig.id), list)
        rig.current.inbox([rig.card()])
        XCTAssertEqual(rig.current.sent("commands.list").count, 1)
        // Another assistant has others.
        var other = rig.card()
        other.agent = .claude
        rig.current.inbox([other])
        XCTAssertNil(store.commands(in: rig.id))
        XCTAssertEqual(rig.current.sent("commands.list").count, 2)
        rig.current.inbox([rig.card()])
        tell(rig)
        rig.clock.advance(300)
        // The next start has them before the Mac is there, and until it says that it has none.
        let again = rig.make()
        XCTAssertEqual(again.commands(in: rig.id), list)
        rig.current.emit(HostMessage(type: "welcome"))
        XCTAssertNil(again.commands(in: rig.id))
    }

    @MainActor func testAnOlderMacIsNotAsked() throws {
        let (rig, store, _) = try online(nil)
        XCTAssertEqual(rig.current.sent("commands.list"), [])
        XCTAssertNil(store.commands(in: rig.id))
    }

    /// A new Codex session: its record begins with the first message.
    @MainActor func testARecordThatAppearsIsOpened() throws {
        let (rig, _, chat) = try online()
        var card = rig.card()
        card.feed = .none
        rig.current.inbox([card])
        rig.current.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        let before = rig.current.sent("feed.open").count
        rig.current.inbox([card])
        XCTAssertEqual(rig.current.sent("feed.open").count, before)
        rig.current.inbox([rig.card()])
        XCTAssertEqual(rig.current.sent("feed.open").count, before + 1)
        // Once. The Mac may still be right that there is none.
        rig.current.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        rig.current.inbox([rig.card()])
        XCTAssertEqual(rig.current.sent("feed.open").count, before + 1)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a", kind: .assistant, text: "Paris")])
        XCTAssertNil(chat.unavailable)
    }

    /// The assistant keeps no record of a command, so its place is known here alone.
    @MainActor func testWhatComesAfterACommandStandsBelowIt() throws {
        let (rig, _, chat) = try online()
        tell(rig)
        let start = rig.clock.now.linkMilliseconds
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a1", kind: .assistant, at: start - 10, text: "before")])
        chat.draft = "/compact"
        chat.send(.submit)
        rig.current.result(rig.current.sent("send")[0])
        rig.clock.advance(1000)
        let next = FeedItem(id: "a2", kind: .assistant, at: rig.clock.now.linkMilliseconds, text: "after")
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [next], turn: .idle))
        XCTAssertEqual(chat.items.map(\.text), ["before", "/compact", "after"])
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a1", kind: .assistant, at: start - 10, text: "before"), next], gen: "g2")
        XCTAssertEqual(chat.items.map(\.text), ["before", "/compact", "after"])
        rig.clock.advance(300)
        XCTAssertEqual(rig.make().conversation(rig.id).items.map(\.text), ["before", "/compact", "after"])
    }

    // MARK: Delivered, and never recognised in the record

    /// Sent while the assistant worked. The Mac delivered it and then never named it.
    @MainActor private func unnamed(_ texts: [String]) throws -> (Rig, Conversation, Int64) {
        let (rig, _, chat) = try online()
        let start = rig.clock.now.linkMilliseconds
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "c1",
                                     items: [FeedItem(id: "a1", kind: .assistant, at: start - 10, text: "before")], hasMore: false, turn: .working))
        for text in texts {
            chat.draft = text
            chat.send(.submit)
            rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
            rig.clock.advance(100)
        }
        return (rig, chat, start)
    }

    @MainActor private func more(_ rig: Rig, _ items: [FeedItem], turn: Turn) {
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c" + (items.last?.id ?? "x"), items: items, turn: turn))
    }

    @MainActor func testAnOldMessageDoesNotStayAtTheEnd() throws {
        let (rig, chat, start) = try unnamed(["one", "two"])
        more(rig, [FeedItem(id: "a2", kind: .assistant, at: start + 90_000, text: "working")], turn: .working)
        XCTAssertEqual(chat.items.map(\.text), ["before", "working", "one", "two"], "It may still be waiting to be read")
        more(rig, [], turn: .idle)
        XCTAssertEqual(chat.items.map(\.text), ["before", "one", "two", "working"])
        more(rig, [FeedItem(id: "a3", kind: .assistant, at: start + 95_000, text: "after")], turn: .working)
        XCTAssertEqual(chat.items.map(\.text), ["before", "one", "two", "working", "after"])
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a3", kind: .assistant, at: start + 95_000, text: "after")], gen: "g2")
        XCTAssertEqual(chat.items.map(\.text), ["one", "two", "after"])
        rig.clock.advance(300)
        XCTAssertEqual(rig.make().conversation(rig.id).items.map(\.text), ["one", "two", "after"])
    }

    @MainActor func testALaterMessageThatWasReadEndsTheWaiting() throws {
        let (rig, chat, start) = try unnamed(["one"])
        more(rig, [FeedItem(id: "u9", kind: .user, at: start + 70_000, text: "from the Mac")], turn: .working)
        XCTAssertEqual(chat.items.map(\.text), ["before", "one", "from the Mac"])
    }

    /// As on the phone of the user: sent last night, and today Claude has worked for hours. What is
    /// loaded are only its steps, and not one message of the user among them.
    @MainActor func testAMessageOfYesterdayIsNotTheNewestThing() throws {
        let (rig, _, start) = try unnamed(["one", "two", "three"]), day: Int64 = 14 * 60 * 60_000
        rig.clock.advance(Int(day))
        let store = rig.make(), chat = store.conversation(rig.id)
        kept.append(store)
        rig.current.welcome()
        rig.current.inbox([rig.card()])
        chat.open()
        let steps = (0..<60).map { FeedItem(id: "t\($0)", kind: .tool, at: start + day - Int64(60 - $0) * 20_000, text: "step \($0)") }
        let socket = rig.current
        socket.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g2", cursor: "c2", items: steps, hasMore: true, turn: .working))
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c3", items: [FeedItem(id: "now", kind: .assistant, at: start + day, text: "newest")], turn: .working))
        XCTAssertEqual(chat.items.count, 64)
        XCTAssertEqual(chat.items.last?.text, "newest")
        XCTAssertEqual(chat.items.prefix(3).map(\.text), ["one", "two", "three"])
        // Only one that was sent just now waits at the end, also when a step takes long.
        chat.draft = "four"
        chat.send(.submit)
        socket.result(try XCTUnwrap(socket.sent("send").last))
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c4", items: [FeedItem(id: "t99", kind: .tool, at: start + day + 300_000, text: "still at it")], turn: .working))
        XCTAssertEqual(chat.items.last?.text, "four")
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c5", items: [FeedItem(id: "t100", kind: .tool, at: start + day + 900_000, text: "much later")], turn: .working))
        XCTAssertEqual(chat.items.suffix(3).map(\.text), ["four", "still at it", "much later"])
        // The same when the app starts with what is on the phone.
        store.scene(.background)
        XCTAssertEqual(rig.make().conversation(rig.id).items.last?.text, "much later")
    }

    /// It stood back at its place, and then the Mac names it after all: behind what it has recorded.
    @MainActor func testARecordThatComesLateStandsWhereTheMacHasIt() async throws {
        let (rig, chat, start) = try unnamed(["one"])
        let steps = (0..<60).map { FeedItem(id: "t\($0)", kind: .tool, at: start + 800_000 + Int64($0), text: "step \($0)") }
        rig.current.snapshot(rig.id, items: steps, gen: "g2", more: true)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c3", items: [FeedItem(id: "t60", kind: .tool, at: start + 801_000, text: "step 60")], turn: .working))
        XCTAssertEqual(chat.items.first?.text, "one")
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c4",
                                     items: [FeedItem(id: "u1", kind: .user, at: start + 802_000, text: "one"), FeedItem(id: "t61", kind: .tool, at: start + 803_000, text: "step 61")], turn: .working))
        XCTAssertEqual(chat.items.first?.text, "step 0")
        XCTAssertEqual(chat.items.suffix(3).map(\.text), ["step 60", "one", "step 61"])
        XCTAssertEqual(chat.items.count, 63, "Once")
        // A later change of a step finds the right one.
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "c5", items: [FeedItem(id: "t60", kind: .tool, at: start + 801_000, text: "changed")], turn: .working))
        XCTAssertEqual(chat.items.suffix(3).map(\.text), ["changed", "one", "step 61"])
        // Older ones are asked for from the first that the Mac has.
        rig.current.onWrite = { [weak rig] message in
            guard let rig, message.type == "feed.before" else { return }
            rig.current.emit(HostMessage(type: "feed.page", id: rig.id, gen: "g2", items: [], hasMore: false, nonce: message.nonce))
        }
        await chat.loadOlder()
        XCTAssertEqual(rig.current.sent("feed.before").map(\.before), ["t0"])
    }

    /// Written without a connection, and delivered a quarter of an hour later: it waits from then on.
    @MainActor func testTheTimeWithoutAConnectionDoesNotCount() throws {
        let (rig, store, chat) = try online()
        let start = rig.clock.now.linkMilliseconds
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "c1", items: [FeedItem(id: "a1", kind: .assistant, at: start - 10, text: "before")], hasMore: false, turn: .working))
        rig.current.closed?(nil)
        chat.draft = "written in the train"
        chat.send(.submit)
        rig.clock.advance(900_000)
        store.refresh()
        rig.current.welcome()
        rig.current.inbox([rig.card()])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        more(rig, [FeedItem(id: "a2", kind: .tool, at: start + 890_000, text: "meanwhile"), FeedItem(id: "a3", kind: .tool, at: start + 901_000, text: "now")], turn: .working)
        XCTAssertEqual(chat.items.map(\.text), ["before", "meanwhile", "now", "written in the train"])
    }

    @MainActor func testAFreshMessageStaysAtTheEnd() throws {
        let (rig, chat, start) = try unnamed(["one"])
        more(rig, [FeedItem(id: "a2", kind: .assistant, at: start + 5000, text: "just now")], turn: .idle)
        XCTAssertEqual(chat.items.map(\.text), ["before", "just now", "one"])
    }

    @MainActor func testAnOlderPageHoldsTheRecord() async throws {
        let (rig, chat, start) = try unnamed(["one", "one", "two"])
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a9", kind: .assistant, at: start + 900_000, text: "today")], gen: "g2", more: true)
        XCTAssertEqual(chat.items.map(\.text), ["one", "one", "two", "today"])
        let page = [FeedItem(id: "a0", kind: .assistant, at: start - 20, text: "yesterday"), FeedItem(id: "u0", kind: .user, at: start - 5, text: "one"),
                    FeedItem(id: "u1", kind: .user, at: start + 10, text: "one"), FeedItem(id: "a5", kind: .assistant, at: start + 20, text: "answer")]
        rig.current.onWrite = { [weak rig] message in
            guard let rig, message.type == "feed.before" else { return }
            rig.current.emit(HostMessage(type: "feed.page", id: rig.id, gen: "g2", items: page, hasMore: false, nonce: message.nonce))
        }
        XCTAssertTrue(chat.hasMore)
        await chat.loadOlder()
        XCTAssertEqual(rig.current.sent("feed.before").map(\.before), ["a9"])
        XCTAssertEqual(chat.items.map(\.text), ["yesterday", "one", "one", "answer", "one", "two", "today"])
        XCTAssertEqual(chat.items.filter { $0.delivery == .delivered }.map(\.text), ["one", "two"], "Each record settles one message")
        XCTAssertEqual(rig.disk.record?.outbox.map(\.text), ["one", "two"])
    }

    // MARK: Refused messages

    @MainActor private func refused(_ code: String, screen: [String]? = nil, draft: String? = nil, canClose: Bool? = nil, readOnly: Bool? = nil) throws -> (Rig, AppStore, Conversation, String) {
        let (rig, store, chat) = try online()
        chat.draft = "mine"
        chat.send(.submit)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        var result = HostMessage(type: "result", id: rig.id, nonce: sent.nonce, status: "rejected", code: code, message: "x")
        (result.screen, result.draft, result.canClose, result.draftReadOnly) = (screen, draft, canClose, readOnly)
        rig.current.emit(result)
        return (rig, store, chat, try XCTUnwrap(sent.nonce))
    }

    @MainActor private func trouble(_ chat: Conversation, _ nonce: String) throws -> SendTrouble {
        try XCTUnwrap(SendTrouble(try XCTUnwrap(chat.items.last { $0.nonce == nonce }), recovery: chat.recovery(nonce)))
    }

    @MainActor func testAnUnknownScreen() throws {
        let (rig, _, chat, nonce) = try refused("unavailable", screen: ["Welcome", "Press any key"])
        let shown = try trouble(chat, nonce)
        XCTAssertEqual(shown.screen, ["Welcome", "Press any key"])
        XCTAssertEqual(shown.steps, [.go(.sure), .putBack, .terminal])
        XCTAssertFalse(chat.retry(nonce, by: .close) || chat.retry(nonce, by: .join), "The Mac did not offer it")
        XCTAssertTrue(chat.retry(nonce, by: .sure))
        let again = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(again.text, "mine")
        XCTAssertEqual(again.sure, true)
        XCTAssertNil(again.close ?? again.mac.map { _ in true })
        XCTAssertNotEqual(again.nonce, nonce)
    }

    @MainActor func testAPageThatIsStillOpen() throws {
        let (rig, _, chat, nonce) = try refused("prompt_pending", screen: ["Select model"], canClose: true)
        XCTAssertEqual(try trouble(chat, nonce).steps, [.go(.close), .putBack, .terminal])
        XCTAssertTrue(chat.retry(nonce, by: .close))
        XCTAssertEqual(rig.current.sent("send").last?.close, true)
        let (_, _, other, second) = try refused("prompt_pending", screen: ["Allow this?"])
        XCTAssertEqual(try trouble(other, second).steps, [.again(twice: false), .putBack, .terminal])
        XCTAssertFalse(other.retry(second, by: .close))
    }

    @MainActor func testTheTextOnTheMac() throws {
        let (rig, _, chat, nonce) = try refused("draft", draft: "half a thought")
        let shown = try trouble(chat, nonce)
        XCTAssertEqual(shown.draft, "half a thought")
        XCTAssertEqual(shown.steps, [.go(.join), .go(.aside), .putBack, .terminal])
        XCTAssertTrue(chat.retry(nonce, by: .join))
        XCTAssertEqual(rig.current.sent("send").last?.mac, MacText(text: "half a thought", do: .join))
        XCTAssertEqual(rig.current.sent("send").last?.text, "mine")
        XCTAssertEqual(chat.draft, "")
    }

    /// Attachments and a folded paste stand there. The phone sees only how many, so it offers nothing that would take them out.
    @MainActor func testADraftThatOnlyTheMacCanMove() throws {
        let (_, _, chat, nonce) = try refused("draft", draft: "已附加 2 个文件", readOnly: true)
        let shown = try trouble(chat, nonce)
        XCTAssertEqual(shown.draft, "已附加 2 个文件")
        XCTAssertEqual(shown.steps, [.again(twice: false), .putBack, .terminal])
        XCTAssertTrue(shown.reason.contains("搬不走"))
        XCTAssertFalse(chat.retry(nonce, by: .aside))
        XCTAssertFalse(chat.retry(nonce, by: .join))
    }

    /// The text of the Mac is on disk here before the message leaves, also beside a draft.
    @MainActor func testPuttingTheTextAsideLosesNothing() throws {
        let (rig, store, chat, nonce) = try refused("draft", draft: "half a thought")
        chat.draft = "next"
        rig.disk.holdWrites = true
        XCTAssertTrue(chat.retry(nonce, by: .aside))
        XCTAssertEqual(rig.current.sent("send").count, 1, "Not before it is saved")
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], "half a thought\nnext")
        XCTAssertEqual(rig.disk.record?.outbox.last?.mac, MacText(text: "half a thought", do: .aside))
        rig.disk.holdWrites = false
        rig.disk.writes.forEach { $0(true) }
        XCTAssertEqual(rig.current.sent("send").last?.mac?.do, .aside)
        XCTAssertEqual(chat.draft, "half a thought\nnext")
        XCTAssertEqual(store.draftTarget(in: rig.id), .same)
    }

    @MainActor func testARefusalSurvivesARestart() throws {
        let (rig, _, _, nonce) = try refused("draft", draft: "half a thought")
        let store = rig.make(), chat = store.conversation(rig.id)
        rig.current.emit(HostMessage(type: "welcome"))
        rig.current.inbox([rig.card()])
        XCTAssertEqual(try trouble(chat, nonce).draft, "half a thought")
        XCTAssertTrue(chat.retry(nonce, by: .join))
        XCTAssertEqual(rig.current.sent("send").last?.text, "mine")
    }

    // MARK: Stop first, then send

    @MainActor private func working() throws -> (Rig, AppStore, Conversation, SessionCard) {
        let (rig, store, chat) = try online()
        var card = rig.card()
        card.state = .working
        card.turn = .working
        rig.current.inbox([card])
        return (rig, store, chat, card)
    }

    @MainActor func testAMessageWaitsForTheEndOfTheTurn() async throws {
        let (rig, store, chat, card) = try working()
        let actions = Actions(store: store, toaster: Toaster())
        chat.draft = "the other way"
        XCTAssertTrue(actions.interrupt(card, with: chat))
        XCTAssertEqual(chat.draft, "")
        XCTAssertEqual(rig.disk.record?.outbox.map(\.text), ["the other way"], "On disk before anything ended")
        XCTAssertEqual(chat.items.last?.afterStop, true)
        // Something else that is written now stays behind it.
        chat.draft = "and then"
        chat.send(.submit)
        XCTAssertEqual(rig.current.sent("send"), [])
        XCTAssertFalse(actions.interrupt(card, with: chat), "One at a time")
        rig.current.result(try XCTUnwrap(rig.current.sent("stop").first))
        for _ in 0..<50 where rig.current.sent("send").isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["the other way"])
        rig.current.result(rig.current.sent("send")[0])
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["the other way", "and then"])
        XCTAssertEqual(rig.current.sent("stop").count, 1)
    }

    @MainActor func testItStaysWhenTheTurnGoesOn() async throws {
        let (rig, store, chat, card) = try working()
        let actions = Actions(store: store, toaster: Toaster())
        chat.draft = "the other way"
        XCTAssertTrue(actions.interrupt(card, with: chat))
        rig.current.result(try XCTUnwrap(rig.current.sent("stop").first), "unknown")
        for _ in 0..<50 where chat.items.last?.delivery == .queued { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(rig.current.sent("send"), [])
        let nonce = try XCTUnwrap(chat.items.last?.nonce)
        XCTAssertEqual(try trouble(chat, nonce).steps.first, .again(twice: false))
        XCTAssertTrue(chat.retry(nonce))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["the other way"])
    }

    func testWhatClaudeGivesBack() {
        let long = "Look at the cache of the search, find out why every page is read twice, and write a test for it"
        XCTAssertFalse(SaidText.isBack("fix the  search\n", of: "fix the search"))
        XCTAssertTrue(SaidText.isBack("修一下\n搜索", of: "修一下搜索"))
        // Wrapped, but cut at the end. It might be a different draft.
        XCTAssertFalse(SaidText.isBack("Look at the cache of the search, find\nout why every page is read twi", of: long))
        XCTAssertFalse(SaidText.isBack("Look at the cache of the search, find\nout why every page is read twi…", of: long))
        XCTAssertFalse(SaidText.isBack("a bc", of: "ab c"))
        // Too short to be sure, another text, or one that goes on.
        for draft in ["Look at the", "fix the cache", "", " \n", "…", long + " and also this", "Look at the cache of the search, find out why every page is slow"] {
            XCTAssertFalse(SaidText.isBack(draft, of: long), draft)
        }
        XCTAssertFalse(SaidText.isBack("x", of: ""))
    }

    /// A session with something said, stopped while it works on it. Then the next message is refused.
    @MainActor private func stopped(_ draft: String) async throws -> (Rig, AppStore, Conversation) {
        let (rig, store, chat, card) = try working()
        rig.current.snapshot(rig.id, items: [FeedItem(id: "u1", kind: .user, at: 1, text: "fix the search")])
        let actions = Actions(store: store, toaster: Toaster())
        chat.draft = "the other way"
        XCTAssertTrue(actions.interrupt(card, with: chat))
        chat.draft = "and then"
        chat.send(.submit)
        rig.current.result(try XCTUnwrap(rig.current.sent("stop").first))
        for _ in 0..<50 where rig.current.sent("send").isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        refuse(rig, draft)
        return (rig, store, chat)
    }

    @MainActor private func refuse(_ rig: Rig, _ draft: String) {
        var result = HostMessage(type: "result", id: rig.id, nonce: rig.current.sent("send").last?.nonce, status: "rejected", code: "draft", message: "x")
        result.draft = draft
        rig.current.emit(result)
    }

    @MainActor func testRejectedStopCannotAutoClearLaterMacDraft() throws {
        for result in ["rejected", "unknown", "pending"] {
            let (rig, store, chat, card) = try working()
            rig.current.snapshot(rig.id, items: [FeedItem(id: "u", kind: .user, text: "original")])
            _ = store.stop(card)
            rig.current.result(try XCTUnwrap(rig.current.sent("stop").first), result)
            chat.draft = "next"
            XCTAssertTrue(chat.send(.submit))
            refuse(rig, "original")
            XCTAssertEqual(rig.current.sent("send").count, 1, result)
            XCTAssertEqual(chat.items.last?.refusal?.draft, "original")
        }
    }

    @MainActor func testConfirmedStopOnlyCoversThatPromptAndTurn() throws {
        for change in ["key", "agent", "turn", "prompt", "prefix", "older stop"] {
            let (rig, store, chat, card) = try working()
            let original = String(repeating: "a", count: 50) + " more"
            rig.current.snapshot(rig.id, items: [FeedItem(id: "u", kind: .user, text: original)])
            _ = store.stop(card)
            let stop = try XCTUnwrap(rig.current.sent("stop").first)
            if change == "older stop" { _ = store.stop(card) }
            rig.current.result(stop)
            var next = card
            if change == "key" { next.key = "new" }
            if change == "agent" { next.agent = .claude }
            if change == "turn" { next.stateAt += 1 }
            rig.current.inbox([next])
            if change == "prompt" { rig.current.snapshot(rig.id, items: [FeedItem(id: "v", kind: .user, text: original)]) }
            chat.draft = "next"
            XCTAssertTrue(chat.send(.submit))
            refuse(rig, change == "prefix" ? String(original.prefix(45)) : original)
            XCTAssertEqual(rig.current.sent("send").count, 1, change)
        }
    }

    @MainActor func testConfirmedStopFollowsTheTurnToItsPermanentKey() throws {
        let (rig, store, chat, card) = try working()
        var current = card
        current.key = "temporary"
        rig.current.inbox([current])
        rig.current.snapshot(rig.id, items: [FeedItem(id: "u", kind: .user, text: "original")])
        _ = store.stop(current)
        current.was = current.key
        current.key = "permanent"
        current.state = .idle
        current.turn = .idle
        current.stateAt += 1
        rig.current.inbox([current])
        rig.current.result(try XCTUnwrap(rig.current.sent("stop").first))
        chat.draft = "next"
        XCTAssertTrue(chat.send(.submit))
        refuse(rig, "original")
        XCTAssertEqual(rig.current.sent("send").map(\.key), ["permanent", "permanent"])
        XCTAssertEqual(rig.current.sent("send").last?.mac?.do, .aside)
    }

    @MainActor func testTheStoppedTextIsPassedOnce() async throws {
        let (rig, _, chat) = try await stopped("fix the\nsearch")
        let sent = rig.current.sent("send")
        XCTAssertEqual(sent.map(\.text), ["the other way", "the other way"], "Before what was written later")
        XCTAssertEqual(sent[1].mac, MacText(text: "fix the\nsearch", do: .aside))
        XCTAssertNotEqual(sent[1].nonce, sent[0].nonce)
        XCTAssertEqual(chat.draft, "", "It stands in the conversation")
        XCTAssertEqual(rig.disk.record?.outbox.first?.mac?.do, .aside)
        XCTAssertEqual(chat.items.compactMap(\.text), ["fix the search", "the other way", "and then"])
        // No loop.
        refuse(rig, "fix the search")
        XCTAssertEqual(try trouble(chat, try XCTUnwrap(sent[1].nonce)).draft, "fix the search")
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["the other way", "the other way", "and then"])
    }

    @MainActor func testAnyOtherDraftIsAskedAbout() async throws {
        let (rig, _, chat) = try await stopped("half a thought")
        let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
        XCTAssertEqual(try trouble(chat, nonce).draft, "half a thought")
        XCTAssertFalse(rig.current.sent("send").contains { $0.mac != nil })
        // Without a stop the same text is asked about as well.
        let (other, _, second, _) = try working()
        other.current.snapshot(other.id, items: [FeedItem(id: "u1", kind: .user, at: 1, text: "fix the search")])
        second.draft = "the other way"
        second.send(.submit)
        refuse(other, "fix the search")
        XCTAssertEqual(other.current.sent("send").count, 1)
    }

    func testWhyAMessageStays() {
        func card(_ state: SessionCard.State, _ turn: Turn = .idle) -> SessionCard {
            SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready, turn: turn)
        }
        XCTAssertNil(Actions.problem(.done, code: nil, now: card(.working, .working)))
        // It ended by itself.
        XCTAssertNil(Actions.problem(.rejected("x"), code: "not_running", now: card(.working, .working)))
        XCTAssertNil(Actions.problem(.rejected("x"), code: nil, now: card(.done)))
        XCTAssertNil(Actions.problem(.rejected("x"), code: nil, now: card(.working)), "Only workers are left")
        XCTAssertNotNil(Actions.problem(.rejected("x"), code: "prompt_pending", now: card(.needsYou)))
        XCTAssertNotNil(Actions.problem(.rejected("x"), code: nil, now: card(.working, .working)))
        XCTAssertNotNil(Actions.problem(.unknown, code: nil, now: card(.done)))
    }

    /// The app was closed in between.
    @MainActor func testAWaitingMessageSurvivesARestart() throws {
        let (rig, _, chat, _) = try working()
        chat.draft = "the other way"
        let nonce = try XCTUnwrap(chat.sendAfterStop())
        XCTAssertTrue(chat.withdraw(nonce, toDraft: true))
        XCTAssertEqual(chat.draft, "the other way")
        let again = try XCTUnwrap(chat.sendAfterStop())
        let store = rig.make(), after = store.conversation(rig.id)
        rig.current.emit(HostMessage(type: "welcome"))
        rig.current.inbox([rig.card()])
        XCTAssertEqual(rig.current.sent("send"), [], "Nobody knows how the turn ended")
        XCTAssertEqual(try trouble(after, again).steps, [.again(twice: false), .putBack])
        XCTAssertTrue(after.retry(again))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["the other way"])
    }

    // MARK: 常用语

    func testWhenTheUsualIsOffered() {
        func card(_ state: SessionCard.State, _ agent: AgentKind = .claude) -> SessionCard {
            SessionCard(id: "a", agent: agent, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready)
        }
        XCTAssertTrue(Phrases.fit(card(.done), isWriting: false) && Phrases.fit(card(.idle), isWriting: false) && Phrases.fit(card(.working), isWriting: true))
        XCTAssertFalse(Phrases.fit(card(.working), isWriting: false) || Phrases.fit(card(.needsYou), isWriting: true))
        XCTAssertFalse(Phrases.fit(card(.shell, .shell), isWriting: true) || Phrases.fit(nil, isWriting: true))
        var page = card(.done)
        (page.menu, page.screen) = (true, ["Status"])
        XCTAssertFalse(Phrases.fit(page, isWriting: true))
        XCTAssertEqual(Phrases.clean([" 继续 ", "", "测试", "继续", "\n"]), ["继续", "测试"])
    }

    @MainActor func testTheUsualIsKept() throws {
        let name = "phrases-" + UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let settings = PhoneSettings(defaults: defaults)
        XCTAssertEqual(settings.phrases, ["继续"])
        settings.phrases = ["测试", "继续"]
        XCTAssertEqual(PhoneSettings(defaults: defaults).phrases, ["测试", "继续"])
        settings.phrases = []
        XCTAssertEqual(PhoneSettings(defaults: defaults).phrases, [], "Taken out is taken out")
    }

    // MARK: Lists and pages

    @MainActor func testWritingOnClosesThePageOfACommand() throws {
        let (rig, _, chat) = try online()
        var card = rig.card()
        card.menu = true
        card.screen = ["Status"]
        rig.current.inbox([card])
        chat.draft = "go on"
        chat.send(.submit)
        XCTAssertEqual(rig.current.sent("send").last?.close, true)
        rig.current.result(rig.current.sent("send")[0])
        rig.current.inbox([rig.card()])
        chat.draft = "and on"
        chat.send(.submit)
        XCTAssertNil(rig.current.sent("send").last?.close)
    }

    /// Turning goes the way of a row, and only where the Mac has said that there is a page.
    @MainActor func testTurningThePagesOfAList() async throws {
        let list = try card(#""state":"done","menu":true,"# + menu.replacingOccurrences(of: #""more":true"#, with: #""more":true,"flip":["next"],"range":"1-10 / 1658""#))
        XCTAssertEqual(list.prompt?.range, "1-10 / 1658")
        XCTAssertTrue(PageWords.flips(list.list))
        XCTAssertEqual(PageWords.beyond(list.list), "还能用按键 ←/→，在终端里", "Not that some are missing")
        XCTAssertFalse(PageWords.flips(try card(#""state":"done","menu":true,"# + menu).list))
        let (rig, store, _) = try online()
        let decisions = Decisions(store: store)
        var shown = rig.card()
        (shown.menu, shown.prompt) = (true, list.prompt)
        rig.current.inbox([shown])
        decisions.choose("next", on: shown)
        let turn = try XCTUnwrap(rig.current.sent("answer").last)
        XCTAssertEqual([turn.prompt, turn.option], ["m1", "next"])
        XCTAssertEqual(decisions.choice(in: shown)?.isFlip, true)
        decisions.choices = [:]
        decisions.choose("prev", on: shown)
        for _ in 0..<50 where decisions.choice(in: shown)?.phase == .sending { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(rig.current.sent("answer").count, 1, "There is none before it")
    }

    @MainActor func testClosingAPageAndChoosingARow() async throws {
        let (rig, store, _) = try online()
        let decisions = Decisions(store: store)
        var card = rig.card()
        card.menu = true
        card.screen = ["Status"]
        card.page = "pg1"
        rig.current.inbox([card])
        decisions.choose(Decisions.esc, on: card)
        decisions.choose(Decisions.esc, on: card)
        XCTAssertEqual(rig.current.sent("answer").count, 1)
        let closing = try XCTUnwrap(rig.current.sent("answer").first)
        XCTAssertEqual([closing.prompt, closing.fp, closing.option], ["pg1", "pg1", "esc"])
        rig.current.result(closing, "rejected")
        for _ in 0..<50 where decisions.choice(in: card)?.phase == .sending { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(decisions.choice(in: card)?.phase, .refused("请求已变化"))
        // A list. A row of an older one is not chosen.
        var next = rig.card()
        next.menu = true
        next.prompt = Prompt(id: "m1", fp: "f1", kind: .menu, title: "Select model", options: [.init(id: "1", label: "Opus", role: .neutral)], freeText: false, assurance: .checked)
        rig.current.inbox([next])
        XCTAssertNil(decisions.choice(in: next))
        decisions.choose("1", on: card)
        XCTAssertEqual(rig.current.sent("answer").count, 1)
        decisions.choices = [:]
        decisions.choose("1", on: next)
        XCTAssertEqual(rig.current.sent("answer").last?.option, "1")
        XCTAssertNil(decisions.held[rig.id], "It is no request")
    }
}

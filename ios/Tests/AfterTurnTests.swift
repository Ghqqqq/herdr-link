import XCTest
@testable import HerdrLink

/// A message for after the turn, and what the line under a message says. Against the wire of docs/protocol-v2.md §17.
@MainActor final class AfterTurnTests: XCTestCase {
    private var kept: [AppStore] = []

    private func inbox(_ rig: Rig, state: String = "working", turn: String = "working", more: String = "") throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"""
        {"type":"inbox","sessions":[{"id":"term_a","agent":"codex","key":"k","title":"测试","folder":"Atlas","state":"\#(state)",
        "stateAt":1000,"feed":"ready","turn":"\#(turn)","lastItem":"i1"\#(more)}],"usage":[]}
        """#))
    }

    private func online(_ features: [String] = ["send.next"]) throws -> (Rig, AppStore, Conversation) {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        kept.append(store)
        // The Mac answers every knock at once.
        let line = rig.current
        line.onWrite = { [weak line] in if $0.type == "ping" { line?.emit(HostMessage(type: "pong", t: $0.t)) } }
        rig.current.emit(HostMessage(type: "welcome", features: features))
        rig.current.emit(try inbox(rig))
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "c1", items: [FeedItem(id: "i1", kind: .assistant, text: "On it.")], hasMore: false, turn: .working))
        return (rig, store, chat)
    }

    private func result(_ message: PhoneMessage, _ more: String) throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"{"type":"result","id":"term_a","nonce":"\#(message.nonce ?? "")",\#(more)}"#))
    }

    private let waiting = #""status":"pending","code":"waiting","message":"正在等这一轮结束。""#

    private func line(_ item: FeedItem?, _ store: AppStore) -> String? {
        guard let item else { return nil }
        switch item.delivery {
        case .queued, .sending: return DeliveryWords.moving(item, isOffline: false, isLoading: false)
        case .delivered: return DeliveryWords.arrived(item)
        case nil: return item.nonce == nil ? nil : DeliveryWords.read(store.landing(of: item.nonce, in: "term_a"))
        case .failed, .unknown: return "trouble"
        }
    }

    private func canTakeBack(_ item: FeedItem?, _ store: AppStore? = nil) -> Bool {
        item.map { DeliveryWords.canTakeBack($0, fromQueue: store?.recallsQueued == true) } ?? false
    }

    private func later(_ text: String, _ chat: Conversation, _ rig: Rig) throws -> PhoneMessage {
        chat.draft = text
        XCTAssertTrue(chat.sendLater())
        XCTAssertTrue(chat.draft.isEmpty)
        return try XCTUnwrap(rig.current.sent("send").last)
    }

    private func plain(_ text: String, _ chat: Conversation, _ rig: Rig) throws -> PhoneMessage {
        chat.draft = text
        XCTAssertTrue(chat.send(.submit))
        return try XCTUnwrap(rig.current.sent("send").last)
    }

    private func echo(_ rig: Rig, _ id: String, _ text: String, nonce: String?, turn: Turn = .working) {
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c-" + id,
                                     items: [FeedItem(id: id, kind: .user, at: rig.clock.now.linkMilliseconds, text: text, nonce: nonce)], turn: turn))
    }

    // MARK: Where a message went

    func testEveryLandingHasItsWordsAndKeepsThem() throws {
        for (into, delivered, read) in [(#""into":"turn""#, "已补充到本轮", "已补充到本轮"), (#""into":"queue""#, "已排队，等这轮结束", "已送达"),
                                        (#""into":"new""#, "已送达", "已送达"), (#""code":"""#, "已交给 Mac", "已送达")] {
            let (rig, store, chat) = try online(), message = try plain("a", chat, rig)
            XCTAssertNil(message.when)
            XCTAssertEqual(line(chat.items.last, store), "发送中")
            rig.current.emit(try result(message, #""status":"delivered","# + into))
            XCTAssertEqual(line(chat.items.last, store), delivered)
            // The connection goes and comes back, and the same is said.
            rig.current.closed?(nil)
            rig.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
            rig.current.emit(try inbox(rig))
            XCTAssertEqual(line(chat.items.last, store), delivered)
            rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [], turn: .working))
            echo(rig, "u1", "a", nonce: message.nonce)
            XCTAssertEqual(line(chat.items.last, store), read)
            XCTAssertEqual(chat.items.count, 2)
            XCTAssertEqual(rig.disk.record?.outbox.count, 0)
            // The app is started again, and the Mac has forgotten whose message it was.
            let next = Rig()
            next.disk.record = rig.disk.record
            next.disk.snapshot = InboxCache(address: next.address, sessions: store.sessions, inboxAt: next.clock.now, feeds: [rig.id: try XCTUnwrap(chat.saved)])
            let cold = next.make(), again = cold.conversation(rig.id)
            XCTAssertEqual(line(again.items.last, cold), read)
            let id = try XCTUnwrap(again.items.last.map { FeedRow.user($0, last: true).id })
            next.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
            next.current.emit(try inbox(next))
            again.open()
            var bare = try XCTUnwrap(chat.items.last)
            bare.nonce = nil
            next.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g2", cursor: "d1", items: [bare], hasMore: false, turn: .idle))
            XCTAssertEqual(line(again.items.last, cold), read, "The Mac has started its helper again")
            XCTAssertEqual(again.items.last.map { FeedRow.user($0, last: true).id }, id, "The same row")
        }
    }

    func testTheRecordCanComeBeforeTheReceipt() throws {
        let (rig, store, chat) = try online(), message = try plain("a", chat, rig)
        echo(rig, "u1", "a", nonce: message.nonce)
        XCTAssertEqual(line(chat.items.last, store), "发送中")
        rig.current.emit(try result(message, #""status":"delivered","into":"turn""#))
        XCTAssertEqual(line(chat.items.last, store), "已补充到本轮")
        XCTAssertNil(chat.items.last?.delivery)
    }

    func testASendAcrossFeedRestMatchesItsEchoOnce() throws {
        for inFlight in [true, false] {
            let (rig, store, chat) = try online(), message = try plain("a", chat, rig)
            store.lingers = { nil }
            store.scene(.background)
            rig.clock.advance(3_000)
            XCTAssertEqual(rig.current.sent("feed.close").map(\.id), [chat.id])
            if inFlight {
                echo(rig, "u1", "a", nonce: message.nonce)
                XCTAssertEqual(line(chat.items.last, store), "发送中")
                XCTAssertTrue(chat.isStale)
            }
            rig.current.emit(try result(message, #""status":"delivered","into":"turn""#))
            XCTAssertFalse(store.hasOutgoing)
            store.scene(.active)
            XCTAssertEqual(rig.current.sent("feed.open").last?.cursor, inFlight ? "c-u1" : "c1")
            echo(rig, "u1", "a", nonce: message.nonce)
            XCTAssertEqual(chat.items.map(\.id), ["i1", "u1"])
            XCTAssertEqual(line(chat.items.last, store), "已补充到本轮")
            XCTAssertEqual(rig.current.sent("send"), [message])
        }
    }

    func testAHeldMessageFollowsTheInboxWhileTheFeedRests() throws {
        let (rig, store, chat) = try online(), message = try later("a", chat, rig)
        rig.current.emit(try result(message, waiting))
        store.lingers = { nil }
        store.scene(.background)
        rig.clock.advance(4_000)
        XCTAssertTrue(chat.isStale)
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        rig.clock.advance(1_100)
        XCTAssertEqual(rig.current.sent("send"), [message, message], "The same nonce asks about the held message")
        rig.current.emit(try result(message, #""status":"delivered","into":"new""#))
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        XCTAssertEqual(rig.current.sent("feed.open").count, 1)
    }

    func testAnOlderMacSaysWhatItSaidBefore() throws {
        let (rig, store, chat) = try online([]), message = try plain("a", chat, rig)
        rig.current.emit(try result(message, #""status":"delivered""#))
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        XCTAssertFalse(store.keepsForLater)
    }

    /// It stands at the end for as long as the turn runs, also for hours.
    func testAQueuedMessageStaysAtTheEndOfALongTurn() throws {
        let (rig, store, chat) = try online(), message = try plain("a", chat, rig)
        rig.current.emit(try result(message, #""status":"delivered","into":"queue""#))
        rig.clock.advance(40 * 60_000)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c5",
                                     items: [FeedItem(id: "t", kind: .assistant, at: rig.clock.now.linkMilliseconds, text: "Still at it.")], turn: .working))
        XCTAssertEqual(chat.items.last?.nonce, message.nonce)
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        // The end of the turn alone moves nothing either. The record comes a moment later.
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c6", items: [], turn: .idle))
        XCTAssertEqual(chat.items.last?.nonce, message.nonce)
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        echo(rig, "u1", "a", nonce: message.nonce)
        XCTAssertEqual(chat.items.map(\.id), ["i1", "t", "u1"])
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        XCTAssertEqual(DeliveryWords.arrived(FeedItem(id: "x", kind: .user, into: .queue), isOver: true), "已交给 Mac", "No record will ever tell")
    }

    func testFillingIsNotSending() throws {
        let (rig, store, chat) = try online([])
        chat.draft = "make index"
        XCTAssertTrue(chat.send(.fill))
        let message = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(line(chat.items.last, store), "正在填入")
        rig.current.emit(try result(message, #""status":"rejected","code":"unavailable","message":"没有写进去""#))
        let refused = try XCTUnwrap(chat.items.last), trouble = try XCTUnwrap(SendTrouble(refused, recovery: .retry))
        XCTAssertEqual(trouble.steps.first.map { SendTrouble.title($0, code: refused.deliveryCode, isFill: refused.isFill) }, "再填一次")
        XCTAssertTrue(chat.retry(try XCTUnwrap(refused.nonce)))
        let again = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(again.mode, .fill)
        rig.current.emit(try result(again, #""status":"delivered""#))
        XCTAssertEqual(line(chat.items.last, store), "已填入 Mac，未提交")
        // After a new start the same is said.
        let next = Rig()
        next.disk.record = rig.disk.record
        let cold = next.make()
        XCTAssertEqual(line(cold.conversation(rig.id).items.last, cold), "已填入 Mac，未提交")
        XCTAssertEqual(SendTrouble.title(.again(twice: false), code: nil), "再发一次")
        XCTAssertTrue(SendTrouble.warning("a", isFill: true).contains("再填到"))
    }

    // MARK: After this turn

    func testItWaitsOnTheMacAndLetsOthersPass() throws {
        let (rig, store, chat) = try online(), message = try later("then the notes", chat, rig)
        XCTAssertEqual(message.when, "next")
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        XCTAssertFalse(canTakeBack(chat.items.last), "Codex may take it into its queue in a moment")
        rig.current.emit(try result(message, waiting))
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        XCTAssertTrue(canTakeBack(chat.items.last))
        // Another word for the running turn goes at once and stands above it.
        let now = try plain("use the cache", chat, rig)
        XCTAssertEqual(now.text, "use the cache")
        XCTAssertNil(now.when)
        XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "use the cache", "then the notes"])
        rig.current.emit(try result(now, #""status":"delivered","into":"turn""#))
        echo(rig, "u1", "use the cache", nonce: now.nonce)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c9", items: [FeedItem(id: "a2", kind: .assistant, at: rig.clock.now.linkMilliseconds, text: "Good.")], turn: .working))
        XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "use the cache", "Good.", "then the notes"], "What waits stays at the end")
        // Nobody asks every few seconds while the turn runs.
        let asked = rig.current.sent("send").count
        rig.clock.advance(600_000)
        XCTAssertEqual(rig.current.sent("send").count, asked)
        XCTAssertTrue(rig.current.sent("outcome").isEmpty)
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        rig.current.emit(try result(message, #""status":"delivered","into":"new""#))
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        rig.clock.advance(60_000)
        XCTAssertEqual(rig.current.sent("send").count, asked)
    }

    /// Codex keeps it in its own queue, and then it is delivered. It still stands at the end until it was read.
    func testWhatTheAssistantQueuesStaysBehindWhatItReads() throws {
        for isLater in [true, false] {
            let (rig, store, chat) = try online(), message = try isLater ? later("then the notes", chat, rig) : plain("then the notes", chat, rig)
            chat.draft = "use the cache"
            if !isLater { XCTAssertTrue(chat.send(.submit)); XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "then the notes", "use the cache"]) }
            rig.current.emit(try result(message, #""status":"delivered","into":"queue""#))
            if isLater { XCTAssertTrue(chat.send(.submit)) }
            XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "use the cache", "then the notes"])
            XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
            XCTAssertFalse(canTakeBack(chat.items.last, store), "This Mac cannot get it out of there")
            let now = try XCTUnwrap(rig.current.sent("send").last)
            XCTAssertEqual(now.text, "use the cache")
            rig.current.emit(try result(now, #""status":"delivered","into":"turn""#))
            echo(rig, "u1", "use the cache", nonce: now.nonce)
            rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c9", items: [FeedItem(id: "a2", kind: .assistant, at: rig.clock.now.linkMilliseconds, text: "Good.")], turn: .working))
            XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "use the cache", "Good.", "then the notes"])
            let rows = FeedRow.build(chat.items)
            XCTAssertEqual(rows.compactMap { if case .user(let item, true) = $0 { return item.text } else { return nil } }, ["use the cache"], "Its line stays")
            echo(rig, "u2", "then the notes", nonce: message.nonce)
            XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "use the cache", "Good.", "then the notes"], "Nothing jumps when it is read")
            XCTAssertEqual(line(chat.items.last, store), "已送达")
        }
    }

    /// The word about the end was lost: the phone asks under the same name, and never as a new message.
    func testTheEndOfTheTurnIsAskedFor() throws {
        let (rig, _, chat) = try online(), message = try later("a", chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        rig.clock.advance(1_100)
        XCTAssertEqual(rig.current.sent("send"), [message, message])
    }

    func testAReconnectAndANewStartAskAgainUnderTheSameName() throws {
        let (rig, store, chat) = try online(), message = try later("a", chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.closed?(nil)
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        rig.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        XCTAssertEqual(rig.current.sent("send"), [message])
        rig.current.emit(try inbox(rig))
        rig.current.emit(try result(message, waiting))
        let next = Rig()
        next.disk.record = rig.disk.record
        next.disk.snapshot = InboxCache(address: next.address, sessions: store.sessions, inboxAt: next.clock.now)
        let cold = next.make()
        XCTAssertEqual(line(cold.conversation(rig.id).items.last, cold), "已排队，等这轮结束")
        next.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        XCTAssertEqual(next.current.sent("send"), [message])
        XCTAssertEqual(cold.conversation(rig.id).items.count, 1)
    }

    func testItComesBackIntoTheDraftOnlyWhenTheMacLetsGo() throws {
        let (rig, store, chat) = try online(), message = try later("first", chat, rig)
        rig.current.emit(try result(message, waiting))
        chat.draft = "second"
        var ends: [RecallEnd] = []
        chat.recall(try XCTUnwrap(message.nonce), now: false) { ends.append($0) }
        let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first)
        XCTAssertEqual(cancel.target, message.nonce)
        XCTAssertEqual(line(chat.items.last, store), "正在撤回")
        XCTAssertEqual(chat.draft, "second", "Not before the Mac has answered")
        // The answer is lost with the connection. The same question is asked again.
        rig.current.closed?(nil)
        rig.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        XCTAssertEqual(rig.current.sent("send.cancel"), [cancel])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")","status":"delivered"}"#)))
        XCTAssertEqual(chat.draft, "first\nsecond")
        XCTAssertEqual(ends, [.back])
        XCTAssertEqual(chat.items.map(\.id), ["i1"])
        XCTAssertEqual(rig.disk.record?.outbox.count, 0)
        rig.clock.advance(60_000)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    /// The Mac ends the message itself as well, before or after it answers the question. That is no error.
    func testTheMessageThatWasTakenBackEndsWithoutAnError() throws {
        for isFirst in [true, false] {
            for now in [false, true] {
                let (rig, store, chat) = try online(), message = try later("first", chat, rig)
                rig.current.emit(try result(message, waiting))
                var ends: [RecallEnd] = []
                chat.recall(try XCTUnwrap(message.nonce), now: now) { ends.append($0) }
                let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first), gone = try result(message, #""status":"rejected","code":"gone","message":"没有发送""#)
                let yes = try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")","status":"delivered"}"#))
                for event in isFirst ? [gone, yes] : [yes, gone] { rig.current.emit(event) }
                XCTAssertEqual(ends, [.back])
                XCTAssertTrue(store.stuck.isEmpty)
                XCTAssertTrue(store.lost.isEmpty)
                XCTAssertEqual(chat.draft, now ? "" : "first")
                XCTAssertEqual(rig.current.sent("send").count, now ? 2 : 1)
                XCTAssertEqual(chat.items.count, now ? 2 : 1)
            }
        }
    }

    func testOneThatWasTakenBackBeforeANewStart() throws {
        let (rig, store, chat) = try online()
        // Wanted back, and the app was ended before the answer came. The next start asks once more.
        let asked = try later("third", chat, rig)
        rig.current.emit(try result(asked, waiting))
        chat.recall(try XCTUnwrap(asked.nonce), now: false)
        let cancel = try XCTUnwrap(rig.current.sent("send.cancel").last), next = Rig()
        next.disk.record = rig.disk.record
        next.disk.snapshot = InboxCache(address: next.address, sessions: store.sessions, inboxAt: next.clock.now)
        let cold = next.make()
        next.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        XCTAssertEqual(next.current.sent("send.cancel"), [cancel])
        XCTAssertTrue(next.current.sent("send").isEmpty)
        next.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")","status":"delivered"}"#)))
        XCTAssertEqual(cold.conversation(rig.id).draft, "third")
        XCTAssertTrue(cold.conversation(rig.id).items.isEmpty)
        // Its window has been closed: that is another “gone”, and it is said.
        let other = try later("second", chat, rig)
        rig.current.emit(try result(other, waiting))
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: []))
        rig.current.emit(try result(other, #""status":"rejected","code":"gone","message":"没有发送""#))
        XCTAssertEqual(store.lost[rig.id]?.map(\.text), ["second"])
    }

    func testTooLateToTakeItBack() throws {
        let (rig, store, chat) = try online(), message = try later("first", chat, rig)
        rig.current.emit(try result(message, waiting))
        var ends: [RecallEnd] = []
        chat.recall(try XCTUnwrap(message.nonce), now: false) { ends.append($0) }
        let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first)
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")","status":"rejected","code":"busy"}"#)))
        XCTAssertEqual(ends, [.gone])
        XCTAssertEqual(chat.draft, "")
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        XCTAssertEqual(rig.current.sent("send").count, 2, "What became of it is asked at once")
        rig.current.emit(try result(message, #""status":"delivered","into":"new""#))
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        // The receipt itself is no answer. That comes for itself.
        let other = try later("other", chat, rig)
        rig.current.emit(try result(other, waiting))
        chat.recall(try XCTUnwrap(other.nonce), now: false) { ends.append($0) }
        rig.current.emit(try result(other, #""status":"delivered","into":"new""#))
        XCTAssertEqual(ends, [.gone])
        XCTAssertEqual(line(chat.items.last, store), "正在撤回")
        rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").last), #""status":"rejected","code":"busy""#))
        XCTAssertEqual(ends, [.gone, .gone])
        XCTAssertEqual(line(chat.items.last, store), "已送达")
    }

    func testItCanGoAtOnceInstead() throws {
        let (rig, store, chat) = try online(), message = try later("first", chat, rig), second = try later("second", chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.emit(try result(second, waiting))
        chat.recall(try XCTUnwrap(second.nonce), now: true)
        let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first)
        XCTAssertEqual(line(chat.items.last, store), "发送中")
        XCTAssertEqual(rig.current.sent("send").count, 2, "Not twice: first the Mac lets go of it")
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")","status":"delivered"}"#)))
        let now = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(now.text, "second")
        XCTAssertNil(now.when)
        XCTAssertNotEqual(now.nonce, second.nonce)
        XCTAssertEqual(chat.items.compactMap(\.text), ["On it.", "second", "first"])
        XCTAssertEqual(rig.current.sent("send").count, 3)
        rig.current.emit(try result(now, #""status":"delivered","into":"turn""#))
        XCTAssertEqual(line(chat.items[1], store), "已补充到本轮")
        XCTAssertEqual(line(chat.items[2], store), "已排队，等这轮结束")
    }

    /// It has not left the phone, so nobody has to be asked.
    func testOfflineItBelongsToThePhone() throws {
        let (rig, store, chat) = try online(), message = try plain("a", chat, rig)
        _ = message
        chat.draft = "later"
        XCTAssertTrue(chat.sendLater())
        XCTAssertEqual(chat.items.last?.delivery, .queued)
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        XCTAssertTrue(canTakeBack(chat.items.last), "It waits behind another one")
        chat.draft = "more"
        var back: RecallEnd?
        chat.recall(try XCTUnwrap(chat.items.last?.nonce), now: false) { back = $0 }
        XCTAssertEqual(back, .back)
        XCTAssertEqual(chat.draft, "later\nmore")
        XCTAssertTrue(rig.current.sent("send.cancel").isEmpty)
        XCTAssertTrue(chat.sendLater())
        chat.recall(try XCTUnwrap(chat.items.last?.nonce), now: true)
        XCTAssertEqual(line(chat.items.last, store), "等上一条发出")
        XCTAssertEqual(chat.items.last?.later, false)
    }

    func testItIsOfferedOnlyWhileTheTurnRuns() throws {
        let (rig, store, chat) = try online(), actions = Actions(store: store, toaster: Toaster())
        func offered() -> Bool { actions.canSendLater(store.card(rig.id), with: chat) }
        XCTAssertFalse(offered(), "Nothing is written")
        chat.draft = "then the notes"
        XCTAssertTrue(offered())
        for text in ["/clear", "/new", "/resume", "  "] { chat.draft = text; XCTAssertFalse(offered(), text) }
        chat.draft = "then the notes"
        rig.current.emit(try inbox(rig, state: "working", turn: "idle"))
        XCTAssertFalse(offered(), "Only workers are left")
        rig.current.emit(try inbox(rig, state: "needs_you", more: #","prompt":{"id":"p","fp":"f","kind":"approval","title":"?","options":[],"freeText":false,"assurance":"bound"}"#))
        XCTAssertFalse(offered())
        rig.current.emit(try inbox(rig, state: "needs_you", more: #","prompt":{"id":"p","fp":"f","kind":"choice","title":"?","options":[],"freeText":false,"assurance":"bound","optional":true}"#))
        XCTAssertTrue(offered(), "It goes on meanwhile")
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        XCTAssertFalse(offered())
        let (_, old, talk) = try online([])
        talk.draft = "a"
        XCTAssertFalse(Actions(store: old, toaster: Toaster()).canSendLater(old.card("term_a"), with: talk), "This Mac cannot keep it")
    }

    /// The question that has come up at the end stops it, and then it says so.
    func testARefusalAtTheEndIsATroubleLikeAnyOther() throws {
        let (rig, store, chat) = try online(), message = try later("a", chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.emit(try result(message, #""status":"rejected","code":"prompt_pending","message":"助手在等你回答""#))
        XCTAssertEqual(line(chat.items.last, store), "trouble")
        XCTAssertEqual(store.stuck[rig.id]?.failed, 1)
        XCTAssertTrue(chat.retry(try XCTUnwrap(message.nonce)))
        XCTAssertEqual(rig.current.sent("send").map(\.when), ["next", "next"], "Another try waits as the first one did")
    }

    func testAfterTurnRetryNeedsAMacThatCanWait() throws {
        let (rig, _, chat) = try online(), message = try later("first", chat, rig)
        rig.current.emit(try result(message, #""status":"rejected","code":"prompt_pending""#))
        let nonce = try XCTUnwrap(message.nonce)
        rig.current.closed?(nil)
        rig.current.emit(HostMessage(type: "welcome", features: []))
        rig.current.emit(try inbox(rig))
        XCTAssertEqual(chat.recovery(nonce), .draftOnly)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertTrue(chat.putBack(nonce))
        XCTAssertEqual(chat.draft, "first")
    }

    func testAnInboxAloneCannotRestoreThePreviousMacsAfterTurnAbility() throws {
        let (rig, _, chat) = try online(), message = try later("first", chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.closed?(nil)
        rig.current.emit(try inbox(rig))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        XCTAssertEqual(rig.current.sent("send"), [message])
    }

    func testAnOlderMacDoesNotGetAHeldOrLocallyQueuedAfterTurnSend() throws {
        let (rig, _, chat) = try online(), held = try later("held", chat, rig)
        rig.current.emit(try result(held, waiting))
        let first = try plain("first", chat, rig)
        chat.draft = "later"
        XCTAssertTrue(chat.sendLater())
        let queued = try XCTUnwrap(chat.items.last?.nonce)
        rig.current.closed?(nil)
        rig.current.emit(HostMessage(type: "welcome", features: []))
        rig.current.emit(try inbox(rig))
        rig.current.result(first)
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        rig.clock.advance(1_100)
        XCTAssertTrue(rig.current.sent("send").allSatisfy { $0 == first })
        XCTAssertNil(rig.disk.record?.outbox.first { $0.nonce == queued }?.attemptedAt)
        rig.current.closed?(nil)
        rig.current.emit(HostMessage(type: "welcome", features: ["send.next"]))
        rig.current.emit(try inbox(rig))
        XCTAssertEqual(Set(rig.current.sent("send").compactMap(\.nonce)), [try XCTUnwrap(held.nonce), queued])
        XCTAssertTrue(rig.current.sent("send").allSatisfy { $0.when == "next" })
    }

    /// The line under what was said last stays there. Dealt again in part it is the same as from the beginning.
    func testTheLastWordStandsAboveWhatWaits() {
        func said(_ id: String, later: Bool = false) -> FeedItem { FeedItem(id: id, kind: .user, text: id, nonce: id, delivery: later ? .sending : nil, later: later) }
        let answer = FeedItem(id: "x", kind: .assistant, text: "x")
        let steps: [[FeedItem]] = [[said("a"), answer], [said("a"), answer, said("w", later: true)], [said("a"), answer, said("b"), said("w", later: true)],
                                   [said("a"), answer, said("b"), said("v", later: true), said("w", later: true)], [said("a"), answer, said("b"), said("v"), said("w", later: true)],
                                   [said("a"), answer, said("b")], [said("w", later: true)]]
        var deck = FeedDeck()
        for (items, last) in zip(steps, ["a", "a", "b", "b", "v", "b", nil]) {
            deck.replaceTail(from: 0, with: items) {}
            XCTAssertEqual(deck, FeedDeck(items))
            XCTAssertEqual(deck.rows.compactMap { row -> String? in if case .user(let item, true) = row { return item.id } else { return nil } }, last.map { [$0] } ?? [])
            XCTAssertEqual(deck.lastAsk.map { deck.rows[$0].items[0].id }, last, "Never one that waits, also when it is the only one")
        }
        let items = steps[3]
        for first in 0...items.count {
            var part = FeedDeck(steps[2])
            guard first <= steps[2].count, Array(steps[2][..<first]) == Array(items[..<first]) else { continue }
            part.replaceTail(from: first, with: items) {}
            XCTAssertEqual(part, FeedDeck(items), "from \(first)")
        }
    }

    // MARK: Back from the queue of Codex

    private let both = ["send.next", "send.recall"]

    private func answer(_ cancel: PhoneMessage, _ more: String) throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"\#(cancel.nonce ?? "")",\#(more)}"#))
    }

    /// One that lies in the queue, chosen for after the turn or put there by Codex itself.
    private func queued(_ text: String, _ chat: Conversation, _ rig: Rig, later isLater: Bool = true) throws -> PhoneMessage {
        let message = try isLater ? later(text, chat, rig) : plain(text, chat, rig)
        rig.current.emit(try result(message, #""status":"delivered","into":"queue""#))
        return message
    }

    func testCodexGivesBackWhatLiesInItsQueue() throws {
        for isLater in [true, false] {
            let (rig, store, chat) = try online(both), message = try queued("first", chat, rig, later: isLater)
            let row = try XCTUnwrap(chat.items.last)
            XCTAssertEqual(line(row, store), "已排队，等这轮结束")
            XCTAssertTrue(canTakeBack(row, store))
            XCTAssertEqual(row.canHurry, isLater)
            chat.draft = "second"
            var ends: [RecallEnd] = []
            // Two quick taps are one question.
            for _ in 0..<2 { chat.recall(try XCTUnwrap(message.nonce), now: false) { ends.append($0) } }
            XCTAssertEqual(rig.current.sent("send.cancel").map(\.target), [message.nonce])
            XCTAssertEqual(line(chat.items.last, store), "正在撤回")
            XCTAssertFalse(canTakeBack(chat.items.last, store))
            // Pinyin that is not chosen yet is left alone until it is.
            chat.isComposing = true
            rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").first), #""status":"delivered""#))
            XCTAssertEqual(ends, [.back])
            XCTAssertEqual(chat.draft, "second")
            chat.isComposing = false
            XCTAssertEqual(chat.draft, "first\nsecond", "Where one that the Mac keeps comes back to")
            XCTAssertEqual(chat.items.map(\.id), ["i1"])
            XCTAssertEqual(rig.disk.record?.outbox.count, 0)
            // The Mac still calls the message delivered. Nobody asks, and saying it again brings nothing back.
            rig.current.closed?(nil)
            rig.current.emit(HostMessage(type: "welcome", features: both))
            XCTAssertTrue(rig.current.sent("outcome").isEmpty)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            rig.current.emit(try result(message, #""status":"delivered","into":"queue""#))
            XCTAssertEqual(chat.items.map(\.id), ["i1"])
        }
    }

    func testItsFilesComeBackAsWell() throws {
        let rig = Rig(), at = rig.clock.now.linkMilliseconds
        let file = Attachment(id: "one", name: "one.pdf", kind: "application/pdf", size: 20, at: at, token: "f_1")
        var item = OutgoingItem(id: rig.id, nonce: "a", text: "look at this", mode: .submit, madeAt: at, attemptedAt: at, deliveredAt: at, delivery: .delivered, agent: .codex, key: "k")
        (item.into, item.files) = (.queue, [file])
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [item], sent: ["a": SentFiles(id: rig.id, files: [file])])
        let store = rig.make()
        rig.current.emit(HostMessage(type: "welcome", features: both + ["files"]))
        rig.current.emit(try inbox(rig))
        let chat = store.conversation(rig.id)
        chat.recall("a", now: false)
        rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").first), #""status":"delivered""#))
        XCTAssertEqual(chat.draft, "look at this")
        XCTAssertEqual(store.files(in: rig.id).map(\.id), ["one"])
        XCTAssertNil(store.files(in: rig.id).first?.token, "The word of the Mac for it was good for one message")
        XCTAssertNil(rig.disk.record?.sent?["a"])
    }

    func testAnOlderMacDoesNotGiveItBack() throws {
        let (rig, store, chat) = try online(), message = try queued("first", chat, rig)
        XCTAssertFalse(canTakeBack(chat.items.last, store))
        var ends: [RecallEnd] = []
        chat.recall(try XCTUnwrap(message.nonce), now: false) { ends.append($0) }
        XCTAssertEqual(ends, [.gone])
        XCTAssertTrue(rig.current.sent("send.cancel").isEmpty)
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
    }

    /// It has begun, or this Codex cannot delete: it stays as it is. Which of the two it is only the queue can tell.
    func testOneThatHasBegunStaysWhereItIs() throws {
        let (rig, store, chat) = try online(both), message = try queued("first", chat, rig)
        var ends: [RecallEnd] = []
        chat.recall(try XCTUnwrap(message.nonce), now: false) { ends.append($0) }
        rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").first), #""status":"rejected","code":"busy""#))
        XCTAssertEqual(ends, [.refused])
        XCTAssertEqual(chat.draft, "")
        XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束")
        XCTAssertTrue(canTakeBack(chat.items.last, store), "Another tap may do it")
        XCTAssertEqual(rig.current.sent("send").count, 1)
        echo(rig, "u1", "first", nonce: message.nonce)
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        // The record can also be what answers.
        let other = try queued("other", chat, rig)
        chat.recall(try XCTUnwrap(other.nonce), now: false) { ends.append($0) }
        echo(rig, "u2", "other", nonce: other.nonce)
        XCTAssertEqual(ends, [.refused, .gone])
        XCTAssertEqual(line(chat.items.last, store), "已送达")
        rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").last), #""status":"rejected","code":"busy""#))
        XCTAssertEqual(chat.items.map(\.id), ["i1", "u1", "u2"])
        rig.clock.advance(20_000)
        XCTAssertEqual(rig.current.sent("send.cancel").count, 2)
    }

    func testAnotherConversationsTurnCannotTakeTheQueueHead() throws {
        let (rig, store, chat) = try online(both)
        let message = try queued("first", chat, rig)
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        var other = try XCTUnwrap(store.card(rig.id))
        other.key = "other"
        other.state = .working
        other.turn = .working
        rig.current.inbox([other])
        rig.current.emit(try inbox(rig, state: "done", turn: "idle"))
        XCTAssertTrue(canTakeBack(chat.items.first { $0.nonce == message.nonce }, store))
        XCTAssertTrue(store.holdsMessage(in: rig.id))
        chat.recall(try XCTUnwrap(message.nonce), now: false)
        XCTAssertEqual(rig.current.sent("send.cancel").first?.target, message.nonce)
    }

    /// The next turn takes the first one. The key of that goes, also when the end of the last turn was never seen.
    func testTheKeyGoesWithTheTurnThatTookIt() throws {
        for isSeen in [true, false] {
            let (rig, store, chat) = try online(both)
            rig.current.emit(try inbox(rig, more: #","end":"e1""#))
            _ = try queued("first", chat, rig)
            _ = try queued("second", chat, rig)
            func keys() -> [Bool] { chat.items.dropFirst().map { canTakeBack($0, store) } }
            XCTAssertEqual(keys(), [true, true])
            rig.current.emit(try inbox(rig, more: #","end":"e1","activity":"tests""#))
            XCTAssertEqual(keys(), [true, true], "Still the same turn")
            if isSeen {
                rig.current.emit(try inbox(rig, state: "done", turn: "idle", more: #","end":"e2""#))
                XCTAssertEqual(keys(), [true, true], "At rest it still lies there")
            }
            rig.current.emit(try inbox(rig, more: #","end":"e2""#))
            XCTAssertEqual(keys(), [false, true], "The second waits for the turn after that")
            rig.current.emit(try inbox(rig, more: #","end":"e2","activity":"docs""#))
            XCTAssertEqual(keys(), [false, true])
            rig.current.emit(try inbox(rig, more: #","end":"e3""#))
            XCTAssertEqual(keys(), [false, false])
            XCTAssertEqual(line(chat.items.last, store), "已排队，等这轮结束", "The record says when it was read")
        }
    }

    /// The connection of the Mac broke in the middle. It says so and never goes out again by itself.
    func testNobodyKnowsWhetherItCameBack() throws {
        for isRead in [true, false] {
            let (rig, store, chat) = try online(both), message = try queued("first", chat, rig), nonce = try XCTUnwrap(message.nonce)
            var ends: [RecallEnd] = []
            chat.recall(nonce, now: true) { ends.append($0) }
            rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").first), #""status":"unknown""#))
            XCTAssertEqual(ends, [.unsure])
            let trouble = try XCTUnwrap(SendTrouble(try XCTUnwrap(chat.items.last), recovery: chat.recovery(nonce)))
            XCTAssertEqual(trouble.reason, "不确定有没有撤回，它可能还会被读到")
            XCTAssertEqual(trouble.steps.first, .again(twice: true))
            XCTAssertTrue(trouble.steps.contains(.putBack))
            XCTAssertEqual(chat.draft, "")
            XCTAssertEqual(store.stuck[rig.id]?.uncertain, 1)
            XCTAssertTrue(store.lost.isEmpty, "It did arrive. That is nothing to ring for")
            rig.current.closed?(nil)
            rig.current.emit(HostMessage(type: "welcome", features: both))
            rig.current.emit(try inbox(rig))
            rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [], turn: .working))
            rig.clock.advance(5_000)
            XCTAssertTrue((rig.current.sent("send") + rig.current.sent("send.cancel") + rig.current.sent("outcome")).isEmpty)
            if isRead {
                echo(rig, "u1", "first", nonce: nonce)
                XCTAssertEqual(line(chat.items.last, store), "已送达")
                XCTAssertTrue(store.stuck.isEmpty)
            } else {
                XCTAssertTrue(chat.putBack(nonce))
                XCTAssertEqual(chat.draft, "first")
                XCTAssertTrue(store.uncertainDraft(in: rig.id), "It asks before it goes out a second time")
            }
        }
    }

    /// Nothing was written. The next tap is a new question.
    func testAfterABrokenLineATapTriesItAgain() throws {
        let (rig, store, chat) = try online(both), message = try queued("first", chat, rig), nonce = try XCTUnwrap(message.nonce)
        var ends: [RecallEnd] = []
        chat.recall(nonce, now: false) { ends.append($0) }
        let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first)
        rig.current.emit(try answer(cancel, #""status":"rejected","code":"offline""#))
        XCTAssertEqual(ends, [.offline])
        XCTAssertTrue(canTakeBack(chat.items.last, store))
        rig.clock.advance(20_000)
        XCTAssertEqual(rig.current.sent("send.cancel").count, 1, "Not by itself")
        chat.recall(nonce, now: false) { ends.append($0) }
        let again = try XCTUnwrap(rig.current.sent("send.cancel").last)
        XCTAssertNotEqual(again.nonce, cancel.nonce)
        // Still under way: the same question once more.
        rig.current.emit(try answer(again, #""status":"pending""#))
        rig.clock.advance(1_100)
        XCTAssertEqual(rig.current.sent("send.cancel"), [cancel, again, again])
        rig.current.emit(try answer(again, #""status":"delivered""#))
        XCTAssertEqual(ends, [.offline, .back])
        XCTAssertEqual(chat.draft, "first")
    }

    /// The app ends between the question and its answer.
    func testANewStartAsksForTheAnswerAndNotForTheMessage() throws {
        for (reply, draft, count) in [(#""status":"delivered""#, "first", 0), (#""status":"rejected","code":"busy""#, "", 1)] {
            let (rig, store, chat) = try online(both), message = try queued("first", chat, rig)
            chat.recall(try XCTUnwrap(message.nonce), now: false)
            let cancel = try XCTUnwrap(rig.current.sent("send.cancel").first), next = Rig()
            next.disk.record = rig.disk.record
            next.disk.snapshot = InboxCache(address: next.address, sessions: store.sessions, inboxAt: next.clock.now)
            let cold = next.make(), again = cold.conversation(rig.id)
            XCTAssertEqual(line(again.items.last, cold), "正在撤回")
            next.current.emit(HostMessage(type: "welcome", features: both))
            XCTAssertEqual(next.current.sent("send.cancel"), [cancel])
            XCTAssertTrue((next.current.sent("send") + next.current.sent("outcome")).isEmpty)
            next.current.emit(try answer(cancel, reply))
            XCTAssertEqual(again.draft, draft)
            XCTAssertEqual(again.items.count, count)
            next.clock.advance(5_000)
            XCTAssertEqual(next.current.sent("send.cancel").count, 1)
        }
    }

    func testOneFromTheQueueCanGoAtOnce() throws {
        let (rig, store, chat) = try online(both), message = try queued("first", chat, rig)
        chat.recall(try XCTUnwrap(message.nonce), now: true)
        XCTAssertEqual(line(chat.items.last, store), "发送中")
        XCTAssertEqual(rig.current.sent("send").count, 1, "First Codex lets go of it")
        rig.current.emit(try answer(XCTUnwrap(rig.current.sent("send.cancel").first), #""status":"delivered""#))
        let now = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(now.text, "first")
        XCTAssertNil(now.when)
        XCTAssertNotEqual(now.nonce, message.nonce)
        rig.current.emit(try result(now, #""status":"delivered","into":"turn""#))
        XCTAssertEqual(line(chat.items.last, store), "已补充到本轮")
        XCTAssertEqual(chat.items.count, 2)
    }

    /// Codex goes on keeping its queue after a stop. Whoever closes that session loses the message.
    func testAMessageInTheQueueKeepsASessionFromBeingClosedWithOthers() throws {
        let (rig, store, chat) = try online(["send.next", "send.recall"]), app = AppModel(store: store)
        let sent = try later("then the notes", chat, rig)
        rig.current.emit(try result(sent, #""status":"delivered","into":"queue""#))
        rig.current.emit(try inbox(rig, state: "idle", turn: "idle"))
        XCTAssertTrue(store.holdsMessage(in: rig.id))
        XCTAssertEqual(app.actions.obstacle(try XCTUnwrap(store.card(rig.id))), "还有消息没送到")
    }
}

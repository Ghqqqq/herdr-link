import XCTest
@testable import HerdrLink

/// Holds back what was only to be saved, as a real disk does. What `withdraw` writes is there when it returns.
@MainActor private final class SlowDisk: CoreDisk {
    var record: PhoneRecord?
    private var waiting: [(PhoneRecord, @MainActor (Bool) -> Void)] = []
    var isSlow = false
    var isFull = false

    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) { receive(record, nil) }
    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void) {
        waiting.append((record, completion))
        if !isSlow { finish() }
    }
    func withdraw(_ record: PhoneRecord) -> Bool {
        finish()
        guard !isFull else { return false }
        self.record = record
        return true
    }
    func finish() {
        while !waiting.isEmpty {
            let (next, done) = waiting.removeFirst()
            record = next
            done(true)
        }
    }
    func cache(_ snapshot: InboxCache) {}
    func flush() { finish() }
    func erase() throws { record = nil }
}

/// A message that waits for the end of the turn is settled only by what is about it: its own receipt, its own name in
/// the record, or the answer to the wish to have it back. Written without names that only the newest code has.
@MainActor final class WaitingEntryTests: XCTestCase {
    private var kept: [Any] = []
    private let both = ["send.next", "send.recall"]
    private let waiting = #""status":"pending","code":"waiting","message":"正在等这一轮结束。""#
    private let inQueue = #""status":"delivered","into":"queue""#

    private func inbox(_ state: String = "working", _ end: String? = nil, key: String = "k", more: String = "") throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"""
        {"type":"inbox","sessions":[{"id":"term_a","agent":"codex","key":"\#(key)","title":"测试","folder":"Atlas","state":"\#(state)","stateAt":1000,
        "feed":"ready","turn":"\#(state == "working" ? "working" : "idle")","lastItem":"i1"\#(end.map { #","end":"\#($0)""# } ?? "")}],"usage":[]\#(more)}
        """#))
    }

    private func greet(_ rig: Rig, _ event: HostMessage? = nil) throws {
        let line = rig.current
        line.onWrite = { [weak line] in if $0.type == "ping" { line?.emit(HostMessage(type: "pong", t: $0.t)) } }
        line.emit(HostMessage(type: "welcome", features: both))
        line.emit(try event ?? inbox("working", "e1"))
    }

    private func online(disk: CoreDisk? = nil) throws -> (Rig, AppStore, Conversation) {
        let rig = Rig(), store = rig.make(disk: disk)
        kept += [rig, store]
        try store.pair(rig.address)
        try greet(rig)
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "c1", items: [FeedItem(id: "i1", kind: .assistant, at: 1, text: "On it.")], hasMore: false, turn: .working))
        return (rig, store, chat)
    }

    private func restart(_ rig: Rig, after milliseconds: Int = 0) throws -> (Rig, AppStore) {
        let next = Rig(), bytes = try JSONEncoder().encode(XCTUnwrap(rig.disk.record))
        next.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: bytes)
        next.clock.advance(Int(rig.clock.now.linkMilliseconds - next.clock.now.linkMilliseconds) + milliseconds)
        let store = next.make()
        kept += [next, store]
        return (next, store)
    }

    private func result(_ message: PhoneMessage, _ more: String) throws -> HostMessage {
        let id = message.type == "send" ? #""id":"term_a","# : ""
        return try XCTUnwrap(HostMessage.decode(#"{"type":"result",\#(id)"nonce":"\#(message.nonce ?? "")",\#(more)}"#))
    }

    private func send(_ text: String, later: Bool, _ chat: Conversation, _ rig: Rig) throws -> PhoneMessage {
        chat.draft = text
        XCTAssertTrue(later ? chat.sendLater() : chat.send(.submit))
        return try XCTUnwrap(rig.current.sent("send").last)
    }

    private func echo(_ rig: Rig, _ id: String, _ text: String, nonce: String?, turn: Turn = .working) {
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c-" + id,
                                     items: [FeedItem(id: id, kind: .user, at: rig.clock.now.linkMilliseconds, text: text, nonce: nonce)], turn: turn))
    }

    private func cancel(_ rig: Rig) throws -> PhoneMessage { try XCTUnwrap(rig.current.sent("send.cancel").last) }
    private func words(_ chat: Conversation) -> [String] { chat.items.compactMap(\.text) }
    private func hasKey(_ item: FeedItem) -> Bool { DeliveryWords.canTakeBack(item, fromQueue: true) }

    // MARK: Taking back is a state of its own

    /// Codex puts it into its queue while the wish to have it back is on its way. The receipt says nothing about that.
    func testTheReceiptOfTheMessageDoesNotEndTheWishToHaveItBack() throws {
        for now in [false, true] {
            let (rig, store, chat) = try online(), message = try send("first", later: true, chat, rig)
            rig.current.emit(try result(message, waiting))
            var ends: [String] = []
            chat.recall(try XCTUnwrap(message.nonce), now: now) { ends.append("\($0)") }
            let wish = try cancel(rig)
            rig.current.emit(try result(message, inQueue))
            XCTAssertEqual(ends, [])
            XCTAssertEqual(chat.items.last?.recall?.now, now)
            // It is asked for again when no answer comes.
            rig.clock.advance(1_100)
            XCTAssertEqual(rig.current.sent("send.cancel"), [wish, wish])
            rig.current.emit(try result(wish, #""status":"delivered""#))
            XCTAssertEqual(ends, ["back"])
            XCTAssertEqual(chat.draft, now ? "" : "first")
            XCTAssertEqual(rig.current.sent("send").map(\.text), now ? ["first", "first"] : ["first"])
            XCTAssertTrue(store.stuck.isEmpty)
        }
    }

    /// The Mac can let go of it at once, and this app can end at once. From then on only the disk has the words.
    func testTheWishIsOnTheDiskBeforeTheMacHearsOfIt() throws {
        let disk = SlowDisk(), (rig, _, chat) = try online(disk: disk), message = try send("first", later: true, chat, rig)
        rig.current.emit(try result(message, inQueue))
        disk.finish()
        disk.isSlow = true
        var saved: [String?] = []
        let line = rig.current
        line.onWrite = { [weak line] in
            if $0.type == "ping" { line?.emit(HostMessage(type: "pong", t: $0.t)) }
            if $0.type == "send.cancel" { saved.append(disk.record?.outbox.first?.recall?.nonce) }
        }
        chat.recall(try XCTUnwrap(message.nonce), now: false)
        XCTAssertEqual(saved, [try cancel(rig).nonce])
        // Without room for that the Mac is not asked, and the message stays as it is.
        let full = SlowDisk(), (second, _, talk) = try online(disk: full), other = try send("second", later: true, talk, second)
        second.current.emit(try result(other, inQueue))
        full.isFull = true
        var ends: [String] = []
        talk.recall(try XCTUnwrap(other.nonce), now: false) { ends.append("\($0)") }
        XCTAssertEqual(ends, ["unsaved"])
        XCTAssertTrue(second.current.sent("send.cancel").isEmpty)
        XCTAssertNil(talk.items.last?.recall)
        XCTAssertTrue(talk.items.last.map(hasKey) == true)
    }

    func testAWishWaitsLongerThanADayAndKeepsTheFiles() throws {
        let rig = Rig(), at = rig.clock.now.linkMilliseconds
        let file = Attachment(id: "one", name: "one.pdf", kind: "application/pdf", size: 20, at: at, token: "f_1")
        var item = OutgoingItem(id: rig.id, nonce: "a", text: "look at this", mode: .submit, madeAt: at, attemptedAt: at, deliveredAt: at, delivery: .delivered, agent: .codex, key: "k")
        (item.into, item.files, item.recall) = (.queue, [file], Recall(nonce: "wish", now: false))
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [item], sent: ["a": SentFiles(id: rig.id, files: [file])])
        let (next, store) = try restart(rig, after: 40 * 3_600_000), chat = store.conversation(rig.id)
        XCTAssertEqual(words(chat), ["look at this"])
        try greet(next)
        XCTAssertEqual(next.current.sent("send.cancel").map(\.nonce), ["wish"])
        next.current.emit(try result(cancel(next), #""status":"delivered""#))
        XCTAssertEqual(chat.draft, "look at this")
        XCTAssertEqual(store.files(in: rig.id).map(\.id), ["one"])
        // Once it is answered the ordinary time counts again.
        let (late, old) = try restart(rig, after: 40 * 3_600_000), talk = old.conversation(rig.id)
        try greet(late)
        late.current.emit(try result(cancel(late), #""status":"rejected","code":"busy""#))
        late.clock.advance(1_000)
        XCTAssertTrue(talk.items.isEmpty)
        XCTAssertEqual(talk.draft, "")
    }

    /// Nobody asked for it, so nobody gets it back in silence.
    func testGoneWithoutAWishIsAFailure() throws {
        let (rig, store, chat) = try online(), message = try send("first", later: true, chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.emit(try result(message, #""status":"rejected","code":"gone","message":"这个会话已经不在了""#))
        XCTAssertEqual(chat.draft, "")
        XCTAssertEqual(chat.items.last?.delivery, .failed("这个会话已经不在了"))
        XCTAssertEqual(store.stuck[rig.id]?.failed, 1)
        XCTAssertEqual(store.lost[rig.id]?.map(\.text), ["first"])
        XCTAssertEqual(chat.recovery(try XCTUnwrap(message.nonce)), .retry)
    }

    // MARK: Only its own name

    /// “continue” from the Mac, as a word for the running turn.
    func testTheSameWordsFromTheMacAreAnotherMessage() throws {
        for state in ["held", "queued", "wanted back", "queued before its receipt"] {
            let (rig, store, chat) = try online(), message = try send("continue", later: state != "queued before its receipt", chat, rig)
            if state == "held" || state == "wanted back" { rig.current.emit(try result(message, waiting)) }
            if state == "queued" { rig.current.emit(try result(message, inQueue)) }
            if state == "wanted back" { chat.recall(try XCTUnwrap(message.nonce), now: false) }
            rig.clock.advance(100)
            echo(rig, "u1", "continue", nonce: nil)
            if state == "queued before its receipt" { rig.current.emit(try result(message, inQueue)) }
            XCTAssertEqual(words(chat), ["On it.", "continue", "continue"], state)
            XCTAssertEqual(chat.items.last?.nonce, message.nonce, state)
            XCTAssertEqual(chat.items.last?.waits, true, state)
            XCTAssertTrue(store.holdsMessage(in: rig.id), state)
            if state == "held" { rig.current.emit(try result(message, #""status":"delivered","into":"new""#)) }
            echo(rig, "u2", "continue", nonce: message.nonce)
            XCTAssertEqual(chat.items.map(\.id), ["i1", "u1", "u2"], state)
            XCTAssertFalse(store.holdsMessage(in: rig.id), state)
        }
    }

    // MARK: The queue

    /// This Codex cannot delete just now. That is no proof that it has read the message.
    func testARefusalKeepsTheMessageProtected() throws {
        let (rig, store, chat) = try online(), message = try send("first", later: true, chat, rig), nonce = try XCTUnwrap(message.nonce)
        rig.current.emit(try result(message, inQueue))
        var ends: [String] = []
        chat.recall(nonce, now: false) { ends.append("\($0)") }
        rig.current.emit(try result(cancel(rig), #""status":"rejected","code":"busy""#))
        XCTAssertEqual(ends, ["refused"])
        // The turn was stopped, and the message still lies there.
        rig.current.emit(try inbox("idle", "e2"))
        XCTAssertTrue(store.holdsMessage(in: rig.id), "Closing now would lose it")
        XCTAssertTrue(chat.items.last.map(hasKey) == true)
        chat.recall(nonce, now: false) { ends.append("\($0)") }
        XCTAssertEqual(Set(rig.current.sent("send.cancel").compactMap(\.nonce)).count, 2, "A new question")
        rig.current.emit(try result(cancel(rig), #""status":"rejected","code":"busy""#))
        // The next turn has taken it.
        rig.current.emit(try inbox("working", "e2"))
        XCTAssertFalse(chat.items.last.map(hasKey) == true)
        XCTAssertFalse(store.holdsMessage(in: rig.id))
    }

    /// During a review Codex queues ordinary messages as well.
    func testTheQueueIsInTheOrderInWhichItWasConfirmed() throws {
        let (rig, _, chat) = try online(), a = try send("a", later: false, chat, rig)
        rig.current.emit(try result(a, inQueue))
        let b = try send("b", later: false, chat, rig)
        XCTAssertEqual(words(chat), ["On it.", "b", "a"], "It may still be for this turn")
        rig.current.emit(try result(b, inQueue))
        XCTAssertEqual(words(chat), ["On it.", "a", "b"])
        let held = try send("held", later: true, chat, rig)
        rig.current.emit(try result(held, waiting))
        let c = try send("c", later: false, chat, rig)
        rig.current.emit(try result(c, inQueue))
        XCTAssertEqual(words(chat), ["On it.", "a", "b", "c", "held"], "What the Mac keeps itself comes later")
        rig.current.emit(try inbox("working", "e2"))
        XCTAssertEqual(chat.items.dropFirst().map(hasKey), [false, true, true, true])
        echo(rig, "u1", "a", nonce: a.nonce)
        XCTAssertEqual(words(chat), ["On it.", "a", "b", "c", "held"])
    }

    /// The card at rest, the record and the working card tell of one step. Any of the first two can be missing or late.
    func testTheEndOfATurnIsOneStepHoweverItIsHeard() throws {
        let rest = "rest", record = "record", card = "card"
        for order in [[rest, record, card], [record, rest, card], [rest, card, record], [record, card], [card, record], [rest, card], [card]] {
            let (rig, _, chat) = try online()
            let a = try send("a", later: true, chat, rig)
            rig.current.emit(try result(a, inQueue))
            let b = try send("b", later: true, chat, rig)
            rig.current.emit(try result(b, inQueue))
            rig.current.emit(try inbox("working", "e1"))
            for step in order {
                switch step {
                case rest: rig.current.emit(try inbox("done", "e2"))
                case record: echo(rig, "u1", "a", nonce: a.nonce)
                default: for _ in 0..<2 { rig.current.emit(try inbox("working", "e2")) }
                }
            }
            let last = try XCTUnwrap(chat.items.last)
            XCTAssertEqual(last.nonce, b.nonce, "\(order)")
            XCTAssertTrue(hasKey(last), "\(order)")
            // The turn after that takes the second one.
            rig.current.emit(try inbox("working", "e3"))
            XCTAssertFalse(chat.items.last.map(hasKey) == true, "\(order)")
        }
    }

    /// The first one is taken back while nothing runs. The next turn takes the second.
    func testWhoStoodBehindOneThatWasTakenBackGoesNext() throws {
        let (rig, _, chat) = try online()
        let a = try send("a", later: true, chat, rig)
        rig.current.emit(try result(a, inQueue))
        for text in ["b", "c"] { let next = try send(text, later: true, chat, rig); rig.current.emit(try result(next, inQueue)) }
        rig.current.emit(try inbox("done", "e2"))
        chat.recall(try XCTUnwrap(a.nonce), now: false)
        rig.current.emit(try result(cancel(rig), #""status":"delivered""#))
        rig.current.emit(try inbox("working", "e2"))
        XCTAssertEqual(words(chat), ["On it.", "b", "c"])
        XCTAssertEqual(chat.items.dropFirst().map(hasKey), [false, true])
    }

    // MARK: What a new try keeps

    func testAnotherTryStillWaitsForTheEndOfTheTurn() throws {
        let (rig, store, chat) = try online(), message = try send("then the notes", later: true, chat, rig)
        rig.current.emit(try result(message, waiting))
        rig.current.emit(try result(message, #""status":"rejected","code":"prompt_pending","message":"助手在等你回答""#))
        XCTAssertTrue(chat.retry(try XCTUnwrap(message.nonce)))
        XCTAssertEqual(rig.current.sent("send").map(\.when), ["next", "next"])
        // A file that did not get to the Mac.
        let at = rig.clock.now.linkMilliseconds, file = Attachment(id: "one", name: "one.pdf", kind: "application/pdf", size: 20, at: at)
        var item = OutgoingItem(id: rig.id, nonce: "file", text: "look at this", mode: .submit, madeAt: at, files: [file])
        item.later = true
        store.enqueue(item)
        store.stopWaiting(for: "one", because: "没传上去")
        XCTAssertTrue(chat.retry("file"))
        XCTAssertEqual(rig.disk.record?.outbox.last?.later, true)
        XCTAssertEqual(rig.disk.record?.outbox.last?.files?.map(\.id), ["one"])
    }

    /// Behind a “/clear” that has not gone out yet the message has no recipient of its own.
    func testAtOnceIsStillBehindAClear() throws {
        for works in [true, false] {
            let (rig, _, chat) = try online(), first = try send("first", later: false, chat, rig)
            chat.draft = "/clear"
            XCTAssertTrue(chat.send(.submit))
            chat.draft = "second"
            XCTAssertTrue(chat.sendLater())
            chat.recall(try XCTUnwrap(chat.items.last?.nonce), now: true)
            XCTAssertEqual(rig.current.sent("send"), [first])
            rig.current.emit(try result(first, #""status":"delivered","into":"turn""#))
            let clear = try XCTUnwrap(rig.current.sent("send").last)
            XCTAssertEqual(clear.text, "/clear")
            rig.current.emit(try result(clear, works ? #""status":"delivered""# : #""status":"rejected","code":"unavailable","message":"没有写进去""#))
            if works {
                rig.current.emit(try inbox("done", "e2", key: "new"))
                let last = try XCTUnwrap(rig.current.sent("send").last)
                XCTAssertEqual(last.text, "second")
                XCTAssertEqual(last.key, "new")
                XCTAssertNil(last.when)
            } else {
                XCTAssertEqual(rig.current.sent("send").count, 2)
                XCTAssertEqual(chat.items.last?.delivery, .failed("没有写进去"), "It stops with the command")
                XCTAssertEqual(rig.disk.record?.outbox.last?.key, "k")
            }
        }
    }

    // MARK: Notices

    /// The notice action has said nothing, because the Mac had taken the words. Then they were thrown away.
    func testAReplyThatIsThrownAwayLaterIsAFailedMessage() throws {
        let rig = Rig(), at = rig.clock.now.linkMilliseconds
        func reply(_ nonce: String, _ delivery: Delivery, delivered: Int64?) -> OutgoingItem {
            OutgoingItem(id: rig.id, nonce: nonce, text: nonce, mode: .submit, madeAt: at, attemptedAt: at, deliveredAt: delivered, delivery: delivery, isNoticeReply: true, agent: .codex, key: "k")
        }
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [reply("taken", .delivered, delivered: at), reply("refused", .failed("x"), delivered: nil), reply("unsure", .unknown, delivered: nil)])
        let store = rig.make()
        kept += [rig, store]
        try greet(rig)
        XCTAssertNil(store.lost[rig.id])
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"result","id":"term_a","nonce":"taken","status":"rejected","code":"dropped","late":true}"#)))
        XCTAssertEqual(store.lost[rig.id]?.map(\.nonce), ["taken"], "The other two were told by the notice action")
        XCTAssertEqual(store.lost[rig.id]?.map(\.isUncertain), [false])
        XCTAssertEqual(store.stuck[rig.id]?.failed, 2)
    }

    func testWhatMayHaveArrivedIsNotCalledLost() {
        func text(_ unsure: [Bool], words: String = "看一下") -> String? {
            Herald.notice(unsure.enumerated().map { LostSend(nonce: "\($0.offset)", text: words, isUncertain: $0.element) }, in: "a", card: nil, .trouble)?.text
        }
        XCTAssertEqual(text([true, false]), "1 条没发出去，1 条待核对")
        XCTAssertEqual(text([false, true, false], words: ""), "2 条没发出去，1 条待核对")
        XCTAssertEqual(text([false, false]), "2 条消息没发出去：看一下")
        XCTAssertEqual(text([true, true]), "2 条消息待核对：看一下")
        XCTAssertEqual(text([true]), "不确定有没有送到：看一下")
        XCTAssertEqual(text([false], words: ""), "没发出去")
        XCTAssertEqual(SystemBoard.sendKind.hiddenPreviewsBodyPlaceholder, "有消息可能没送到", "One word for both")
    }

    // MARK: Herdr

    /// The list is old because Herdr cannot give it any more. That is the very thing to say.
    func testAnOldListCanSayWhatHerdrHasLost() throws {
        let (rig, store, _) = try online()
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"inbox","stale":true,"sessions":[],"usage":[],"health":{"herdr":"sessions"}}"#)))
        XCTAssertEqual(store.herdrLoss, .sessions)
        XCTAssertEqual(store.sessions.count, 1, "It proves nothing else")
        XCTAssertFalse(store.hasFreshInbox)
        rig.current.emit(HostMessage(type: "inbox", stale: true))
        XCTAssertEqual(store.herdrLoss, .sessions, "Silence is no recovery")
        rig.current.emit(try inbox())
        XCTAssertNil(store.herdrLoss)
    }

    // MARK: The journal of an installed app

    /// As build 19 wrote it. Nothing in it is lost, and nothing waits that did not wait before.
    func testAJournalOfBuild19Opens() throws {
        let rig = Rig(), at = rig.clock.now.linkMilliseconds
        func entry(_ nonce: String, _ delivery: String, _ more: String = "") -> String {
            #"{"id":"term_a","nonce":"\#(nonce)","text":"\#(nonce)","mode":"submit","madeAt":\#(at),"agent":"codex","key":"k","title":"测试","delivery":\#(delivery)\#(more)}"#
        }
        let journal = #"""
        {"address":"\#(rig.address)","focus":"term_a","drafts":{"term_a":"half a word"},"recipients":{"term_a":{"agent":"codex","key":"k","title":"测试"}},
         "read":{"conversation codex k":"i1"},"taskDraft":"a task","web":"6F1C1E0E-7C7B-4A51-9C1B-1D1C5E3B7A10",
         "attached":{"term_a":[{"id":"two","name":"two.pdf","kind":"application/pdf","size":3,"at":\#(at)}]},
         "sent":{"files":{"id":"term_a","files":[{"id":"one","name":"one.pdf","kind":"application/pdf","size":3,"at":\#(at),"token":"f_1","tokenAt":\#(at)}]}},
         "textEchoes":{"term_a":{"i0":1}},"pendingClears":[],
         "outbox":[\#([entry("delivered", #"{"delivered":{}}"#, #","attemptedAt":\#(at),"deliveredAt":\#(at)"#),
                      entry("failed", #"{"failed":{"_0":"没有写进去"}}"#, #","deliveryCode":"draft","deliveryMessage":"没有写进去","refusal":{"draft":"mac text"}"#),
                      entry("unsure", #"{"unknown":{}}"#, #","attemptedAt":\#(at)"#),
                      entry("dropped", #"{"failed":{"_0":"没有被读到"}}"#, #","attemptedAt":\#(at),"deliveredAt":\#(at),"deliveryCode":"dropped""#),
                      entry("sending", #"{"sending":{}}"#, #","attemptedAt":\#(at),"checkingOutcome":true"#),
                      entry("files", #"{"queued":{}}"#, #","files":[{"id":"one","name":"one.pdf","kind":"application/pdf","size":3,"at":\#(at),"token":"f_1","tokenAt":\#(at)}]"#),
                      entry("queued", #"{"queued":{}}"#)].joined(separator: ","))]}
        """#
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: Data(journal.utf8))
        let store = rig.make(), chat = store.conversation(rig.id)
        kept += [rig, store]
        XCTAssertEqual(words(chat), ["delivered", "failed", "unsure", "dropped", "sending", "files", "queued"])
        XCTAssertEqual(chat.items.map(\.waits), Array(repeating: false, count: 7))
        XCTAssertEqual(chat.draft, "half a word")
        XCTAssertEqual(store.taskDraft, "a task")
        XCTAssertEqual(store.files(in: rig.id).map(\.id), ["two"])
        try greet(rig)
        XCTAssertEqual(rig.current.sent("outcome").flatMap { $0.nonces ?? [] }, ["sending"], "As before it is asked for, not sent again")
        rig.current.emit(try result(PhoneMessage(type: "send", nonce: "sending"), #""status":"delivered""#))
        let files = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(files.files, ["f_1"])
        rig.current.emit(try result(files, #""status":"delivered""#))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["files", "queued"])
        XCTAssertEqual(rig.current.sent("send").compactMap(\.when), [])
        // The same words in the record still settle an ordinary message, also without its name.
        chat.open()
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "c1", items: [FeedItem(id: "i1", kind: .assistant, at: 1, text: "On it.")], hasMore: false, turn: .idle))
        echo(rig, "u1", "delivered", nonce: nil, turn: .idle)
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), ["failed", "unsure", "dropped", "sending", "files", "queued"])
    }
}

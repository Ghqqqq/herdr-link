import XCTest
import Observation
@testable import HerdrLink

private extension TestChannel {
    func recipient(_ agent: String, key: String) throws {
        let card = #"{"id":"term_a","agent":"\#(agent)","key":"\#(key)","title":"A","folder":"b","state":"idle","stateAt":1,"feed":"ready"}"#
        inbox([try JSONDecoder().decode(SessionCard.self, from: Data(card.utf8))])
    }

    func answerPings() {
        onWrite = { [weak self] message in
            if message.type == "ping" { self?.emit(HostMessage(type: "pong", t: message.t)) }
        }
    }
}

private func encodedFields<T: Encodable>(_ value: T) throws -> [String: Any] {
    try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
}

extension Core2Tests {
    @MainActor func testReplacementWithoutRecordDropsOldFeedAndCursorAcrossRelaunch() throws {
        let rig = Rig(), store = try rig.online()
        var original = rig.card()
        original.key = "old"
        rig.current.inbox([original])
        let chat = store.conversation(rig.id)
        chat.open()
        let row = FeedItem(id: "old", kind: .user, text: "old record")
        rig.current.snapshot(rig.id, items: [row], more: true)
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: []))
        XCTAssertNotNil(chat.crew)
        chat.draft = "keep"
        rig.clock.advance(500)
        XCTAssertEqual(rig.disk.snapshot?.feeds[rig.id]?.items, [row])
        var next = original
        next.key = "new"
        next.feed = .none
        rig.current.emit(HostMessage(type: "inbox", sessions: [next], usage: [], stale: true))
        XCTAssertEqual(chat.items, [row])
        let before = rig.current.sent("feed.open").count
        rig.current.inbox([next])
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertNil(chat.crew)
        XCTAssertFalse(chat.hasMore)
        XCTAssertEqual(rig.current.sent("feed.open").count, before + 1)
        XCTAssertNil(rig.current.sent("feed.open").last?.cursor)
        rig.current.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        XCTAssertEqual(chat.unavailable, .noRecord)
        XCTAssertNil(chat.request.gen)
        XCTAssertNil(chat.request.cursor)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draftTarget, .newConversation)
        store.scene(.background)
        XCTAssertNil(rig.disk.snapshot?.feeds[rig.id])
        let again = rig.make(), restored = again.conversation(rig.id)
        XCTAssertTrue(restored.items.isEmpty)
        XCTAssertNil(restored.request.cursor)
        XCTAssertEqual(restored.draft, "keep")
        XCTAssertEqual(restored.draftTarget, .newConversation)
    }

    @MainActor func testProvisionalFeedAndSnapshotAheadOfInboxKeepTheirRows() throws {
        let rig = Rig(), store = try rig.online()
        var card = rig.card()
        card.key = "temporary"
        rig.current.inbox([card])
        let chat = store.conversation(rig.id)
        chat.open()
        let row = FeedItem(id: "i1", kind: .assistant)
        rig.current.snapshot(rig.id, items: [row], more: true)
        card.was = card.key
        card.key = "permanent"
        let before = rig.current.sent("feed.open").count
        rig.current.inbox([card])
        card.was = nil
        rig.current.inbox([card])
        XCTAssertEqual(chat.items, [row])
        XCTAssertEqual(chat.request.gen, "g1")
        XCTAssertTrue(chat.hasMore)
        XCTAssertEqual(rig.current.sent("feed.open").count, before)
        let fresh = FeedItem(id: "newest", kind: .assistant, at: 123)
        rig.current.snapshot(rig.id, items: [fresh], gen: "fresh")
        card.key = "another"
        card.lastItem = fresh.id
        card.lastAt = fresh.at
        rig.current.inbox([card])
        XCTAssertEqual(chat.items, [fresh])
        XCTAssertEqual(chat.request.gen, "fresh")
        card.agent = .claude
        rig.current.inbox([card])
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertNil(chat.request.gen)
    }

    @MainActor func testLatePeekAndUnopenedCacheCannotCrossAReplacement() throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.current.welcome()
        var a = rig.card(), b = rig.card("b")
        a.key = "a"
        b.key = "b"
        rig.current.inbox([a, b])
        let nonce = try XCTUnwrap(rig.current.sent("feed.peek").first?.nonce)
        func peek(_ id: String) {
            rig.current.emit(HostMessage(type: "feed.peek", id: id, gen: "g", cursor: "c", items: [.init(id: "i1", kind: .user)],
                                         hasMore: false, turn: .idle, nonce: nonce))
        }
        peek(a.id)
        rig.clock.advance(300)
        XCTAssertNotNil(rig.disk.snapshot?.feeds[a.id])
        a.key = "changed"
        b.agent = .claude
        rig.current.inbox([a, b])
        peek(b.id)
        for id in [a.id, b.id] { XCTAssertNil(store.conversation(id).request.cursor) }
    }

    @MainActor func testReplacementEndsOldRequestsAndKeepsRecoverableLocalWork() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        let tool = FeedItem(id: "tool", kind: .tool, more: true)
        rig.current.snapshot(rig.id, items: [tool], more: true)
        chat.draft = "sent"
        XCTAssertTrue(chat.send(.submit))
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        chat.draft = "recover"
        XCTAssertTrue(chat.send(.submit))
        let pending = try XCTUnwrap(rig.current.sent("send").last)
        rig.current.snapshot(rig.id, items: [tool, .init(id: "same", kind: .user, text: pending.text, nonce: pending.nonce)], more: true)
        let request = Task { try await chat.detail(tool) }
        for _ in 0..<100 where rig.current.sent("feed.detail").isEmpty { await Task.yield() }
        let detail = try XCTUnwrap(rig.current.sent("feed.detail").last)
        var next = rig.card()
        next.key = "changed"
        rig.current.inbox([next])
        rig.current.emit(HostMessage(type: "feed.detail", id: rig.id, gen: "g1", nonce: detail.nonce, item: tool.id,
                                     body: "old", diff: false, truncated: false))
        rig.clock.advance(12_000)
        do { _ = try await request.value; XCTFail("Outdated detail") }
        catch LinkIssue.outdated {}
        catch { XCTFail("Wrong error \(error)") }
        XCTAssertEqual(chat.items.map(\.text), ["recover"])
        XCTAssertTrue(chat.items.first?.isLocal == true)
    }

    @MainActor func testOldFeedCacheLoadsAndBoundCacheRejectsAnUnrelatedCard() throws {
        let rig = Rig()
        rig.disk.record = PhoneRecord(address: rig.address, focus: rig.id)
        let row = FeedItem(id: "r", kind: .user, text: "record")
        let feed = SavedFeed(gen: "g", cursor: "c", items: [row], hasMore: true, turn: .idle)
        let old = InboxCache(address: rig.address, sessions: [rig.card()], feeds: [rig.id: feed])
        let previous = try JSONEncoder().encode(old)
        XCTAssertFalse(String(decoding: previous, as: UTF8.self).contains("recipient"))
        rig.disk.snapshot = try JSONDecoder().decode(InboxCache.self, from: previous)
        let store = rig.make()
        XCTAssertEqual(store.conversation(rig.id).items, [row])
        rig.current.inbox([rig.card()])
        rig.clock.advance(300)
        var bound = try XCTUnwrap(rig.disk.snapshot)
        XCTAssertNotNil(bound.feeds[rig.id]?.recipient)
        bound.sessions[0].key = "new"
        rig.disk.snapshot = try JSONDecoder().decode(InboxCache.self, from: JSONEncoder().encode(bound))
        let restored = rig.make()
        XCTAssertTrue(restored.conversation(rig.id).items.isEmpty)
        XCTAssertNil(rig.current.sent("hello").first?.open?.cursor)
    }

    @MainActor func testReusedRowIDDoesNotHideAnEarlierUnresolvedSendOnRestore() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        chat.draft = "keep"
        XCTAssertTrue(chat.send(.submit))
        let row = FeedItem(id: "same", kind: .user, at: rig.clock.now.linkMilliseconds, text: "keep")
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items, [row])
        var card = rig.card()
        card.key = "replacement"
        rig.current.inbox([card])
        rig.current.snapshot(rig.id, items: [.init(id: row.id, kind: .user, at: row.at, text: "new")], gen: "g2")
        XCTAssertEqual(chat.items.map(\.text), ["new", "keep"])
        store.scene(.background)
        let restored = rig.make()
        XCTAssertEqual(restored.conversation(rig.id).items.map(\.text), ["new", "keep"])
    }

    @MainActor func testSafetyRecipientSurvivesChangeAndRetryIsExplicit() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("claude", key: "old")
        let chat = store.conversation(rig.id)
        store.scene(.background)
        chat.draft = "检查"
        chat.send(.submit)
        let queued = try XCTUnwrap(rig.disk.record?.outbox.first)
        XCTAssertEqual(try encodedFields(queued)["agent"] as? String, "claude")
        XCTAssertEqual(try encodedFields(queued)["key"] as? String, "old")
        rig.clock.advance(3000)
        store.scene(.active)
        try rig.current.recipient("codex", key: "new")
        let request = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(try encodedFields(request)["agent"] as? String, "claude")
        XCTAssertEqual(request.key, "old")
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: request.nonce,
                                    status: "rejected", code: "changed", message: "对象已改变"))
        XCTAssertEqual(chat.items.first?.delivery, .failed("对象已改变"))
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertEqual(chat.recovery(queued.nonce), .draftOnly)
        XCTAssertFalse(chat.retry(queued.nonce))
        XCTAssertFalse(chat.retarget(queued.nonce, to: try XCTUnwrap(store.sessions.first)))
        XCTAssertEqual(rig.current.sent("send").count, 1)
        try rig.current.recipient("claude", key: "new")
        XCTAssertEqual(chat.recovery(queued.nonce), .retarget)
        XCTAssertFalse(chat.retry(queued.nonce))
        XCTAssertTrue(chat.retarget(queued.nonce, to: try XCTUnwrap(store.sessions.first)))
        XCTAssertTrue(chat.draft.isEmpty)
        let next = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertNotEqual(request.nonce, next.nonce)
        XCTAssertEqual(try encodedFields(next)["agent"] as? String, "claude")
        XCTAssertEqual(next.key, "new")
    }

    @MainActor func testSafetyEchoCannotPreemptFinalRejection() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        chat.draft = "第一条"
        chat.send(.submit)
        let request = try XCTUnwrap(rig.current.sent("send").first)
        let row = FeedItem(id: "remote", kind: .user, text: request.text, nonce: request.nonce)
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items.map(\.withoutOutcome), [row])
        XCTAssertEqual(chat.items.first?.delivery, .sending)
        XCTAssertEqual(chat.items.first?.recorded, true)
        XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, request.nonce)
        chat.draft = "第二条"
        chat.send(.submit)
        XCTAssertEqual(rig.current.sent("send").count, 1)
        rig.current.result(request, "rejected")
        XCTAssertEqual(chat.items.first { $0.delivery == .failed("请求已变化") }?.nonce, request.nonce)
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.failed("请求已变化"), .sending])
        XCTAssertEqual(rig.current.sent("send").count, 2)
    }

    @MainActor func testSafetyIdenticalTextCannotSettleOrConsumeAnotherRow() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        for _ in 0..<2 { chat.draft = "相同"; chat.send(.submit) }
        let first = try XCTUnwrap(rig.current.sent("send").first)
        let second = try XCTUnwrap(chat.items.last?.nonce)
        let row = FeedItem(id: "one", kind: .user, at: rig.clock.now.linkMilliseconds, text: first.text)
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items.last?.nonce, second)
        XCTAssertEqual(rig.disk.record?.outbox.count, 2)
        rig.current.result(first)
        rig.current.snapshot(rig.id)
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items.compactMap(\.nonce), [second])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), [second])
    }

    @MainActor func testSafetyBusyAndPendingBackOffInOrder() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        socket.answerPings()
        let chat = store.conversation(rig.id)
        chat.draft = "等待"
        chat.send(.submit)
        let first = try XCTUnwrap(socket.sent("send").first)
        let nonce = try XCTUnwrap(first.nonce)
        chat.draft = "排队"
        chat.send(.submit)
        for (step, delay) in [1000, 2000, 4000, 8000, 8000].enumerated() {
            if step == 0 { socket.emit(HostMessage(type: "error", nonce: nonce, code: "busy")) }
            else { socket.result(first, "pending") }
            let count = socket.sent("send").count + socket.sent("outcome").count
            rig.clock.advance(delay - 1)
            XCTAssertEqual(socket.sent("send").count + socket.sent("outcome").count, count)
            rig.clock.advance(1)
            XCTAssertEqual(socket.sent("send").count + socket.sent("outcome").count, count + 1)
            XCTAssertEqual(socket.sent("send").last, first)
            if step > 0 { XCTAssertEqual(socket.sent("outcome").last?.nonces, [nonce]) }
        }
        socket.result(first)
        XCTAssertEqual(socket.sent("send").last?.text, "排队")
    }

    @MainActor func testSafetyLaunchIntentPrecedesWireAndOutlivesDay() throws {
        let rig = Rig()
        var store: AppStore? = try rig.online()
        rig.disk.holdWrites = true
        let pending = try XCTUnwrap(store?.launch(.claude, like: rig.id, text: "新任务"))
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertEqual(pending.state, .sending)
        rig.disk.holdWrites = false
        for completion in rig.disk.writes { completion(true) }
        let launch = try XCTUnwrap(rig.current.sent("launch").first)
        let nonce = try XCTUnwrap(launch.nonce)
        let data = try JSONEncoder().encode(rig.disk.record)
        XCTAssertTrue(String(decoding: data, as: UTF8.self).contains(nonce))
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: data)
        store?.scene(.background)
        rig.clock.advance(3000)
        store = nil
        rig.clock.advance(90_000_000)
        let restored = rig.make()
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        rig.current.emit(HostMessage(type: "result", id: "term_new", nonce: nonce, status: "pending"))
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("outcome").count, 2)
        rig.current.emit(HostMessage(type: "result", id: "term_new", nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(restored.conversation("term_new").draft, "新任务")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testSafetyAttemptExpiresUnknownAndChecksLedger() throws {
        let rig = Rig()
        let store = try rig.online()
        rig.current.answerPings()
        let chat = store.conversation(rig.id)
        chat.draft = "检查状态"
        chat.send(.submit)
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        rig.clock.advance(2000)
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        store.scene(.background)
        rig.clock.advance(43_198_000)
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        XCTAssertTrue(chat.items.first?.mayDuplicate == true)
        XCTAssertNotNil(chat.items.first?.deliveryMessage)
        store.scene(.active)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        chat.retry(nonce)
        XCTAssertTrue(chat.items.first?.mayDuplicate == true)
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertNotEqual(rig.current.sent("send").first?.nonce, nonce)
    }

    @MainActor func testSafetyWithdrawalRequiresDurableSuccess() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "取消"
        rig.disk.holdWrites = true
        chat.send(.submit)
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        rig.disk.failWrites = true
        XCTAssertFalse(chat.cancelQueued(nonce))
        XCTAssertEqual(rig.disk.withdrawals, 1)
        XCTAssertNotNil(store.storageIssue)
        for completion in rig.disk.writes { completion(true) }
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        guard case .failed = chat.items.first?.delivery else { return XCTFail("Withdrawal failure hidden") }
    }

    @MainActor func testSafetyViewScopesTerminalAndDroppedKeys() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let terminal = store.terminal(rig.id)
        var drops: [Int] = []
        terminal.onDropped = { drops.append($0) }
        terminal.open(cols: 48, rows: 30)
        let first = try XCTUnwrap(try encodedFields(socket.sent("term.open").first)["view"] as? Int)
        terminal.close()
        terminal.open(cols: 48, rows: 30)
        let second = try XCTUnwrap(try encodedFields(socket.sent("term.open").last)["view"] as? Int)
        XCTAssertNotEqual(first, second)
        func event(_ type: String, _ view: Int, _ extra: String = "") throws {
            socket.emit(try XCTUnwrap(HostMessage.decode("{\"type\":\"term.\(type)\",\"id\":\"term_a\",\"view\":\(view)\(extra)}")))
        }
        try event("ready", first)
        XCTAssertFalse(terminal.ready)
        try event("ready", second)
        try event("closed", first)
        try event("history", first, ",\"lines\":[\"stale\"],\"hasMore\":false")
        XCTAssertTrue(terminal.historyLines.isEmpty)
        XCTAssertTrue(terminal.ready)
        terminal.text("x")
        try event("echo", second, ",\"n\":1,\"echo\":true")
        XCTAssertTrue(terminal.acknowledged(1))
        terminal.text("y")
        XCTAssertEqual(terminal.lastSequence, 2)
        XCTAssertFalse(terminal.acknowledged(2))
        try event("echo", first, ",\"n\":2,\"echo\":false,\"dropped\":true")
        XCTAssertFalse(terminal.dropped(2))
        try event("echo", second, ",\"n\":2,\"echo\":true,\"dropped\":true")
        XCTAssertFalse(terminal.acknowledged(2))
        XCTAssertEqual(terminal.lastDropped, 2)
        XCTAssertTrue(terminal.dropped(2))
        terminal.key(.enter)
        terminal.key(.up)
        try event("echo", second, ",\"n\":4,\"echo\":false")
        try event("echo", second, ",\"n\":3,\"dropped\":true")
        try event("echo", second, ",\"n\":3,\"dropped\":true")
        XCTAssertEqual(drops, [2, 3])
        XCTAssertEqual(terminal.lastConfirmed, 4)
        terminal.resize(cols: 60, rows: 30)
        terminal.scroll(older: true, lines: 2)
        terminal.history()
        terminal.close()
        for message in socket.writes.filter({ $0.type.hasPrefix("term.") }).dropFirst(2) {
            XCTAssertEqual(try encodedFields(message)["view"] as? Int, second)
        }
        let other = store.terminal("term_b")
        other.open(cols: 48, rows: 30)
        XCTAssertNotEqual(other.view, second)
    }

    func testSafetyCardKeyIsOptionalAndTolerant() throws {
        for (field, expected) in [(",\"key\":\"a1\"", "a1"), ("", nil), (",\"key\":42", nil)] {
            let data = Data("{\"agent\":\"codex\",\"id\":\"a\",\"title\":\"t\",\"state\":\"idle\",\"stateAt\":1,\"feed\":\"ready\",\"folder\":\"f\"\(field)}".utf8)
            let card = try JSONDecoder().decode(SessionCard.self, from: data)
            XCTAssertEqual(try encodedFields(card)["key"] as? String, expected)
        }
    }
}

// The ledger is independent of the store and survives phone restarts. A write
// can be lost on either side of the commit, and any reply can arrive late.
@MainActor private final class ModelMac {
    let seed: UInt64
    private var random: UInt64
    var step = 0
    var trace: String { "seed \(seed), step \(step)" }
    var stable = false
    var card: SessionCard
    var intended: [String: (nonce: String, agent: AgentKind, key: String?)] = [:]
    var withdrawn = Set<String>()
    var delivered = Set<String>()
    var history: [FeedItem] = []
    var delayed: [HostMessage] = []
    var ledger: [String: (PhoneMessage, HostMessage)] = [:]
    var effects = 0
    var replayed = 0
    var changes = 0
    var losses = 0

    init(seed: UInt64, card: SessionCard) {
        self.seed = seed
        random = seed
        self.card = card
        self.card.key = "initial"
    }

    func roll(_ limit: Int) -> Int {
        random = random &* 6364136223846793005 &+ 1442695040888963407
        return Int((random >> 32) % UInt64(limit))
    }

    func attach(_ socket: TestChannel) {
        socket.onWrite = { [weak socket, weak self] request in
            guard let self, let socket else { return }
            switch request.type {
            case "ping": socket.emit(HostMessage(type: "pong", t: request.t))
            case "send": self.submit(request, on: socket)
            case "outcome":
                for nonce in request.nonces ?? [] {
                    let result = self.ledger[nonce]?.1 ?? HostMessage(type: "result", nonce: nonce,
                                                                    status: "rejected", code: "gone")
                    self.reply(result, on: socket)
                }
            default: break
            }
        }
        socket.inbox([card])
    }

    private func submit(_ request: PhoneMessage, on socket: TestChannel) {
        guard let nonce = request.nonce, let text = request.text, let expected = intended[text] else {
            return XCTFail("Unexpected request, \(trace)")
        }
        XCTAssertEqual(expected.nonce, nonce, trace)
        XCTAssertEqual(expected.agent, request.agent, trace)
        XCTAssertEqual(expected.key, request.key, trace)
        XCTAssertFalse(withdrawn.contains(text), trace)
        if let (recorded, result) = ledger[nonce] {
            replayed += 1
            XCTAssertTrue(recorded == request, "Nonce payload changed, \(trace)")
            return reply(result, on: socket)
        }
        if !stable {
            switch roll(10) {
            case 0: losses += 1; return
            case 1: return socket.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
            default: break
            }
        }
        var result = HostMessage(type: "result", id: request.id, nonce: nonce, status: "delivered")
        if request.agent != card.agent || request.key != card.key {
            result.status = "rejected"
            result.code = "changed"
            result.message = "会话已改变"
        } else if !stable && roll(12) == 0 {
            result.status = "unknown"
        } else {
            effects += 1
            XCTAssertTrue(delivered.insert(text).inserted, "Duplicate effect, \(trace)")
            history.append(FeedItem(id: "row-\(effects)", kind: .user, at: request.madeAt,
                                    text: text, nonce: roll(3) == 0 ? nil : nonce))
        }
        ledger[nonce] = (request, result)
        reply(result, on: socket)
    }

    private func reply(_ result: HostMessage, on socket: TestChannel) {
        if !stable {
            switch roll(7) {
            case 0: losses += 1; return
            case 1, 2: delayed.append(result); return
            case 3:
                delayed.append(result)
                return socket.emit(HostMessage(type: "result", id: result.id, nonce: result.nonce, status: "pending"))
            default: break
            }
        }
        socket.emit(result)
    }

    func check(_ chat: Conversation, final: Bool = false) {
        let remaining = Set(intended.keys).subtracting(delivered).subtracting(withdrawn)
        var accounted = Set<String>()
        for row in chat.items {
            guard let delivery = row.delivery, let text = row.text else { continue }
            switch delivery {
            case .queued, .sending:
                XCTAssertFalse(final, "Still in flight after recovery, \(trace)")
                accounted.insert(text)
            case .unknown, .failed: accounted.insert(text)
            case .delivered: XCTAssertTrue(delivered.contains(text), "False delivery, \(trace)")
            }
        }
        accounted.insert(chat.draft)
        XCTAssertTrue(remaining.isSubset(of: accounted), "Missing message, \(trace)")
        XCTAssertTrue(withdrawn.isDisjoint(with: delivered), "Withdrawn effect, \(trace)")
        XCTAssertEqual(delivered.count, effects, trace)
    }
}

extension Core2Tests {
    @MainActor func testModelMacSurvivesRandomLossRestartsAndRecipientChanges() throws {
        for seed: UInt64 in [0x005eed, 0xbadbee, 0xc0ffee, 0x12345678] {
            let rig = Rig()
            let mac = ModelMac(seed: seed, card: rig.card())
            var store = try rig.online()
            mac.attach(rig.current)
            var chat = store.conversation(rig.id)
            chat.open()
            for step in 1...1250 {
                mac.step = step
                switch mac.roll(18) {
                case 0...4:
                    guard let card = store.sessions.first else { continue }
                    let text = "m\(step)"
                    chat.draft = text
                    if card.agent == .shell {
                        XCTAssertFalse(chat.send(.submit), mac.trace)
                        XCTAssertEqual(chat.draft, text, mac.trace)
                        chat.draft = ""
                        break
                    }
                    // Register before the synchronous fake disk releases a write.
                    rig.disk.holdWrites = true
                    XCTAssertTrue(chat.send(.submit), mac.trace)
                    let nonce = try XCTUnwrap(chat.items.last?.nonce, mac.trace)
                    mac.intended[text] = (nonce, card.agent, card.key)
                    let completions = rig.disk.writes
                    rig.disk.writes = []
                    rig.disk.holdWrites = false
                    for completion in completions { completion(true) }
                case 5, 6:
                    if let item = chat.items.last(where: { $0.delivery == .queued }),
                       let nonce = item.nonce, let text = item.text, chat.cancelQueued(nonce) {
                        mac.withdrawn.insert(text)
                        XCTAssertFalse(rig.disk.record?.outbox.contains { $0.nonce == nonce } == true, mac.trace)
                    }
                case 7:
                    if store.isOnline { rig.current.closed?(nil) }
                    else { mac.attach(rig.current) }
                case 8:
                    // A cold start gets only a serialized journal and the
                    // independently checkpointed feed, never the old objects.
                    let data = try JSONEncoder().encode(rig.disk.record)
                    rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: data)
                    store = rig.make()
                    mac.attach(rig.current)
                    chat = store.conversation(rig.id)
                    chat.open()
                case 9:
                    if !mac.delayed.isEmpty && store.isOnline {
                        rig.current.emit(mac.delayed.remove(at: mac.roll(mac.delayed.count)))
                    }
                case 10:
                    mac.changes += 1
                    mac.card.agent = [AgentKind.shell, .codex, .claude][mac.roll(3)]
                    mac.card.key = "k\(step)"
                    if store.isOnline { rig.current.inbox([mac.card]) }
                case 11, 12:
                    if store.isOnline { rig.current.snapshot(rig.id, items: Array(mac.history.suffix(12))) }
                case 13 where mac.roll(6) == 0:
                    store.scene(.background)
                    rig.clock.advance(43_201_000)
                    store.scene(.active)
                    mac.attach(rig.current)
                default:
                    if !store.isOnline { mac.attach(rig.current) }
                    rig.clock.advance(mac.roll(3800))
                }
                mac.check(chat)
            }
            mac.stable = true
            if !store.isOnline { mac.attach(rig.current) }
            for _ in 0..<5 { rig.clock.advance(8000) }
            for event in mac.delayed { rig.current.emit(event) }
            mac.check(chat, final: true)
            XCTAssertGreaterThan(mac.effects, 20, mac.trace)
            XCTAssertGreaterThan(mac.losses, 0, mac.trace)
            XCTAssertGreaterThan(mac.replayed, 0, mac.trace)
            XCTAssertGreaterThan(mac.changes, 0, mac.trace)
            XCTAssertFalse(mac.withdrawn.isEmpty, mac.trace)
        }
    }
}

extension Core2Tests {
    @MainActor func testLaunchJournalRestoresEveryFinalOutcomeAfterCreation() throws {
        for status in ["delivered", "not_sent", "unknown"] {
            let rig = Rig()
            var store: AppStore? = try rig.online()
            let pending = try XCTUnwrap(store?.launch(.codex, like: rig.id, text: "开始"))
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            let id = "term_new"
            let created = HostMessage(type: "result", id: id, nonce: nonce, status: "delivered")
            rig.current.emit(created)
            rig.current.emit(created)
            XCTAssertEqual(pending.id, id)
            XCTAssertNotNil(rig.disk.record?.launches?[nonce])
            store?.scene(.background)
            rig.clock.advance(86_400_001)
            XCTAssertEqual(store?.conversation(id).items.first?.delivery, .unknown)
            store = nil
            let restored = rig.make()
            let chat = restored.conversation(id)
            XCTAssertEqual(chat.items.first?.delivery, .unknown)
            let socket = rig.current
            socket.answerPings()
            socket.welcome()
            XCTAssertEqual(socket.sent("outcome").first?.nonces, [nonce])
            for pause in [1000, 2000, 4000, 8000] {
                let count = socket.sent("outcome").count
                socket.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending"))
                rig.clock.advance(pause)
                XCTAssertEqual(socket.sent("outcome").count, count + 1)
            }
            socket.emit(HostMessage(type: "result", id: id, nonce: nonce,
                                    status: status == "not_sent" ? "delivered" : status,
                                    code: status == "not_sent" ? "not_sent" : nil))
            if status == "not_sent" {
                XCTAssertEqual(chat.draft, "开始")
                XCTAssertTrue(chat.items.isEmpty)
            } else {
                XCTAssertEqual(chat.items.map(\.delivery), [status == "unknown" ? .unknown : .delivered])
                XCTAssertTrue(chat.draft.isEmpty)
            }
            XCTAssertNil(rig.disk.record?.launches?[nonce])
            XCTAssertTrue(restored.launchIssues.isEmpty)
            XCTAssertTrue(socket.sent("launch").isEmpty)
            XCTAssertTrue(socket.sent("send").isEmpty)
        }
    }

    @MainActor func testLaunchWithoutSessionKeepsUnknownAndWriteFailureIsVisible() throws {
        let rig = Rig()
        var store: AppStore? = try rig.online()
        rig.disk.failWrites = true
        let rejected = try XCTUnwrap(store?.launch(.codex, like: nil, text: "保存失败"))
        guard case .rejected = rejected.state else { return XCTFail("Write failure not surfaced") }
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertEqual(store?.launchIssues.first?.text, "保存失败")
        rig.disk.failWrites = false
        let firstIssue = try XCTUnwrap(store?.launchIssues.first)
        store?.dismissLaunchIssue(firstIssue.id)
        let pending = try XCTUnwrap(store?.launch(.claude, like: nil, text: "尚未确认"))
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "pending"))
        store?.scene(.background)
        rig.clock.advance(90_000_000)
        XCTAssertEqual(pending.state, .unknown)
        XCTAssertEqual(store?.launchIssues.first?.id, nonce)
        store = nil
        let resumed = rig.make()
        rig.current.welcome()
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "gone"))
        XCTAssertEqual(resumed.launchIssues.map(\.delivery), [.unknown])
        XCTAssertEqual(resumed.launchIssues.first?.text, "尚未确认")
        XCTAssertEqual(rig.make().launchIssues, resumed.launchIssues)
        resumed.dismissLaunchIssue(nonce)
        XCTAssertTrue(rig.make().launchIssues.isEmpty)
    }

    @MainActor func testEchoBeforeDisconnectPersistsUntilLedgerReply() throws {
        let rig = Rig()
        var store: AppStore? = try rig.online()
        let chat = try XCTUnwrap(store?.conversation(rig.id))
        chat.open()
        chat.draft = "未确认"
        chat.send(.submit)
        let request = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(request.nonce)
        let row = FeedItem(id: "echo", kind: .user, text: request.text, nonce: nonce)
        rig.current.snapshot(rig.id, items: [row])
        store?.scene(.background)
        rig.clock.advance(3000)
        store = nil
        let second = rig.make()
        let restored = second.conversation(rig.id)
        XCTAssertEqual(restored.items.map(\.withoutOutcome), [row])
        XCTAssertEqual(restored.items.first?.delivery, .sending)
        XCTAssertEqual(restored.items.first?.recorded, true)
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.snapshot(rig.id, gen: "regenerated")
        XCTAssertEqual(restored.items.first?.delivery, .sending)
        rig.current.result(request, "rejected")
        XCTAssertEqual(restored.items.first?.delivery, .failed("请求已变化"))
        XCTAssertEqual(restored.items.first?.nonce, nonce)
    }

    @MainActor func testProtectedWithdrawalSurvivesImmediateColdStart() async throws {
        let rig = Rig()
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        let disk = ProtectedDisk(directory: directory)
        let store = rig.make(disk: disk)
        func drain() async {
            disk.flush()
            await withCheckedContinuation { continuation in
                DispatchQueue.main.async { continuation.resume() }
            }
        }
        await drain()
        try store.pair(rig.address)
        rig.current.inbox([rig.card()])
        let chat = store.conversation(rig.id)
        chat.draft = "取消"
        chat.send(.submit)
        XCTAssertTrue(chat.cancelQueued(try XCTUnwrap(chat.items.first?.nonce)))
        let data = try Data(contentsOf: directory.appending(path: "phone"))
        XCTAssertTrue(try JSONDecoder().decode(PhoneRecord.self, from: data).outbox.isEmpty)
        let restored = rig.make(disk: disk)
        await drain()
        rig.current.welcome()
        XCTAssertTrue(restored.conversation(rig.id).items.isEmpty)
        XCTAssertTrue(rig.sockets.flatMap { $0.sent("send") }.isEmpty)
    }
}

extension Core2Tests {
    @MainActor func testTextOnlyEchoChangesDisplayButNeverRetryPolicy() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        chat.draft = "同一段话"
        chat.send(.submit)
        let original = try XCTUnwrap(rig.current.sent("send").first)
        let row = FeedItem(id: "other", kind: .user, at: original.madeAt, text: original.text)
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items, [row])
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("send"), [original])
        XCTAssertEqual(chat.items, [row])
        rig.current.snapshot(rig.id, gen: "g2")
        XCTAssertEqual(chat.items.map(\.delivery), [.sending])
        rig.current.result(original)
        XCTAssertEqual(chat.items.map(\.delivery), [.delivered])
        rig.current.snapshot(rig.id, items: [row], gen: "g2")
        XCTAssertEqual(chat.items, [row])
        XCTAssertEqual(rig.disk.record?.outbox, [])
    }

    @MainActor func testLegacyCardAndUnknownAgentAreNotMistakenForShellAuthorization() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "旧版"
        chat.send(.submit)
        let request = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(request.agent, .codex)
        XCTAssertNil(request.key)
        rig.current.result(request)
        try rig.current.recipient("future", key: "unsupported")
        chat.draft = "新的会话"
        XCTAssertFalse(chat.send(.submit))
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertEqual(chat.draft, "新的会话")
        XCTAssertEqual(chat.draftTarget, .shell)
        XCTAssertEqual(chat.items.count, 1)
    }

    @MainActor func testNewerDraftSurvivesChangedAndPendingChecksSurviveRestart() throws {
        let rig = Rig()
        var store: AppStore? = try rig.online()
        try rig.current.recipient("claude", key: "old")
        let chat = try XCTUnwrap(store?.conversation(rig.id))
        chat.draft = "原消息"
        chat.send(.submit)
        let request = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(request.nonce)
        rig.current.result(request, "pending")
        chat.draft = "更新的草稿"
        rig.clock.advance(400)
        store = nil
        let restored = rig.make()
        try rig.current.recipient("codex", key: "new")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "rejected",
                                    code: "changed", message: "新会话"))
        let resumed = restored.conversation(rig.id)
        XCTAssertEqual(resumed.draft, "更新的草稿")
        XCTAssertEqual(resumed.items.first?.delivery, .failed("新会话"))
        XCTAssertEqual(resumed.recovery(nonce), .draftOnly)
        XCTAssertFalse(resumed.retry(nonce))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(resumed.draft, "更新的草稿")
        XCTAssertTrue(resumed.putBack(nonce))
        XCTAssertEqual(resumed.draft, "原消息\n更新的草稿")
    }
}

extension Core2Tests {
    @MainActor func testChangedRecipientCannotRetryIntoShellEvenAfterRestart() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("claude", key: "original")
        let chat = store.conversation(rig.id)
        chat.draft = "检查本地改动"
        chat.send(.submit)
        let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "rejected",
                                     code: "changed", message: "原会话已结束"))
        XCTAssertEqual(chat.recovery(nonce), .draftOnly, "The replacement inbox can arrive after the rejection")
        try rig.current.recipient("shell", key: "terminal")
        XCTAssertEqual(chat.items.first?.deliveryCode, "changed")
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertFalse(chat.retarget(nonce, to: try XCTUnwrap(store.sessions.first)))
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertEqual(rig.disk.record?.outbox.first?.agent, .claude)
        XCTAssertEqual(rig.disk.record?.outbox.first?.key, "original")
        let restored = rig.make()
        try rig.current.recipient("shell", key: "terminal")
        let current = restored.conversation(rig.id)
        XCTAssertEqual(current.recovery(nonce), .draftOnly)
        XCTAssertFalse(current.retry(nonce))
        XCTAssertTrue(current.discard(nonce))
        XCTAssertFalse(current.putBack(nonce))
        XCTAssertTrue(current.items.isEmpty)
        XCTAssertTrue(current.draft.isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(rig.disk.record?.outbox, [])
    }

    @MainActor func testRetargetOnlyConfirmsTheDisplayedConversation() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("codex", key: "old")
        let chat = store.conversation(rig.id)
        chat.draft = "检查"
        chat.send(.submit)
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "rejected", code: "changed"))
        try rig.current.recipient("codex", key: "second")
        let captured = try XCTUnwrap(store.sessions.first)
        XCTAssertEqual(chat.recovery(nonce), .retarget)
        try rig.current.recipient("codex", key: "third")
        XCTAssertFalse(chat.retarget(nonce, to: captured))
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertTrue(chat.retarget(nonce, to: try XCTUnwrap(store.sessions.first)))
        let request = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(request.agent, .codex)
        XCTAssertEqual(request.key, "third")
        XCTAssertNotEqual(request.nonce, nonce)
        XCTAssertEqual(request.text, "检查")
        XCTAssertFalse(chat.retarget(nonce, to: captured))
    }

    @MainActor func testMacDraftRejectionIsFinalAndHasIndependentRecoveryActions() throws {
        for putBack in [true, false] {
            let rig = Rig()
            let store = try rig.online()
            let chat = store.conversation(rig.id)
            chat.draft = "第二条"
            chat.send(.submit)
            let nonce = try XCTUnwrap(chat.items.first?.nonce)
            chat.draft = "另写一条"
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "rejected", code: "draft"))
            rig.current.closed?(nil)
            rig.current.welcome()
            rig.current.answerPings()
            rig.clock.advance(20_000)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertTrue(rig.current.sent("outcome").isEmpty)
            XCTAssertEqual(chat.items.first?.deliveryCode, "draft")
            XCTAssertEqual(chat.items.first?.delivery, .failed("Mac 上的输入框里还有没发出的文字"))
            XCTAssertEqual(chat.recovery(nonce), .retry)
            XCTAssertEqual(chat.draft, "另写一条")
            store.terminal(rig.id).open(cols: 48, rows: 30)
            XCTAssertEqual(rig.current.sent("term.open").first?.id, rig.id)
            if putBack {
                XCTAssertTrue(chat.putBack(nonce))
                XCTAssertFalse(chat.putBack(nonce))
                XCTAssertEqual(chat.draft, "第二条\n另写一条")
                XCTAssertEqual(rig.disk.record?.drafts[rig.id], chat.draft)
                XCTAssertTrue(chat.items.isEmpty)
            } else {
                XCTAssertTrue(chat.retry(nonce))
                XCTAssertEqual(rig.current.sent("send").first?.text, "第二条")
                XCTAssertNotEqual(rig.current.sent("send").first?.nonce, nonce)
                XCTAssertEqual(chat.draft, "另写一条")
            }
        }
    }

    @MainActor func testCreationOpensBeforeDeliveryAndReservesFirstSubmission() throws {
        for result in ["delivered", "not_sent", "unknown"] {
            let rig = Rig()
            let store = try rig.online()
            let pending = store.launch(.codex, like: nil, text: "第一条")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            let id = "term_new"
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending"))
            XCTAssertNil(pending.id)
            XCTAssertEqual(pending.state, .sending)
            let created = try XCTUnwrap(HostMessage.decode(
                #"{"type":"result","status":"pending","created":true,"id":"term_new","nonce":"\#(nonce)"}"#
            ))
            rig.current.emit(created)
            rig.current.emit(created)
            XCTAssertEqual(pending.state, .done)
            XCTAssertEqual(pending.id, id)
            let chat = store.conversation(id)
            XCTAssertEqual(chat.items.map(\.delivery), [.sending])
            XCTAssertEqual(chat.items.first?.text, "第一条")
            rig.current.inbox([rig.card(id)])
            chat.open()
            let row = FeedItem(id: "record", kind: .user, text: "第一条", nonce: nonce)
            rig.current.snapshot(id, items: [row])
            XCTAssertEqual(chat.items.map(\.delivery), [.sending])
            XCTAssertEqual(chat.items.first?.recorded, true)
            XCTAssertEqual(rig.disk.record?.launches?[nonce]?.awaitingSubmission, true)
            chat.draft = "第二条"
            chat.send(.submit)
            chat.draft = "还没写完"
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce,
                                         status: result == "unknown" ? result : "delivered",
                                         code: result == "not_sent" ? result : nil))
            XCTAssertNil(rig.disk.record?.launches?[nonce])
            XCTAssertEqual(rig.current.sent("send").map(\.text), ["第二条"])
            XCTAssertEqual(chat.items.map(\.text), ["第一条", "第二条"])
            XCTAssertEqual(chat.items.first?.delivery, result == "unknown" ? .unknown : nil)
            XCTAssertEqual(pending.notSent, result == "not_sent")
            XCTAssertEqual(chat.draft, "还没写完")
            if result == "not_sent" {
                XCTAssertEqual(chat.items.first, row)
                XCTAssertNil(chat.recovery(nonce), "An exact echo already holds this message")
            }
            if result == "unknown" {
                XCTAssertEqual(chat.items.first?.recorded, true)
                XCTAssertEqual(chat.recovery(nonce), .draftOnly)
                XCTAssertFalse(chat.retry(nonce))
            }
        }
    }

    @MainActor func testDeliveredLaunchAfterWorkerRestartJoinsNonceLessFirstUserInEitherOrder() throws {
        for feedFirst in [true, false] {
            let rig = Rig(), store = try rig.online(), id = "new"
            _ = store.launch(.codex, like: nil, text: "first")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
            var card = rig.card(id)
            card.key = "launched"
            rig.current.inbox([card])
            store.conversation(id).open()
            rig.current.closed?(nil)
            rig.current.welcome()
            rig.current.inbox([card])
            XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
            let row = FeedItem(id: "first-row", kind: .user, at: rig.clock.now.linkMilliseconds, text: "first \n")
            let chat = store.conversation(id)
            if feedFirst {
                rig.current.snapshot(id, items: [row])
                XCTAssertNotNil(rig.disk.record?.launches?[nonce])
                XCTAssertEqual(rig.disk.record?.outbox.first?.delivery, .sending)
            }
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
            if !feedFirst { rig.current.snapshot(id, items: [row]) }
            XCTAssertEqual(chat.items, [row])
            XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
            XCTAssertNil(rig.disk.record?.launches?[nonce])
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("launch") }.count, 1)
            XCTAssertTrue(rig.sockets.flatMap { $0.sent("send") }.isEmpty)
            store.scene(.background)
            let restored = rig.make()
            XCTAssertEqual(restored.conversation(id).items, [row])
        }
    }

    @MainActor func testLaunchTextCannotClaimAnotherPromptOrANotSentResult() throws {
        for condition in ["other first", "old", "other nonce", "replacement", "not_sent", "unknown", "paged"] {
            let rig = Rig(), store = try rig.online(), id = "new"
            var card = rig.card(id)
            card.key = "launched"
            rig.current.inbox([card])
            _ = store.launch(.codex, like: nil, text: "first")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
            let chat = store.conversation(id)
            chat.open()
            if condition == "replacement" { card.key = "different"; rig.current.inbox([card]) }
            let now = rig.clock.now.linkMilliseconds
            var rows = [FeedItem(id: "second", kind: .user, at: condition == "old" ? now - 1 : now,
                                 text: "first", nonce: condition == "other nonce" ? "other" : nil)]
            if condition == "other first" { rows.insert(.init(id: "one", kind: .user, at: now, text: "different"), at: 0) }
            rig.current.snapshot(id, items: rows, more: condition == "paged")
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: condition == "unknown" ? "unknown" : "delivered",
                                         code: condition == "not_sent" ? condition : nil))
            XCTAssertEqual(chat.items.filter { !$0.isLocal }, rows)
            XCTAssertEqual(chat.items.filter(\.isLocal).count, ["not_sent", "replacement"].contains(condition) ? 0 : 1, condition)
            XCTAssertEqual(rig.disk.record?.outbox.count, condition == "not_sent" ? 0 : 1, condition)
            XCTAssertEqual(chat.draft, condition == "not_sent" ? "first" : "")
            XCTAssertTrue(rig.current.sent("send").isEmpty)
        }
    }

    @MainActor func testRepeatedFirstPromptKeepsBothRecordedRows() throws {
        let rig = Rig(), store = try rig.online(), id = "new"
        _ = store.launch(.codex, like: nil, text: "same")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
        rig.current.inbox([rig.card(id)])
        let chat = store.conversation(id)
        chat.open()
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
        chat.draft = "same"
        XCTAssertTrue(chat.send(.submit))
        let second = try XCTUnwrap(rig.current.sent("send").first)
        let rows = ["one", "two"].map { FeedItem(id: $0, kind: .user, at: rig.clock.now.linkMilliseconds, text: "same") }
        rig.current.snapshot(id, items: rows)
        XCTAssertEqual(chat.items, rows)
        XCTAssertEqual(rig.disk.record?.outbox.first?.echoID, "two")
        XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, second.nonce)
        rig.current.result(second)
        XCTAssertEqual(chat.items, rows)
        XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
    }

    @MainActor func testCreatedLaunchRestoresAndNeverTreatsFeedAsConfirmation() throws {
        let rig = Rig()
        let store = try rig.online()
        let pending = store.launch(.codex, like: nil, text: "启动")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        let id = "term_created"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
        XCTAssertEqual(pending.id, id)
        rig.current.inbox([rig.card(id)])
        let chat = store.conversation(id)
        chat.open()
        rig.current.snapshot(id, items: [.init(id: "r", kind: .user, text: "相同的记录", nonce: nonce)])
        chat.draft = "继续"
        chat.send(.submit)
        XCTAssertEqual(rig.disk.record?.outbox.map(\.delivery), [.sending, .queued])
        XCTAssertNil(rig.disk.record?.drafts[id])
        store.scene(.background)
        rig.clock.advance(3000)
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(rig.disk.record))
        let restored = rig.make()
        let open = restored.conversation(id)
        XCTAssertEqual(open.items.map(\.delivery), [.sending, .queued])
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("outcome").count, 2)
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(open.draft, "启动")
        XCTAssertEqual(open.items.map(\.text), ["相同的记录", "继续"])
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["继续"])
        XCTAssertNil(rig.disk.record?.launches?[nonce])
    }
}

extension Core2Tests {
    @MainActor func testRecordedItemAndUnconfirmedOutcomeSurviveInEitherOrder() throws {
        for status in ["unknown", "rejected"] {
            for echoFirst in [true, false] {
                let rig = Rig()
                let store = try rig.online()
                let chat = store.conversation(rig.id)
                chat.open()
                chat.draft = "复制到输入框"
                chat.send(.submit)
                let message = try XCTUnwrap(rig.current.sent("send").first)
                let nonce = try XCTUnwrap(message.nonce)
                let row = FeedItem(id: "record", kind: .user, text: message.text, nonce: nonce)
                let delivery: Delivery = status == "unknown" ? .unknown : .failed("请求已变化")
                if echoFirst { rig.current.snapshot(rig.id, items: [row]) }
                rig.current.result(message, status)
                rig.current.snapshot(rig.id, items: [row])
                rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2",
                                             items: [row], turn: .idle))
                XCTAssertEqual(chat.items.map(\.withoutOutcome), [row])
                XCTAssertEqual(chat.items.map(\.delivery), [delivery])
                XCTAssertTrue(try XCTUnwrap(chat.items.first?.recorded))
                XCTAssertEqual(rig.disk.record?.outbox.first?.delivery, delivery)
                store.scene(.background)
                rig.clock.advance(3000)
                let restored = rig.make()
                let current = restored.conversation(rig.id)
                XCTAssertEqual(current.items, chat.items)
                rig.current.inbox([rig.card()])
                if status == "unknown" {
                    XCTAssertEqual(current.recovery(nonce), .draftOnly)
                    XCTAssertFalse(current.retry(nonce))
                    XCTAssertFalse(current.retarget(nonce, to: rig.card()))
                }
                rig.current.snapshot(rig.id, gen: "new")
                XCTAssertEqual(current.items.map(\.delivery), [delivery])
                XCTAssertEqual(current.items.first?.recorded, false)
                if status == "unknown" { XCTAssertFalse(current.retry(nonce)) }
                XCTAssertTrue(rig.current.sent("send").isEmpty)
            }
        }
    }

    @MainActor func testLostSendBeforeFirstAckStillReplaysSameNonceAfterProbeTimeout() throws {
        for cold in [false, true] {
            let rig = Rig()
            var store = try rig.online()
            let mac = ModelMac(seed: 1, card: rig.card())
            mac.stable = true
            let lost = rig.current
            lost.inbox([mac.card])
            let chat = store.conversation(rig.id)
            chat.draft = "再看一次"
            XCTAssertTrue(chat.send(.submit))
            let send = try XCTUnwrap(lost.sent("send").first)
            let nonce = try XCTUnwrap(send.nonce)
            mac.intended[try XCTUnwrap(send.text)] = (nonce, mac.card.agent, mac.card.key)
            rig.clock.advance(1000)
            XCTAssertEqual(lost.sent("outcome").map(\.nonces), [[nonce]])
            rig.clock.advance(2000)
            XCTAssertTrue(lost.ended)
            if cold {
                rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(rig.disk.record))
                store = rig.make()
            }
            mac.attach(rig.current)
            XCTAssertEqual(rig.current.sent("send"), [send])
            XCTAssertTrue(rig.current.sent("outcome").isEmpty)
            XCTAssertEqual(mac.effects, 1)
            XCTAssertEqual(store.conversation(rig.id).items.first?.delivery, .delivered)
            rig.current.closed?(nil)
            mac.attach(rig.current)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertEqual(mac.effects, 1)
        }
    }

    @MainActor func testBusyOutcomeSurvivesReconnectBeforeExpiry() throws {
        let rig = Rig(), store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "检查"
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
        rig.clock.advance(1000)
        rig.current.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testBusyOutcomeNeverTurnsIntoASendEvenAcrossExpiry() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        socket.answerPings()
        let chat = store.conversation(rig.id)
        chat.draft = "检查"
        chat.send(.submit)
        let nonce = try XCTUnwrap(socket.sent("send").first?.nonce)
        rig.clock.advance(1000)
        XCTAssertEqual(socket.sent("outcome").first?.nonces, [nonce])
        socket.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
        rig.clock.advance(1999)
        XCTAssertEqual(socket.sent("outcome").count, 1)
        rig.clock.advance(1)
        XCTAssertEqual(socket.sent("outcome").count, 2)
        XCTAssertEqual(socket.sent("send").count, 1)
        XCTAssertEqual(chat.items.first?.delivery, .sending)
        store.scene(.background)
        rig.clock.advance(43_197_000)
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        store.scene(.active)
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("outcome").count, 2)
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }.count, 1)
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "delivered"))
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
    }

    @MainActor func testDelayedWriteCannotReleaseAnExpiredSend() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        rig.current.answerPings()
        chat.draft = "等磁盘"
        rig.disk.holdWrites = true
        chat.send(.submit)
        rig.clock.advance(43_200_001)
        rig.disk.holdWrites = false
        for write in rig.disk.writes { write(true) }
        guard case .failed(let reason) = chat.items.first?.delivery else { return XCTFail("Message didn't expire") }
        XCTAssertTrue(reason.contains("12"))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor private func question(_ rig: Rig, promptID: String = "prompt") -> SessionCard {
        var card = rig.card()
        card.state = .needsYou
        card.prompt = Prompt(id: promptID, fp: "fp", kind: .choice, title: "选哪一项？", options: [
            .init(id: "1", label: "第一个", role: .neutral), .init(id: "2", label: "第二个", role: .neutral)
        ], freeText: true, assurance: .checked)
        return card
    }

    @MainActor func testAnswerVerifiesCurrentPromptOptionAndDurableSingleUse() throws {
        let rig = Rig()
        let store = try rig.online()
        let card = question(rig)
        let prompt = try XCTUnwrap(card.prompt)
        let next = question(rig, promptID: "next")
        let replacement = try XCTUnwrap(next.prompt)
        rig.current.inbox([card])
        var fake = prompt
        fake.fp = "superseded"
        var relabelled = prompt
        relabelled.options[1].label = "授权更多"
        for (captured, choice) in [(replacement, "1"), (fake, "2"), (relabelled, "2"), (prompt, "missing")] {
            guard case .rejected = store.answer(captured, in: card.id, with: .option(choice)).state else {
                return XCTFail("Answered a stale or invalid option")
            }
        }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        let first = store.answer(prompt, in: card.id, with: .option("1"))
        let request = try XCTUnwrap(rig.current.sent("answer").first)
        guard case .rejected = store.answer(prompt, in: card.id, with: .option("2")).state else {
            return XCTFail("Second tap sent another answer")
        }
        rig.current.result(request, "rejected")
        guard case .rejected = first.state else { return XCTFail("Expected rejection") }
        // Rejected means that nothing was written: the user may answer again.
        _ = store.answer(prompt, in: card.id, with: .option("2"))
        XCTAssertEqual(rig.current.sent("answer").map(\.option), ["1", "2"])
        let again = try XCTUnwrap(rig.current.sent("answer").last)
        rig.current.result(again, "unknown")
        _ = store.answer(prompt, in: card.id, with: .option("1"))
        XCTAssertEqual(rig.current.sent("answer").count, 2)
        let restored = rig.make()
        rig.current.inbox([card])
        _ = restored.answer(prompt, in: card.id, with: .option("1"))
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        rig.current.inbox([next])
        _ = restored.answer(prompt, in: card.id, with: .option("1"))
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        _ = restored.answer(replacement, in: card.id, with: .option("1"))
        XCTAssertEqual(rig.current.sent("answer").map(\.prompt), ["next"])
    }

    @MainActor func testAnswerRechecksPromptAfterJournalWriteAndReturnsText() throws {
        let rig = Rig()
        let store = try rig.online()
        let card = question(rig)
        rig.current.inbox([card])
        let chat = store.conversation(card.id)
        chat.draft = "我的回答"
        rig.disk.holdWrites = true
        let pending = store.answer(try XCTUnwrap(card.prompt), in: card.id, with: .text(chat.draft))
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertEqual(rig.disk.record?.answers?.values.first?.text, "我的回答")
        XCTAssertTrue(chat.draft.isEmpty)
        rig.current.inbox([question(rig, promptID: "replacement")])
        rig.disk.holdWrites = false
        for completion in rig.disk.writes { completion(true) }
        guard case .rejected = pending.state else { return XCTFail("Prompt changed during persistence") }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertEqual(pending.returnedText, "我的回答")
        XCTAssertEqual(chat.draft, "我的回答")
    }

    @MainActor func testTextAnswersSurviveLostRepliesTimeoutAndNewTyping() throws {
        for status in ["delivered", "rejected", "unknown", "timeout"] {
            let rig = Rig()
            let store = try rig.online()
            rig.current.answerPings()
            let card = question(rig)
            let prompt = try XCTUnwrap(card.prompt)
            rig.current.inbox([card])
            let chat = store.conversation(card.id)
            let pending = store.answer(prompt, in: card.id, with: .text("第一条"))
            let request = try XCTUnwrap(rig.current.sent("answer").first)
            let nonce = try XCTUnwrap(request.nonce)
            chat.draft = "第二条"
            XCTAssertEqual(rig.disk.record?.answers?[nonce]?.text, "第一条")
            if status == "timeout" {
                rig.clock.advance(15_000)
                XCTAssertEqual(pending.state, .unknown)
            } else {
                rig.current.closed?(nil)
                rig.current.welcome()
                XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
                rig.current.result(request, status)
                rig.current.result(request, status)
            }
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("answer") }.count, 1)
            XCTAssertEqual(pending.returnedText, status == "delivered" ? nil : "第一条")
            XCTAssertEqual(chat.draft, "第二条")
            if status == "delivered" {
                XCTAssertTrue(chat.items.isEmpty)
            } else {
                let item = try XCTUnwrap(rig.disk.record?.outbox.first)
                XCTAssertEqual(item.nonce, nonce)
                XCTAssertEqual(item.text, "第一条")
                XCTAssertEqual(item.recipient.request, prompt.id)
                XCTAssertEqual(item.isUncertain, status != "rejected")
                XCTAssertEqual(chat.items.map(\.nonce), [nonce])
                XCTAssertEqual(chat.recovery(nonce), .draftOnly)
                XCTAssertFalse(chat.retry(nonce), "An answer cannot be retried as an ordinary message")
            }
            XCTAssertEqual(rig.disk.record?.drafts[card.id], chat.draft)
            XCTAssertNil(rig.disk.record?.answers?[nonce])
        }
    }

    @MainActor func testColdStartRestoresPendingTextAnswerThroughOutcomeOnly() throws {
        let rig = Rig()
        let store = try rig.online()
        let card = question(rig)
        rig.current.inbox([card])
        let prompt = try XCTUnwrap(card.prompt)
        _ = store.answer(prompt, in: card.id, with: .text("不会丢失"))
        let request = try XCTUnwrap(rig.current.sent("answer").first)
        let nonce = try XCTUnwrap(request.nonce)
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(rig.disk.record))
        let restored = rig.make()
        rig.current.inbox([card])
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "error", nonce: nonce, code: "busy"))
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("outcome").count, 2)
        rig.current.result(request, "unknown")
        XCTAssertEqual(restored.conversation(card.id).draft, "不会丢失")
        XCTAssertEqual(restored.drafts, [card.id])
        _ = restored.answer(prompt, in: card.id, with: .text("不会丢失"))
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertEqual(restored.conversation(card.id).draft, "不会丢失")
    }
}

extension Core2Tests {
    @MainActor func testOlderRecordedItemJoinsAnUnknownWithoutGrantingRetry() async throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: [.init(id: "recent", kind: .assistant)], more: true)
        chat.draft = "历史输入"
        chat.send(.submit)
        let request = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(request.nonce)
        rig.current.result(request, "unknown")
        XCTAssertEqual(chat.recovery(nonce), .retry)
        let socket = rig.current
        let row = FeedItem(id: "record", kind: .user, text: request.text, nonce: nonce)
        socket.onWrite = { [weak socket] command in
            if command.type == "feed.before" {
                socket?.emit(HostMessage(type: "feed.page", id: command.id, gen: command.gen,
                                         items: [row, row], hasMore: false, nonce: command.nonce))
            }
        }
        await chat.loadOlder()
        XCTAssertEqual(chat.items.map(\.id), [row.id, "recent"])
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        XCTAssertEqual(chat.items.first?.recorded, true)
        XCTAssertEqual(chat.recovery(nonce), .draftOnly)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertEqual(socket.sent("send").count, 1)
        XCTAssertEqual(chat.saved?.items.first, row)
    }

    @MainActor func testLegacyLaunchJournalIsRecoveredBeforeFeedReconciliation() throws {
        let rig = Rig()
        let now = rig.clock.now.linkMilliseconds
        let launch = OutgoingItem(id: rig.id, text: "旧版本的第一条", mode: .submit, madeAt: now,
                                  attemptedAt: now, deliveredAt: now, delivery: .delivered, isLaunch: true, agent: .codex)
        let row = FeedItem(id: "record", kind: .user, text: launch.text, nonce: launch.nonce)
        rig.disk.record = PhoneRecord(address: rig.address, focus: rig.id, outbox: [launch])
        let feed = SavedFeed(gen: "g1", cursor: "c1", items: [row], hasMore: false, turn: .idle)
        rig.disk.snapshot = InboxCache(address: rig.address, sessions: [rig.card()], feeds: [rig.id: feed])
        let store = rig.make()
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [launch.nonce])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: launch.nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(store.conversation(rig.id).draft, launch.text)
        XCTAssertEqual(store.conversation(rig.id).items, [row])
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testDuplicateTextAnswerKeepsLaterDraftAndDiskFailureCannotSend() throws {
        let rig = Rig()
        let store = try rig.online()
        let card = question(rig)
        let prompt = try XCTUnwrap(card.prompt)
        rig.current.inbox([card])
        let chat = store.conversation(rig.id)
        chat.draft = "第一份"
        rig.disk.failWrites = true
        let failed = store.answer(prompt, in: rig.id, with: .text(chat.draft))
        XCTAssertEqual(failed.state, .rejected(LinkIssue.storage.localizedDescription))
        XCTAssertEqual(chat.draft, "第一份")
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        rig.disk.failWrites = false
        let submitted = store.answer(prompt, in: rig.id, with: .text(chat.draft))
        let request = try XCTUnwrap(rig.current.sent("answer").first)
        XCTAssertTrue(chat.draft.isEmpty)
        let later = store.answer(prompt, in: rig.id, with: .text("另一份"))
        guard case .rejected = later.state else { return XCTFail("Repeated answer accepted") }
        XCTAssertEqual(later.returnedText, "另一份")
        XCTAssertEqual(chat.draft, "另一份")
        rig.current.result(request)
        XCTAssertEqual(submitted.state, .done)
        XCTAssertEqual(chat.draft, "另一份")
        XCTAssertEqual(rig.current.sent("answer").count, 1)
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], chat.draft)
    }
}

// Regression sequences from the merged-interface review.
extension Core2Tests {
    @MainActor func testDraftStaysBoundThroughShellAgentAndConversationChanges() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("claude", key: "original")
        let chat = store.conversation(rig.id)
        chat.open()
        XCTAssertNil(chat.draftAgent)
        chat.draft = "核对"
        XCTAssertEqual(chat.draftAgent, .claude)
        try rig.current.recipient("shell", key: "shell")
        chat.draft += "目录"
        XCTAssertEqual(chat.draftTarget, .shell)
        XCTAssertEqual(chat.draftAgent, .claude)
        XCTAssertFalse(chat.send(.submit))
        XCTAssertFalse(chat.send(.fill))
        XCTAssertFalse(chat.adoptDraft())
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(chat.draft, "核对目录")
        store.scene(.background)
        let disk = try XCTUnwrap(rig.disk.record)
        XCTAssertEqual(disk.recipients?[rig.id]?.agent, .claude)
        XCTAssertEqual(disk.recipients?[rig.id]?.key, "original")
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(disk))
        let resumed = rig.make()
        let draft = resumed.conversation(rig.id)
        XCTAssertEqual(draft.draftTarget, .shell)
        XCTAssertEqual(draft.draftAgent, .claude)
        try rig.current.recipient("claude", key: "next")
        XCTAssertEqual(draft.draftTarget, .newConversation)
        XCTAssertEqual(draft.draftAgent, .claude)
        XCTAssertFalse(draft.send(.submit))
        XCTAssertFalse(draft.send(.fill))
        XCTAssertTrue(draft.adoptDraft())
        XCTAssertEqual(rig.disk.record?.recipients?[rig.id]?.key, "next")
        try rig.current.recipient("codex", key: "another")
        XCTAssertEqual(draft.draftTarget, .otherAgent(.claude))
        XCTAssertEqual(draft.draftAgent, .claude)
        XCTAssertFalse(draft.send(.submit))
        XCTAssertFalse(draft.send(.fill))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertTrue(draft.adoptDraft())
        XCTAssertEqual(draft.draftTarget, .same)
        XCTAssertEqual(draft.draftAgent, .codex)
        XCTAssertTrue(draft.send(.fill))
        XCTAssertNil(draft.draftAgent)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(sent.agent, .codex)
        XCTAssertEqual(sent.key, "another")
        XCTAssertEqual(sent.text, "核对目录")
        XCTAssertEqual(sent.mode, .fill)
    }

    @MainActor func testLegacyTaskAndUnboundDraftMigrateOnceWithPairingAndOutbox() throws {
        let rig = Rig()
        let json = #"""
        {"address":"100.95.2.3","drafts":{"new task":"新任务","term_a":"旧草稿"},"read":{},
         "outbox":[{"id":"term_a","nonce":"old","text":"未发","mode":"submit","madeAt":1790000000000,
                    "agent":"claude","key":"original","delivery":{"failed":{"_0":"已拒绝"}}}]}
        """#
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: Data(json.utf8))
        let store = rig.make()
        XCTAssertEqual(store.pairedAddress, rig.address)
        XCTAssertEqual(store.taskDraft, "新任务")
        XCTAssertEqual(store.drafts, [rig.id])
        XCTAssertNil(rig.disk.record?.drafts["new task"])
        XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, "old")
        let chat = store.conversation(rig.id)
        XCTAssertFalse(chat.send(.submit))
        try rig.current.recipient("shell", key: "s")
        XCTAssertEqual(chat.draftTarget, .shell)
        XCTAssertNil(chat.draftAgent)
        XCTAssertFalse(chat.adoptDraft())
        try rig.current.recipient("claude", key: "first")
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertEqual(chat.draftAgent, .claude)
        XCTAssertEqual(rig.disk.record?.recipients?[rig.id]?.key, "first")
        store.taskDraft = "编辑过的任务"
        rig.clock.advance(400)
        let restored = rig.make()
        try rig.current.recipient("claude", key: "second")
        XCTAssertEqual(restored.taskDraft, "编辑过的任务")
        XCTAssertEqual(restored.conversation(rig.id).draftTarget, .newConversation)
        XCTAssertEqual(restored.conversation(rig.id).draft, "旧草稿")
        XCTAssertEqual(restored.conversation(rig.id).items.first?.nonce, "old")
    }

    @MainActor func testForegroundProbeAndRefusedWritesCannotPredictOrClaimInput() throws {
        let rig = Rig()
        let store = try rig.online()
        let link = store.terminal(rig.id)
        link.open(cols: 48, rows: 30)
        let socket = rig.current
        socket.emit(HostMessage(type: "term.ready", id: rig.id, view: link.view))
        XCTAssertTrue(link.text("a"))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: 1, echo: true, view: link.view))
        XCTAssertTrue(link.acknowledged(1))
        XCTAssertTrue(store.accepts)
        store.scene(.background)
        rig.clock.advance(500)
        store.scene(.active)
        guard case .online = store.link else { return XCTFail("Expect the warm connection") }
        XCTAssertFalse(store.accepts)
        let changed = expectation(description: "Observable accepts changes on pong")
        _ = withObservationTracking { store.accepts } onChange: { changed.fulfill() }
        XCTAssertFalse(link.text("x"))
        XCTAssertFalse(link.key(.enter))
        XCTAssertFalse(link.paste("y"))
        XCTAssertEqual(socket.sent("term.text").count, 1)
        XCTAssertTrue(socket.sent("term.key").isEmpty)
        let ping = try XCTUnwrap(socket.sent("ping").last?.t)
        rig.clock.advance(600)
        socket.emit(HostMessage(type: "pong", t: ping))
        wait(for: [changed], timeout: 0.1)
        XCTAssertTrue(store.accepts)
        socket.acceptingWrites = false
        XCTAssertFalse(link.text("z"))
        XCTAssertFalse(link.paste("z"))
        XCTAssertFalse(link.key(.enter))
        XCTAssertEqual(link.lastSequence, 1)
        socket.acceptingWrites = true
        XCTAssertFalse(link.paste("a\nb"))
        XCTAssertFalse(link.paste(String(repeating: "a", count: 16_385)))
        XCTAssertTrue(link.paste("c"))
        XCTAssertTrue(link.key(.enter))
        XCTAssertEqual(socket.sent("term.text").compactMap(\.n), [1, 2])
        XCTAssertEqual(socket.sent("term.key").first?.n, 3)
        XCTAssertEqual(link.lastSequence, 3)
        XCTAssertFalse(link.acknowledged(2))
    }

    @MainActor func testClosedTerminalRejectsDelayedCallbacksAndDoesNotReopenOnReconnect() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("shell", key: "old")
        let link = store.terminal(rig.id)
        link.open(cols: 48, rows: 30)
        let view = link.view
        let ready = HostMessage(type: "term.ready", id: rig.id, view: view)
        rig.current.emit(ready)
        var frames = 0
        link.onFrame = { _ in frames += 1 }
        let frame = HostMessage(type: "term.frame", id: rig.id, cols: 48, rows: 30, full: true, bytes: Data(), view: view)
        rig.current.emit(frame)
        try rig.current.recipient("claude", key: "new")
        link.close()
        store.conversation(rig.id).open()
        XCTAssertEqual(rig.current.sent("term.close").map(\.view), [view])
        link.attach()
        link.receive(ready)
        rig.current.emit(frame)
        XCTAssertEqual(frames, 1)
        XCTAssertFalse(link.text("x"))
        XCTAssertFalse(link.key(.enter))
        XCTAssertFalse(link.paste("delayed", view: view))
        XCTAssertFalse(link.ready)
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("term.open").isEmpty)
        link.open(cols: 48, rows: 30)
        XCTAssertNotEqual(link.view, view)
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: link.view))
        rig.current.emit(frame)
        XCTAssertFalse(link.paste("old", view: view))
        XCTAssertFalse(link.key(.enter, view: view))
        XCTAssertFalse(link.text("old", view: view))
        XCTAssertEqual(frames, 1)
        XCTAssertTrue(link.text("new", view: link.view))
        XCTAssertEqual(rig.current.sent("term.text").map(\.text), ["new"])
    }
}

extension Core2Tests {
    @MainActor func testRefusedPairRetriesPreserveIdentityUntilChangingMac() throws {
        let rig = Rig()
        let store = try rig.online()
        let original = store.pairing
        let chat = store.conversation(rig.id)
        let socket = rig.current
        store.taskDraft = "本机的新任务"
        let pending = store.launch(.claude, like: rig.id, text: store.taskDraft)
        let nonce = try XCTUnwrap(socket.sent("launch").first?.nonce)
        socket.closed?(403)
        rig.clock.advance(1500)
        rig.current.closed?(403)
        chat.draft = "排队"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "旧 Mac 草稿"
        store.taskDraft = "下一个任务"
        rig.clock.advance(400)
        let saved = try XCTUnwrap(rig.disk.record)
        XCTAssertEqual(saved.outbox.map(\.text), ["排队"])
        for _ in 0..<5 {
            guard case .refused = store.link else { return XCTFail("Expected 403") }
            rig.clock.advance(4000)
            try store.pair(rig.address)
            rig.current.closed?(403)
            rig.clock.advance(1500)
            rig.current.closed?(403)
            XCTAssertEqual(store.pairing, original)
            XCTAssertEqual(store.taskDraft, "下一个任务")
            XCTAssertEqual(chat.draft, "旧 Mac 草稿")
            XCTAssertEqual(rig.disk.record?.drafts, saved.drafts)
            XCTAssertEqual(rig.disk.record?.outbox, saved.outbox)
            XCTAssertEqual(rig.disk.record?.launches?[nonce]?.text, "本机的新任务")
            XCTAssertEqual(pending.state, .sending)
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
        }
        try store.pair("100.95.2.4")
        XCTAssertNotEqual(store.pairing, original)
        XCTAssertEqual(pending.state, .unknown)
        XCTAssertTrue(store.sessions.isEmpty)
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertNil(chat.draftAgent)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertTrue(store.taskDraft.isEmpty)
        XCTAssertTrue(store.leftovers.isEmpty)
        XCTAssertTrue(store.launchIssues.isEmpty)
        XCTAssertTrue(store.drafts.isEmpty)
        let fresh = try XCTUnwrap(rig.disk.record)
        XCTAssertEqual(fresh.address, "100.95.2.4")
        XCTAssertTrue(fresh.drafts.isEmpty)
        XCTAssertTrue(fresh.outbox.isEmpty)
        XCTAssertNil(fresh.launches)
        XCTAssertNil(fresh.taskDraft)
        socket.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "delivered", code: "not_sent"))
        rig.current.welcome()
        XCTAssertTrue(store.conversation(rig.id).draft.isEmpty)
        XCTAssertTrue(rig.current.sent("outcome").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        let second = store.pairing
        store.taskDraft = "另一个 Mac"
        store.startDemo(latency: .milliseconds(40))
        let demo = store.pairing
        XCTAssertNotEqual(demo, second)
        XCTAssertTrue(store.taskDraft.isEmpty)
        store.taskDraft = "演示"
        store.endDemo()
        XCTAssertNotEqual(store.pairing, demo)
        XCTAssertEqual(store.taskDraft, "另一个 Mac")
        let real = store.pairing
        store.forget()
        XCTAssertNotEqual(store.pairing, real)
        XCTAssertTrue(store.taskDraft.isEmpty)
        XCTAssertNil(rig.disk.record)
    }

    @MainActor func testTaskStartDuringProbeAndDurableHandoffThenAtomicRecovery() throws {
        let rig = Rig()
        let store = try rig.online()
        store.taskDraft = "新任务"
        store.scene(.background)
        rig.clock.advance(500)
        store.scene(.active)
        let refused = store.launch(.claude, like: rig.id, text: store.taskDraft)
        guard case .rejected = refused.state else { return XCTFail("Launch allowed during probe") }
        XCTAssertEqual(rig.disk.record?.taskDraft, "新任务")
        XCTAssertEqual(store.taskDraft, "新任务")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        rig.current.emit(HostMessage(type: "pong", t: try XCTUnwrap(rig.current.sent("ping").last?.t)))
        rig.disk.holdWrites = true
        let before = rig.disk.saves
        let accepted = store.launch(.claude, like: rig.id, text: store.taskDraft)
        XCTAssertEqual(rig.disk.saves, before + 1)
        XCTAssertEqual(accepted.state, .sending)
        XCTAssertEqual(store.taskDraft, "")
        XCTAssertNil(rig.disk.record?.taskDraft)
        let nonce = try XCTUnwrap(rig.disk.record?.launches?.keys.first)
        XCTAssertEqual(rig.disk.record?.launches?[nonce]?.text, "新任务")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        rig.disk.holdWrites = false
        try XCTUnwrap(rig.disk.writes.first)(true)
        XCTAssertEqual(rig.current.sent("launch").map(\.nonce), [nonce])
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "gone"))
        store.taskDraft = "另一个任务"
        rig.disk.failWrites = true
        XCTAssertFalse(store.recoverLaunchIssue(nonce))
        XCTAssertEqual(store.taskDraft, "另一个任务")
        XCTAssertEqual(rig.disk.record?.launchIssues?.first?.id, nonce)
        rig.disk.failWrites = false
        XCTAssertTrue(store.recoverLaunchIssue(nonce))
        XCTAssertFalse(store.recoverLaunchIssue(nonce))
        XCTAssertTrue(store.launchIssues.isEmpty)
        XCTAssertEqual(rig.disk.record?.launchIssues, [])
        XCTAssertEqual(rig.disk.record?.taskDraft, "新任务")
        XCTAssertEqual(rig.make().taskDraft, "新任务")
        XCTAssertEqual(rig.disk.record?.otherTasks?.map(\.text), ["另一个任务"], "Two texts are never made one")
    }

    @MainActor func testNotSentAndQuoteWaitForMarkedTextAndMergeOnlyOnce() throws {
        let rig = Rig()
        let store = try rig.online()
        let pending = store.launch(.codex, like: nil, text: "第一条")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        let id = "term_new"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
        rig.current.inbox([rig.card(id)])
        let chat = store.conversation(id)
        chat.isComposing = true
        chat.draft = "xiang"
        let result = HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent")
        rig.current.emit(result)
        rig.current.emit(result)
        XCTAssertTrue(pending.notSent)
        XCTAssertEqual(chat.draft, "xiang")
        XCTAssertNil(rig.disk.record?.returned?[id])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), [nonce])
        XCTAssertEqual(chat.items.map(\.text), ["第一条"])
        XCTAssertFalse(chat.send(.fill))
        XCTAssertFalse(chat.send(.submit))
        chat.returnText("引用")
        chat.draft = "想继续"
        chat.isComposing = false
        chat.isComposing = false
        XCTAssertEqual(chat.draft, "引用\n想继续")
        XCTAssertEqual(chat.recovery(nonce), .retry)
        XCTAssertEqual(rig.disk.record?.drafts[id], chat.draft)
        XCTAssertNil(rig.disk.record?.returned?[id])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        chat.isComposing = true
        chat.returnText("重新打开")
        let restored = rig.make()
        XCTAssertEqual(restored.conversation(id).draft, "重新打开\n引用\n想继续")
        XCTAssertEqual(restored.conversation(id).items.map(\.nonce), [nonce])
        XCTAssertEqual(restored.conversation(id).items.map(\.text), ["第一条"])
        XCTAssertEqual(rig.make().conversation(id).draft, restored.conversation(id).draft)
    }

    @MainActor func testGoneAndShellLeftoversWaitForNormalInboxAndMoveWithoutSending() throws {
        let rig = Rig()
        var store = try rig.online()
        try rig.current.recipient("claude", key: "first")
        store.scene(.background)
        let chat = store.conversation(rig.id)
        chat.draft = "排队的消息"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "仍在写"
        rig.clock.advance(400)
        store = rig.make()
        XCTAssertTrue(store.leftovers.isEmpty)
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertTrue(store.leftovers.isEmpty)
        rig.current.inbox([])
        let message = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(message.agent, .claude)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: message.nonce, status: "rejected", code: "gone"))
        let entry = try XCTUnwrap(store.leftovers.first)
        XCTAssertEqual(entry.id, rig.id)
        XCTAssertEqual(entry.agent, .claude)
        XCTAssertEqual(entry.title, "A")
        XCTAssertEqual(entry.texts, ["排队的消息", "仍在写"])
        let target = rig.card("term_target")
        var shell = rig.card("term_shell")
        shell.agent = .shell
        shell.state = .shell
        rig.current.inbox([target, shell])
        XCTAssertFalse(store.moveLeftover(rig.id, to: shell.id))
        let destination = store.conversation(target.id)
        destination.draft = "新草稿"
        rig.disk.failWrites = true
        XCTAssertFalse(store.moveLeftover(rig.id, to: target.id))
        XCTAssertEqual(store.leftovers, [entry])
        XCTAssertEqual(destination.draft, "新草稿")
        rig.disk.failWrites = false
        XCTAssertTrue(store.moveLeftover(rig.id, to: target.id))
        XCTAssertEqual(destination.draft, "新草稿\n排队的消息\n仍在写")
        XCTAssertEqual(destination.draftTarget, .same)
        XCTAssertTrue(store.leftovers.isEmpty)
        XCTAssertTrue(store.conversation(rig.id).draft.isEmpty)
        XCTAssertTrue(store.conversation(rig.id).items.isEmpty)
        XCTAssertEqual(rig.disk.record?.outbox, [])
        XCTAssertNil(rig.disk.record?.drafts[rig.id])
        XCTAssertEqual(rig.disk.record?.drafts[target.id], destination.draft)
        XCTAssertEqual(rig.current.sent("send").count, 1)
        let launch = store.launch(.claude, like: nil, text: "只创建了终端")
        let nonce = try XCTUnwrap(rig.current.sent("launch").last?.nonce)
        rig.current.emit(HostMessage(type: "result", id: shell.id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertTrue(launch.notSent)
        XCTAssertEqual(store.leftovers.first?.texts, ["只创建了终端"])
        XCTAssertEqual(store.leftovers.first?.agent, .claude)
        XCTAssertTrue(store.discardLeftover(shell.id))
        XCTAssertTrue(store.leftovers.isEmpty)
        XCTAssertNil(rig.disk.record?.drafts[shell.id])
        XCTAssertFalse(store.conversation(shell.id).send(.submit))
    }
}

extension Core2Tests {
    @MainActor func testFolderPathIsOptionalBoundedAndDisambiguatesFullDemo() throws {
        let rig = Rig()
        let original = rig.card()
        var fields = try encodedFields(original)
        let long = String(repeating: "文", count: 201)
        for (raw, expected): (Any?, String?) in [(nil, nil), (false, nil), (NSNull(), nil),
                                                 ("~/a/Atlas", "~/a/Atlas"), (long, String(long.prefix(200)))] {
            fields["path"] = raw
            let data = try JSONSerialization.data(withJSONObject: fields)
            let card = try JSONDecoder().decode(SessionCard.self, from: data)
            XCTAssertEqual(card.path, expected)
            XCTAssertEqual(try encodedFields(card)["path"] as? String, expected)
            XCTAssertEqual(card.id, original.id)
        }
        let store = rig.make()
        store.startDemo(latency: .milliseconds(40), state: .full)
        rig.clock.advance(40)
        let work = try XCTUnwrap(store.sessions.first { $0.id == "term_work" })
        let other = try XCTUnwrap(store.sessions.first { $0.id == "term_slow" })
        XCTAssertEqual(work.folder, other.folder)
        XCTAssertNotEqual(try XCTUnwrap(work.path), try XCTUnwrap(other.path))
        for card in [work, other] {
            XCTAssertEqual((try XCTUnwrap(card.path) as NSString).lastPathComponent, card.folder)
        }
    }

    @MainActor func testStopCarriesDisplayedTurnAndRefusesAReplacementOrIdleMain() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = rig.card(at: 1790000000000)
        card.turn = .working
        card.state = .working
        rig.current.inbox([card])
        let first = store.stop(card)
        let request = try XCTUnwrap(rig.current.sent("stop").first)
        let object = try encodedFields(request)
        XCTAssertEqual(object["turnAt"] as? Int64, card.stateAt)
        let previous = card
        card.stateAt += 600
        rig.current.inbox([card])
        rig.current.emit(HostMessage(type: "result", id: card.id, nonce: request.nonce, status: "rejected",
                                     code: "not_running", message: "上一轮已结束"))
        XCTAssertEqual(first.state, .rejected("上一轮已结束"))
        guard case .rejected = store.stop(previous).state else { return XCTFail("Would stop a newer turn") }
        card.turn = .idle
        card.crew = CrewCounts(running: 2, waiting: 1, done: 0, failed: 0)
        rig.current.inbox([card])
        guard case .rejected = store.stop(card).state else { return XCTFail("Would stop idle main") }
        XCTAssertEqual(rig.current.sent("stop").count, 1)
    }

    @MainActor func testWithdrawAndTextAnswerHaveNoEmptyJournalBetweenOwners() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        store.scene(.background)
        chat.draft = "排队"
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        chat.draft = "继续"
        let writes = rig.disk.saves
        XCTAssertTrue(chat.withdraw(nonce, toDraft: true))
        XCTAssertEqual(rig.disk.withdrawals, 1)
        XCTAssertEqual(rig.disk.saves, writes)
        XCTAssertEqual(rig.disk.record?.outbox, [])
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], "排队\n继续")
        XCTAssertFalse(chat.withdraw(nonce, toDraft: true))
        let resumed = rig.make()
        let card = question(rig)
        rig.current.inbox([card])
        let editor = resumed.conversation(rig.id)
        XCTAssertEqual(editor.draft, "排队\n继续")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        let before = rig.disk.saves
        rig.disk.holdWrites = true
        let pending = resumed.answer(try XCTUnwrap(card.prompt), in: rig.id, with: .text(editor.draft))
        XCTAssertEqual(rig.disk.saves, before + 1)
        XCTAssertEqual(rig.disk.record?.answers?.values.first?.text, "排队\n继续")
        XCTAssertNil(rig.disk.record?.drafts[rig.id])
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        rig.disk.holdWrites = false
        try XCTUnwrap(rig.disk.writes.first)(true)
        let answer = try XCTUnwrap(rig.current.sent("answer").first)
        editor.isComposing = true
        editor.draft = "pin"
        try rig.current.recipient("claude", key: "new")
        rig.current.result(answer, "rejected")
        XCTAssertEqual(pending.returnedText, "排队\n继续")
        XCTAssertEqual(editor.draft, "pin")
        XCTAssertNil(rig.disk.record?.answers?[try XCTUnwrap(answer.nonce)])
        XCTAssertNil(rig.disk.record?.returned?[rig.id])
        let item = try XCTUnwrap(rig.disk.record?.outbox.first)
        XCTAssertEqual(item.text, pending.returnedText)
        XCTAssertEqual(item.nonce, answer.nonce)
        XCTAssertEqual(item.agent, card.agent)
        XCTAssertEqual(item.key, card.key)
        XCTAssertEqual(item.recipient.request, card.prompt?.id)
        editor.draft = "拼"
        editor.isComposing = false
        XCTAssertEqual(editor.draft, "拼")
        XCTAssertEqual(editor.recovery(item.nonce), .draftOnly)
        XCTAssertTrue(editor.putBack(item.nonce))
        XCTAssertEqual(editor.draft, "排队\n继续\n拼")
        XCTAssertEqual(editor.draftTarget, .otherAgent(.codex))
        XCTAssertFalse(editor.send(.submit))
    }

    @MainActor func testFailedWithdrawToDraftPreservesBothRowsAndCancelsDelayedWrite() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "原消息"
        rig.disk.holdWrites = true
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        chat.draft = "新草稿"
        rig.disk.failWrites = true
        XCTAssertFalse(chat.withdraw(nonce, toDraft: true))
        for callback in rig.disk.writes { callback(true) }
        XCTAssertEqual(chat.draft, "新草稿")
        XCTAssertEqual(chat.items.first?.text, "原消息")
        guard case .failed = chat.items.first?.delivery else { return XCTFail("Missing failure") }
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertNotNil(store.storageIssue)
    }

    @MainActor func testFailedWithdrawalIsStillPausedAfterBackgroundAndRestart() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        rig.current.closed?(nil)
        chat.draft = "queued"
        rig.disk.holdWrites = true
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(rig.disk.record?.outbox.first?.nonce)
        rig.disk.failWrites = true
        XCTAssertFalse(chat.withdraw(nonce, toDraft: true))
        try XCTUnwrap(rig.disk.writes.first)(true)
        XCTAssertNotNil(store.storageIssue)
        rig.disk.holdWrites = false
        rig.disk.failWrites = false
        store.scene(.background)
        XCTAssertNil(store.storageIssue)
        let cold = rig.make()
        rig.current.welcome()
        rig.current.inbox([rig.card()])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        let row = try XCTUnwrap(cold.conversation(rig.id).items.first { $0.nonce == nonce })
        XCTAssertEqual(row.text, "queued")
        guard case .failed = row.delivery else { return XCTFail("Withdrawal was forgotten") }
    }

    @MainActor func testFailedDraftAndAttachmentSaveRetryOnReturnAndOnChange() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        rig.disk.failWrites = true
        chat.draft = "first"
        rig.clock.advance(400)
        XCTAssertNotNil(store.storageIssue)
        store.scene(.background)
        rig.disk.failWrites = false
        store.scene(.active)
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], "first")
        XCTAssertNil(store.storageIssue)
        rig.disk.failWrites = true
        let file = Attachment(id: UUID().uuidString, name: "a.jpg", kind: "image/jpeg", size: 1, at: rig.clock.now.linkMilliseconds)
        let copy = try FileDesk.draft(file.name)
        try Data([1]).write(to: copy)
        XCTAssertTrue(store.attach(file, from: copy, to: rig.id))
        XCTAssertNotNil(store.storageIssue)
        rig.disk.failWrites = false
        chat.draft += " edit"
        rig.clock.advance(400)
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], chat.draft)
        XCTAssertEqual(rig.disk.record?.attached?[rig.id], [file])
        XCTAssertNil(store.storageIssue)
        let saves = rig.disk.saves
        store.scene(.background)
        XCTAssertEqual(rig.disk.saves, saves)
    }

    @MainActor func testFollowingLiveOutputBatchesMarksUntilAnActionOrBackground() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        rig.current.answerPings()
        app.router.open(rig.id)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i1", kind: .assistant)])
        let saves = rig.disk.saves
        var card = rig.card()
        for n in 1...120 {
            card.lastItem = "row-\(n)"
            rig.current.inbox([card])
            app.router.markVisible()
            XCTAssertFalse(store.isUnread(card))
            rig.clock.advance(500)
        }
        XCTAssertEqual(rig.disk.saves - saves, 3)
        var other = rig.card("term_b")
        rig.current.inbox([card, other])
        XCTAssertEqual(rig.disk.record?.read[other.id], other.lastItem)
        other.lastItem = "other"
        rig.current.inbox([card, other])
        app.router.read(other.id)
        XCTAssertEqual(rig.disk.record?.read[other.id], other.lastItem)
        card.lastItem = "end"
        rig.current.inbox([card, other])
        app.router.markVisible()
        let before = rig.disk.saves
        store.scene(.background)
        XCTAssertEqual(rig.disk.saves, before + 1)
        XCTAssertEqual(rig.disk.record?.read[card.id], "end")
        rig.clock.advance(20_000)
        XCTAssertEqual(rig.disk.saves, before + 1)
    }

    @MainActor func testCacheWritesInABusyMinute() throws {
        let rig = Rig(), store = try rig.online()
        var cards = (0..<12).map { rig.card("term_\($0)", at: Int64($0)) }
        rig.current.inbox(cards)
        rig.current.answerPings()
        let text = String(repeating: "x", count: 5_120)
        let rows = (0..<80).map { FeedItem(id: "i\($0)", kind: .assistant, text: text) }
        for card in cards {
            store.conversation(card.id).open()
            rig.current.snapshot(card.id, items: rows)
        }
        var writes = 0, bytes = 0
        var encoder = InboxEncoder()
        rig.disk.cached = { snapshot in
            writes += 1
            do { bytes += try encoder.encode(snapshot).count } catch { XCTFail("\(error)") }
        }
        let saves = rig.disk.saves
        for time in stride(from: 0, to: 60_000, by: 260) {
            cards[0].activity = "task \(time)"
            rig.current.inbox(cards)
            rig.clock.advance(min(260, 60_000 - time))
        }
        store.scene(.background)
        print("Cache minute: \(writes) writes, \(bytes) bytes")
        XCTAssertLessThanOrEqual(writes, 4)
        XCTAssertGreaterThan(bytes, 4_900_000)
        XCTAssertLessThan(bytes, 66_000_000)
        XCTAssertEqual(encoder.encodedTails, 12)
        XCTAssertEqual(rig.disk.saves, saves)
        XCTAssertEqual(rig.disk.snapshot?.sessions, cards)
        XCTAssertEqual(rig.disk.snapshot?.feeds.count, 12)
        XCTAssertTrue(rig.disk.snapshot?.feeds.values.allSatisfy { $0.items == rows } == true)
    }

    @MainActor func testStalledCacheKeepsOnlyTheLatestWithoutHoldingUpBackground() async throws {
        let rig = Rig(), directory = URL.temporaryDirectory.appending(path: UUID().uuidString)
        let writing = expectation(description: "Writing the first snapshot")
        let resume = DispatchSemaphore(value: 0)
        var writes = 0
        let disk = ProtectedDisk(directory: directory, writingCache: { _ in
            XCTAssertFalse(Thread.isMainThread)
            writes += 1
            if writes == 1 {
                writing.fulfill()
                XCTAssertEqual(resume.wait(timeout: .now() + 3), .success, "Leaving the app waited for the cache")
            }
        })
        let store = rig.make(disk: disk)
        try store.pair(rig.address)
        for _ in 0..<100 where store.isRestoring { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertFalse(store.isRestoring)
        let socket = try XCTUnwrap(rig.sockets.last)
        socket.answerPings()
        socket.inbox([rig.card()])
        rig.clock.advance(260)
        await fulfillment(of: [writing], timeout: 2)
        var card = rig.card()
        for n in 1...120 {
            card.activity = "task \(n)"
            socket.inbox([card])
            rig.clock.advance(260)
        }
        store.conversation(rig.id).draft = "save this too"
        store.scene(.background)
        resume.signal()
        disk.flush()
        XCTAssertEqual(writes, 2)
        let latest = try JSONDecoder().decode(InboxCache.self, from: Data(contentsOf: directory.appending(path: "inbox")))
        XCTAssertEqual(latest.sessions, [card])
        let journal = try JSONDecoder().decode(PhoneRecord.self, from: Data(contentsOf: directory.appending(path: "phone")))
        XCTAssertEqual(journal.drafts[rig.id], "save this too")
        disk.cache(latest)
        disk.cache(latest)
        store.forget()
        disk.flush()
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.path))
    }

    @MainActor func testCacheReusesOnlyUnchangedTails() throws {
        let rig = Rig(), id = "term_\"a\\b"
        let row = FeedItem(id: "i1", kind: .assistant, text: "original")
        let feed = SavedFeed(gen: "g", cursor: "c", items: [row], hasMore: false, turn: .idle)
        var cache = InboxCache(address: rig.address, sessions: [rig.card(id), rig.card("b")], feeds: [id: feed, "b": feed])
        var encoder = InboxEncoder()
        func check(_ count: Int) throws {
            cache.trim()
            let bytes = try encoder.encode(cache)
            XCTAssertEqual(encoder.encodedTails, count)
            XCTAssertEqual(try JSONSerialization.jsonObject(with: bytes) as? NSDictionary,
                           try JSONSerialization.jsonObject(with: JSONEncoder().encode(cache)) as? NSDictionary)
            XCTAssertEqual(try JSONDecoder().decode(InboxCache.self, from: bytes).feeds[id]?.items, cache.feeds[id]?.items)
        }
        try check(2)
        cache.sessions[0].title = "changed"
        cache.feeds[id]?.cursor = "next"
        cache.feeds[id]?.turn = .working
        try check(2)
        cache.feeds[id]?.items[0].text = "replacement"
        try check(3)
        cache.sessions[0].key = "another"
        try check(3)
        XCTAssertNil(cache.feeds[id])
    }

    @MainActor func testReadAndTypingWriteBoundsAndClosedConversationLimit() throws {
        let rig = Rig()
        let store = try rig.online()
        var cards = (0..<60).map { rig.card("term_\($0)") }
        rig.current.inbox(cards)
        let writes = rig.disk.saves
        let first = cards[0].id
        for i in 0..<100 {
            cards[1].activity = "任务 \(i)"
            rig.current.inbox(cards)
            store.markRead(first)
        }
        XCTAssertEqual(rig.disk.saves, writes)
        let chat = store.conversation(first)
        for _ in 0..<100 { chat.draft += "字" }
        rig.clock.advance(399)
        XCTAssertEqual(rig.disk.saves, writes)
        rig.clock.advance(1)
        XCTAssertEqual(rig.disk.saves, writes + 1)
        XCTAssertEqual(rig.disk.record?.drafts[first], chat.draft)
        chat.draft += "尾"
        store.scene(.background)
        XCTAssertEqual(rig.disk.record?.drafts[first], chat.draft)
        XCTAssertEqual(rig.disk.saves, writes + 2)
        rig.clock.advance(400)
        XCTAssertEqual(rig.disk.saves, writes + 2)
        store.scene(.active)
        rig.current.emit(HostMessage(type: "pong", t: try XCTUnwrap(rig.current.sent("ping").last?.t)))
        let batch = (0..<1_000).map { FeedItem(id: "i\($0)", kind: .tool, label: "检查") }
        for card in cards {
            let open = store.conversation(card.id)
            open.open()
            rig.current.snapshot(card.id, items: batch)
            XCTAssertEqual(open.items.count, 1_000)
            open.close()
            XCTAssertEqual(open.items.count, 200)
            XCTAssertTrue(open.hasMore)
        }
        chat.open()
        XCTAssertEqual(chat.items.first?.id, "i800")
        XCTAssertEqual(chat.items.last?.id, "i999")
        XCTAssertEqual(chat.draft, String(repeating: "字", count: 100) + "尾")
        rig.current.snapshot(first, items: batch)
        store.conversation(cards[1].id).open()
        XCTAssertEqual(chat.items.count, 200)
    }

    func testExtremeWireDatesAndCountersCannotOverflowReaderArithmetic() throws {
        let json = #"""
        {"type":"inbox","usage":[{"label":"x","active":true,"week":1e300,"fiveHour":-1,"stale":false}],
         "sessions":[{"id":"a","title":"A","agent":"codex","folder":"api","state":"working",
          "stateAt":-9223372036854775808,"lastAt":9223372036854775807,"feed":"ready",
          "crew":{"running":9223372036854775807,"waiting":1,"done":0,"failed":0}}],
         "items":[{"id":"i","at":-9223372036854775808,"kind":"edit","files":[
          {"path":"a","op":"update","add":9223372036854775807,"del":-9223372036854775808},
          {"path":"b","op":"create","add":1,"del":1}]}],
         "workers":[{"id":"w","name":"W","backend":"codex","state":"running","task":"a",
                     "startedAt":-9223372036854775808,"roundAt":9223372036854775807,"round":1,
                     "tokens":9223372036854775807,"tools":-1}],
         "log":[{"at":-9223372036854775808,"kind":"tool","text":"a"}],
         "report":{"summary":"a","files":[],"checks":1,"failedChecks":-9223372036854775808}}
        """#
        let event = try XCTUnwrap(HostMessage.decode(json))
        let card = try XCTUnwrap(event.sessions?.first)
        XCTAssertEqual(card.stateAt, 0)
        XCTAssertEqual(card.lastAt, 0)
        XCTAssertNil(card.crew)
        XCTAssertNil(event.usage?.first?.week)
        XCTAssertNil(event.usage?.first?.fiveHour)
        let item = try XCTUnwrap(event.items?.first)
        XCTAssertEqual(item.at, 0)
        let files = try XCTUnwrap(item.files)
        XCTAssertEqual(files.first?.add, 1_000_000_000)
        XCTAssertEqual(files.first?.del, 0)
        XCTAssertEqual(files.last?.add, 1)
        XCTAssertEqual(event.workers?.first?.startedAt, 0)
        XCTAssertEqual(event.workers?.first?.roundAt, 0)
        XCTAssertEqual(event.workers?.first?.tokens, 1_000_000_000)
        XCTAssertEqual(event.workers?.first?.tools, 0)
        XCTAssertEqual(event.log?.first?.at, 0)
        XCTAssertEqual(event.report?.failedChecks, 0)
    }
}

extension Core2Tests {
    @MainActor func testOldJournalCannotReplayShellOrUnboundWrites() throws {
        let rig = Rig()
        let now = rig.clock.now.linkMilliseconds
        let queued = OutgoingItem(id: rig.id, text: "旧版本未发", mode: .submit, madeAt: now, agent: .shell)
        let attempted = OutgoingItem(id: rig.id, text: "旧版本未确认", mode: .fill, madeAt: now,
                                     attemptedAt: now, delivery: .sending)
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [queued, attempted])
        let store = rig.make()
        try rig.current.recipient("shell", key: "shell")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [attempted.nonce])
        XCTAssertEqual(store.leftovers.first?.texts, [queued.text, attempted.text])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), [queued.nonce, attempted.nonce])
        let chat = store.conversation(rig.id)
        guard case .failed = chat.items.first?.delivery else { return XCTFail("Unbound row disappeared") }
        XCTAssertEqual(chat.items.last?.delivery, .unknown)
        XCTAssertFalse(chat.retry(queued.nonce))
    }

    @MainActor func testDraftOwnerSurvivesEmptyMarkedRangeAndAnswerRechecksAgent() throws {
        let rig = Rig()
        let store = try rig.online()
        try rig.current.recipient("claude", key: "old")
        let chat = store.conversation(rig.id)
        chat.isComposing = true
        try rig.current.recipient("codex", key: "before-first-character")
        chat.draft = "开始"
        chat.isComposing = false
        XCTAssertEqual(chat.draftTarget, .otherAgent(.claude))
        XCTAssertFalse(chat.send(.fill))
        chat.draft = ""
        try rig.current.recipient("claude", key: "old")
        chat.draft = "原文"
        chat.isComposing = true
        chat.draft = ""
        let next = question(rig)
        rig.current.inbox([next])
        chat.draft = "原文补充"
        chat.isComposing = false
        XCTAssertEqual(chat.draftTarget, .otherAgent(.claude))
        XCTAssertFalse(chat.send(.submit))
        XCTAssertTrue(chat.adoptDraft())
        rig.disk.holdWrites = true
        let pending = store.answer(try XCTUnwrap(next.prompt), in: rig.id, with: .text(chat.draft))
        var replacement = next
        replacement.agent = .agy
        rig.current.inbox([replacement])
        rig.disk.holdWrites = false
        try XCTUnwrap(rig.disk.writes.first)(true)
        guard case .rejected = pending.state else { return XCTFail("Answered replacement") }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertEqual(chat.draftTarget, .otherAgent(.codex))
        XCTAssertEqual(chat.draft, "原文补充")
    }

    @MainActor func testClosedTailRestoresUnresolvedRowsAndPagingAnchor() throws {
        let rig = Rig()
        let now = rig.clock.now.linkMilliseconds
        let rows = (0..<205).map {
            OutgoingItem(id: rig.id, text: "未发\($0)", mode: .submit, madeAt: now, delivery: .failed("失败"), agent: .codex)
        }
        rig.disk.record = PhoneRecord(address: rig.address, outbox: rows)
        let store = rig.make()
        rig.current.inbox([rig.card()])
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: [FeedItem(id: "anchor", kind: .assistant, text: "最近")], more: true)
        chat.close()
        XCTAssertEqual(chat.items.count, 200)
        XCTAssertEqual(chat.items.first?.id, "anchor")
        chat.open()
        XCTAssertTrue(chat.hasMore)
        XCTAssertEqual(chat.items.compactMap(\.nonce), rows.map(\.nonce))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testLaunchResultBeforeFirstCardDoesNotProveSessionGone() throws {
        let rig = Rig()
        let store = try rig.online()
        _ = store.launch(.claude, like: nil, text: "待确认")
        let nonce = try XCTUnwrap(rig.current.sent("launch").last?.nonce)
        rig.current.emit(HostMessage(type: "result", id: "new", nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(store.conversation("new").draft, "待确认")
        XCTAssertTrue(store.leftovers.isEmpty)
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertTrue(store.leftovers.isEmpty)
        rig.current.inbox([])
        XCTAssertEqual(store.leftovers.map(\.id), ["new"])
    }
}

extension Core2Tests {
    @MainActor func testLaunchRefusedBetweenJournalAndSocketKeepsBothTaskDrafts() throws {
        for background in [true, false] {
            let rig = Rig()
            let store = try rig.online()
            store.taskDraft = "第一条"
            rig.disk.holdWrites = true
            let pending = store.launch(.claude, like: nil, text: store.taskDraft)
            XCTAssertTrue(store.taskDraft.isEmpty)
            let completion = try XCTUnwrap(rig.disk.writes.first)
            rig.disk.holdWrites = false
            store.taskDraft = "另一条"
            if background { store.scene(.background) }
            else { rig.current.acceptingWrites = false }
            completion(true)
            guard case .rejected = pending.state else { return XCTFail("Refused launch left pending") }
            XCTAssertEqual(store.taskDraft, "另一条")
            XCTAssertEqual(store.otherTasks.map(\.text), ["第一条"])
            XCTAssertEqual(rig.disk.record?.otherTasks, store.otherTasks)
            XCTAssertEqual(rig.disk.record?.taskDraft, store.taskDraft)
            XCTAssertEqual(rig.disk.record?.launches?.count, 0)
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
        }
    }
}

extension Core2Tests {
    @MainActor func testProvisionalDraftAndStopFollowExactlyOneReportedConversation() throws {
        let rig = Rig()
        let store = try rig.online()
        var first = rig.card(at: 1_790_000_000_000)
        first.key = "provisional"
        first.turn = .working
        first.state = .working
        rig.current.inbox([first])
        let chat = store.conversation(first.id)
        chat.draft = "开始时写下"
        var fields = try encodedFields(first)
        fields["key"] = "first"
        for invalid in [false, NSNull(), ""] as [Any] {
            fields["was"] = invalid
            let bytes = try JSONSerialization.data(withJSONObject: fields)
            XCTAssertNil(try JSONDecoder().decode(SessionCard.self, from: bytes).was)
        }
        fields["was"] = "provisional"
        let bytes = try JSONSerialization.data(withJSONObject: fields)
        let current = try JSONDecoder().decode(SessionCard.self, from: bytes)
        XCTAssertEqual(current.was, first.key)
        XCTAssertEqual(try encodedFields(current)["was"] as? String, first.key)
        rig.current.inbox([current])
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertEqual(rig.disk.record?.recipients?[first.id]?.key, current.key)
        XCTAssertEqual(store.stop(first).state, .sending)
        XCTAssertEqual(rig.current.sent("stop").first?.turnAt, first.stateAt)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.current.sent("send").first?.key, current.key)
        chat.draft = "接着写"
        var next = current
        next.key = "third"
        next.was = nil
        rig.current.inbox([next])
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.fill))
        guard case .rejected = store.stop(first).state else { return XCTFail("Stop crossed a later binding") }
        XCTAssertEqual(rig.current.sent("stop").count, 1)
    }

    @MainActor func testProvisionalBindingNeverCrossesAnIDOrAgentAndSurvivesRestart() throws {
        let rig = Rig()
        let store = try rig.online()
        var first = rig.card()
        first.key = "temp-a"
        rig.current.inbox([first])
        let chat = store.conversation(rig.id)
        chat.draft = "留给原会话"
        var other = rig.card("term_b")
        other.key = "b"
        other.was = first.key
        var replacement = first
        replacement.key = "a"
        replacement.was = "temp-b"
        rig.current.inbox([replacement, other])
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.submit))
        replacement.agent = .claude
        replacement.was = first.key
        rig.current.inbox([replacement])
        XCTAssertEqual(chat.draftTarget, .otherAgent(.codex))
        XCTAssertFalse(chat.send(.fill))
        replacement.agent = first.agent
        rig.current.inbox([replacement])
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertEqual(rig.disk.record?.recipients?[rig.id]?.key, "a")
        let restored = rig.make()
        replacement.key = "third"
        replacement.was = nil
        rig.current.inbox([replacement])
        XCTAssertEqual(restored.conversation(rig.id).draftTarget, .newConversation)
        XCTAssertEqual(restored.conversation(rig.id).draft, "留给原会话")
    }

    @MainActor func testQueuedAndFailedSendsFollowProvisionalKeyWithoutRewritingReplay() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = rig.card()
        card.key = "temp"
        rig.current.inbox([card])
        let chat = store.conversation(rig.id)
        chat.draft = "已写入"
        XCTAssertTrue(chat.send(.submit))
        let attempted = try XCTUnwrap(rig.current.sent("send").first)
        chat.draft = "排队"
        XCTAssertTrue(chat.send(.submit))
        let queued = try XCTUnwrap(chat.items.last?.nonce)
        card.was = card.key
        card.key = "permanent"
        rig.current.inbox([card])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.key), ["permanent", "permanent"])
        rig.current.closed?(nil)
        rig.current.inbox([card])
        XCTAssertEqual(rig.current.sent("send"), [attempted])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: attempted.nonce, status: "rejected", code: "changed"))
        XCTAssertEqual(chat.recovery(try XCTUnwrap(attempted.nonce)), .retry)
        let second = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(second.nonce, queued)
        XCTAssertEqual(second.key, "permanent")
        rig.current.result(second)
        XCTAssertTrue(chat.retry(try XCTUnwrap(attempted.nonce)))
        let retried = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertNotEqual(retried.nonce, attempted.nonce)
        XCTAssertEqual(retried.key, "permanent")
    }

    @MainActor func testProvisionalRecoveryWhenKeyArrivesAfterRejectionOrDuringDiskWrite() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = rig.card()
        card.key = "temp"
        rig.current.inbox([card])
        let chat = store.conversation(rig.id)
        chat.draft = "原文"
        XCTAssertTrue(chat.send(.fill))
        let first = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(first.nonce)
        rig.current.result(first, "rejected")
        rig.disk.holdWrites = true
        chat.draft = "等磁盘"
        XCTAssertTrue(chat.send(.submit))
        let completion = try XCTUnwrap(rig.disk.writes.first)
        card.was = card.key
        card.key = "final"
        rig.current.inbox([card])
        XCTAssertEqual(chat.recovery(nonce), .retry)
        XCTAssertEqual(rig.disk.record?.outbox.first?.key, "final")
        XCTAssertEqual(rig.current.sent("send").count, 1)
        rig.disk.holdWrites = false
        completion(true)
        XCTAssertEqual(rig.current.sent("send").map(\.key), ["temp", "final"])
        card.key = "unrelated"
        card.was = nil
        rig.current.inbox([card])
        XCTAssertEqual(chat.recovery(nonce), .retarget)
        XCTAssertFalse(chat.retry(nonce))
    }
}

// Second interface review. Keep the destination the user actually chose.
extension Core2Tests {
    @MainActor func testLaunchChecksTheDisplayedPathBeforeJournaling() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = rig.card()
        card.folder = "api"
        card.path = "~/B/api"
        rig.current.inbox([card])
        store.taskDraft = "ORIG"
        for displayed in ["~/A/api", nil] {
            let pending = store.launch(.codex, like: card.id, path: displayed, text: store.taskDraft)
            guard case .rejected = pending.state else { return XCTFail("Accepted stale folder") }
            XCTAssertEqual(pending.code, "changed")
            XCTAssertEqual(store.taskDraft, "ORIG")
            XCTAssertTrue(store.launchIssues.isEmpty)
            XCTAssertTrue(rig.disk.record?.launches?.isEmpty ?? true)
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
        }
        let accepted = store.launch(.codex, like: card.id, path: card.path, text: store.taskDraft)
        XCTAssertNil(accepted.code)
        XCTAssertEqual(accepted.state, .sending)
        XCTAssertEqual(rig.current.sent("launch").first?.path, "~/B/api")
    }

    @MainActor func testLaunchRejectsReferenceChangesDuringJournalWrite() throws {
        for change in ["folder", "key", "agent", "gone", "lostPath", "lostKey"] {
            let rig = Rig()
            let store = try rig.online()
            var reference = rig.card()
            reference.folder = "api"
            reference.path = "~/A/api"
            reference.key = "original"
            rig.current.inbox([reference])
            store.taskDraft = "ORIG"
            rig.disk.holdWrites = true
            let pending = store.launch(.claude, like: reference.id, text: store.taskDraft)
            let completion = try XCTUnwrap(rig.disk.writes.first)
            let intent = try XCTUnwrap(rig.disk.record?.launches?.values.first)
            XCTAssertEqual(intent.path, "~/A/api")
            XCTAssertEqual(intent.referenceKey, "original")
            XCTAssertEqual(pending.state, .sending)
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
            store.taskDraft = "OTHER"
            var replacement = reference
            switch change {
            case "folder": replacement.path = "~/B/api"
            case "key": replacement.key = "replacement"
            case "agent": replacement.agent = .claude
            case "lostPath": replacement.path = nil
            case "lostKey": replacement.key = nil
            default: break
            }
            rig.current.inbox(change == "gone" ? [] : [replacement])
            rig.disk.holdWrites = false
            completion(true)
            guard case .rejected = pending.state else { return XCTFail("Launched after \(change)") }
            XCTAssertEqual(pending.code, "changed")
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
            XCTAssertEqual(store.taskDraft, "OTHER")
            XCTAssertEqual(store.otherTasks.map(\.text), ["ORIG"])
            XCTAssertEqual(rig.disk.record?.taskDraft, store.taskDraft)
            XCTAssertEqual(rig.disk.record?.otherTasks, store.otherTasks)
            XCTAssertEqual(rig.disk.record?.launches?.count, 0)
            XCTAssertTrue(store.launchIssues.isEmpty)
            rig.clock.advance(2000)
            XCTAssertTrue(rig.current.sent("outcome").isEmpty)
        }
        let rig = Rig()
        let store = try rig.online()
        let missing = store.launch(.codex, like: "missing", text: "ORIG")
        guard case .rejected = missing.state else { return XCTFail("Missing reference accepted") }
        XCTAssertEqual(missing.code, "changed")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertEqual(store.taskDraft, "ORIG")
    }

    @MainActor func testLaunchPathAndLateChangedReturnTextOnceEvenAfterRestart() throws {
        for restart in [false, true] {
            let rig = Rig()
            var store = try rig.online()
            var ref = rig.card()
            ref.path = "~/开发/A/api"
            ref.key = "a"
            rig.current.inbox([ref])
            store.taskDraft = "ORIG"
            let pending = store.launch(.codex, like: ref.id, text: store.taskDraft)
            let request = try XCTUnwrap(rig.current.sent("launch").first)
            let nonce = try XCTUnwrap(request.nonce)
            XCTAssertEqual(try encodedFields(request)["path"] as? String, ref.path)
            XCTAssertEqual(request.ref, ref.id)
            rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "pending"))
            store.taskDraft = "OTHER"
            if restart {
                store.scene(.background)
                store = rig.make()
                rig.current.welcome()
                XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
                XCTAssertTrue(rig.current.sent("launch").isEmpty)
            }
            let event = HostMessage(type: "result", id: restart ? nil : ref.id, nonce: nonce,
                                    status: "rejected", code: "changed", message: "目录已改变")
            rig.current.emit(event)
            rig.current.emit(event)
            if !restart {
                XCTAssertEqual(pending.state, .rejected("目录已改变"))
                XCTAssertEqual(pending.code, "changed")
            }
            XCTAssertEqual(store.taskDraft, "OTHER")
            XCTAssertEqual(store.otherTasks.map(\.text), ["ORIG"], "Once")
            XCTAssertEqual(rig.disk.record?.taskDraft, store.taskDraft)
            XCTAssertEqual(rig.disk.record?.otherTasks, store.otherTasks)
            XCTAssertNil(rig.disk.record?.launches?[nonce])
            XCTAssertTrue(store.launchIssues.isEmpty)
            XCTAssertTrue(store.conversation(ref.id).items.isEmpty)
            XCTAssertTrue(store.conversation(ref.id).draft.isEmpty)
            XCTAssertEqual(rig.make().taskDraft, store.taskDraft)
        }
    }

    @MainActor func testFailedLaunchSaveLeavesExactlyOneRecoveryOwner() throws {
        let rig = Rig()
        let store = try rig.online()
        store.taskDraft = "ORIG"
        rig.disk.holdWrites = true
        let pending = store.launch(.codex, like: nil, text: store.taskDraft)
        let completion = try XCTUnwrap(rig.disk.writes.first)
        XCTAssertTrue(store.taskDraft.isEmpty)
        store.taskDraft = "OTHER"
        rig.disk.holdWrites = false
        completion(false)
        XCTAssertEqual(pending.state, .rejected(LinkIssue.storage.localizedDescription))
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertNil(pending.code)
        XCTAssertEqual(store.taskDraft, "OTHER")
        XCTAssertEqual(store.launchIssues.map(\.text), ["ORIG"])
        let issue = try XCTUnwrap(store.launchIssues.first)
        XCTAssertTrue(store.recoverLaunchIssue(issue.id))
        XCTAssertFalse(store.recoverLaunchIssue(issue.id))
        XCTAssertEqual(store.taskDraft, "ORIG")
        XCTAssertEqual(store.otherTasks.map(\.text), ["OTHER"])
        XCTAssertTrue(store.launchIssues.isEmpty)
        XCTAssertEqual(rig.disk.record?.launchIssues, [])
        XCTAssertEqual(rig.make().taskDraft, "ORIG")
        XCTAssertEqual(rig.make().otherTasks.map(\.text), ["OTHER"])
    }

    @MainActor func testUnknownOrRecordedLeftoverNeverMovesOrLosesEvidence() throws {
        for (status, recorded) in [("unknown", true), ("unknown", false), ("rejected", true)] {
            let rig = Rig()
            let store = try rig.online()
            let chat = store.conversation(rig.id)
            chat.open()
            chat.draft = "原消息"
            XCTAssertTrue(chat.send(.submit))
            let message = try XCTUnwrap(rig.current.sent("send").first)
            let nonce = try XCTUnwrap(message.nonce)
            if recorded {
                let row = FeedItem(id: "user", kind: .user, text: message.text, nonce: nonce)
                rig.current.snapshot(rig.id, items: [row])
            }
            rig.current.result(message, status)
            XCTAssertEqual(chat.items.first?.recorded, recorded)
            chat.draft = "还有草稿"
            var target = rig.card("term_b")
            target.key = "stable"
            rig.current.inbox([target])
            let shown = try XCTUnwrap(store.leftovers.first)
            XCTAssertTrue(shown.isUncertain)
            XCTAssertEqual(shown.texts, ["原消息", "还有草稿"])
            XCTAssertFalse(store.moveLeftover(shown, to: target))
            XCTAssertFalse(store.moveLeftover(shown.id, to: target))
            XCTAssertFalse(store.moveLeftover(shown.id, to: target.id))
            XCTAssertTrue(store.conversation(target.id).draft.isEmpty)
            XCTAssertEqual(store.leftovers, [shown])
            XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, nonce)
            XCTAssertEqual(rig.disk.record?.outbox.first?.nonceEcho == true, recorded)
            XCTAssertEqual(rig.current.sent("send").count, 1)
            let restored = rig.make()
            rig.current.inbox([target])
            XCTAssertEqual(restored.leftovers, [shown])
            XCTAssertFalse(restored.moveLeftover(shown.id, to: target))
            XCTAssertTrue(restored.discardLeftover(shown.id))
            XCTAssertTrue(restored.leftovers.isEmpty)
            XCTAssertEqual(rig.disk.record?.outbox, [])
        }
    }

    @MainActor func testUncertaintySurvivesADeferredReturnToDraftBeforeRemoval() throws {
        for status in ["answer", "unknown", "recorded"] {
            let answer = status == "answer"
            let rig = Rig()
            let store = try rig.online()
            let chat = store.conversation(rig.id)
            chat.open()
            if answer {
                let card = question(rig)
                rig.current.inbox([card])
                let prompt = try XCTUnwrap(card.prompt)
                _ = store.answer(prompt, in: card.id, with: .text("原文"))
            } else {
                chat.draft = "原文"
                XCTAssertTrue(chat.send(.submit))
            }
            let request = try XCTUnwrap(rig.current.sent(answer ? "answer" : "send").first)
            chat.isComposing = true
            chat.draft = "新输入"
            if status == "recorded" {
                let row = FeedItem(id: "record", kind: .user, text: request.text, nonce: request.nonce)
                rig.current.snapshot(rig.id, items: [row])
                rig.current.result(request, "rejected")
                XCTAssertFalse(chat.putBack(try XCTUnwrap(request.nonce)))
            } else {
                rig.current.result(request, "unknown")
                if !answer { XCTAssertTrue(chat.putBack(try XCTUnwrap(request.nonce))) }
            }
            let target = rig.card("target")
            rig.current.inbox([target])
            XCTAssertEqual(store.leftovers.first?.isUncertain, true)
            chat.isComposing = false
            XCTAssertEqual(chat.draft, status == "unknown" ? "原文\n新输入" : "新输入")
            if answer {
                XCTAssertEqual(store.leftovers.first?.texts, ["原文", "新输入"])
                XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, request.nonce)
                XCTAssertEqual(rig.disk.record?.outbox.first?.delivery, .unknown)
            }
            XCTAssertFalse(store.moveLeftover(rig.id, to: target))
            let restored = rig.make()
            rig.current.inbox([target])
            let entry = try XCTUnwrap(restored.leftovers.first)
            XCTAssertTrue(entry.isUncertain)
            XCTAssertFalse(restored.moveLeftover(entry, to: target))
            XCTAssertTrue(restored.discardLeftover(entry.id))
        }
    }

    @MainActor func testMoveLeftoverRequiresTheDisplayedTargetAndCurrentText() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "原文"
        var shownTarget = rig.card("target")
        shownTarget.key = "a"
        rig.current.inbox([shownTarget])
        let shown = try XCTUnwrap(store.leftovers.first)
        XCTAssertFalse(shown.isUncertain)
        var other = shownTarget
        other.agent = .claude
        other.key = "b"
        rig.current.inbox([other])
        XCTAssertFalse(store.moveLeftover(shown.id, to: shownTarget))
        other.key = shownTarget.key
        rig.current.inbox([other])
        XCTAssertFalse(store.moveLeftover(shown.id, to: shownTarget))
        other.agent = shownTarget.agent
        other.key = "b"
        rig.current.inbox([other])
        XCTAssertFalse(store.moveLeftover(shown.id, to: shownTarget))
        rig.current.inbox([])
        XCTAssertFalse(store.moveLeftover(shown.id, to: shownTarget))
        XCTAssertEqual(store.leftovers, [shown])
        XCTAssertTrue(store.conversation(shownTarget.id).draft.isEmpty)
        rig.current.inbox([shownTarget])
        chat.draft = "后来改了"
        XCTAssertFalse(store.moveLeftover(shown, to: shownTarget))
        XCTAssertTrue(store.moveLeftover(try XCTUnwrap(store.leftovers.first), to: shownTarget))
        XCTAssertEqual(store.conversation(shownTarget.id).draft, "后来改了")
        XCTAssertTrue(store.leftovers.isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testTerminalReturnNeedsItsOwnAcknowledgementAndView() throws {
        let rig = Rig()
        let store = try rig.online()
        let link = store.terminal(rig.id)
        link.open(cols: 48, rows: 30)
        let view = link.view
        let socket = rig.current
        socket.emit(HostMessage(type: "term.ready", id: rig.id, view: view))
        XCTAssertTrue(link.key(.enter))
        let enter = link.lastSequence
        XCTAssertEqual(enter, socket.sent("term.key").last?.n)
        XCTAssertTrue(link.text("x"))
        let later = link.lastSequence
        XCTAssertEqual(later, socket.sent("term.text").last?.n)
        XCTAssertEqual(later, enter + 1)
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: later, echo: true, view: view))
        XCTAssertTrue(link.acknowledged(later))
        XCTAssertFalse(link.acknowledged(enter))
        XCTAssertFalse(link.dropped(enter))
        XCTAssertEqual(link.lastConfirmed, 0)
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: enter, view: view, dropped: true))
        XCTAssertTrue(link.dropped(enter))
        XCTAssertFalse(link.acknowledged(enter))
        XCTAssertFalse(link.dropped(later))
        XCTAssertEqual(link.lastConfirmed, later)
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: enter, echo: true, view: view))
        XCTAssertFalse(link.acknowledged(enter))
        XCTAssertTrue(link.key(.enter))
        let next = link.lastSequence
        XCTAssertTrue(link.key(.up))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: link.lastSequence, echo: false, view: view))
        XCTAssertFalse(link.acknowledged(next))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: next, echo: false, view: view))
        XCTAssertTrue(link.acknowledged(next))
        XCTAssertTrue(link.dropped(enter))
        XCTAssertTrue(link.text("abc"))
        let early = link.lastSequence
        XCTAssertTrue(link.text("def"))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: link.lastSequence, echo: true, view: view))
        XCTAssertFalse(link.acknowledged(early))
        XCTAssertFalse(link.dropped(early))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: early, view: view, dropped: true))
        XCTAssertTrue(link.dropped(early))
        XCTAssertTrue(link.dropped(enter))
        let previous = link.lastConfirmed
        XCTAssertTrue(link.text("x"))
        let first = link.lastSequence
        XCTAssertTrue(link.key(.enter))
        XCTAssertTrue(link.key(.up))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: link.lastSequence, echo: false, view: view))
        XCTAssertEqual(link.lastConfirmed, previous)
        XCTAssertFalse(link.acknowledged(first))
        XCTAssertFalse(link.acknowledged(first + 1))
        XCTAssertFalse(link.acknowledged(0))
        XCTAssertFalse(link.acknowledged(Int.max))
        link.close()
        XCTAssertEqual(link.lastSequence, 0)
        XCTAssertFalse(link.dropped(enter))
        link.open(cols: 48, rows: 30)
        socket.emit(HostMessage(type: "term.ready", id: rig.id, view: link.view))
        XCTAssertTrue(link.key(.enter))
        socket.emit(HostMessage(type: "term.echo", id: rig.id, n: enter, echo: true, view: view))
        XCTAssertFalse(link.acknowledged(enter))
        XCTAssertFalse(link.dropped(enter))
    }
}

/// The bridge's bound questions and replies, through the same decoder as a socket.
@MainActor final class BackendTests: XCTestCase {
    private let fruit = #"""
    {"id":"fruit","fp":"pick","kind":"choice","title":"Fruit?","step":"1/2","assurance":"bound",
     "multi":true,"freeText":true,"options":[{"id":"1","label":"[ ] Peach","role":"neutral","checked":false},
                                            {"id":"2","label":"[ ] Pear","role":"neutral","checked":false}]}
    """#
    private let size = #"""
    {"id":"size","fp":"choose","kind":"choice","title":"Size?","step":"2/2","assurance":"bound",
     "freeText":true,"options":[{"id":"1","label":"Small","role":"neutral"},{"id":"2","label":"Large","role":"neutral"}]}
    """#

    private func inbox(_ agent: String = "codex", key: String = "orchard", was: String? = nil,
                       prompt: String? = nil, turn: String = "working", id: String = "term_a") throws -> HostMessage {
        let state = prompt == nil ? turn : "needs_you"
        let previous = was.map { #","was":"\#($0)""# } ?? ""
        let question = prompt.map { #","prompt":\#($0)"# } ?? ""
        return try XCTUnwrap(HostMessage.decode(#"""
        {"type":"inbox","sessions":[{"id":"\#(id)","agent":"\#(agent)","key":"\#(key)"\#(previous),
         "title":"Orchard","folder":"garden","feed":"ready","state":"\#(state)","stateAt":1790000000000,
         "turn":"\#(turn)"\#(question)}],"usage":[]}
        """#))
    }

    private func answer(_ socket: TestChannel, _ action: PhoneMessage, _ status: String = "delivered", code: String = "") throws {
        let nonce = try XCTUnwrap(action.nonce)
        socket.emit(try XCTUnwrap(HostMessage.decode(#"""
        {"type":"result","id":"term_a","nonce":"\#(nonce)","status":"\#(status)","code":"\#(code)","message":""}
        """#)))
    }

    func testLiftingAFingerAfterTheMacAnswersCannotChooseTheNextQuestion() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox("agy", prompt: size))
        let decisions = Decisions(store: store)
        let old = try XCTUnwrap(store.sessions.first?.prompt)
        let spot = AnswerGate.Spot(session: rig.id, place: .session)
        let inboxSpot = AnswerGate.Spot(session: rig.id, place: .inbox)
        let area = CGRect(x: 0, y: 0, width: 200, height: 44)
        decisions.gate.painted(.init(prompt: old, place: area), at: spot, now: 0)
        // Already standing in the session, just appeared in the inbox.
        decisions.gate.painted(.init(prompt: old, place: area), at: inboxSpot, now: 0.99)
        let finger = AnswerGate.Touch(down: 1, point: CGPoint(x: 80, y: 22))
        XCTAssertTrue(decisions.gate.isOpen(spot, now: finger.down))
        XCTAssertFalse(decisions.gate.isOpen(inboxSpot, now: finger.down))
        // Answered elsewhere, then the same words on another request 80 ms later.
        rig.current.emit(try inbox("agy"))
        decisions.follow(store.sessions)
        XCTAssertEqual(decisions.phase(rig.id), .elsewhere)
        rig.clock.advance(80)
        rig.current.emit(try inbox("agy", prompt: size.replacingOccurrences(of: #""id":"size""#, with: #""id":"next""#)))
        decisions.follow(store.sessions)
        let next = try XCTUnwrap(store.sessions.first?.prompt)
        XCTAssertEqual(next.id, "next")
        XCTAssertNil(decisions.held[rig.id], "The answered card must make room for the next question")
        XCTAssertTrue(decisions.accepts(rig.id))
        let picture = AnswerGate.Picture(prompt: next, place: area)
        for place in [spot, inboxSpot] {
            decisions.gate.painted(picture, at: place, now: 1.08)
            XCTAssertNil(decisions.gate.pass(.option("1"), picture, at: place, touch: finger, now: 1.09))
            XCTAssertNil(decisions.gate.pass(.option("1"), picture, at: place, touch: finger, now: 2))
        }
        guard case .rejected = store.answer(old, in: rig.id, with: .option("1")).state else { return XCTFail("The old button still works") }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        let fresh = AnswerGate.Touch(down: 2, point: finger.point)
        let pass = try XCTUnwrap(decisions.gate.pass(.option("2"), picture, at: spot, touch: fresh, now: 2.05))
        _ = store.answer(pass.prompt, in: pass.session, with: pass.answer)
        XCTAssertEqual(rig.current.sent("answer").map(\.prompt), ["next"])
    }

    func testReconnectingKeepsMyChecksOnlyForTheSameQuestion() throws {
        let rig = Rig(), store = try rig.online()
        let question = try inbox("agy", prompt: fruit)
        rig.current.emit(question)
        let decisions = Decisions(store: store)
        let first = try XCTUnwrap(store.sessions.first?.prompt)
        decisions.toggle(first.options[1], of: first, in: rig.id)
        rig.current.closed?(nil)
        decisions.follow(store.sessions)
        rig.current.welcome()
        rig.current.emit(question)
        decisions.follow(store.sessions)
        let back = try XCTUnwrap(store.sessions.first?.prompt)
        XCTAssertEqual(decisions.ticked(back, in: rig.id).ids(back), ["2"])
        rig.current.emit(try inbox("agy", prompt: fruit.replacingOccurrences(of: "fruit", with: "another")))
        decisions.follow(store.sessions)
        let other = try XCTUnwrap(store.sessions.first?.prompt)
        XCTAssertNotEqual(other.id, first.id)
        XCTAssertEqual(other.fp, first.fp)
        XCTAssertTrue(decisions.ticked(other, in: rig.id).chosen.isEmpty)
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
    }

    func testTheNextStepRemembersMyChoicesWhetherItArrivesBeforeOrAfterConfirmation() async throws {
        for inboxFirst in [true, false] {
            let rig = Rig(), store = try rig.online()
            rig.current.emit(try inbox("agy", prompt: fruit))
            let decisions = Decisions(store: store)
            let card = try XCTUnwrap(store.sessions.first), prompt = try XCTUnwrap(card.prompt)
            for option in prompt.options.reversed() { decisions.toggle(option, of: prompt, in: rig.id) }
            decisions.answer(prompt, on: card, with: .options(decisions.ticked(prompt, in: rig.id).ids(prompt)))
            let first = try XCTUnwrap(rig.current.sent("answer").first)
            XCTAssertEqual(first.options, ["1", "2"])
            XCTAssertEqual(first.fp, "pick")
            let second = try inbox("agy", prompt: size)
            if inboxFirst { rig.current.emit(second); decisions.follow(store.sessions) }
            try answer(rig.current, first)
            for _ in 0..<100 {
                if case .sending = decisions.phase(rig.id) { await Task.yield() } else { break }
            }
            if !inboxFirst { rig.current.emit(second); decisions.follow(store.sessions) }
            let next = try XCTUnwrap(store.sessions.first), question = try XCTUnwrap(next.prompt)
            XCTAssertEqual(decisions.answersBefore(question, in: rig.id).map(\.answer), ["Peach、Pear"])
            XCTAssertEqual(decisions.phase(rig.id), .open(nil))
            decisions.answer(question, on: next, with: .option("1"))
            XCTAssertEqual(rig.current.sent("answer").map(\.prompt), ["fruit", "size"])
            XCTAssertEqual(rig.current.sent("answer").last?.option, "1")
            XCTAssertNil(rig.current.sent("answer").last?.options)
            try answer(rig.current, XCTUnwrap(rig.current.sent("answer").last))
        }
    }

    func testAQuestionThatDoesNotFitInItsTitleIsShownInFullOnce() throws {
        let start = String(repeating: "a", count: 159), full = start + " or the other option?"
        let question = #"""
        {"id":"long","fp":"longer","kind":"choice","assurance":"bound","freeText":true,"options":[],
         "title":"\#(start)…","detail":"\#(full)\n\nBe brief"}
        """#
        let prompt = try XCTUnwrap(inbox("claude", prompt: question).sessions?.first?.prompt)
        XCTAssertEqual(prompt.title.count, 160)
        let shown = Ask(prompt, agent: .claude)
        XCTAssertEqual(shown.body, full + "\n\nBe brief")
        XCTAssertTrue(shown.notes.isEmpty)
        XCTAssertNil(shown.draft)
    }

    func testTheChecksGoWithMyWrittenAnswerForEachAssistant() async throws {
        for agent in ["codex", "claude", "agy"] {
            let stage = try Stage()
            defer { stage.close() }
            stage.channel.emit(try inbox(agent, prompt: fruit))
            let card = try XCTUnwrap(stage.app.store.sessions.first), prompt = try XCTUnwrap(card.prompt)
            stage.openSession()
            let open = try await stage.opens(.session)
            XCTAssertTrue(open, agent)
            let decisions = stage.app.decisions
            XCTAssertFalse(decisions.answer(prompt, on: card, with: .options([]), at: .session), "A bound step needs choices or words")
            decisions.toggle(prompt.options[1], of: prompt, in: card.id)
            stage.type("Lime", under: prompt)
            XCTAssertTrue(decisions.answer(prompt, on: card, with: .text("Lime"), at: .session), agent)
            let sent = try XCTUnwrap(stage.channel.sent("answer").first)
            XCTAssertEqual(sent.options, ["2"], agent)
            XCTAssertEqual(sent.text, "Lime", agent)
            XCTAssertNil(sent.option)
            try answer(stage.channel, sent)
        }
    }

    private func followUp(writeIn: Bool, optional: Bool = true) -> String {
        let flag = optional ? #","optional":true"# : ""
        return #"""
        {"id":"follow","fp":"colour","kind":"choice","assurance":"bound","title":"Which colour?",
         "options":[{"id":"1","label":"Blue","role":"neutral"},{"id":"2","label":"Red","role":"neutral"}],
         "freeText":\#(writeIn)\#(flag)}
        """#
    }

    func testICanSendAndStopWhileCodexKeepsWorkingOnAnOptionalQuestion() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox(prompt: followUp(writeIn: false)))
        let card = try XCTUnwrap(store.sessions.first)
        let rules = ComposerRules(card: card, turn: .working, draft: "Keep going", online: true, marked: false)
        XCTAssertEqual(rules.send, .message)
        XCTAssertNil(rules.messageInstead)
        let chat = store.conversation(rig.id)
        let decisions = Decisions(store: store)
        decisions.typed(in: rig.id, under: ComposerRules.draftRequest(card.prompt))
        XCTAssertTrue(decisions.isMessage(in: rig.id), "The very first tap should send it")
        let message = try send("Keep going", from: chat, on: rig.current)
        XCTAssertEqual(message.key, card.key)
        try answer(rig.current, message)
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertTrue(rules.showsStop)
        XCTAssertTrue(Actions.isSameTurn(card, card))
        let actions = Actions(store: store, toaster: Toaster())
        actions.stop(card, from: .session)
        XCTAssertEqual(rig.current.sent("stop").map(\.turnAt), [card.stateAt])
        try answer(rig.current, XCTUnwrap(rig.current.sent("stop").first))
    }

    func testAQuestionWithoutTheOptionalFlagStillBlocksMessagesAndStop() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox(prompt: followUp(writeIn: false, optional: false)))
        let card = try XCTUnwrap(store.sessions.first)
        let rules = ComposerRules(card: card, turn: .working, draft: "Hold this", online: true, marked: false)
        XCTAssertNil(rules.send)
        XCTAssertFalse(rules.showsStop)
        XCTAssertFalse(Actions.isSameTurn(card, card))
        guard case .rejected = store.stop(card).state else { return XCTFail("Stopped through a blocking question") }
        XCTAssertTrue(rig.current.sent("stop").isEmpty)
    }

    func testAnOptionalWriteInStillAnswersOnTapAndOffersStop() throws {
        let card = try XCTUnwrap(inbox(prompt: followUp(writeIn: true)).sessions?.first)
        let rules = ComposerRules(card: card, turn: .idle, draft: "Green", online: true, marked: false)
        XCTAssertEqual(rules.send, .answer)
        XCTAssertEqual(rules.messageInstead, "follow")
        XCTAssertTrue(rules.showsStop, "The card can arrive before the working feed")
        let idle = try XCTUnwrap(inbox(prompt: followUp(writeIn: true), turn: "idle").sessions?.first)
        XCTAssertFalse(ComposerRules(card: idle, turn: .working, draft: "Green", online: true, marked: false).showsStop)
    }

    func testHoldingSendCanSendAnOrdinaryMessageWithoutAnsweringAnOptionalQuestion() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox(prompt: followUp(writeIn: true)))
        let chat = store.conversation(rig.id), card = try XCTUnwrap(store.sessions.first)
        let text = "Please keep going"
        chat.draft = text
        store.bindDraft(in: rig.id, to: card.prompt?.id)
        let rules = ComposerRules(card: card, turn: .working, draft: text, online: true, marked: false)
        XCTAssertTrue(rules.sendAsMessage(text, in: chat, on: store))
        XCTAssertEqual(rig.current.sent("send").map(\.text), [text])
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertNil(store.draftRequest(in: rig.id))
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        chat.draft = text
        rig.current.emit(try inbox(prompt: followUp(writeIn: true, optional: false)))
        XCTAssertFalse(rules.sendAsMessage(text, in: chat, on: store))
        let blocking = ComposerRules(card: store.sessions.first, turn: .working, draft: text, online: true, marked: false)
        XCTAssertEqual(blocking.send, .answer)
        XCTAssertNil(blocking.messageInstead)
        XCTAssertEqual(chat.draft, text)
        XCTAssertEqual(rig.current.sent("send").count, 1)
    }

    func testTheCardCanAlreadyBeIdleWhenStopIsConfirmed() async throws {
        let rig = Rig(), store = try rig.online(), chat = try running(rig, store)
        let card = try XCTUnwrap(store.sessions.first)
        let actions = Actions(store: store, toaster: Toaster())
        actions.stop(card, from: .session)
        let stop = try XCTUnwrap(rig.current.sent("stop").first)
        rig.current.emit(try inbox("claude", turn: "idle"))
        try answer(rig.current, stop)
        for _ in 0..<100 where !actions.stopping.isEmpty { await Task.yield() }
        XCTAssertTrue(actions.stopping.isEmpty)
        let idle = try XCTUnwrap(store.sessions.first)
        XCTAssertEqual(idle.turn, .idle)
        XCTAssertFalse(ComposerRules(card: idle, turn: chat.turn, draft: "", online: true, marked: false).showsStop)
        chat.draft = "Another thought"
        XCTAssertFalse(actions.canInterrupt(idle, with: chat))
        actions.stop(card, from: .session)
        XCTAssertEqual(rig.current.sent("stop").count, 1)
    }

    // MARK: Sends and the assistant's queue

    private func send(_ text: String, from chat: Conversation, on socket: TestChannel) throws -> PhoneMessage {
        chat.draft = text
        XCTAssertTrue(chat.send(.submit))
        let request = try XCTUnwrap(socket.sent("send").last)
        XCTAssertEqual(request.text, text)
        return request
    }

    func testAfterNewOnTheMacOnlyOneDeliberateTapSendsMyRefusedTextToTheNewConversation() throws {
        for inboxFirst in [true, false] {
            let rig = Rig(), store = try rig.online()
            rig.current.emit(try inbox())
            let chat = store.conversation(rig.id)
            let request = try send("Study pears", from: chat, on: rig.current)
            let nonce = try XCTUnwrap(request.nonce)
            let replacement = try inbox(key: "new", turn: "idle")
            if inboxFirst { rig.current.emit(replacement) }
            try answer(rig.current, request, "rejected", code: "changed")
            if !inboxFirst {
                XCTAssertEqual(chat.recovery(nonce), .draftOnly)
                rig.current.emit(replacement)
            }
            rig.current.closed?(nil)
            rig.current.welcome()
            rig.current.emit(replacement)
            let row = try XCTUnwrap(chat.items.first)
            XCTAssertEqual(row.text, request.text)
            XCTAssertEqual(row.deliveryCode, "changed")
            XCTAssertEqual(SendTrouble(row, recovery: chat.recovery(nonce))?.steps.first, .anyway)
            XCTAssertFalse(chat.retry(nonce))
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }, [request])
            XCTAssertTrue(chat.retarget(nonce, to: try XCTUnwrap(store.sessions.first)))
            let again = try XCTUnwrap(rig.current.sent("send").first)
            XCTAssertEqual(again.key, "new")
            XCTAssertEqual(again.text, request.text)
            XCTAssertNotEqual(again.nonce, nonce)
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }.count, 2)
        }
    }

    func testWhenTheAssistantNamesTheSameConversationMyDraftAndWaitingMessageGoWithIt() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox("claude", key: "starting"))
        let chat = store.conversation(rig.id)
        let first = try send("Start", from: chat, on: rig.current)
        chat.draft = "Waiting"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "Still writing"
        rig.current.emit(try inbox("claude", key: "named", was: "starting"))
        rig.current.emit(try inbox("claude", key: "named"))
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertEqual(chat.draft, "Still writing")
        XCTAssertEqual(rig.current.sent("send"), [first])
        try answer(rig.current, first)
        XCTAssertEqual(rig.current.sent("send").map(\.key), ["starting", "named"])
        XCTAssertEqual(rig.current.sent("send").last?.text, "Waiting")
        XCTAssertEqual(chat.draft, "Still writing")
    }

    func testANewConversationDoesNotInheritTheOldDraftOrDeliveredMessages() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox("claude"))
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: [.init(id: "old", kind: .assistant, text: "Before")])
        let first = try send("Already queued", from: chat, on: rig.current)
        try answer(rig.current, first)
        let second = try send("On the way", from: chat, on: rig.current)
        chat.draft = "Still writing"
        rig.current.emit(try inbox("claude", key: "different"))
        try answer(rig.current, second)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draft, "Still writing")
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.submit))
        XCTAssertEqual(rig.current.sent("send").map(\.key), ["orchard", "orchard"])
    }

    func testTheFirstMessageThatCouldNotBeSentBelongsToItsNewSessionEvenIfTheCardComesLast() throws {
        for inboxFirst in [true, false] {
            let rig = Rig(), store = try rig.online()
            let pending = store.launch(.claude, like: nil, text: "Study pears")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            let id = "term_created", card = try inbox("claude", key: "born", turn: "idle", id: id)
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
            if inboxFirst { rig.current.emit(card) }
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
            if !inboxFirst { rig.current.emit(card) }
            let chat = store.conversation(id)
            XCTAssertTrue(pending.notSent)
            XCTAssertEqual(chat.draft, "Study pears")
            XCTAssertEqual(chat.draftTarget, .same)
            rig.current.emit(try inbox("claude", key: "other", id: id))
            XCTAssertEqual(chat.draftTarget, .newConversation)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
        }
    }

    private func running(_ rig: Rig, _ store: AppStore) throws -> Conversation {
        rig.current.answerPings()
        rig.current.emit(try inbox("claude"))
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"""
        {"type":"feed.snapshot","id":"term_a","gen":"g","cursor":"c1","hasMore":false,"turn":"working","items":[]}
        """#)))
        return chat
    }

    private func delta(_ rig: Rig, _ items: [FeedItem]) {
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g", cursor: "c\(rig.clock.now.linkMilliseconds)",
                                     items: items, turn: .working))
    }

    func testAfterMinutesInTheQueueTheSameMessageCanBeSentAgainAndEachAppearsOnce() throws {
        let rig = Rig(), store = try rig.online(), chat = try running(rig, store)
        let first = try send("More", from: chat, on: rig.current)
        try answer(rig.current, first)
        for minute in 1...5 {
            rig.clock.advance(60_000)
            delta(rig, [.init(id: "work\(minute)", kind: .tool, at: rig.clock.now.linkMilliseconds)])
            XCTAssertEqual(chat.items.last?.nonce, first.nonce)
            XCTAssertEqual(chat.items.last?.delivery, .delivered)
        }
        XCTAssertEqual(rig.current.sent("send"), [first])
        let row = FeedItem(id: "read:0", kind: .user, at: first.madeAt, text: first.text, nonce: first.nonce)
        delta(rig, [row])
        XCTAssertEqual(chat.items.filter { $0.kind == .user }, [row])
        let again = try send("More", from: chat, on: rig.current)
        try answer(rig.current, again)
        delta(rig, [row])
        XCTAssertEqual(chat.items.compactMap(\.nonce), [try XCTUnwrap(first.nonce), try XCTUnwrap(again.nonce)])
        XCTAssertEqual(chat.items.last?.delivery, .delivered)
        let next = FeedItem(id: "later:0", kind: .user, at: again.madeAt, text: again.text, nonce: again.nonce)
        delta(rig, [next])
        XCTAssertEqual(chat.items.filter { $0.kind == .user }, [row, next])
        XCTAssertEqual(rig.disk.record?.outbox.count, 0)
    }

    func testWhenClaudeReadsOneOfTwoMessagesTheOtherStillWaitsBelowItsWork() throws {
        let rig = Rig(), store = try rig.online(), chat = try running(rig, store)
        let first = try send("Apples", from: chat, on: rig.current)
        try answer(rig.current, first)
        let second = try send("Pears", from: chat, on: rig.current)
        try answer(rig.current, second)
        rig.clock.advance(180_000)
        let row = FeedItem(id: "read:0", kind: .user, at: first.madeAt, text: first.text, nonce: first.nonce)
        delta(rig, [row, .init(id: "update", kind: .assistant, at: rig.clock.now.linkMilliseconds, text: "Checking")])
        XCTAssertEqual(chat.items.map(\.text), ["Apples", "Checking", "Pears"])
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.delivered])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), [try XCTUnwrap(second.nonce)])
        XCTAssertEqual(rig.current.sent("send").count, 2)
    }

    func testReconnectingCannotMistakeAnEarlierCopyForMySecondIdenticalMessage() throws {
        let rig = Rig(), store = try rig.online(), chat = try running(rig, store)
        let first = try send("Continue", from: chat, on: rig.current)
        try answer(rig.current, first)
        rig.clock.advance(180_000)
        // When the queue is read, the Mac's clock is one second ahead of the phone.
        var read = FeedItem(id: "read:0", kind: .user, at: rig.clock.now.linkMilliseconds + 1_000,
                            text: first.text, nonce: first.nonce)
        delta(rig, [read])
        XCTAssertEqual(chat.items, [read])
        rig.clock.advance(500)
        let again = try send("Continue", from: chat, on: rig.current)
        try answer(rig.current, again)
        // A fresh bridge can read the same record without its in-memory labels.
        rig.current.closed?(nil)
        rig.current.welcome()
        rig.current.emit(try inbox("claude"))
        read.nonce = nil
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "fresh", cursor: "c1",
                                     items: [read], hasMore: false, turn: .working))
        XCTAssertEqual(chat.items.map(\.text), ["Continue", "Continue"])
        XCTAssertEqual(chat.items.last?.nonce, again.nonce)
        XCTAssertEqual(chat.items.last?.delivery, .delivered)
        XCTAssertEqual(rig.disk.record?.outbox.count, 1)
    }

    func testAnUncertainSendIsNeverRepeatedAndALateRecordStillLeavesOneCopy() throws {
        let rig = Rig(), store = try rig.online(), chat = try running(rig, store)
        let sent = try send("Try pears", from: chat, on: rig.current)
        let nonce = try XCTUnwrap(sent.nonce)
        try answer(rig.current, sent, "unknown", code: "unavailable")
        let row = try XCTUnwrap(chat.items.first)
        XCTAssertEqual(row.delivery, .unknown)
        XCTAssertEqual(SendTrouble(row, recovery: chat.recovery(nonce))?.steps.first, .again(twice: true))
        rig.current.closed?(nil)
        rig.current.welcome()
        rig.current.emit(try inbox("claude"))
        delta(rig, [.init(id: "seen:0", kind: .user, at: sent.madeAt, text: sent.text, nonce: nonce)])
        XCTAssertEqual(chat.items.count, 1)
        XCTAssertEqual(chat.items.first?.recorded, true)
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }, [sent])
    }
}

extension Core2Tests {
    @MainActor func testOnlyReceiptTimeChangedDoesNotRewriteTheCache() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.answerPings()
        var writes = 0
        rig.disk.cached = { _ in writes += 1 }
        rig.clock.advance(250)
        for _ in 0..<12 {
            rig.current.inbox([rig.card()])
            rig.clock.advance(5000)
        }
        XCTAssertEqual(writes, 1)
        XCTAssertEqual(store.inboxAt, rig.clock.now.addingTimeInterval(-5))
        var card = rig.card()
        card.state = .needsYou
        card.prompt = Prompt(id: "p", fp: "f", kind: .choice, title: "Pick", options: [], freeText: true, assurance: .bound)
        rig.current.inbox([card])
        rig.clock.advance(250)
        XCTAssertEqual(rig.disk.snapshot?.sessions, [card])
        rig.current.inbox([rig.card()])
        rig.clock.advance(250)
        XCTAssertEqual(rig.disk.snapshot?.sessions, [rig.card()])
    }

    @MainActor func testOpenCardAndAnswerChecksIgnoreOtherActivityAndRTT() throws {
        let rig = Rig(), store = try rig.online()
        let macs = Macs(store), decisions = Decisions(store: store)
        @MainActor final class Count { var changes = 0 }
        let cards = Count(), checks = Count()
        for n in 1...12 {
            _ = withObservationTracking { macs.card(rig.id) } onChange: {
                MainActor.assumeIsolated { cards.changes += 1 }
            }
            _ = withObservationTracking { decisions.accepts(rig.id) } onChange: {
                MainActor.assumeIsolated { checks.changes += 1 }
            }
            rig.current.inbox([rig.card(), rig.card("other", at: Int64(n))], rtt: n)
        }
        XCTAssertEqual(cards.changes, 0)
        XCTAssertEqual(checks.changes, 0)
        rig.current.inbox([])
        XCTAssertNil(macs.card(rig.id))
        XCTAssertGreaterThan(cards.changes, 0)
        let removed = cards.changes
        _ = withObservationTracking { macs.card(rig.id) } onChange: {
            MainActor.assumeIsolated { cards.changes += 1 }
        }
        rig.current.inbox([rig.card()])
        XCTAssertEqual(cards.changes, removed + 1)
        rig.current.closed?(nil)
        XCTAssertGreaterThan(checks.changes, 0)
    }
}

extension Core2Tests {
    @MainActor func testUnreadDoesNotSearchAgainForEveryCard() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        var cards = (0..<60).map { rig.card("term_\($0)") }
        rig.current.inbox(cards)
        for i in cards.indices { cards[i].lastItem = "next" }
        rig.current.inbox(cards)
        store.unreadComparisons = 0
        XCTAssertEqual(app.unread, Set(cards.map(\.id)))
        XCTAssertEqual(store.unreadComparisons, 0)
    }

    @MainActor func testPeeksWaitForTheForegroundAndUseTheNewestInbox() throws {
        let rig = Rig(), store = try rig.online(), channel = rig.current
        channel.answerPings()
        store.lingers = { nil }
        store.scene(.background)
        let start = channel.sent("feed.peek").count
        for n in 1...3 {
            rig.clock.advance(60_000)
            channel.inbox([rig.card("other\(n)")])
        }
        XCTAssertEqual(channel.sent("feed.peek").count - start, 0)
        XCTAssertEqual(store.sessions.first?.id, "other3")
        store.scene(.active)
        XCTAssertEqual(channel.sent("feed.peek").count - start, 1)
        XCTAssertEqual(channel.sent("feed.peek").last?.ids, ["other3"])
        XCTAssertEqual(rig.sockets.count, 1)
    }

    @MainActor func testPagingReusesTheRowIndexAndReleasesItOnExit() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        let socket = rig.current
        chat.open()
        func page(_ offset: Int) -> [FeedItem] {
            (offset..<(offset + 60)).map { FeedItem(id: "i\($0)", kind: .assistant) }
        }
        var offset = 5940
        socket.snapshot(chat.id, items: page(offset), more: true)
        socket.onWrite = { [weak socket] request in
            guard request.type == "feed.before" else { return }
            offset -= 60
            socket?.emit(.init(type: "feed.page", id: request.id, gen: "g1", items: page(offset),
                               hasMore: offset > 0, nonce: request.nonce))
        }
        for _ in 1..<100 { await chat.loadOlder() }
        XCTAssertEqual(chat.items.count, 6000)
        XCTAssertEqual(chat.items.first?.id, "i0")
        XCTAssertEqual(chat.knownVisits, 0)
        chat.close()
        XCTAssertEqual(chat.items.count, 200)
        XCTAssertLessThan(chat.indexCapacity, 512)
        print("Paging index capacity \(chat.indexCapacity)")
    }

    @MainActor func testOpeningOneToolLeavesOtherReadersAlone() {
        let memory = FeedMemory()
        @MainActor final class Count { var changes = 0 }
        let unrelated = Count(), same = Count()
        for n in 0..<100 {
            _ = withObservationTracking { memory.isOpen("row\(n)") } onChange: {
                MainActor.assumeIsolated { unrelated.changes += 1 }
            }
        }
        _ = withObservationTracking { memory.isOpen("tool") } onChange: {
            MainActor.assumeIsolated { same.changes += 1 }
        }
        memory.toggle("tool")
        XCTAssertEqual(unrelated.changes, 0)
        XCTAssertEqual(same.changes, 1)
        XCTAssertTrue(memory.isOpen("tool"))
        memory.toggle("tool")
        XCTAssertFalse(memory.isOpen("tool"))
    }

    @MainActor func testReaderCopiesTheCodeBytesOnce() {
        for source in [String(repeating: "let x = 1\n", count: 5900), String(repeating: "x", count: 262144)] {
            let before = Syntax.copies.counts.main
            let result = Syntax.rich(source, language: "swift", font: .systemFont(ofSize: 15), spacing: 3)
            XCTAssertEqual(result.string, source)
            XCTAssertEqual(Syntax.copies.counts.main - before, source.utf8.count > Syntax.limit ? 0 : 1)
        }
    }

    @MainActor func testCursorOnlyFramesDoNotTriggerLinkSearches() async throws {
        let canvas = TerminalCanvas(size: 13)
        defer { canvas.close() }
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 360)
        canvas.layoutIfNeeded()
        canvas.show(.init(bytes: Data("https://example.org".utf8), cols: 46, rows: 10, full: true))
        canvas.isSuspended = true
        canvas.isSuspended = false
        let before = canvas.linkSearches
        for row in 2...5 {
            canvas.show(.init(bytes: Data("\u{1B}[\(row);1H".utf8), cols: 46, rows: 10, full: false))
        }
        try await Task.sleep(for: .milliseconds(180))
        XCTAssertEqual(canvas.shown.cursor.row, 4)
        XCTAssertEqual(canvas.linkSearches - before, 0)
        canvas.show(.init(bytes: Data("new text".utf8), cols: 46, rows: 10, full: false))
        try await Task.sleep(for: .milliseconds(180))
        XCTAssertEqual(canvas.linkSearches - before, 1)
    }
}

extension BackendTests {
    func testReturningQuestionKeepsChecksAndImmediatelyReplacesTheHold() throws {
        let rig = Rig(), store = try rig.online()
        let question = try inbox("claude", prompt: fruit)
        rig.current.emit(question)
        let decisions = Decisions(store: store)
        let prompt = try XCTUnwrap(store.sessions.first?.prompt)
        decisions.toggle(prompt.options[1], of: prompt, in: rig.id)
        rig.current.emit(try inbox("claude"))
        decisions.follow(store.sessions)
        XCTAssertNotNil(decisions.held[rig.id])
        rig.current.emit(question)
        decisions.follow(store.sessions)
        XCTAssertNil(decisions.held[rig.id])
        XCTAssertTrue(decisions.accepts(rig.id))
        XCTAssertEqual(decisions.ticked(prompt, in: rig.id).ids(prompt), ["2"])
    }

    func testAHoldNeverCoversADifferentConversation() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox("claude", prompt: fruit))
        let decisions = Decisions(store: store)
        rig.current.emit(try inbox("claude"))
        decisions.follow(store.sessions)
        XCTAssertNotNil(decisions.held[rig.id])
        rig.current.emit(try inbox("claude", key: "other"))
        XCTAssertNil(decisions.held[rig.id])
        decisions.follow(store.sessions)
        XCTAssertNil(decisions.held[rig.id])
        XCTAssertEqual(decisions.phase(rig.id), .open(nil))
    }

    func testOnlyTheAntigravityScreenMaySubmitNoChoices() throws {
        for agent in ["agy", "claude", "codex"] {
            for bound in [true, false] {
                let rig = Rig(), store = try rig.online()
                rig.current.emit(try inbox(agent, prompt: bound ? fruit : fruit.replacingOccurrences(of: "bound", with: "checked")))
                let prompt = try XCTUnwrap(store.sessions.first?.prompt)
                let pending = store.answer(prompt, in: rig.id, with: .options([]))
                if agent == "agy" && !bound {
                    XCTAssertEqual(rig.current.sent("answer").first?.options, [])
                    XCTAssertEqual(pending.state, .sending)
                } else {
                    XCTAssertTrue(rig.current.sent("answer").isEmpty)
                    XCTAssertTrue(rig.disk.record?.answers?.isEmpty ?? true)
                }
            }
        }
    }
}

extension Core2Tests {
    @MainActor func testCachedQuestionsWaitForThisConnectionsInbox() throws {
        let rig = Rig(), card = question(rig), prompt = try XCTUnwrap(card.prompt)
        rig.disk.record = PhoneRecord(address: rig.address)
        rig.disk.snapshot = InboxCache(address: rig.address, sessions: [card], inboxAt: rig.clock.now)
        let store = rig.make()
        for _ in 0..<2 {
            let channel = rig.current
            channel.welcome()
            let pending = store.answer(prompt, in: card.id, with: .option("1"))
            XCTAssertTrue(channel.sent("answer").isEmpty)
            XCTAssertTrue(rig.disk.record?.answers?.isEmpty ?? true)
            guard case .rejected = pending.state else { return XCTFail("The cached answer went out") }
            channel.inbox([card])
            _ = store.answer(prompt, in: card.id, with: .option("1"))
            XCTAssertEqual(channel.sent("answer").count, 1)
            channel.result(try XCTUnwrap(channel.sent("answer").first), "rejected")
            channel.closed?(nil)
        }
    }

    @MainActor func testAPathChangeChecksASurvivingSocketOnce() throws {
        let rig = Rig(), store = try rig.online(), socket = rig.current
        for _ in 0..<3 { rig.path.changed?() }
        XCTAssertFalse(socket.ended)
        XCTAssertEqual(socket.sent("ping").count, 1)
        XCTAssertFalse(store.accepts)
        let probe = try XCTUnwrap(socket.sent("ping").last?.t)
        socket.emit(.init(type: "pong", t: probe - 1))
        XCTAssertFalse(store.accepts)
        socket.emit(.init(type: "pong", t: probe))
        XCTAssertTrue(store.accepts)
        XCTAssertEqual(rig.sockets.count, 1)
        rig.clock.advance(10_000)
        XCTAssertEqual(socket.sent("ping").count, 2)
        rig.path.changed?()
        rig.clock.advance(2500)
        XCTAssertTrue(socket.ended)
        XCTAssertEqual(rig.sockets.count, 2)
        XCTAssertFalse(store.accepts)
    }
}

extension Core2Tests {
    @MainActor func testOnlyReadersOfTheRequestedToolFollowItsDetail() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        let memory = FeedMemory()
        chat.open()
        let tool = FeedItem(id: "tool", kind: .tool, more: true)
        rig.current.snapshot(chat.id, items: [tool])
        memory.follow(chat.request.gen)
        @MainActor final class Count { var changes = 0 }
        let unrelated = Count(), same = Count()
        for n in 0..<100 {
            let row = FeedItem(id: "other\(n)", kind: .tool, more: true)
            _ = withObservationTracking { memory.detail(row, in: chat) } onChange: {
                MainActor.assumeIsolated { unrelated.changes += 1 }
            }
        }
        _ = withObservationTracking { memory.detail(tool, in: chat) } onChange: {
            MainActor.assumeIsolated { same.changes += 1 }
        }
        memory.load(tool, from: chat)
        XCTAssertEqual(unrelated.changes, 0)
        XCTAssertEqual(same.changes, 1)
        XCTAssertEqual(memory.detail(tool, in: chat), .loading)
        chat.close()
    }

    @MainActor func testReceiptTimeIsReadOnlyForADatedNotice() throws {
        let rig = Rig(), store = try rig.online()
        @MainActor final class Count { var changes = 0 }
        let count = Count()
        for _ in 0..<12 {
            _ = withObservationTracking {
                (store.hasInbox, LinkNotice(link: store.steadyLink, inboxAt: store.inboxAt, reason: store.waitingReason))
            } onChange: { MainActor.assumeIsolated { count.changes += 1 } }
            rig.clock.advance(100)
            rig.current.inbox([rig.card()])
        }
        XCTAssertEqual(count.changes, 0)
        rig.current.closed?(nil)
        XCTAssertGreaterThan(count.changes, 0)
        let notice = LinkNotice(link: .waiting(since: rig.clock.now), inboxAt: store.inboxAt)
        XCTAssertTrue(notice?.text.contains(Words.clock(rig.clock.now)) == true)
    }
}

@MainActor final class SendRepairTests: XCTestCase {
    func testReturningOrRetargetingAnUncertainSendCannotWriteWithoutAsking() throws {
        for putBack in [true, false] {
            let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
            chat.draft = "再看一眼"
            XCTAssertTrue(chat.send(.submit))
            let sent = try XCTUnwrap(rig.current.sent("send").first)
            let nonce = try XCTUnwrap(sent.nonce)
            rig.current.result(sent, "unknown")
            if putBack {
                XCTAssertTrue(chat.putBack(nonce))
                XCTAssertFalse(chat.send(.submit))
                XCTAssertEqual(chat.draft, sent.text)
            } else {
                var replacement = rig.card()
                replacement.key = "other"
                rig.current.inbox([replacement])
                XCTAssertFalse(chat.retarget(nonce, to: replacement))
            }
            XCTAssertEqual(rig.current.sent("send"), [sent])
            if putBack {
                let check = try XCTUnwrap(chat.sendCheck)
                XCTAssertTrue(SendTrouble.warning(check.card.title).contains("可能会重复"))
                XCTAssertTrue(chat.confirm(check) { XCTAssertTrue(chat.send(.submit)) })
                XCTAssertFalse(chat.confirm(check) { XCTFail("Confirmed twice") })
            } else {
                XCTAssertTrue(chat.retarget(nonce, to: try XCTUnwrap(store.card(rig.id)), confirmed: true))
                XCTAssertEqual(rig.current.sent("send").last?.key, "other")
            }
            XCTAssertEqual(rig.current.sent("send").count, 2)
            XCTAssertNotEqual(rig.current.sent("send").last?.nonce, nonce)
            XCTAssertEqual(chat.items.last?.mayDuplicate, true)
        }
    }

    func testConfirmationBelongsToTheShownDraftAndConversationAfterRelaunch() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.draft = "看看"
        chat.send(.submit)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        rig.current.result(sent, "unknown")
        XCTAssertTrue(chat.putBack(try XCTUnwrap(sent.nonce)))
        let restored = rig.make(), editor = restored.conversation(rig.id)
        rig.current.inbox([rig.card()])
        XCTAssertFalse(editor.send(.submit))
        let check = try XCTUnwrap(editor.sendCheck)
        editor.draft += "别的"
        XCTAssertFalse(editor.confirm(check) { XCTFail("New words") })
        editor.draft = "看看"
        try rig.current.recipient("codex", key: "new")
        XCTAssertTrue(editor.adoptDraft())
        XCTAssertFalse(editor.confirm(check) { XCTFail("New target") })
        XCTAssertFalse(editor.send(.fill))
        XCTAssertNil(editor.sendAfterStop())
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testAnExactEchoStillCountsAfterTheMacStopsShowingIt() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        chat.draft = "看看"
        XCTAssertTrue(chat.send(.submit))
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(sent.nonce)
        rig.current.snapshot(rig.id, items: [.init(id: "echo", kind: .user, text: sent.text, nonce: nonce)])
        rig.current.result(sent, "rejected")
        rig.current.snapshot(rig.id, gen: "new")
        let row = try XCTUnwrap(chat.items.first)
        XCTAssertEqual(SendTrouble(row, recovery: chat.recovery(nonce))?.steps, [])
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertFalse(chat.putBack(nonce))
        XCTAssertEqual(rig.current.sent("send"), [sent])
    }

    func testUnreadablePreviewsCannotAuthorizeSure() throws {
        for screen in [[], [""], [" ", "\t", "　"], ["\u{200B}"]] {
            let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
            chat.draft = "看看"
            chat.send(.submit)
            let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
            rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "unavailable", screen: screen))
            let row = try XCTUnwrap(chat.items.first)
            let shown = try XCTUnwrap(SendTrouble(row, recovery: chat.recovery(nonce)))
            XCTAssertTrue(shown.screen.isEmpty)
            XCTAssertFalse(shown.steps.contains(.go(.sure)))
            XCTAssertFalse(chat.retry(nonce, by: .sure))
        }
    }

    func testUnknownAfterTypingKeepsTheMacDraftForReadingOnly() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.draft = "看看"
        chat.send(.submit)
        let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "unknown", code: "draft", message: "请先核对", draft: "还在这里"))
        let row = try XCTUnwrap(chat.items.first)
        let shown = try XCTUnwrap(SendTrouble(row, recovery: chat.recovery(nonce)))
        XCTAssertEqual(shown.draft, "还在这里")
        XCTAssertEqual(row.refusal?.ways("draft"), [])
        XCTAssertEqual(shown.reason, "请先核对")
        XCTAssertEqual(shown.steps, [.again(twice: true), .putBack, .terminal])
        XCTAssertFalse(chat.retry(nonce, by: .join))
        XCTAssertFalse(chat.retry(nonce, by: .aside))
        XCTAssertTrue(chat.draft.isEmpty)
    }

    func testAStopThatStaysPendingReleasesItsHeldTextWithoutSending() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        var card = rig.card()
        card.state = .working
        card.turn = .working
        rig.current.inbox([card])
        rig.current.answerPings()
        let actions = Actions(store: store, toaster: Toaster())
        chat.draft = "先停下"
        XCTAssertTrue(actions.interrupt(card, with: chat))
        let stop = try XCTUnwrap(rig.current.sent("stop").first)
        rig.current.result(stop, "pending")
        rig.clock.advance(15_000)
        for _ in 0..<50 where actions.stopping.contains(rig.id) { await Task.yield() }
        XCTAssertFalse(actions.stopping.contains(rig.id))
        XCTAssertEqual(chat.items.first?.afterStop, false)
        guard case .failed = chat.items.first?.delivery else { return XCTFail("Held text stayed locked") }
        XCTAssertEqual(rig.current.sent("stop"), [stop])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testPendingAndReconnectCannotExtendAnAnswerOrStop() throws {
        for answer in [true, false] {
            for reconnect in [true, false] {
                let rig = Rig(), store = try rig.online()
                rig.current.answerPings()
                var card = rig.card()
                let prompt = Prompt(id: "ask", fp: "fp", kind: .choice, title: "哪一个？", options: [], freeText: true, assurance: .checked)
                card.state = answer ? .needsYou : .working
                if answer { card.prompt = prompt }
                rig.current.inbox([card])
                let pending = answer ? store.answer(prompt, in: rig.id, with: .text("第一个")) : store.stop(card)
                let kind = answer ? "answer" : "stop"
                let sent = try XCTUnwrap(rig.current.sent(kind).first)
                rig.clock.advance(1_000)
                if reconnect {
                    rig.current.closed?(nil)
                    rig.current.welcome()
                } else {
                    rig.current.result(sent, "pending")
                }
                rig.current.answerPings()
                rig.clock.advance(13_999)
                XCTAssertEqual(pending.state, .sending)
                XCTAssertFalse(rig.current.sent("outcome").isEmpty)
                rig.clock.advance(1)
                XCTAssertEqual(pending.state, .unknown)
                XCTAssertEqual(rig.sockets.flatMap { $0.sent(kind) }, [sent])
                if answer { XCTAssertEqual(store.conversation(rig.id).draft, "第一个") }
                rig.current.result(sent)
                XCTAssertEqual(pending.state, .unknown)
            }
        }
    }

    func testAColdLaunchStaysVisibleUntilCreationAndCannotBlockForever() throws {
        let rig = Rig(), store = try rig.online()
        _ = store.launch(.codex, like: nil, text: "先看看")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        store.scene(.background)
        rig.clock.advance(3_000)
        let restored = rig.make(), launches = Launches(store: restored)
        XCTAssertEqual(launches.running.map(\.text), ["先看看"])
        rig.current.welcome()
        let id = "term_started"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
        XCTAssertTrue(launches.running.isEmpty)
        rig.current.inbox([rig.card(id)])
        restored.scene(.background)
        rig.clock.advance(86_400_000)
        restored.scene(.active)
        rig.current.welcome()
        rig.current.inbox([rig.card(id)])
        let chat = restored.conversation(id)
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertTrue(rig.current.sent("outcome").contains { $0.nonces?.contains(nonce) == true })
        chat.draft = "下一条"
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["下一条"])
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
    }

    func testDisconnectedLaunchDoesNotBorrowAReplacementKey() throws {
        for created in [false, true] {
            for cardFirst in [false, true] {
                let rig = Rig(), store = try rig.online()
                _ = store.launch(.codex, like: nil, text: "先看看")
                let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
                let id = "term_started"
                if created { rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true)) }
                rig.current.closed?(nil)
                rig.current.welcome()
                var replacement = rig.card(id)
                replacement.key = "other"
                if cardFirst { rig.current.inbox([replacement]) }
                rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
                if !cardFirst { rig.current.inbox([replacement]) }
                let chat = store.conversation(id)
                XCTAssertEqual(chat.draft, "先看看")
                XCTAssertEqual(chat.draftTarget, .newConversation)
                XCTAssertFalse(chat.send(.submit))
                XCTAssertTrue(rig.current.sent("send").isEmpty)
            }
        }
    }

    func testWaitingAndFollowingRowsChangeOnlyWhenTheirStatusChanges() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        rig.current.answerPings()
        chat.draft = "先看看"
        chat.send(.submit)
        let first = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(first.nonce)
        let waiting = HostMessage(type: "result", id: rig.id, nonce: nonce, status: "pending", code: "waiting", message: "正在等输入框就绪")
        rig.current.emit(waiting)
        chat.draft = "下一条"
        chat.send(.submit)
        XCTAssertEqual(chat.items.map(\.deliveryMessage), ["正在等输入框就绪", "等上一条发出"])
        let revision = chat.revision
        rig.current.emit(waiting)
        rig.current.result(first, "pending")
        XCTAssertEqual(chat.revision, revision)
        XCTAssertFalse(chat.withdraw(nonce, toDraft: true))
        rig.clock.advance(3_000)
        XCTAssertTrue(rig.current.sent("outcome").contains { $0.nonces == [nonce] })
        XCTAssertFalse(chat.withdraw(nonce, toDraft: true))
        XCTAssertEqual(rig.current.sent("send"), [first])
        rig.current.result(first)
        XCTAssertEqual(chat.items.map(\.delivery), [.delivered, .sending])
        XCTAssertNil(chat.items.last?.deliveryMessage)
        rig.current.emit(waiting)
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["先看看", "下一条"])
    }

    func testWaitingSurvivesRestartAndOnlyAsksForTheOutcome() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.draft = "看看"
        chat.send(.submit)
        let first = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(first.nonce)
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "pending", code: "waiting", message: "正在等输入框就绪"))
        let restored = rig.make(), open = restored.conversation(rig.id)
        rig.current.inbox([rig.card()])
        XCTAssertEqual(open.items.first?.deliveryMessage, "正在等输入框就绪")
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.result(first, "rejected")
        XCTAssertEqual(open.items.first?.deliveryMessage, "请求已变化")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testCardKeepsOnlyKnownFallbackReasons() throws {
        let words = ["reopen": "这个窗口通过终端收发，重新打开这个对话后会直接连接",
                     "reconnecting": "正在重新连接，暂时通过终端收发", "terminal": "这个窗口通过终端收发"]
        for value in ["reopen", "reconnecting", "terminal", "future"] {
            let raw = #"{"id":"term_a","agent":"codex","title":"A","folder":"b","state":"idle","stateAt":1,"feed":"ready","fallback":"\#(value)"}"#
            let card = try JSONDecoder().decode(SessionCard.self, from: Data(raw.utf8))
            XCTAssertEqual(try encodedFields(card)["fallback"] as? String, value == "future" ? nil : value)
            XCTAssertEqual(card.fallback?.words, words[value])
            for delivery in [Delivery.unknown, .failed("没有发出去")] {
                let row = FeedItem(id: "r", kind: .user, delivery: delivery, deliveryMessage: "请核对")
                let reason = try XCTUnwrap(SendTrouble(row, recovery: .retry, fallback: card.fallback)?.reason)
                XCTAssertEqual(reason, value == "reopen" ? "请核对。" + (words["reopen"] ?? "") : "请核对")
            }
        }
    }
}

@MainActor final class DroppedSendTests: XCTestCase {
    private let reason = "打断时它还在排队，没有被读到"

    private func drop(_ nonce: String, in id: String = "term_a") throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"{"type":"result","id":"\#(id)","nonce":"\#(nonce)","status":"rejected","code":"dropped","late":true,"message":"\#(reason)"}"#))
    }

    func testAReturnedQueueEntryNeedsConfirmationAndItsOwnEcho() throws {
        for missedDrop in [false, true] {
            let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
            var card = rig.card()
            card.agent = .agy
            rig.current.inbox([card])
            chat.open()
            chat.draft = "first"
            XCTAssertTrue(chat.send(.submit))
            let sent = try XCTUnwrap(rig.current.sent("send").first), nonce = try XCTUnwrap(sent.nonce)
            rig.current.result(sent)
            if !missedDrop { rig.current.emit(try drop(nonce)) }
            let returned = HostMessage(type: "result", id: rig.id, nonce: nonce, status: "unknown", late: true, code: "restored")
            rig.current.emit(returned)
            let row = try XCTUnwrap(chat.items.first)
            XCTAssertEqual(row.delivery, .unknown)
            XCTAssertTrue(row.mayDuplicate)
            XCTAssertEqual(SendTrouble(row, recovery: chat.recovery(nonce))?.steps, [.again(twice: true), .putBack, .terminal])
            let saves = rig.disk.saves
            rig.current.emit(returned)
            XCTAssertEqual(rig.disk.saves, saves)
            let echo = FeedItem(id: "record", kind: .user, at: sent.madeAt, text: sent.text, nonce: nonce)
            rig.current.snapshot(rig.id, items: [echo])
            rig.current.emit(returned)
            XCTAssertTrue(store.stuck.isEmpty)
            XCTAssertEqual(chat.items, [echo])
            XCTAssertEqual(rig.current.sent("send"), [sent])
        }
    }

    func testTheRecordWinsWhenTheFirstAnswerIsAlreadyACorrection() throws {
        for echoFirst in [false, true] {
            let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
            var card = rig.card()
            card.agent = .agy
            rig.current.inbox([card])
            chat.open()
            chat.draft = "first"
            XCTAssertTrue(chat.send(.submit))
            let sent = try XCTUnwrap(rig.current.sent("send").first), nonce = try XCTUnwrap(sent.nonce)
            let echo = FeedItem(id: "record", kind: .user, at: sent.madeAt, text: sent.text, nonce: nonce)
            if echoFirst { rig.current.snapshot(rig.id, items: [echo]) }
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "unknown", code: "restored"))
            if !echoFirst { rig.current.snapshot(rig.id, items: [echo]) }
            XCTAssertEqual(chat.items, [echo])
            XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
            XCTAssertFalse(chat.retry(nonce))
        }
    }

    func testOnlyOneFailureWithoutDisturbingTheNextSend() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        for text in ["第一条", "第二条", "第三条"] {
            chat.draft = text
            XCTAssertTrue(chat.send(.submit))
        }
        let first = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(first.nonce), late = try drop(nonce)
        rig.current.result(first)
        let second = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(second.text, "第二条")
        rig.current.emit(late)
        XCTAssertEqual(chat.items.map(\.delivery), [.failed(reason), .sending, .queued])
        XCTAssertEqual(chat.items.map(\.text), ["第一条", "第二条", "第三条"])
        let trouble = try XCTUnwrap(SendTrouble(try XCTUnwrap(chat.items.first), recovery: chat.recovery(nonce)))
        XCTAssertEqual(trouble.reason, reason)
        XCTAssertEqual(trouble.steps, [.again(twice: false), .putBack])
        XCTAssertEqual(store.stuck[rig.id], Stuck(first: nonce, failed: 1))
        let saved = rig.disk.saves, revision = chat.revision
        rig.current.emit(late)
        XCTAssertEqual(rig.disk.saves, saved)
        XCTAssertEqual(chat.revision, revision)
        XCTAssertEqual(rig.current.sent("send"), [first, second])
        rig.current.result(second)
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["第一条", "第二条", "第三条"])
        XCTAssertTrue(chat.retry(nonce))
        rig.current.emit(late)
        XCTAssertTrue(store.stuck.isEmpty)
        XCTAssertEqual(chat.items.map(\.delivery), [.delivered, .sending, .queued])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["第一条", "第二条", "第三条", "第一条"])
        XCTAssertNotEqual(rig.current.sent("send").last?.nonce, nonce)
    }

    func testLateNoticeAfterRelaunchAndAfterReturningToTheEditor() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.draft = "第一条"
        chat.send(.submit)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(sent.nonce), late = try drop(nonce)
        rig.current.result(sent)
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(rig.disk.record))
        let second = rig.make()
        rig.current.inbox([rig.card()])
        rig.current.emit(late)
        XCTAssertEqual(second.conversation(rig.id).items.first?.delivery, .failed(reason))
        let third = rig.make(), open = third.conversation(rig.id)
        rig.current.inbox([rig.card()])
        XCTAssertEqual(open.items.first?.deliveryCode, "dropped")
        XCTAssertTrue(open.putBack(nonce))
        rig.current.emit(late)
        XCTAssertEqual(open.draft, sent.text)
        XCTAssertTrue(open.items.isEmpty)
        XCTAssertTrue(third.stuck.isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertTrue(open.send(.submit))
        XCTAssertNil(open.sendCheck)
    }

    func testOnlyTheNamedUnrecordedDeliveryCanChange() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.draft = "第一条"
        chat.send(.submit)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        let nonce = try XCTUnwrap(sent.nonce)
        rig.current.emit(try drop(nonce))
        XCTAssertEqual(chat.items.first?.delivery, .sending)
        rig.current.result(sent)
        let revision = chat.revision
        rig.current.emit(try drop("another"))
        rig.current.emit(try drop(nonce, in: "other"))
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce, status: "rejected", code: "dropped"))
        var other = try drop(nonce)
        other.code = "gone"
        rig.current.emit(other)
        other.code = "dropped"
        other.status = "unknown"
        rig.current.emit(other)
        XCTAssertEqual(chat.revision, revision)
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        rig.current.emit(try drop(nonce))
        XCTAssertEqual(chat.items.first?.delivery, .failed(reason))
    }

    func testTheRecordWinsInEitherOrderWithOrWithoutANonce() throws {
        for recordedFirst in [false, true] {
            for exact in [false, true] {
                let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
                chat.open()
                chat.draft = "第一条"
                chat.send(.submit)
                let sent = try XCTUnwrap(rig.current.sent("send").first)
                let nonce = try XCTUnwrap(sent.nonce), late = try drop(nonce)
                let row = FeedItem(id: "record", kind: .user, at: sent.madeAt, text: sent.text, nonce: exact ? nonce : nil)
                rig.current.result(sent)
                if recordedFirst { rig.current.snapshot(rig.id, items: [row]) }
                rig.current.emit(late)
                if !recordedFirst {
                    XCTAssertEqual(chat.items.first?.delivery, .failed(reason))
                    rig.current.snapshot(rig.id, items: [row])
                }
                rig.current.emit(late)
                XCTAssertEqual(chat.items, [row])
                XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
                XCTAssertTrue(store.stuck.isEmpty)
                XCTAssertFalse(chat.retry(nonce))
                XCTAssertFalse(chat.putBack(nonce))
                XCTAssertEqual(rig.current.sent("send"), [sent])
            }
        }
    }
}

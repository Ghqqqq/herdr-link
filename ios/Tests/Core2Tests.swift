import XCTest
import SwiftUI
@testable import HerdrLink

@MainActor final class ManualClock: LinkClock {
    private var time: Int64 = 1_790_000_000_000
    private var nextID = 0
    private var tasks: [Int: (date: Int64, run: @MainActor () -> Void)] = [:]
    var now: Date { Date(timeIntervalSince1970: Double(time) / 1000) }

    func after(_ delay: TimeInterval, _ action: @escaping @MainActor () -> Void) -> LinkTimer {
        nextID += 1
        let id = nextID
        tasks[id] = (time + Int64((delay * 1000).rounded()), action)
        return LinkTimer { [weak self] in self?.tasks[id] = nil }
    }

    func advance(_ milliseconds: Int) {
        let target = time + Int64(milliseconds)
        while let next = tasks.min(by: { ($0.value.date, $0.key) < ($1.value.date, $1.key) }),
              next.value.date <= target {
            time = next.value.date
            tasks[next.key] = nil
            next.value.run()
        }
        time = target
    }
}

@MainActor final class TestPath: LinkPath {
    var changed: (@MainActor () -> Void)?
    func start(_ changed: @escaping @MainActor () -> Void) { self.changed = changed }
    func stop() { changed = nil }
}

@MainActor final class TestDisk: CoreDisk {
    var record: PhoneRecord?
    var snapshot: InboxCache?
    var cached: ((InboxCache) -> Void)?
    var holdLoad = false
    var finishLoad: (() -> Void)?
    var holdWrites = false
    var failWrites = false
    var withdrawals = 0
    var writes: [(@MainActor (Bool) -> Void)] = []
    var flushes = 0
    var saves = 0

    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        if holdLoad { finishLoad = { [weak self] in receive(self?.record, self?.snapshot) } }
        else { receive(record, snapshot) }
    }

    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void) {
        saves += 1
        if failWrites { completion(false); return }
        self.record = record
        if holdWrites { writes.append(completion) }
        else { completion(true) }
    }

    func withdraw(_ record: PhoneRecord) -> Bool {
        withdrawals += 1
        guard !failWrites else { return false }
        self.record = record
        return true
    }

    func cache(_ snapshot: InboxCache) { self.snapshot = snapshot; cached?(snapshot) }
    func flush() { flushes += 1 }
    func erase() throws { record = nil; snapshot = nil }
}

@MainActor final class TestChannel: LiveSocket {
    var tunnelRoute = TunnelRoute.external
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    var writes: [PhoneMessage] = []
    var onWrite: ((PhoneMessage) -> Void)?
    var onStart: (() -> Void)?
    var ended = false
    var acceptingWrites = true
    func offer(_ command: PhoneMessage) -> Bool {
        guard acceptingWrites else { return false }
        write(command)
        return true
    }
    func start() { onStart?(); opened?() }
    func write(_ command: PhoneMessage) { writes.append(command); onWrite?(command) }
    func end() { ended = true }
    func emit(_ event: HostMessage) { received?(event) }
    func sent(_ type: String) -> [PhoneMessage] { writes.filter { $0.type == type } }
    func welcome() { emit(HostMessage(type: "welcome")) }
    func inbox(_ cards: [SessionCard] = [], rtt: Int = 600) {
        emit(HostMessage(type: "inbox", sessions: cards, usage: [], route: "direct", rtt: rtt))
    }
    func snapshot(_ id: String, items: [FeedItem] = [], gen: String = "g1", more: Bool = false) {
        emit(HostMessage(type: "feed.snapshot", id: id, gen: gen, cursor: "c1", items: items, hasMore: more, turn: .idle))
    }
    func result(_ message: PhoneMessage, _ status: String = "delivered") {
        emit(HostMessage(type: "result", id: message.id, nonce: message.nonce, status: status, message: "请求已变化"))
    }
}

@MainActor final class Rig {
    let clock = ManualClock()
    let path = TestPath()
    let disk = TestDisk()
    var sockets: [TestChannel] = []
    var onStart: (() -> Void)?
    var current: TestChannel { sockets.last! }
    var jitter: Double = 0.25
    let address = "100.95.2.3"
    let id = "term_a"

    func make(disk: CoreDisk? = nil) -> AppStore {
        AppStore(clock: clock, path: path, disk: disk ?? self.disk, jitter: { self.jitter }) { _ in
            let socket = TestChannel()
            socket.onStart = self.onStart
            self.sockets.append(socket)
            return socket
        }
    }

    func online() throws -> AppStore {
        let store = make()
        try store.pair(address)
        current.welcome()
        current.inbox([card()])
        return store
    }

    func card(_ id: String = "term_a", at: Int64 = 1) -> SessionCard {
        SessionCard(id: id, agent: .codex, title: "测试", folder: "Atlas", state: .idle,
                    stateAt: at, lastItem: "i1", feed: .ready)
    }
}

final class Core2Tests: XCTestCase {
    @MainActor func testColdRestorePublishesBeforeOpeningAndResumesCursor() throws {
        let rig = Rig()
        let row = FeedItem(id: "i1", kind: .assistant, text: "缓存")
        let feed = SavedFeed(gen: "g1", cursor: "c9", items: [row], hasMore: true, turn: .working)
        rig.disk.holdLoad = true
        rig.disk.snapshot = InboxCache(address: rig.address, sessions: [rig.card()], inboxAt: rig.clock.now, feeds: [rig.id: feed])
        rig.disk.record = PhoneRecord(address: rig.address, focus: rig.id, drafts: [rig.id: "继续写"])
        let store = rig.make()
        XCTAssertTrue(rig.sockets.isEmpty)
        let beforeLoad = store.conversation(rig.id)
        var inspected = false
        rig.onStart = { [weak store, weak rig] in
            guard let store, let rig else { return XCTFail("Lost store before opening") }
            inspected = true
            XCTAssertEqual(store.sessions, [rig.card()])
            XCTAssertEqual(store.inboxAt, rig.clock.now)
            XCTAssertEqual(store.focus, rig.id)
            let chat = store.conversation(rig.id)
            XCTAssertTrue(chat === beforeLoad)
            XCTAssertEqual(chat.items, [row])
            XCTAssertEqual(chat.draft, "继续写")
            XCTAssertTrue(chat.isStale)
            XCTAssertEqual(chat.turn, .working)
        }
        rig.disk.finishLoad?()
        XCTAssertTrue(inspected)
        let hello = try XCTUnwrap(rig.current.writes.first)
        XCTAssertEqual(hello.type, "hello")
        XCTAssertEqual(hello.client, "ios-2")
        XCTAssertEqual(hello.open, FeedRequest(id: rig.id, gen: "g1", cursor: "c9"))
        rig.current.welcome()
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c10", items: [], turn: .idle))
        XCTAssertFalse(store.conversation(rig.id).isStale)
        XCTAssertEqual(store.conversation(rig.id).turn, .idle)
    }

    @MainActor func testThreeRapidSendsAt600msReplaceInPlaceOnce() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let chat = store.conversation(rig.id)
        chat.open()
        socket.snapshot(rig.id)
        let texts = ["相同的文字", "相同的文字", "第三条"]
        var replies: [LinkTimer] = []
        var accepted = Set<String>()
        socket.onWrite = { [weak socket, weak rig] message in
            guard let rig, let socket, message.type == "send", let nonce = message.nonce else { return }
            XCTAssertTrue(accepted.insert(nonce).inserted)
            XCTAssertEqual(rig.disk.record?.outbox.first(where: { $0.nonce == nonce })?.delivery, .sending)
            let index = accepted.count - 1
            replies.append(rig.clock.after(0.6) { [weak socket] in
                guard let socket else { return }
                let row = FeedItem(id: "m\(index)", kind: .user, at: rig.clock.now.linkMilliseconds, text: message.text,
                                   nonce: index == 1 ? nil : nonce)
                let echo = HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c\(index)", items: [row], turn: .idle)
                if index == 1 { socket.result(message) }
                socket.emit(echo)
                socket.emit(echo)
                if index != 1 {
                    XCTAssertEqual(socket.sent("send").count, index + 1)
                    socket.result(message)
                }
            })
        }
        for text in texts {
            chat.draft = text
            chat.send(.submit)
            XCTAssertEqual(chat.draft, "")
            XCTAssertEqual(chat.items.last?.text, text)
        }
        let localIDs = chat.items.map(\.id)
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.sending, .queued, .queued])
        XCTAssertEqual(socket.sent("send").count, 1)
        for index in texts.indices {
            rig.clock.advance(599)
            XCTAssertEqual(chat.items[index].id, localIDs[index])
            rig.clock.advance(1)
            XCTAssertEqual(chat.items.map(\.text), texts)
            XCTAssertEqual(chat.items[index].id, "m\(index)")
            XCTAssertNil(chat.items[index].delivery)
            XCTAssertEqual(Array(chat.items.dropFirst(index + 1).map(\.id)), Array(localIDs.dropFirst(index + 1)))
        }
        XCTAssertEqual(accepted.count, 3)
        XCTAssertEqual(socket.sent("send").map(\.text), texts)
        XCTAssertEqual(socket.sent("ping").count, 3)
        XCTAssertTrue(try XCTUnwrap(rig.disk.record?.outbox).isEmpty)
        socket.onWrite = nil
        replies.removeAll()
    }

    @MainActor func testWriteBarrierIndependentQueuesAndCancellation() throws {
        let rig = Rig()
        let store = try rig.online()
        rig.current.inbox([rig.card(), rig.card("term_b"), rig.card("term_c")])
        let chat = store.conversation(rig.id)
        let other = store.conversation("term_b")
        chat.draft = "保存后才能发送"
        rig.disk.holdWrites = true
        chat.send(.submit)
        XCTAssertEqual(chat.items.first?.delivery, .queued)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.disk.holdWrites = false
        rig.disk.writes.removeFirst()(true)
        XCTAssertEqual(chat.items.first?.delivery, .sending)
        XCTAssertFalse(chat.cancelQueued(try XCTUnwrap(chat.items.first?.nonce)))
        chat.draft = "撤回"
        chat.send(.fill)
        XCTAssertTrue(chat.cancelQueued(try XCTUnwrap(chat.items.last?.nonce)))
        other.draft = "另一会话"
        other.send(.submit)
        XCTAssertEqual(rig.current.sent("send").compactMap(\.id), [rig.id, other.id])
        XCTAssertEqual(chat.items.count, 1)
        let third = store.conversation("term_c")
        third.draft = "无法保存"
        rig.disk.holdWrites = true
        third.send(.submit)
        rig.disk.writes.removeFirst()(false)
        guard case .failed(let reason) = third.items.first?.delivery else { return XCTFail("Disk failure was hidden") }
        XCTAssertFalse(reason.isEmpty)
        XCTAssertEqual(rig.current.sent("send").count, 2)
    }

    @MainActor func testLossResendsOnlyOriginalSendAndQueriesOutcomes() throws {
        let rig = Rig()
        let store = try rig.online()
        let old = rig.current
        let chat = store.conversation(rig.id)
        chat.draft = "请检查"
        chat.send(.submit)
        let sent = try XCTUnwrap(old.sent("send").first)
        let prompt = Prompt(id: "p1", fp: "fp", kind: .text, title: "名字", options: [], freeText: true, assurance: .checked)
        var card = rig.card()
        card.state = .needsYou
        card.prompt = prompt
        var working = rig.card("term_b")
        working.state = .working
        working.turn = .working
        old.inbox([card, working])
        let actions = [store.answer(prompt, in: rig.id, with: .text("回答")), store.stop(working),
                       store.launch(.claude, like: rig.id), store.rename(rig.id, to: "改名")]
        let kinds = ["answer", "stop", "launch", "rename"]
        let nonces = try kinds.map { try XCTUnwrap(old.sent($0).first?.nonce) }
        XCTAssertEqual(old.sent("answer").first?.fp, prompt.fp)
        XCTAssertEqual(old.sent("answer").first?.prompt, prompt.id)
        let terminal = store.terminal(rig.id)
        terminal.open(cols: 48, rows: 30)
        old.emit(HostMessage(type: "term.ready", id: rig.id))
        terminal.key(.enter)
        terminal.text("a")
        XCTAssertEqual(old.sent("term.key").first?.n, 1)
        XCTAssertEqual(old.sent("term.text").first?.n, 2)
        old.closed?(nil)
        XCTAssertTrue(old.ended)
        XCTAssertFalse(terminal.ready)
        XCTAssertEqual(store.link, .connecting)
        old.result(sent, "rejected")
        let next = rig.current
        next.welcome()
        XCTAssertEqual(next.sent("send"), [sent])
        XCTAssertEqual(Set(try XCTUnwrap(next.sent("outcome").first?.nonces)), Set(nonces))
        for kind in kinds + ["term.key", "term.text"] { XCTAssertTrue(next.sent(kind).isEmpty) }
        next.result(sent)
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        for (index, nonce) in nonces.enumerated() {
            next.emit(HostMessage(type: "result", id: index == 1 ? working.id : rig.id, nonce: nonce,
                                  status: ["rejected", "unknown", "delivered", "delivered"][index], message: "提示已改变"))
        }
        XCTAssertEqual(actions.map(\.state), [.rejected("提示已改变"), .unknown, .done, .done])
        next.closed?(nil)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertTrue(rig.current.sent("outcome").isEmpty)
    }

    @MainActor func testExpirationAndExplicitRetryPreserveLaterDraft() throws {
        let rig = Rig()
        let store = try rig.online()
        store.scene(.background)
        let chat = store.conversation(rig.id)
        chat.draft = "等待"
        chat.send(.submit)
        let old = try XCTUnwrap(chat.items.first?.nonce)
        rig.clock.advance(43_199_999)
        XCTAssertEqual(chat.items.first?.delivery, .queued)
        rig.clock.advance(1)
        guard case .failed(let reason) = chat.items.first?.delivery else { return XCTFail("Did not expire") }
        XCTAssertTrue(reason.contains("12"))
        store.scene(.active)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        chat.draft = "保留"
        chat.retry(old)
        let retry = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertNotEqual(retry.nonce, old)
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], "保留")
        rig.current.result(retry, "unknown")
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(chat.items.first?.delivery, .unknown)
        chat.retry(try XCTUnwrap(retry.nonce))
        XCTAssertNotEqual(rig.current.sent("send").first?.nonce, retry.nonce)
    }
}

extension Core2Tests {
    @MainActor func testRetryScheduleWaitingPathResetAndRefusal() throws {
        let rig = Rig()
        let store = rig.make()
        let start = rig.clock.now
        try store.pair(rig.address)
        rig.current.closed?(nil)
        XCTAssertEqual(rig.sockets.count, 2)
        for delay in [500, 1000, 2000, 4000, 8000, 15_250, 15_250] {
            let count = rig.sockets.count
            rig.current.closed?(nil)
            if delay == 2000 {
                rig.clock.advance(499)
                XCTAssertEqual(store.link, .connecting)
                rig.clock.advance(1)
                XCTAssertEqual(store.link, .waiting(since: start))
                rig.clock.advance(1499)
            } else {
                rig.clock.advance(delay - 1)
            }
            XCTAssertEqual(rig.sockets.count, count)
            rig.clock.advance(1)
            XCTAssertEqual(rig.sockets.count, count + 1)
        }
        let count = rig.sockets.count
        rig.current.closed?(nil)
        rig.path.changed?()
        XCTAssertEqual(rig.sockets.count, count + 1)
        XCTAssertEqual(store.link, .connecting)
        rig.current.closed?(nil)
        XCTAssertEqual(rig.sockets.count, count + 2)
        rig.current.closed?(403)
        XCTAssertEqual(store.link, .connecting)
        rig.clock.advance(1499)
        XCTAssertEqual(rig.sockets.count, count + 2)
        rig.clock.advance(1)
        XCTAssertEqual(rig.sockets.count, count + 3)
        rig.current.closed?(403)
        guard case .refused(let message) = store.link else { return XCTFail("Expected two refusals") }
        XCTAssertFalse(message.isEmpty)
        let refused = store.link
        rig.clock.advance(59_999)
        XCTAssertEqual(rig.sockets.count, count + 3)
        rig.clock.advance(1)
        XCTAssertEqual(rig.sockets.count, count + 4)
        XCTAssertEqual(store.link, refused)
        rig.current.closed?(403)
        rig.clock.advance(1500)
        XCTAssertEqual(rig.sockets.count, count + 4)
        rig.path.changed?()
        XCTAssertEqual(rig.sockets.count, count + 5)
        rig.current.closed?(nil)
        XCTAssertEqual(store.link, refused)
        store.refresh()
        XCTAssertEqual(rig.sockets.count, count + 6)
        rig.current.closed?(503)
        XCTAssertEqual(store.link, refused)
        store.lingers = { nil }
        store.scene(.background)
        rig.clock.advance(90_000)
        XCTAssertEqual(rig.sockets.count, count + 6)
        store.scene(.inactive)
        store.scene(.active)
        XCTAssertEqual(rig.sockets.count, count + 7)
        XCTAssertEqual(store.link, refused)
        rig.current.welcome()
        XCTAssertTrue(store.isOnline)
        rig.current.closed?(403)
        XCTAssertEqual(store.link, .connecting)
        rig.clock.advance(1500)
        XCTAssertEqual(rig.sockets.count, count + 8)
        rig.current.welcome()
        XCTAssertTrue(store.isOnline)
        try store.pair(rig.address)
        XCTAssertEqual(rig.sockets.count, count + 9)
    }

    @MainActor func testPictureCanHoldPongForTenSecondsAlsoOnReturn() async throws {
        for returning in [false, true] {
            let rig = Rig(), store = try rig.online()
            let chat = store.conversation(rig.id), socket = rig.current
            chat.open()
            socket.snapshot(rig.id)
            socket.onWrite = { [weak socket] command in
                guard command.type == "feed.picture", let socket else { return }
                if returning {
                    store.scene(.background)
                    store.scene(.active)
                    XCTAssertFalse(store.accepts)
                } else { rig.clock.advance(10_000) }
                let ping = socket.sent("ping").last?.t
                XCTAssertNotNil(ping)
                rig.clock.advance(10_000)
                XCTAssertFalse(socket.ended)
                socket.emit(HostMessage(type: "feed.picture", id: rig.id, nonce: command.nonce, jpeg: "YQ=="))
                if returning { XCTAssertFalse(store.accepts) }
                socket.emit(HostMessage(type: "pong", t: ping))
            }
            let data = try await chat.picture(at: "picture.jpg", .full)
            socket.onWrite = nil
            XCTAssertEqual(data, Data([97]))
            XCTAssertTrue(store.accepts)
            XCTAssertEqual(rig.sockets.count, 1)
            chat.draft = "还在吗"
            XCTAssertTrue(chat.send(.submit))
            rig.clock.advance(2999)
            XCTAssertFalse(socket.ended)
            rig.clock.advance(1)
            XCTAssertTrue(socket.ended)
        }
    }

    @MainActor func testWallpaperCanHoldPongWithoutAnOpenConversation() async throws {
        let rig = Rig(), store = try rig.online(), socket = rig.current
        socket.emit(HostMessage(type: "welcome", features: ["look.picture"]))
        rig.clock.advance(9000)
        socket.onWrite = { [weak socket] command in
            guard command.type == "look.picture", let socket else { return }
            rig.clock.advance(1000)
            let ping = socket.sent("ping").last?.t
            rig.clock.advance(10_000)
            socket.emit(HostMessage(type: "look.picture", nonce: command.nonce, jpeg: "YQ=="))
            socket.emit(HostMessage(type: "pong", t: ping))
        }
        let answer = await store.picture("wallpaper", stamp: nil)
        socket.onWrite = nil
        XCTAssertEqual(answer?.jpeg, "YQ==")
        XCTAssertFalse(socket.ended)
    }

    @MainActor func testTrafficRenewsDeadlineButWritingMoreDoesNot() throws {
        let rig = Rig(), store = try rig.online()
        let socket = rig.current, chat = store.conversation(rig.id)
        chat.draft = "先发"
        XCTAssertTrue(chat.send(.submit))
        rig.clock.advance(2000)
        socket.inbox([rig.card()])
        rig.clock.advance(2000)
        _ = store.rename(rig.id, to: "新的名字")
        XCTAssertEqual(socket.sent("ping").count, 2)
        rig.clock.advance(999)
        XCTAssertFalse(socket.ended)
        rig.clock.advance(1)
        XCTAssertTrue(socket.ended)
    }

    @MainActor func testSnapshotRequestedDuringProbeGetsFifteenSecondsOfSilence() throws {
        let rig = Rig(), store = try rig.online()
        let socket = rig.current
        rig.clock.advance(10_000)
        XCTAssertEqual(socket.sent("ping").count, 1)
        store.conversation(rig.id).open()
        rig.clock.advance(9000)
        socket.inbox([rig.card()])
        rig.clock.advance(14_999)
        XCTAssertFalse(socket.ended)
        rig.clock.advance(1)
        XCTAssertTrue(socket.ended)
    }

    @MainActor func testBackgroundGraceForegroundProbeAndDeadlines() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        store.scene(.background)
        XCTAssertEqual(rig.disk.flushes, 1)
        rig.clock.advance(2999)
        XCTAssertFalse(socket.ended)
        store.scene(.active)
        XCTAssertEqual(socket.sent("ping").count, 1)
        rig.clock.advance(2499)
        XCTAssertFalse(socket.ended)
        rig.clock.advance(1)
        XCTAssertTrue(socket.ended)
        XCTAssertEqual(rig.sockets.count, 2)
        let second = rig.current
        second.welcome()
        store.scene(.background)
        rig.clock.advance(3000)
        XCTAssertTrue(second.ended)
        rig.clock.advance(40_000)
        XCTAssertEqual(rig.sockets.count, 2)
        store.scene(.active)
        XCTAssertEqual(rig.sockets.count, 3)
        let third = rig.current
        third.welcome()
        store.scene(.background)
        store.scene(.active)
        let ping = try XCTUnwrap(third.sent("ping").last?.t)
        rig.clock.advance(1100)
        third.emit(HostMessage(type: "pong", t: ping))
        XCTAssertEqual(store.link, .online(.init(kind: .unknown, rtt: 1100)))
        rig.clock.advance(8899)
        XCTAssertEqual(third.sent("ping").count, 1)
        rig.clock.advance(1)
        XCTAssertEqual(third.sent("ping").count, 2)
        third.emit(HostMessage(type: "pong", t: ping))
        rig.clock.advance(4399)
        XCTAssertFalse(third.ended)
        rig.clock.advance(1)
        XCTAssertTrue(third.ended)
        let fourth = rig.current
        fourth.welcome()
        fourth.inbox([rig.card()])
        let chat = store.conversation(rig.id)
        chat.draft = "探测"
        chat.send(.submit)
        XCTAssertEqual(fourth.sent("ping").count, 1)
        rig.clock.advance(2999)
        XCTAssertFalse(fourth.ended)
        rig.clock.advance(1)
        XCTAssertTrue(fourth.ended)
    }

    @MainActor func testPagingSurvivesFeedNoneAndSameGenerationDelta() async throws {
        let rig = Rig(), store = try rig.online(), socket = rig.current
        let chat = store.conversation(rig.id)
        chat.open()
        socket.snapshot(rig.id, items: [.init(id: "anchor", kind: .assistant)], more: true)
        socket.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        chat.close()
        chat.open()
        XCTAssertEqual(socket.sent("feed.open").last?.cursor, "c1")
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [], turn: .idle))
        XCTAssertNil(chat.unavailable)
        socket.onWrite = { [weak socket] request in
            if request.type == "feed.before" {
                socket?.emit(HostMessage(type: "feed.page", id: request.id, gen: request.gen, items: [.init(id: "earlier", kind: .user)],
                                         hasMore: true, nonce: request.nonce))
            }
        }
        await chat.loadOlder()
        XCTAssertEqual(socket.sent("feed.before").map(\.before), ["anchor"])
        XCTAssertEqual(chat.items.map(\.id), ["earlier", "anchor"])
        socket.snapshot(rig.id, items: [.init(id: "new", kind: .user)], gen: "new")
        await chat.loadOlder()
        XCTAssertFalse(chat.hasMore)
        XCTAssertEqual(socket.sent("feed.before").count, 1)
    }

    @MainActor func testGenerationChangePagingDetailsAndLocalTextMatching() async throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        let socket = rig.current
        chat.open()
        socket.snapshot(rig.id, items: [FeedItem(id: "old", kind: .notice)])
        chat.draft = "相同的文字"
        chat.send(.submit)
        chat.draft = "接着写"
        let local = try XCTUnwrap(chat.items.last)
        let tool = FeedItem(id: "run", kind: .tool, label: "测试", more: true)
        let prior = FeedItem(id: "prior", kind: .user, at: rig.clock.now.linkMilliseconds - 1, text: local.text)
        socket.snapshot(rig.id, items: [prior, tool], gen: "g2", more: true)
        XCTAssertTrue(chat === store.conversation(rig.id))
        XCTAssertEqual(chat.items, [prior, tool, local])
        XCTAssertEqual(chat.draft, "接着写")
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "bad", items: [], turn: .working))
        XCTAssertEqual(chat.turn, .idle)
        socket.onWrite = { [weak socket] message in
            switch message.type {
            case "feed.before":
                XCTAssertEqual(message.gen, "g2")
                XCTAssertEqual(message.before, "prior")
                let older = FeedItem(id: "first", kind: .assistant)
                socket?.emit(HostMessage(type: "feed.page", id: message.id, gen: "g2", items: [older, older, prior],
                                         hasMore: false, nonce: message.nonce))
            case "feed.detail":
                XCTAssertEqual(message.item, "run")
                socket?.emit(HostMessage(type: "feed.detail", id: message.id, gen: "g2", nonce: message.nonce,
                                         item: "run", body: "完成", diff: false, truncated: false))
            default: break
            }
        }
        await chat.loadOlder()
        XCTAssertEqual(chat.items.map(\.id), ["first", "prior", "run", local.id])
        XCTAssertFalse(chat.hasMore)
        let detail = try await chat.detail(tool)
        XCTAssertEqual(detail, ItemDetail(body: "完成", diff: false, truncated: false))
        let update = FeedItem(id: "run", kind: .tool, state: .ok)
        let echo = FeedItem(id: "echo", kind: .user, at: rig.clock.now.linkMilliseconds + 1, text: local.text)
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g2", cursor: "next",
                                items: [update, echo, echo], turn: .working))
        XCTAssertEqual(chat.items.map(\.id), ["first", "prior", "run", "echo"])
        XCTAssertEqual(chat.items[2], update)
        socket.emit(HostMessage(type: "live", id: rig.id, lines: ["1", "2", "3", "4"]))
        XCTAssertEqual(chat.live, ["1", "2", "3"])
        socket.emit(HostMessage(type: "feed.none", id: rig.id, reason: .ambiguous))
        XCTAssertEqual(chat.unavailable, .ambiguous)
        XCTAssertTrue(chat.live.isEmpty)
    }

    @MainActor func testProtectedFilesRestoreQueuedAndAttemptedThenForget() async throws {
        let rig = Rig()
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: directory) }
        let disk = ProtectedDisk(directory: directory)
        // Flush both file queues, then drain completions already enqueued on
        // the main queue. This avoids assuming a specific Task scheduling order.
        func drain() async {
            disk.flush()
            await withCheckedContinuation { continuation in
                DispatchQueue.main.async { continuation.resume() }
            }
        }
        let first = rig.make(disk: disk)
        try first.pair(rig.address)
        await drain()
        XCTAssertFalse(first.isRestoring)
        let socket = rig.current
        socket.inbox([rig.card()])
        first.markRead(rig.id)
        let chat = first.conversation(rig.id)
        chat.open()
        let row = FeedItem(id: "i1", kind: .user, text: "历史")
        socket.snapshot(rig.id, items: [row])
        chat.draft = "已写入"
        chat.send(.submit)
        await drain()
        let original = try XCTUnwrap(socket.sent("send").first)
        chat.draft = "待发"
        chat.send(.fill)
        chat.draft = "草稿"
        first.scene(.background)
        rig.clock.advance(3000)
        await drain()
        for entry in ["phone", "inbox"] {
            let url = directory.appending(path: entry)
            let values = try url.resourceValues(forKeys: [.isExcludedFromBackupKey])
            XCTAssertEqual(values.isExcludedFromBackup, true)
            let protection = try url.resourceValues(forKeys: [.fileProtectionKey])
            XCTAssertEqual(protection.fileProtection, .completeUntilFirstUserAuthentication)
        }
        let second = rig.make(disk: disk)
        await drain()
        XCTAssertFalse(second.isRestoring)
        XCTAssertEqual(second.pairedAddress, rig.address)
        XCTAssertEqual(second.sessions, [rig.card()])
        XCTAssertFalse(second.isUnread(rig.id))
        XCTAssertEqual(second.focus, rig.id)
        let restored = second.conversation(rig.id)
        XCTAssertEqual(restored.draft, "草稿")
        XCTAssertEqual(restored.items.first, row)
        XCTAssertEqual(restored.items.compactMap(\.delivery), [.sending, .queued])
        XCTAssertFalse(restored.cancelQueued(try XCTUnwrap(original.nonce)))
        rig.current.welcome()
        await drain()
        XCTAssertEqual(rig.current.sent("send"), [original])
        rig.current.result(original)
        await drain()
        XCTAssertEqual(rig.current.sent("send").last?.mode, .fill)
        second.forget()
        XCTAssertTrue(restored.items.isEmpty)
        XCTAssertTrue(restored.draft.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.path))
        XCTAssertEqual(second.link, .none)
        XCTAssertNil(second.pairedAddress)
        XCTAssertNil(second.focus)
        XCTAssertTrue(second.sessions.isEmpty)
        let third = rig.make(disk: disk)
        await drain()
        XCTAssertFalse(third.isRestoring)
        XCTAssertNil(third.pairedAddress)
        XCTAssertTrue(third.conversation(rig.id).items.isEmpty)
    }

    func testCacheBoundsOnEncodedBytesAndRecency() throws {
        var cache = InboxCache(address: "100.80.1.2")
        let large = String(repeating: "x", count: 24_000)
        let rows = (0..<82).map { FeedItem(id: "m\($0)", kind: .assistant, text: large) }
        for index in 0..<13 {
            let id = "term_\(index)"
            cache.sessions.append(SessionCard(id: id, agent: .claude, title: "标题", folder: "App", state: .done,
                                              stateAt: Int64(20 - index), lastAt: Int64(index), feed: .ready))
            cache.feeds[id] = SavedFeed(gen: "g", cursor: "c", items: rows, hasMore: false, turn: .idle)
        }
        cache.trim()
        XCTAssertEqual(cache.feeds.count, 12)
        XCTAssertNil(cache.feeds["term_0"])
        XCTAssertEqual(cache.feeds["term_1"]?.items.count, 80)
        let bytes = try cache.encoded()
        XCTAssertLessThanOrEqual(bytes.count, 20_000_000)
        let restored = try JSONDecoder().decode(InboxCache.self, from: bytes)
        XCTAssertEqual(restored.sessions.count, 13)
        XCTAssertLessThan(restored.feeds.count, 12)
        let latest = try XCTUnwrap(restored.feeds["term_12"])
        XCTAssertTrue(latest.hasMore)
        XCTAssertEqual(latest.items.count, 80)
        XCTAssertEqual(latest.items.first?.id, "m2")
        XCTAssertEqual(latest.items.last?.id, "m81")
    }
}

extension Core2Tests {
    @MainActor func testDemoAtEverySupportedDelay() async throws {
        for ms in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(ms))
            XCTAssertTrue(store.isDemo)
            rig.clock.advance(ms - 1)
            XCTAssertTrue(store.sessions.isEmpty)
            rig.clock.advance(1)
            let cards = store.sessions
            // A list only opens after a command.
            XCTAssertEqual(Set(cards.compactMap { $0.prompt?.kind }), Set(Prompt.Kind.allCases).subtracting([.menu]))
            XCTAssertTrue(store.usage.contains { ($0.week ?? 100) < 15 })
            let working = try XCTUnwrap(cards.first { $0.state == .working })
            let chat = store.conversation(working.id)
            chat.open()
            rig.clock.advance(ms)
            XCTAssertEqual(chat.turn, .working)
            XCTAssertFalse(chat.live.isEmpty)
            XCTAssertEqual(Set(chat.items.map(\.kind)), Set(FeedItem.Kind.allCases))
            let edit = try XCTUnwrap(chat.items.first { $0.kind == .edit })
            Task { @MainActor in rig.clock.advance(ms) }
            let diff = try await chat.detail(edit)
            XCTAssertTrue(diff.diff)
            XCTAssertTrue(diff.body.contains("@@"))
            Task { @MainActor in rig.clock.advance(ms) }
            await chat.loadOlder()
            XCTAssertFalse(chat.hasMore)
            XCTAssertGreaterThan(chat.items.count, 60)
            let stopped = store.stop(working.id)
            rig.clock.advance(ms)
            XCTAssertEqual(stopped.state, .done)
            XCTAssertEqual(chat.turn, .idle)
            for card in cards {
                guard let prompt = card.prompt else { continue }
                let response: Answer = prompt.kind == .text ? .text("冬天") : .option(try XCTUnwrap(prompt.options.first?.id))
                let reply = store.answer(prompt, in: card.id, with: response)
                XCTAssertEqual(reply.state, .sending)
                rig.clock.advance(ms)
                if prompt.kind == .text {
                    guard case .rejected(let reason) = reply.state else { return XCTFail("Expected rejected answer") }
                    XCTAssertFalse(reason.isEmpty)
                    let replacement = try XCTUnwrap(store.sessions.first { $0.id == card.id }?.prompt)
                    XCTAssertNotEqual(replacement.fp, prompt.fp)
                    let accepted = store.answer(replacement, in: card.id, with: response)
                    rig.clock.advance(ms)
                    XCTAssertEqual(accepted.state, .done)
                } else { XCTAssertEqual(reply.state, .done) }
            }

            let shell = try XCTUnwrap(cards.first { $0.agent == .shell })
            let terminal = store.terminal(shell.id)
            XCTAssertTrue(terminal === store.terminal(shell.id))
            var frames: [TerminalLink.Frame] = []
            terminal.onFrame = { frames.append($0) }
            terminal.open(cols: 48, rows: 30)
            rig.clock.advance(ms)
            XCTAssertTrue(terminal.ready)
            XCTAssertEqual(terminal.lastSequence, 0)
            terminal.text("ls")
            terminal.key(.enter)
            terminal.resize(cols: 60, rows: 32)
            terminal.history(10)
            rig.clock.advance(ms)
            XCTAssertEqual(terminal.lastConfirmed, 2)
            XCTAssertTrue(terminal.acknowledged(1))
            XCTAssertTrue(terminal.acknowledged(2))
            XCTAssertEqual(terminal.historyLines.count, 10)
            XCTAssertEqual(frames.last?.cols, 60)
            XCTAssertTrue(String(decoding: try XCTUnwrap(frames.last?.bytes), as: UTF8.self).contains("ls"))
            terminal.close()
            XCTAssertFalse(terminal.acknowledged(1))
            XCTAssertEqual(terminal.lastSequence, 0)

            chat.draft = "断线前"
            chat.send(.submit)
            store.simulateDemoDisconnect()
            rig.clock.advance(2000)
            guard case .waiting = store.link else { return XCTFail("Expected a visible outage") }
            chat.draft = "离线排队"
            chat.send(.submit)
            rig.clock.advance(600 + ms * 4)
            guard case .online(let route) = store.link else { return XCTFail("Demo did not reconnect") }
            XCTAssertEqual(route.rtt, ms)
            XCTAssertEqual(chat.items.filter { $0.text == "断线前" }.count, 1)
            XCTAssertEqual(chat.items.filter { $0.text == "离线排队" }.count, 1)
            XCTAssertTrue(chat.items.allSatisfy { $0.delivery == nil })
            let launch = store.launch(.codex, like: working.id)
            rig.clock.advance(ms)
            XCTAssertEqual(launch.state, .done)
            let id = try XCTUnwrap(launch.id)
            let rename = store.rename(id, to: "新任务")
            rig.clock.advance(ms)
            XCTAssertEqual(rename.state, .done)
            XCTAssertEqual(store.sessions.first { $0.id == id }?.title, "新任务")
            XCTAssertTrue(rig.sockets.isEmpty)
            XCTAssertEqual(rig.disk.saves, 0)
            XCTAssertNil(rig.disk.snapshot)
        }
    }

    func testWireExtensionsAndInvalidBase64() throws {
        let json = #"""
        {"type":"inbox","rev":1,"sessions":[
            {"id":"term_a","title":"标题","folder":"目录","agent":"codex","state":"needs_you","stateAt":1234,
             "activity":null,"feed":"ready","extra":1,"prompt":{"kind":"future"}},
            {"id":"term_b","title":"标题","folder":"目录","agent":"future","state":"future","stateAt":4567,"feed":"future"}
        ],"usage":[{"label":"A","active":true,"stale":false,"future":1}],"route":"relay","rtt":542}
        """#
        let event = try XCTUnwrap(HostMessage.decode(json))
        XCTAssertEqual(event.sessions?.count, 2)
        XCTAssertEqual(event.sessions?.first?.state, .needsYou)
        XCTAssertNil(event.sessions?.first?.prompt)
        XCTAssertEqual(event.sessions?.last?.feed, SessionCard.Feed.none)
        XCTAssertNil(event.usage?.first?.week)
        let delta = try XCTUnwrap(HostMessage.decode(#"{"type":"feed.delta","items":[{"id":"a","kind":"future","delivery":"sending"},{"id":"b","kind":"tool","tool":"future"}]}"#))
        XCTAssertEqual(delta.items?.first?.kind, .notice)
        XCTAssertNil(delta.items?.first?.delivery)
        XCTAssertEqual(delta.items?.last?.tool, .other)
        XCTAssertNil(HostMessage.decode(#"{"type":"term.frame","bytes":"%%"}"#))
        XCTAssertEqual(HostMessage.decode(#"{"type":"term.frame","bytes":"YWJj"}"#)?.bytes, Data("abc".utf8))
        XCTAssertNil(HostMessage.decode(String(repeating: " ", count: 2_097_152) + #"{"type":"welcome"}"#))
        XCTAssertNil(PhoneMessage(type: "send", text: String(repeating: "a", count: 102_400)).encoded())
    }

    @MainActor func testPrivatePairing() throws {
        let rig = Rig()
        let store = rig.make()
        for address in ["127.0.0.1", "localhost", "100.64.1.1:80", "100.64.1.1/", "10.0.0.1", "100.128.1.1", "100.64.1.01"] {
            XCTAssertThrowsError(try store.pair(address))
        }
        XCTAssertTrue(rig.sockets.isEmpty)
        let request = PrivateSocket(try XCTUnwrap(PrivateMac(rig.address))).request
        XCTAssertEqual(request.url?.absoluteString, "ws://\(rig.address)/v2/live")
        XCTAssertEqual(request.value(forHTTPHeaderField: "X-Herdr-Client"), "ios-v2")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Cache-Control"), "no-store")
    }
}

extension Core2Tests {
    @MainActor func testReopeningDuringAProbeReplaysFromTheLastGoodCursor() throws {
        for switchAway in [false, true] {
            let rig = Rig(), store = try rig.online(), socket = rig.current
            let chat = store.conversation(rig.id)
            let first = FeedItem(id: "first", kind: .user, text: "开始")
            let missed = FeedItem(id: "missed", kind: .assistant, text: "第一段")
            let last = FeedItem(id: "last", kind: .assistant, text: "第二段")
            chat.open()
            socket.snapshot(chat.id, items: [first])
            store.scene(.background)
            store.scene(.active)
            let ping = try XCTUnwrap(socket.sent("ping").last?.t)
            if switchAway { store.conversation("other").open() } else { chat.close() }
            socket.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [missed], turn: .working))
            chat.open()
            if switchAway {
                socket.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c3", items: [last], turn: .idle))
            }
            XCTAssertEqual(socket.sent("feed.open").count, 1)
            socket.onWrite = { [weak socket] request in
                guard request.type == "feed.open", request.cursor == "c1" else { return }
                // The old subscription can have one more delta in flight after the pong.
                if !switchAway {
                    socket?.emit(.init(type: "feed.delta", id: request.id, gen: request.gen, cursor: "c3", items: [last], turn: .idle))
                }
                socket?.emit(.init(type: "feed.delta", id: request.id, gen: request.gen, cursor: "c3", items: [missed, last], turn: .idle))
            }
            socket.emit(.init(type: "pong", t: ping))
            XCTAssertEqual(socket.sent("feed.open").map(\.id), [chat.id, chat.id])
            XCTAssertEqual(socket.sent("feed.open").last?.cursor, "c1")
            XCTAssertEqual(chat.items, [first, missed, last])
            XCTAssertEqual(chat.request.cursor, "c3")
            store.scene(.background)
            store.scene(.active)
            socket.emit(.init(type: "pong", t: try XCTUnwrap(socket.sent("ping").last?.t)))
            XCTAssertEqual(socket.sent("feed.open").count, 2, "No navigation, no replay")
        }
    }

    @MainActor func testNavigationDuringHandshakeAndProbeOnlySubscribesCurrentFeed() throws {
        let rig = Rig()
        let store = rig.make()
        try store.pair(rig.address)
        let socket = rig.current
        let a = store.conversation(rig.id)
        let b = store.conversation("term_b")
        a.open()
        b.open()
        a.close()
        socket.welcome()
        XCTAssertEqual(socket.sent("feed.open").map(\.id), [b.id])
        socket.snapshot(b.id, items: [FeedItem(id: "ok", kind: .notice)])
        XCTAssertFalse(b.isStale)
        store.scene(.background)
        store.scene(.active)
        a.open()
        b.close()
        let ping = try XCTUnwrap(socket.sent("ping").last?.t)
        socket.emit(HostMessage(type: "pong", t: ping))
        XCTAssertEqual(socket.sent("feed.open").map(\.id), [b.id, a.id])
        socket.closed?(nil)
        let next = rig.current
        XCTAssertEqual(next.writes.first?.open?.id, a.id)
        a.close()
        next.welcome()
        XCTAssertEqual(next.sent("feed.close").map(\.id), [a.id])
        XCTAssertTrue(next.sent("feed.open").isEmpty)
    }

    @MainActor func testCancellationAndForgetFenceLateDiskCompletions() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let chat = store.conversation(rig.id)
        chat.draft = "撤回"
        rig.disk.holdWrites = true
        chat.send(.submit)
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        XCTAssertTrue(chat.cancelQueued(nonce))
        XCTAssertTrue(chat.items.isEmpty)
        rig.disk.writes.removeFirst()(true)
        XCTAssertTrue(socket.sent("send").isEmpty)
        chat.draft = "忘记"
        chat.send(.submit)
        store.forget()
        for completion in rig.disk.writes { completion(true) }
        socket.inbox([rig.card()])
        XCTAssertTrue(socket.sent("send").isEmpty)
        XCTAssertTrue(store.sessions.isEmpty)
        XCTAssertNil(rig.disk.record)
        XCTAssertNil(rig.disk.snapshot)
        XCTAssertTrue(chat.items.isEmpty)
    }

    @MainActor func testLaterEchoKeepsItsPositionBesideFailedMessage() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        chat.draft = "被拒绝"
        chat.send(.submit)
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first), "rejected")
        let failed = try XCTUnwrap(chat.items.first)
        chat.draft = "通过"
        chat.send(.submit)
        let message = try XCTUnwrap(rig.current.sent("send").last)
        let row = FeedItem(id: "remote", kind: .user, text: message.text, nonce: message.nonce)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [row], turn: .working))
        XCTAssertEqual(chat.items.map(\.withoutOutcome), [failed, row])
        XCTAssertEqual(chat.items.last?.delivery, .sending)
        XCTAssertEqual(chat.items.last?.recorded, true)
        rig.current.result(message)
        XCTAssertEqual(chat.items, [failed, row])
    }
}

private extension TestChannel {
    func peek(_ id: SessionID, nonce: String?, items: [FeedItem], gen: String = "warm", cursor: String = "c30") {
        emit(HostMessage(type: "feed.peek", id: id, gen: gen, cursor: cursor, items: items,
                         hasMore: true, turn: .working, nonce: nonce))
    }
}

extension Core2Tests {
    @MainActor func testAnOldToolCannotReturnBelowTheAnswerAfterRetirement() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        var tool = FeedItem(id: "early", kind: .tool, state: .running, tool: .run)
        let answers = (1...200).map { FeedItem(id: "a\($0)", kind: .assistant, text: "答 \($0)") }
        chat.open()
        rig.current.snapshot(chat.id, items: [tool] + answers)
        chat.close()
        XCTAssertEqual(chat.items, answers)
        XCTAssertTrue(chat.hasMore)
        chat.open()
        let open = try XCTUnwrap(rig.current.sent("feed.open").last)
        XCTAssertNil(open.gen)
        XCTAssertNil(open.cursor)
        tool.state = .ok
        // A delta from the old subscription can still be on the wire.
        rig.current.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [tool], turn: .idle))
        XCTAssertEqual(chat.items.last, answers.last)
        if open.cursor == nil { rig.current.snapshot(chat.id, items: Array(answers.suffix(60)), more: true) }
        XCTAssertEqual(chat.items.last, answers.last)
        XCTAssertEqual(chat.request.cursor, "c1")
        chat.close()
        chat.open()
        XCTAssertEqual(rig.current.sent("feed.open").last?.cursor, "c1", "The Mac supplied this whole window")
    }

    @MainActor func testRestartKeepsTheSavedTailButNotItsWiderCursor() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        let tool = FeedItem(id: "early", kind: .tool, state: .running, tool: .run)
        let answers = (1...80).map { FeedItem(id: "a\($0)", kind: .assistant, text: "答 \($0)") }
        chat.open()
        rig.current.snapshot(chat.id, items: [tool] + answers)
        XCTAssertEqual(chat.request.cursor, "c1", "Saving must not shorten the open subscription")
        let tail = try XCTUnwrap(chat.saved)
        let cache = InboxCache(address: rig.address, sessions: [rig.card()], feeds: [rig.id: tail])
        rig.disk.snapshot = try JSONDecoder().decode(InboxCache.self, from: cache.encoded())
        rig.disk.record = PhoneRecord(address: rig.address, focus: rig.id)
        let next = rig.make(), restored = next.conversation(rig.id)
        XCTAssertEqual(restored.items, answers)
        XCTAssertTrue(restored.hasMore)
        XCTAssertEqual(rig.current.sent("hello").first?.open, FeedRequest(id: rig.id))
        rig.current.welcome()
        var done = tool
        done.state = .ok
        rig.current.emit(.init(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [done], turn: .idle))
        XCTAssertEqual(restored.items.last, answers.last)
        rig.current.snapshot(rig.id, items: Array(answers.suffix(60)), more: true)
        XCTAssertEqual(restored.request.cursor, "c1")
    }

    @MainActor func testCacheCutsAtEitherBoundInvalidateOnlyTheShortenedFeed() throws {
        let rig = Rig(), store = try rig.online()
        let text = String(repeating: "x", count: 65_536)
        let rows = (1...80).map { FeedItem(id: "a\($0)", kind: .assistant, text: text) }
        let feed = SavedFeed(gen: "g", cursor: "all", items: rows, hasMore: false, turn: .idle)
        var cache = InboxCache(address: rig.address)
        for i in 0..<4 {
            let card = rig.card("chat-\(i)", at: Int64(4 - i))
            cache.sessions.append(card)
            cache.feeds[card.id] = feed
        }
        cache.feeds["chat-0"]?.items.insert(.init(id: "early", kind: .tool), at: 0)
        let bytes = try cache.encoded()
        XCTAssertLessThanOrEqual(bytes.count, InboxCache.maxBytes)
        let saved = try JSONDecoder().decode(InboxCache.self, from: bytes)
        for i in 0..<4 {
            let id = "chat-\(i)"
            let tail = try XCTUnwrap(saved.feeds[id])
            let restored = Conversation(id: id, store: store, draft: "", feed: tail, locals: [])
            XCTAssertEqual(restored.items.last, rows.last)
            XCTAssertEqual(restored.hasMore, i == 0 || i == 3)
            XCTAssertEqual(restored.request.cursor, i == 0 || i == 3 ? nil : "all")
        }
        let older = try JSONDecoder().decode(SavedFeed.self, from: Data(#"{"gen":"g","cursor":"old","hasPictureData":true,"items":[{"id":"a","kind":"user"}],"turn":"idle","hasMore":true}"#.utf8))
        XCTAssertNil(Conversation(id: rig.id, store: store, draft: "", feed: older, locals: []).request.cursor)
    }

    @MainActor func testPeekPublishesBeforeFirstOpenAndResumesFromTheReturnedCursor() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let peek = try XCTUnwrap(socket.sent("feed.peek").first)
        XCTAssertEqual(peek.ids, [rig.id])
        XCTAssertEqual(peek.limit, 30)
        let nonce = try XCTUnwrap(peek.nonce)
        XCTAssertTrue((8...64).contains(nonce.utf8.count))
        let row = FeedItem(id: "i1", kind: .assistant, text: "已缓存的正文")
        socket.peek(rig.id, nonce: nonce, items: [row])
        XCTAssertTrue(socket.sent("feed.open").isEmpty)
        XCTAssertNil(store.focus)
        let chat = store.conversation(rig.id)
        XCTAssertEqual(chat.items, [row])
        XCTAssertTrue(chat.isStale)
        XCTAssertTrue(chat.hasMore)
        XCTAssertEqual(chat.turn, .working)
        chat.open()
        XCTAssertEqual(chat.items, [row])
        let open = try XCTUnwrap(socket.sent("feed.open").first)
        XCTAssertEqual(open.id, rig.id)
        XCTAssertEqual(open.gen, "warm")
        XCTAssertEqual(open.cursor, "c30")
        rig.clock.advance(250)
        let saved = try XCTUnwrap(rig.disk.snapshot?.feeds[rig.id])
        XCTAssertEqual(saved.items, [row])
        XCTAssertEqual(saved.gen, open.gen)
        XCTAssertEqual(saved.cursor, open.cursor)
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "warm", cursor: "c31", items: [], turn: .idle))
        XCTAssertFalse(chat.isStale)
        XCTAssertEqual(chat.items, [row])
    }

    @MainActor func testPeekCoalescesInboxesSkipsOpenSessionAndIgnoresOldReplies() throws {
        let rig = Rig()
        let store = rig.make()
        try store.pair(rig.address)
        let socket = rig.current
        socket.welcome()
        var cards = (0..<10).map { rig.card("term_\($0)", at: Int64($0)) }
        var shell = rig.card("term_shell", at: 11)
        shell.agent = .shell
        var unavailable = rig.card("term_none", at: 12)
        unavailable.feed = .none
        cards += [shell, unavailable]
        let selected = store.conversation("term_9")
        selected.open()
        socket.inbox(cards)
        XCTAssertTrue(socket.sent("feed.peek").isEmpty)
        socket.snapshot(selected.id, items: [FeedItem(id: "i1", kind: .assistant)])
        let first = try XCTUnwrap(socket.sent("feed.peek").first)
        XCTAssertEqual(first.ids, (1...8).reversed().map { "term_\($0)" })
        let warm = store.conversation("term_8")
        warm.draft = "别动草稿"
        socket.peek(warm.id, nonce: "wrong_nonce", items: [FeedItem(id: "wrong", kind: .notice)])
        XCTAssertTrue(warm.items.isEmpty)
        socket.peek(warm.id, nonce: first.nonce, items: [FeedItem(id: "i1", kind: .user)])
        XCTAssertEqual(warm.items.map(\.id), ["i1"])
        XCTAssertEqual(warm.draft, "别动草稿")
        let tapped = store.conversation("term_7")
        tapped.open()
        socket.snapshot(tapped.id, items: [FeedItem(id: "live", kind: .assistant)], gen: "live")
        socket.peek(tapped.id, nonce: first.nonce, items: [FeedItem(id: "late", kind: .notice)])
        XCTAssertEqual(tapped.items.map(\.id), ["live"])
        XCTAssertFalse(tapped.isStale)
        socket.inbox(cards)
        socket.inbox(cards)
        rig.clock.advance(9_999)
        XCTAssertEqual(socket.sent("feed.peek").count, 1)
        rig.clock.advance(1)
        XCTAssertEqual(socket.sent("feed.peek").count, 2)
        let second = try XCTUnwrap(socket.sent("feed.peek").last)
        XCTAssertNotEqual(first.nonce, second.nonce)
        XCTAssertEqual(second.ids, (0...6).reversed().map { "term_\($0)" })
        socket.peek("term_6", nonce: first.nonce, items: [FeedItem(id: "late", kind: .notice)])
        XCTAssertTrue(store.conversation("term_6").items.isEmpty)
        // An older Mac answers heartbeats but ignores every peek.
        socket.emit(HostMessage(type: "pong", t: socket.sent("ping").last?.t))
        socket.onWrite = { [weak socket] message in
            if message.type == "ping" { socket?.emit(HostMessage(type: "pong", t: message.t)) }
        }
        rig.clock.advance(30_000)
        XCTAssertEqual(socket.sent("feed.peek").count, 2)
        XCTAssertEqual(rig.sockets.count, 1)
        XCTAssertTrue(store.isOnline)
        XCTAssertNil(store.storageIssue)
    }

    @MainActor func testPeekWaitsForPageDetailAndOutgoingMessages() async throws {
        let rig = Rig()
        let store = rig.make()
        try store.pair(rig.address)
        let socket = rig.current
        socket.welcome()
        let chat = store.conversation(rig.id)
        chat.open()
        let tool = FeedItem(id: "tool", kind: .tool, more: true)
        socket.snapshot(rig.id, items: [tool], more: true)
        let cards = [rig.card(), rig.card("term_b")]
        socket.onWrite = { [weak socket] command in
            guard let socket else { return }
            switch command.type {
            case "feed.before":
                socket.inbox(cards)
                XCTAssertTrue(socket.sent("feed.peek").isEmpty)
                socket.emit(HostMessage(type: "feed.page", id: command.id, gen: "g1", items: [],
                                        hasMore: false, nonce: command.nonce))
            case "feed.detail":
                socket.inbox(cards)
                rig.clock.advance(10_000)
                XCTAssertEqual(socket.sent("feed.peek").count, 1)
                socket.emit(HostMessage(type: "feed.detail", id: command.id, gen: "g1", nonce: command.nonce,
                                        item: command.item, body: "完成", diff: false, truncated: false))
            case "ping": socket.emit(HostMessage(type: "pong", t: command.t))
            default: break
            }
        }
        await chat.loadOlder()
        XCTAssertEqual(socket.sent("feed.peek").count, 1)
        _ = try await chat.detail(tool)
        XCTAssertEqual(socket.sent("feed.peek").count, 2)
        rig.clock.advance(10_000)
        chat.draft = "消息优先"
        chat.send(.submit)
        socket.inbox(cards)
        XCTAssertEqual(socket.sent("feed.peek").count, 2)
        socket.result(try XCTUnwrap(socket.sent("send").last))
        XCTAssertEqual(socket.sent("feed.peek").count, 3)
        socket.onWrite = nil
    }

    @MainActor func testEndDemoRestoresFilesPairingAndOutboxUntilForget() async throws {
        let rig = Rig()
        let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: root) }
        let disk = ProtectedDisk(directory: root)
        func drain() async {
            disk.flush()
            await withCheckedContinuation { continuation in
                DispatchQueue.main.async { continuation.resume() }
            }
        }
        func files() throws -> [Data] {
            try ["phone", "inbox"].map { try Data(contentsOf: root.appending(path: $0)) }
        }
        let store = rig.make(disk: disk)
        try store.pair(rig.address)
        await drain()
        let socket = rig.current
        socket.welcome()
        socket.inbox([rig.card()])
        let chat = store.conversation(rig.id)
        chat.open()
        socket.snapshot(rig.id, items: [FeedItem(id: "i1", kind: .assistant, text: "真实会话")])
        rig.clock.advance(250)
        socket.closed?(nil)
        chat.draft = "待发"
        chat.send(.submit)
        let queued = try XCTUnwrap(chat.items.last?.nonce)
        chat.draft = "还没写完"
        rig.clock.advance(400)
        await drain()
        let original = try files()
        store.startDemo(latency: .milliseconds(40))
        rig.clock.advance(80)
        XCTAssertTrue(store.isDemo)
        XCTAssertNil(store.pairedAddress)
        let example = store.conversation("term_done")
        example.open()
        example.draft = "演示消息"
        example.send(.submit)
        rig.clock.advance(1_000)
        await drain()
        XCTAssertEqual(try files(), original)
        store.endDemo()
        await drain()
        XCTAssertFalse(store.isDemo)
        XCTAssertTrue(example.items.isEmpty)
        XCTAssertEqual(store.pairedAddress, rig.address)
        XCTAssertEqual(store.focus, rig.id)
        XCTAssertEqual(store.sessions, [rig.card()])
        let restored = store.conversation(rig.id)
        XCTAssertEqual(restored.items.compactMap(\.text), ["真实会话", "待发"])
        XCTAssertEqual(restored.items.last?.delivery, .queued)
        XCTAssertEqual(restored.items.last?.nonce, queued)
        XCTAssertEqual(restored.draft, "还没写完")
        XCTAssertEqual(try files(), original)
        rig.current.welcome()
        await drain()
        XCTAssertEqual(rig.current.sent("send").compactMap(\.nonce), [queued])
        store.forget()
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.path))
        store.startDemo(latency: .milliseconds(40))
        store.endDemo()
        await drain()
        XCTAssertEqual(store.link, .none)
        XCTAssertNil(store.pairedAddress)
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.path))
    }
}

extension Core2Tests {
    @MainActor func testFirstSightIsReadAndOnlyLastItemChangesMakeItUnread() throws {
        let rig = Rig()
        let store = try rig.online()
        XCTAssertFalse(store.isUnread(rig.id))
        var known = rig.card()
        known.title = "重命名"
        known.lastAt = 42
        known.state = .working
        var new = rig.card("term_b")
        new.lastItem = "b1"
        var empty = rig.card("term_c")
        empty.lastItem = nil
        rig.current.inbox([known, new, empty])
        for card in store.sessions { XCTAssertFalse(store.isUnread(card.id)) }
        new.lastItem = "b2"
        empty.lastItem = "c1"
        rig.current.inbox([known, new, empty])
        XCTAssertFalse(store.isUnread(known.id))
        XCTAssertTrue(store.isUnread(new.id))
        XCTAssertTrue(store.isUnread(empty.id))
        store.markRead(empty.id)
        rig.clock.advance(250)
        let restored = rig.make()
        XCTAssertTrue(restored.isUnread(new.id))
        XCTAssertFalse(restored.isUnread(empty.id))
        restored.markRead(new.id)
        rig.current.inbox([new])
        XCTAssertFalse(restored.isUnread(new.id))
        XCTAssertEqual(rig.disk.record?.read[new.id], "b2")
    }

    @MainActor func testNormalizedEchoOnlyMatchesLaterUserTextAndPreservesMacFormatting() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        let original = "第一行  \n  第二行 \n\n"
        chat.draft = original
        chat.send(.submit)
        let message = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(message.text, original)
        let sent = try XCTUnwrap(message.madeAt)
        rig.current.result(message)
        let local = try XCTUnwrap(chat.items.last)
        XCTAssertEqual(local.delivery, .delivered)
        chat.draft = "新草稿"
        let recorded = "第一行\r\n  第二行\t\r\n"
        let unrelated = [
            FeedItem(id: "old", kind: .user, at: sent - 1, text: recorded),
            FeedItem(id: "assistant", kind: .assistant, at: sent + 10, text: recorded),
            FeedItem(id: "indent", kind: .user, at: sent + 20, text: "第一行\n第二行"),
            FeedItem(id: "other", kind: .user, at: sent + 25, text: recorded, nonce: "another_nonce")
        ]
        rig.current.snapshot(rig.id, items: unrelated, gen: "g2")
        XCTAssertEqual(chat.items.last, local)
        let echo = FeedItem(id: "echo", kind: .user, at: sent + 30, text: recorded)
        rig.current.snapshot(rig.id, items: unrelated + [echo], gen: "g3")
        XCTAssertEqual(chat.items, unrelated + [echo])
        XCTAssertEqual(chat.items.last?.text, recorded)
        XCTAssertEqual(chat.draft, "新草稿")
        XCTAssertTrue(try XCTUnwrap(rig.disk.record?.outbox).isEmpty)
    }

    @MainActor func testUnconfirmedEchoExpires24HoursAfterDeliveryEvenAcrossRelaunch() throws {
        let rig = Rig()
        var store: AppStore? = try rig.online()
        let chat = try XCTUnwrap(store?.conversation(rig.id))
        chat.draft = "填入后没有记录"
        chat.send(.fill)
        rig.clock.advance(600)
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        chat.draft = "等待手动重试"
        chat.send(.submit)
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last), "rejected")
        chat.draft = "草稿"
        store?.scene(.background)
        rig.clock.advance(3600_000)
        store = nil
        let restored = rig.make()
        restored.scene(.background)
        let current = restored.conversation(rig.id)
        rig.clock.advance(23 * 3600_000 - 1)
        XCTAssertEqual(current.items.map(\.delivery), [.delivered, .failed("请求已变化")])
        rig.clock.advance(1)
        XCTAssertEqual(current.items.map(\.delivery), [.failed("请求已变化")])
        XCTAssertEqual(current.draft, "草稿")
        XCTAssertEqual(rig.disk.record?.outbox.map(\.delivery), [.failed("请求已变化")])
        let relaunched = rig.make()
        XCTAssertEqual(relaunched.conversation(rig.id).items, current.items)
    }

    @MainActor func testLaunchWithoutReferenceOmitsRefEvenWithFocusedSession() throws {
        let rig = Rig()
        let store = try rig.online()
        store.focus = rig.id
        let pending = store.launch(.codex, like: nil)
        let launch = try XCTUnwrap(rig.current.sent("launch").first)
        XCTAssertNil(launch.ref)
        XCTAssertFalse(try XCTUnwrap(launch.encoded()).contains("\"ref\""))
        rig.current.result(launch)
        XCTAssertEqual(pending.state, .done)
        rig.current.inbox([])
        let empty = store.launch(.claude, like: nil)
        XCTAssertEqual(empty.state, .sending)
        XCTAssertNil(rig.current.sent("launch").last?.ref)
        XCTAssertNil(rig.current.sent("launch").last?.path)
        rig.current.inbox([rig.card("term_specific")])
        _ = store.launch(.agy, like: "term_specific")
        XCTAssertEqual(rig.current.sent("launch").last?.ref, "term_specific")
        XCTAssertNil(rig.current.sent("launch").last?.path)
    }

    @MainActor func testBusyAndPendingPromptRejectionsWaitForExplicitRetryAndPreserveDraft() throws {
        for (code, reason) in [("busy", "会话正忙，请稍后重试"), ("prompt_pending", "请先回答当前问题")] {
            let rig = Rig()
            let store = try rig.online()
            let chat = store.conversation(rig.id)
            chat.draft = "要发送的消息"
            chat.send(.submit)
            let original = try XCTUnwrap(rig.current.sent("send").last)
            let nonce = try XCTUnwrap(original.nonce)
            chat.draft = "下一条消息"
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: nonce,
                                         status: "rejected", code: code, message: reason))
            XCTAssertEqual(chat.items.count, 1)
            XCTAssertEqual(chat.items.first?.delivery, .failed(reason))
            XCTAssertEqual(chat.items.first?.text, original.text)
            XCTAssertEqual(chat.draft, "下一条消息")
            rig.current.closed?(nil)
            rig.current.welcome()
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            chat.retry(nonce)
            let retry = try XCTUnwrap(rig.current.sent("send").first)
            XCTAssertNotEqual(retry.nonce, nonce)
            XCTAssertEqual(retry.text, original.text)
            XCTAssertEqual(retry.mode, original.mode)
            XCTAssertEqual(chat.items.count, 1)
            XCTAssertEqual(chat.items.first?.delivery, .sending)
            XCTAssertEqual(chat.draft, "下一条消息")
            XCTAssertEqual(rig.disk.record?.drafts[rig.id], chat.draft)
        }
    }

    @MainActor func testDemoPeekWarmsSlowSessionBeforeItsFirstLiveAnswer() throws {
        for delay in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(delay))
            rig.clock.advance(delay * 2)
            let slow = try XCTUnwrap(store.sessions.first { $0.id == "term_slow" })
            let chat = store.conversation(slow.id)
            XCTAssertEqual(chat.items.count, 30)
            XCTAssertEqual(chat.items.last?.id, slow.lastItem)
            XCTAssertTrue(chat.isStale)
            chat.open()
            rig.clock.advance(delay + 1499)
            XCTAssertTrue(chat.isStale)
            XCTAssertEqual(chat.items.count, 30)
            rig.clock.advance(1)
            XCTAssertFalse(chat.isStale)
            XCTAssertEqual(chat.items.count, 60)
            chat.close()
            chat.open()
            rig.clock.advance(delay)
            XCTAssertFalse(chat.isStale)
            XCTAssertTrue(rig.sockets.isEmpty)
            XCTAssertEqual(rig.disk.saves, 0)
        }
    }
}

private extension Rig {
    func worker(_ id: String = "w1") -> Worker {
        let now = clock.now.linkMilliseconds
        return Worker(id: id, name: "Noether", backend: .gemini, task: "检查搜索结果",
                      state: .running, startedAt: now - 120_000, roundAt: now - 120_000,
                      round: 1, activity: "读取测试记录", activityAt: now)
    }
}

extension Core2Tests {
    func testCrewDecodingDropsOnlyDamagedWorkersAndPreservesUnknownValues() throws {
        let json = #"""
        {"type":"crew","id":"term_a",
         "run":{"goal":"核对结果","startedAt":100,"criteria":4,"mode":"future","closed":"future"},
         "workers":[
          {"id":"w1","name":"Goudsmit","backend":"codex","task":"检查索引","state":"running",
           "model":"gpt-6.3-astra","effort":"xhigh","speed":"fast","startedAt":101,"roundAt":240,"round":2,
           "activity":"运行测试","activityAt":300,"verdict":"rework","tools":14,"tokens":2394},
          {"name":"无编号"},false,null,"broken",[],
          {"id":"bad","name":"bad","backend":"codex","task":"x","state":"running","startedAt":1,"roundAt":"bad","round":1},
          {"id":"w2","name":"Hopper","backend":"gemini","task":"检查布局","state":"waiting",
           "startedAt":150,"roundAt":150,"round":1,"question":"包括横屏吗？"},
          {"id":"w1","name":"重复","backend":"claude","task":"x","state":"done","startedAt":10,"roundAt":10,"round":1},
          {"id":"w3","name":"新成员","backend":"future","task":"支持新版本","state":"future","verdict":"future",
           "speed":"future","startedAt":200,"roundAt":200,"round":1},
          {"id":"w4","name":"校对","backend":"claude","task":"核对文案","state":"done","verdict":"accepted",
           "startedAt":220,"roundAt":220,"round":1,"endedAt":450,"summary":"已完成"}
         ]}
        """#
        let event = try XCTUnwrap(HostMessage.decode(json))
        let workers = try XCTUnwrap(event.workers)
        XCTAssertEqual(workers.map(\.id), ["w1", "w2", "w3", "w4"])
        XCTAssertEqual(workers[0].verdict, .rework)
        XCTAssertEqual(workers[0].speed, .fast)
        XCTAssertEqual(workers[0].tokens, 2394)
        XCTAssertEqual(workers[1].question, "包括横屏吗？")
        XCTAssertEqual(workers[2].state, .unknown)
        XCTAssertEqual(workers[2].backend, .unknown)
        XCTAssertEqual(workers[2].speed, .unknown)
        XCTAssertEqual(workers[2].verdict, .unknown)
        XCTAssertEqual(workers[3].verdict, .accepted)
        XCTAssertEqual(event.run?.mode, .unknown)
        XCTAssertEqual(event.run?.closed, .unknown)
        let decoded = try JSONDecoder().decode(CrewState.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.workers, workers)
        XCTAssertEqual(decoded.running.map(\.id), ["w1"])
        XCTAssertEqual(decoded.waiting.map(\.id), ["w2"])
        XCTAssertEqual(decoded.finished.map(\.id), ["w3", "w4"])
        XCTAssertEqual(try JSONDecoder().decode(CrewState.self, from: JSONEncoder().encode(decoded)), decoded)
        let noRun = try XCTUnwrap(HostMessage.decode(#"{"type":"crew","id":"term_a","run":null,"workers":[]}"#))
        XCTAssertNil(noRun.run)
        XCTAssertEqual(noRun.workers, [])
        let badRun = try XCTUnwrap(HostMessage.decode(#"{"type":"crew","id":"term_a","run":{"bad":true},"workers":[]}"#))
        XCTAssertNil(badRun.run)
        XCTAssertEqual(badRun.workers, [])
    }

    func testCrewCountsAndWorkerFeedEventsDecodeIndependently() throws {
        let inbox = #"""
        {"type":"inbox","sessions":[
          {"id":"term_a","agent":"claude","title":"任务","folder":"Atlas","state":"working","stateAt":1,
           "feed":"ready","crew":{"running":4,"waiting":1,"done":2,"failed":1}},
          {"id":"term_b","agent":"claude","title":"另一任务","folder":"Atlas","state":"idle","stateAt":1,
           "feed":"ready","crew":{"running":-4,"waiting":0,"done":0,"failed":0}}
        ],"usage":[]}
        """#
        let cards = try XCTUnwrap(HostMessage.decode(inbox)?.sessions)
        XCTAssertEqual(cards.count, 2)
        XCTAssertEqual(cards[0].crew, CrewCounts(running: 4, waiting: 1, done: 2, failed: 1))
        XCTAssertNil(cards[1].crew)
        let json = #"""
        {"type":"feed.snapshot","items":[
          {"id":"start","kind":"worker","label":"Noether","sub":"检查结果","worker":{"id":"w1","name":"Noether","event":"started"}},
          {"id":"message","kind":"worker","worker":{"id":"w1","name":"Noether","event":"message"}},
          {"id":"end","kind":"worker","text":"全部通过","worker":{"id":"w1","name":"Noether","event":"finished"}},
          {"id":"partial","kind":"worker","worker":{"id":"w1"}},
          {"id":"future","kind":"other"}
        ]}
        """#
        let items = try XCTUnwrap(HostMessage.decode(json)?.items)
        XCTAssertEqual(items.map(\.kind), [.worker, .worker, .worker, .worker, .notice])
        XCTAssertEqual(items.compactMap { $0.worker?.event }, [.started, .message, .finished])
        XCTAssertEqual(items.first?.worker?.id, "w1")
        XCTAssertNil(items[3].worker)
        XCTAssertEqual(try JSONDecoder().decode([FeedItem].self, from: JSONEncoder().encode(items)), items)
    }

    @MainActor func testCrewCacheRestoresOriginalConfirmationAndDoesNotInventLiveProgress() async throws {
        let rig = Rig()
        let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: root) }
        let disk = ProtectedDisk(directory: root)
        func drain() async {
            disk.flush()
            await withCheckedContinuation { continuation in
                DispatchQueue.main.async { continuation.resume() }
            }
        }
        let first = rig.make(disk: disk)
        try first.pair(rig.address)
        await drain()
        let socket = rig.current
        socket.welcome()
        var card = rig.card()
        card.agent = .claude
        card.crew = .init(running: 1, waiting: 0, done: 0, failed: 0)
        socket.inbox([card])
        let chat = first.conversation(rig.id)
        chat.open()
        let event = FeedItem(id: "i1", kind: .worker, worker: .init(id: "w1", name: "Noether", event: .started))
        socket.snapshot(rig.id, items: [event])
        XCTAssertNil(chat.crew)
        let worker = rig.worker()
        let run = CrewRun(goal: "验证索引", startedAt: worker.startedAt, criteria: 3, mode: .pair)
        socket.emit(HostMessage(type: "crew", id: "term_other", run: run, workers: [worker]))
        XCTAssertNil(chat.crew)
        rig.clock.advance(600)
        let confirmation = rig.clock.now
        socket.emit(HostMessage(type: "crew", id: rig.id, run: run, workers: [worker]))
        let expected = CrewState(run: run, workers: [worker], confirmedAt: confirmation)
        XCTAssertEqual(chat.crew, expected)
        XCTAssertFalse(chat.isStale)
        first.scene(.background)
        rig.clock.advance(60_000)
        XCTAssertTrue(chat.isStale)
        XCTAssertEqual(chat.crew?.confirmedAt, confirmation)
        let second = rig.make(disk: disk)
        await drain()
        let restored = second.conversation(rig.id)
        XCTAssertEqual(second.focus, rig.id)
        XCTAssertEqual(second.sessions.first?.crew, card.crew)
        XCTAssertEqual(restored.items, [event])
        XCTAssertEqual(restored.crew, expected)
        XCTAssertTrue(restored.isStale)
        XCTAssertLessThan(try XCTUnwrap(restored.crew?.confirmedAt), rig.clock.now)
        rig.current.welcome()
        // Crew may precede the first feed response on a new connection.
        let live = rig.worker("w2")
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: [live]))
        rig.current.snapshot(rig.id, gen: "new")
        XCTAssertFalse(restored.isStale)
        XCTAssertEqual(restored.crew?.workers, [live])
        XCTAssertEqual(restored.crew?.confirmedAt, rig.clock.now)
        XCTAssertNil(restored.crew?.run)
        rig.current.closed?(nil)
        XCTAssertTrue(restored.isStale)
        rig.current.welcome()
        // A Mac that only sends a feed must not revive the old crew.
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "new", cursor: "c2", items: [], turn: .idle))
        XCTAssertFalse(restored.isStale)
        XCTAssertNil(restored.crew)
        second.forget()
        XCTAssertNil(restored.crew)
        XCTAssertFalse(FileManager.default.fileExists(atPath: root.path))
    }
}

extension Core2Tests {
    @MainActor func testWorkerDetailMatchesNonceSessionAndWorkerThroughActivityChanges() async throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let chat = store.conversation(rig.id)
        chat.open()
        socket.snapshot(chat.id)
        var worker = rig.worker()
        socket.emit(HostMessage(type: "crew", id: chat.id, workers: [worker]))
        socket.onWrite = { [weak socket] message in
            guard let socket, message.type == "crew.detail", let nonce = message.nonce else { return }
            XCTAssertEqual(message.id, rig.id)
            XCTAssertEqual(message.worker, worker.id)
            XCTAssertNil(message.gen)
            XCTAssertTrue(message.encoded()?.contains(#""worker":"w1""#) == true)
            socket.emit(HostMessage(type: "crew.detail", id: "term_other", nonce: nonce, worker: worker.id, log: []))
            socket.emit(HostMessage(type: "crew.detail", id: rig.id, nonce: nonce, worker: "other", log: []))
            socket.emit(HostMessage(type: "crew.detail", id: rig.id, nonce: "wrong_nonce", worker: worker.id, log: []))
            worker.activity = "核对检查结果"
            socket.emit(HostMessage(type: "crew", id: rig.id, workers: [worker]))
            let json = """
            {"type":"crew.detail","id":"term_a","worker":"w1","nonce":"\(nonce)",
             "log":[{"at":100,"kind":"command","text":"swift test"},{"at":200,"kind":"report","text":"已完成"}],
             "report":{"summary":"已完成","files":["Sources/Search.swift"],"checks":12,"failedChecks":0}}
            """
            if let event = HostMessage.decode(json) { socket.emit(event) }
            rig.clock.advance(12_000)
        }
        let result = try await chat.workerDetail(worker.id)
        socket.onWrite = nil
        XCTAssertEqual(chat.crew?.workers.first?.activity, worker.activity)
        XCTAssertEqual(result.log.map(\.kind), [.command, .report])
        XCTAssertEqual(result.log.first?.text, "swift test")
        XCTAssertEqual(result.report?.summary, "已完成")
        XCTAssertEqual(result.report?.files, ["Sources/Search.swift"])
        XCTAssertEqual(result.report?.checks, 12)
        XCTAssertEqual(result.report?.failedChecks, 0)
        XCTAssertEqual(socket.sent("crew.detail").count, 1)
    }

    @MainActor private func expectWorkerError(_ issue: LinkIssue, in chat: Conversation, worker: String = "w1",
                                             file: StaticString = #filePath, line: UInt = #line) async {
        do {
            _ = try await chat.workerDetail(worker)
            XCTFail("Unexpected worker detail", file: file, line: line)
        } catch {
            XCTAssertEqual(error as? LinkIssue, issue, file: file, line: line)
        }
    }

    @MainActor func testWorkerDetailTimeoutUnavailableAndDisconnect() async throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        let socket = rig.current
        await expectWorkerError(.disconnected, in: chat)
        chat.open()
        socket.snapshot(chat.id)
        await expectWorkerError(.unavailable, in: chat)
        socket.emit(HostMessage(type: "crew", id: rig.id, workers: [rig.worker()]))
        await expectWorkerError(.unavailable, in: chat, worker: "missing")
        XCTAssertTrue(socket.sent("crew.detail").isEmpty)
        var reply = "error"
        socket.onWrite = { [weak socket] message in
            guard let socket, message.type == "crew.detail" else { return }
            switch reply {
            case "error":
                socket.emit(HostMessage(type: "error", nonce: message.nonce, code: "gone"))
            case "malformed":
                socket.emit(HostMessage(type: "crew.detail", id: rig.id, nonce: message.nonce, worker: message.worker,
                                        log: [.init(at: 0, kind: .tool, text: String(repeating: "x", count: 601))]))
            case "timeout":
                rig.clock.advance(12_000)
                socket.emit(HostMessage(type: "crew.detail", id: rig.id, nonce: message.nonce, worker: message.worker, log: []))
            case "noFeed":
                socket.emit(HostMessage(type: "feed.none", id: rig.id, reason: .unsupported))
            default: socket.closed?(nil)
            }
        }
        await expectWorkerError(.unavailable, in: chat)
        reply = "malformed"
        await expectWorkerError(.unavailable, in: chat)
        reply = "timeout"
        await expectWorkerError(.timeout, in: chat)
        reply = "noFeed"
        await expectWorkerError(.unavailable, in: chat)
        XCTAssertNil(chat.crew)
        socket.snapshot(chat.id)
        socket.emit(HostMessage(type: "crew", id: rig.id, workers: [rig.worker()]))
        reply = "disconnect"
        await expectWorkerError(.disconnected, in: chat)
        socket.onWrite = nil
        XCTAssertTrue(chat.isStale)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("crew.detail").isEmpty)
    }

    @MainActor func testWorkerDetailRejectsReplacedRoundsRunsAndFeeds() async throws {
        for change in ["round", "run", "removed", "generation", "close"] {
            let rig = Rig()
            let store = try rig.online()
            let chat = store.conversation(rig.id)
            let socket = rig.current
            chat.open()
            socket.snapshot(chat.id)
            var worker = rig.worker()
            var run = CrewRun(goal: "核对结果", startedAt: worker.startedAt, criteria: 2)
            socket.emit(HostMessage(type: "crew", id: chat.id, run: run, workers: [worker]))
            socket.onWrite = { [weak socket] command in
                guard let socket, command.type == "crew.detail" else { return }
                switch change {
                case "round":
                    worker.round += 1
                    worker.roundAt += 10_000
                    socket.emit(HostMessage(type: "crew", id: chat.id, run: run, workers: [worker]))
                case "run":
                    run.startedAt += 60_000
                    socket.emit(HostMessage(type: "crew", id: chat.id, run: run, workers: [worker]))
                case "removed": socket.emit(HostMessage(type: "crew", id: chat.id, run: run, workers: []))
                case "generation": socket.snapshot(chat.id, gen: "g2")
                default: chat.close()
                }
                socket.emit(HostMessage(type: "crew.detail", id: chat.id, nonce: command.nonce, worker: worker.id, log: []))
                rig.clock.advance(12_000)
            }
            await expectWorkerError(change == "close" ? .disconnected : .outdated, in: chat)
            socket.onWrite = nil
            if change == "generation" { XCTAssertNil(chat.crew) }
        }
    }

    @MainActor func testDemoCrewShowsActivityReportsAndAnIdleMainTurn() async throws {
        for ms in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(ms))
            rig.clock.advance(ms * 2)
            let cards = store.sessions.filter { $0.crew != nil }
            XCTAssertEqual(cards.count, 1)
            let card = try XCTUnwrap(cards.first)
            XCTAssertEqual(card.agent, .claude)
            XCTAssertEqual(card.state, .working)
            XCTAssertEqual(card.crew, CrewCounts(running: 4, waiting: 1, done: 2, failed: 1))
            let chat = store.conversation(card.id)
            XCTAssertTrue(chat.isStale)
            XCTAssertEqual(chat.turn, .idle)
            chat.open()
            rig.clock.advance(ms)
            XCTAssertEqual(chat.turn, .idle)
            XCTAssertTrue(chat.live.isEmpty)
            let crew = try XCTUnwrap(chat.crew)
            XCTAssertEqual(crew.workers.count, 8)
            XCTAssertEqual(Set(crew.workers.map(\.backend)), [.codex, .gemini, .claude])
            XCTAssertEqual(crew.running.count, card.crew?.running)
            XCTAssertEqual(crew.waiting.count, 1)
            XCTAssertFalse(try XCTUnwrap(crew.waiting.first?.question).isEmpty)
            XCTAssertEqual(crew.finished.count, 3)
            XCTAssertTrue(crew.running.contains { $0.round == 2 && $0.verdict == .rework })
            XCTAssertTrue(crew.finished.contains { $0.state == .done && $0.verdict == .accepted })
            XCTAssertTrue(crew.finished.contains { $0.state == .failed })
            let events = chat.items.compactMap(\.worker)
            XCTAssertEqual(Set(events.map(\.event)), [.started, .message, .finished])
            XCTAssertEqual(Set(events.map(\.id)), Set(crew.workers.map(\.id)))
            rig.clock.advance(1_500)
            let updated = try XCTUnwrap(chat.crew)
            XCTAssertNotEqual(updated.running.first?.activity, crew.running.first?.activity)
            XCTAssertGreaterThan(updated.confirmedAt, crew.confirmedAt)
            for worker in updated.workers {
                Task { @MainActor in rig.clock.advance(ms) }
                let detail = try await chat.workerDetail(worker.id)
                XCTAssertEqual(detail.log.first?.text, worker.task)
                if worker.state == .waiting {
                    XCTAssertEqual(detail.log.last?.kind, .question)
                    XCTAssertEqual(detail.log.last?.text, worker.question)
                }
                if worker.state == .done || worker.state == .failed {
                    let report = try XCTUnwrap(detail.report)
                    XCTAssertEqual(report.summary, worker.summary)
                    XCTAssertEqual(report.failedChecks, worker.state == .failed ? 1 : 0)
                }
            }
            XCTAssertEqual(chat.turn, .idle)
            let latest = chat.crew
            store.simulateDemoDisconnect()
            rig.clock.advance(2_000)
            XCTAssertTrue(chat.isStale)
            XCTAssertEqual(chat.crew, latest)
            rig.clock.advance(600 + ms)
            XCTAssertFalse(chat.isStale)
            XCTAssertGreaterThan(try XCTUnwrap(chat.crew?.confirmedAt), try XCTUnwrap(latest?.confirmedAt))
            chat.close()
            let closed = chat.crew
            rig.clock.advance(2_000)
            XCTAssertEqual(chat.crew, closed)
            XCTAssertEqual(rig.disk.saves, 0)
        }
    }
}

extension Core2Tests {
    @MainActor func testLaunchWithTextUsesOneNonceAndReplacesLocalInPlace() throws {
        let rig = Rig()
        let store = try rig.online()
        let text = "第一条\n消息"
        let id = "term_new"
        let pending = store.launch(.claude, like: rig.id, text: text)
        let request = try XCTUnwrap(rig.current.sent("launch").first)
        let nonce = try XCTUnwrap(request.nonce)
        XCTAssertEqual(pending.state, .sending)
        XCTAssertNil(pending.id)
        XCTAssertEqual(request.kind, .claude)
        XCTAssertEqual(request.ref, rig.id)
        XCTAssertEqual(request.text, text)
        XCTAssertTrue(try XCTUnwrap(request.encoded()).contains("\"text\":"))
        let result = HostMessage(type: "result", id: id, nonce: nonce, status: "delivered")
        rig.current.emit(result)
        XCTAssertEqual(pending.id, id)
        XCTAssertEqual(pending.state, .done)
        XCTAssertFalse(pending.notSent)
        let chat = store.conversation(id)
        XCTAssertEqual(chat.items.map(\.nonce), [nonce])
        XCTAssertEqual(chat.items.map(\.text), [text])
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        var launched = rig.card(id)
        launched.agent = .claude
        rig.current.inbox([launched])
        chat.open()
        rig.current.snapshot(id)
        chat.draft = "第二条"
        chat.send(.submit)
        let secondID = try XCTUnwrap(chat.items.last?.id)
        let row = FeedItem(id: "user1", kind: .user, text: text, nonce: nonce)
        let echo = HostMessage(type: "feed.delta", id: id, gen: "g1", cursor: "c2", items: [row], turn: .working)
        rig.current.emit(echo)
        XCTAssertEqual(chat.items.map(\.id), [row.id, secondID])
        rig.current.emit(echo)
        rig.current.emit(result)
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(chat.items.map(\.id), [row.id, secondID])
        XCTAssertEqual(chat.items.first, row)
        XCTAssertTrue(pending.notSent, "Only the Mac's result can settle a launch, even after an echo")
        XCTAssertEqual(chat.draft, text)
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["第二条"])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.text), ["第二条"])
    }

    @MainActor func testLaunchNotSentImmediatelyAndAfterReconnectRestoresDraftOnce() throws {
        for late in [false, true] {
            let rig = Rig()
            let store = try rig.online()
            let pending = store.launch(.codex, like: nil, text: "第一条")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            let id = "term_created"
            let chat = store.conversation(id)
            if late {
                rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
                XCTAssertEqual(chat.items.map(\.nonce), [nonce])
                XCTAssertEqual(pending.state, .done)
                XCTAssertFalse(pending.notSent)
                chat.draft = "继续写"
                rig.current.closed?(nil)
                rig.current.welcome()
                XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
                rig.current.emit(HostMessage(type: "result", id: "term_other", nonce: nonce,
                                             status: "delivered", code: "not_sent"))
                XCTAssertFalse(pending.notSent)
            }
            let result = HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent")
            rig.current.emit(result)
            rig.current.emit(result)
            XCTAssertEqual(pending.id, id)
            XCTAssertEqual(pending.state, .done)
            XCTAssertTrue(pending.notSent)
            XCTAssertEqual(chat.items.map(\.nonce), late ? [nonce] : [])
            XCTAssertEqual(chat.draft, late ? "继续写" : "第一条")
            XCTAssertEqual(rig.disk.record?.drafts[id], chat.draft)
            XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), late ? [nonce] : [])
            if late {
                XCTAssertEqual(chat.items.first?.text, "第一条")
                XCTAssertEqual(chat.recovery(nonce), .draftOnly)
                XCTAssertEqual(rig.disk.record?.outbox.first?.needsAdoption, true)
            }
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("launch") }.count, 1)
            XCTAssertTrue(rig.sockets.flatMap { $0.sent("send") }.isEmpty)
        }
    }

    /// The session exists before its assistant does, and gets its key while the first sentence waits.
    @MainActor func testTheFirstSentenceBelongsToTheNewSession() throws {
        let rig = Rig()
        let store = try rig.online()
        _ = store.launch(.codex, like: nil, text: "第一条")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce), id = "term_created"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "pending", created: true))
        var card = rig.card(id)
        card.agent = .codex
        card.key = "born"
        rig.current.inbox([card])
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertEqual(store.conversation(id).draft, "第一条")
        XCTAssertEqual(store.draftTarget(in: id), .same)
        card.was = "born"
        card.key = "named"
        rig.current.inbox([card])
        XCTAssertEqual(store.draftTarget(in: id), .same, "Its conversation has a name now")
        card.was = nil
        card.key = "another"
        rig.current.inbox([card])
        XCTAssertEqual(store.draftTarget(in: id), .newConversation)
    }

    @MainActor func testLaunchRejectionAndUnknownNeverResubmit() throws {
        for (status, id, state) in [("rejected", nil, Pending.State.rejected("未能启动")),
                                    ("unknown", nil, .unknown), ("unknown", "term_new", .unknown)] {
            let rig = Rig()
            let store = try rig.online()
            let pending = store.launch(.codex, like: nil, text: "请检查")
            let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
            rig.current.closed?(nil)
            rig.current.welcome()
            XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
            rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: status, message: "未能启动"))
            XCTAssertEqual(pending.id, id)
            XCTAssertEqual(pending.state, state)
            XCTAssertFalse(pending.notSent)
            let chat = store.conversation("term_new")
            XCTAssertEqual(chat.items.compactMap(\.delivery), id == nil ? [] : [.unknown])
            XCTAssertTrue(chat.draft.isEmpty)
            rig.current.closed?(nil)
            rig.current.welcome()
            XCTAssertTrue(rig.current.sent("outcome").isEmpty)
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("launch") }.count, 1)
            XCTAssertTrue(rig.sockets.flatMap { $0.sent("send") }.isEmpty)
        }
    }

    @MainActor func testUnconfirmedLaunchSurvivesRelaunchAndNeverEntersSendQueue() throws {
        let rig = Rig()
        let store = try rig.online()
        let pending = store.launch(.codex, like: nil, text: "一次")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        let id = "term_new"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
        XCTAssertEqual(pending.id, id)
        let data = try JSONEncoder().encode(rig.disk.record)
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: data)
        let restored = rig.make()
        let chat = restored.conversation(id)
        XCTAssertEqual(chat.items.map(\.nonce), [nonce])
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [nonce])
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draft, "一次")
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    @MainActor func testLaunchEchoBeforeResultAndInvalidFirstText() throws {
        let rig = Rig()
        let store = try rig.online()
        for (kind, text) in [(AgentKind.codex, ""), (.claude, "\t"), (.shell, "pwd"),
                             (.codex, String(repeating: "a", count: InputRule.capacity + 1))] {
            guard case .rejected = store.launch(kind, like: nil, text: text).state else {
                return XCTFail("Unsafe launch accepted")
            }
        }
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        let pending = store.launch(.codex, like: nil, text: "第一条")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        let chat = store.conversation("term_new")
        chat.open()
        let row = FeedItem(id: "remote", kind: .user, text: "第一条", nonce: nonce)
        rig.current.snapshot(chat.id, items: [row])
        rig.current.emit(HostMessage(type: "result", id: chat.id, nonce: nonce, status: "delivered"))
        XCTAssertEqual(pending.id, chat.id)
        XCTAssertEqual(chat.items, [row])
        XCTAssertEqual(rig.disk.record?.outbox, [])
    }

    @MainActor func testDemoLaunchFirstTextIsEchoedAtAllLatencies() throws {
        for delay in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(delay))
            rig.clock.advance(delay)
            let pending = store.launch(.claude, like: nil, text: "开始工作")
            rig.clock.advance(delay)
            let id = try XCTUnwrap(pending.id)
            let chat = store.conversation(id)
            let nonce = try XCTUnwrap(chat.items.first?.nonce)
            XCTAssertEqual(chat.items.first?.delivery, .delivered)
            XCTAssertEqual(store.sessions.first { $0.id == id }?.state, .working)
            chat.open()
            rig.clock.advance(delay)
            XCTAssertEqual(chat.items.map(\.nonce), [nonce])
            XCTAssertEqual(chat.items.map(\.text), ["开始工作"])
            XCTAssertNil(chat.items.first?.delivery)
            XCTAssertEqual(chat.turn, .working)
            XCTAssertEqual(rig.disk.saves, 0)
        }
    }

    @MainActor func testLateUnknownLaunchDoesNotReturnTextToTheDraftOrResubmit() throws {
        let rig = Rig()
        let store = try rig.online()
        let pending = store.launch(.claude, like: nil, text: "提交状态未确认")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        let id = "term_new"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
        let chat = store.conversation(id)
        chat.draft = "继续写"
        rig.current.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "unknown"))
        XCTAssertEqual(pending.id, id)
        XCTAssertEqual(pending.state, .done)
        XCTAssertFalse(pending.notSent)
        XCTAssertEqual(chat.draft, "继续写")
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.unknown])
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        chat.open()
        let echo = FeedItem(id: "remote", kind: .user, text: "提交状态未确认", nonce: nonce)
        rig.current.snapshot(id, items: [echo])
        XCTAssertEqual(chat.items.map(\.withoutOutcome), [echo])
        XCTAssertEqual(chat.items.map(\.delivery), [.unknown])
        XCTAssertEqual(chat.items.first?.recorded, true)
        XCTAssertEqual(rig.disk.record?.outbox.map(\.delivery), [.unknown])
        XCTAssertFalse(chat.retry(nonce))
    }

    @MainActor func testLaunchReconnectDuringStartupRechecksMissingEchoOnce() throws {
        let rig = Rig()
        let store = try rig.online()
        let pending = store.launch(.codex, like: nil, text: "第一条")
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        rig.current.closed?(nil)
        let socket = rig.current
        socket.onWrite = { [weak socket] request in
            if request.type == "ping" { socket?.emit(HostMessage(type: "pong", t: request.t)) }
        }
        socket.welcome()
        let id = "term_new"
        socket.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered"))
        XCTAssertEqual(pending.id, id)
        XCTAssertEqual(store.conversation(id).items.map(\.nonce), [nonce])
        rig.clock.advance(34_999)
        XCTAssertEqual(socket.sent("outcome").count, 1)
        rig.clock.advance(1)
        XCTAssertEqual(socket.sent("outcome").map(\.nonces), [[nonce], [nonce]])
        socket.emit(HostMessage(type: "result", id: id, nonce: nonce, status: "delivered", code: "not_sent"))
        XCTAssertTrue(pending.notSent)
        XCTAssertEqual(store.conversation(id).draft, "第一条")
        rig.clock.advance(40_000)
        XCTAssertEqual(socket.sent("outcome").count, 2)
        XCTAssertTrue(socket.sent("launch").isEmpty)
        XCTAssertTrue(socket.sent("send").isEmpty)
    }
}

extension Core2Tests {
    @MainActor func testStaleInboxPreservesConfirmedCardsUsageReadMarksAndOpenFeed() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        let usage = [Usage(label: "主账号", active: true, week: 37, stale: false)]
        var first = rig.card()
        first.lastItem = "changed"
        first.state = .needsYou
        first.prompt = Prompt(id: "prompt", fp: "a", kind: .text, title: "问题", options: [],
                              freeText: true, assurance: .checked)
        let second = rig.card("term_b")
        socket.emit(HostMessage(type: "inbox", sessions: [second, first], usage: usage))
        let confirmed = try XCTUnwrap(store.inboxAt)
        let marks = rig.disk.record?.read
        let chat = store.conversation(rig.id)
        chat.open()
        let row = FeedItem(id: "item", kind: .assistant, text: "保留记录")
        socket.snapshot(rig.id, items: [row], gen: "saved", more: true)
        chat.draft = "继续写"
        rig.clock.advance(500)
        let stale = try XCTUnwrap(HostMessage.decode(#"{"type":"inbox","sessions":[],"usage":[],"stale":true}"#))
        XCTAssertEqual(stale.stale, true)
        socket.emit(stale)
        let start = rig.clock.now
        rig.clock.advance(500)
        socket.emit(HostMessage(type: "inbox", sessions: [rig.card("other")], usage: [], stale: true))
        first.prompt = nil
        XCTAssertEqual(store.sessions, [second, first])
        XCTAssertTrue(store.isUnread(rig.id))
        XCTAssertFalse(store.isUnread(second.id))
        XCTAssertEqual(rig.disk.record?.read, marks)
        XCTAssertEqual(store.usage, usage)
        XCTAssertEqual(store.inboxAt, confirmed)
        XCTAssertEqual(rig.disk.snapshot?.sessions, [second, first])
        XCTAssertEqual(rig.disk.snapshot?.inboxAt, confirmed)
        XCTAssertEqual(store.link, .waiting(since: start))
        socket.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        socket.emit(HostMessage(type: "error", id: rig.id, code: "gone"))
        XCTAssertNil(chat.unavailable)
        XCTAssertFalse(chat.isGone)
        XCTAssertEqual(chat.draft, "继续写")
        XCTAssertEqual(chat.items, [row])
        XCTAssertTrue(chat.hasMore)
        XCTAssertEqual(store.focus, rig.id)
        XCTAssertTrue(chat === store.conversation(rig.id))
        XCTAssertTrue(socket.sent("feed.close").isEmpty)
        socket.inbox([first])
        XCTAssertEqual(socket.sent("feed.open").count, 2)
        XCTAssertEqual(socket.sent("feed.open").last?.gen, "saved")
        XCTAssertEqual(socket.sent("feed.open").last?.cursor, "c1")
        XCTAssertFalse(chat.isGone)
        XCTAssertEqual(chat.draft, "继续写")
        socket.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        XCTAssertEqual(chat.unavailable, .noRecord)
    }

    @MainActor func testStaleFirstInboxOnlyOffersFallbackCardsUntilConfirmed() throws {
        let rig = Rig()
        let store = rig.make()
        try store.pair(rig.address)
        var fallback = rig.card()
        fallback.state = .needsYou
        fallback.prompt = Prompt(id: "p", fp: "fp", kind: .text, title: "问题", options: [],
                                 freeText: true, assurance: .checked)
        rig.current.emit(HostMessage(type: "inbox", sessions: [fallback, fallback],
                                    usage: [Usage(label: "旧", active: true, stale: true)], stale: true))
        XCTAssertEqual(store.sessions.map(\.id), [rig.id])
        XCTAssertNil(store.sessions.first?.prompt)
        XCTAssertNil(store.inboxAt)
        XCTAssertTrue(store.usage.isEmpty)
        XCTAssertFalse(store.isUnread(rig.id))
        XCTAssertEqual(rig.disk.record?.read, [:])
        XCTAssertFalse(store.isOnline)
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.welcome()
        XCTAssertFalse(store.isOnline)
        XCTAssertTrue(rig.current.sent("feed.open").isEmpty)
        rig.current.inbox([fallback])
        XCTAssertTrue(store.isOnline)
        XCTAssertEqual(store.sessions, [fallback])
        XCTAssertFalse(store.isUnread(rig.id))
        XCTAssertEqual(rig.current.sent("feed.open").count, 1)
        XCTAssertEqual(store.inboxAt, rig.clock.now)
    }

    @MainActor func testStaleGatesActionsAndOutboxButKeepsPingsOnSameSocket() throws {
        let rig = Rig()
        let store = try rig.online()
        let socket = rig.current
        socket.onWrite = { [weak socket] command in
            if command.type == "ping" { socket?.emit(HostMessage(type: "pong", t: command.t)) }
        }
        let prompt = Prompt(id: "p", fp: "fp", kind: .text, title: "问题", options: [],
                            freeText: true, assurance: .checked)
        socket.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        let since = rig.clock.now
        let reason = "Mac 上的 Herdr 没有回应，正在重试"
        XCTAssertEqual(store.waitingReason, reason)
        let actions = [store.answer(prompt, in: rig.id, with: .text("答复")), store.stop(rig.id),
                       store.launch(.codex, like: rig.id, text: "开始"), store.rename(rig.id, to: "改名")]
        for pending in actions { XCTAssertEqual(pending.state, .rejected(reason)) }
        for type in ["answer", "stop", "launch", "rename"] { XCTAssertTrue(socket.sent(type).isEmpty) }
        let chat = store.conversation(rig.id)
        for text in ["第一条", "第二条"] { chat.draft = text; chat.send(.submit) }
        let queued = chat.items.compactMap(\.nonce)
        XCTAssertEqual(queued.count, 2)
        chat.draft = "第三条"
        rig.clock.advance(30_100)
        XCTAssertEqual(socket.sent("ping").count, 3)
        store.scene(.background)
        store.scene(.active)
        XCTAssertEqual(socket.sent("ping").count, 4)
        XCTAssertEqual(store.link, .waiting(since: since))
        XCTAssertEqual(store.waitingReason, reason)
        XCTAssertFalse(store.isOnline)
        XCTAssertEqual(rig.sockets.count, 1)
        XCTAssertFalse(socket.ended)
        XCTAssertTrue(socket.sent("send").isEmpty)
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.queued, .queued])
        XCTAssertEqual(rig.disk.record?.outbox.map(\.nonce), queued)
        // Measure the send's own ping at the same RTT as the recovered inbox.
        socket.onWrite = nil
        socket.inbox([rig.card()])
        XCTAssertEqual(store.link, .online(.init(kind: .direct, rtt: 600)))
        XCTAssertNil(store.waitingReason)
        XCTAssertEqual(socket.sent("send").count, 1)
        let t = try XCTUnwrap(socket.sent("ping").last?.t)
        rig.clock.advance(600)
        socket.emit(HostMessage(type: "pong", t: t))
        XCTAssertEqual(store.link, .online(.init(kind: .direct, rtt: 600)))
        socket.result(try XCTUnwrap(socket.sent("send").first))
        XCTAssertEqual(socket.sent("send").compactMap(\.nonce), queued)
        XCTAssertEqual(chat.draft, "第三条")
    }

    @MainActor func testStaleDuringDiskWriteAndReconnectWaitsForRealInbox() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.draft = "等待"
        rig.disk.holdWrites = true
        chat.send(.submit)
        let nonce = try XCTUnwrap(chat.items.first?.nonce)
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        rig.disk.holdWrites = false
        rig.disk.writes.removeFirst()(true)
        XCTAssertEqual(chat.items.first?.delivery, .queued)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.closed?(nil)
        let next = rig.current
        next.welcome()
        XCTAssertTrue(next.sent("send").isEmpty)
        XCTAssertFalse(store.isOnline)
        next.inbox([rig.card()])
        XCTAssertEqual(next.sent("send").compactMap(\.nonce), [nonce])
    }

    @MainActor func testNonStaleEmptyInboxConfirmsRemovalAndNormalReappearance() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        chat.draft = "保留草稿"
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertFalse(chat.isGone)
        rig.clock.advance(100)
        let empty = try XCTUnwrap(HostMessage.decode(#"{"type":"inbox","sessions":[],"usage":[]}"#))
        XCTAssertNil(empty.stale)
        rig.current.emit(empty)
        XCTAssertTrue(store.sessions.isEmpty)
        XCTAssertEqual(store.inboxAt, rig.clock.now)
        XCTAssertTrue(store.isOnline)
        XCTAssertTrue(chat.isGone)
        XCTAssertEqual(chat.draft, "保留草稿")
        rig.current.inbox([rig.card()])
        XCTAssertFalse(chat.isGone)
        rig.current.inbox([rig.card("term_b")])
        XCTAssertTrue(chat.isGone)
    }

    @MainActor func testDemoStaleAndRecoveryAtAllLatencies() throws {
        for ms in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(ms))
            rig.clock.advance(ms)
            let cards = store.sessions
            XCTAssertFalse(cards.compactMap(\.prompt).isEmpty)
            let chat = store.conversation("term_done")
            chat.open()
            rig.clock.advance(ms)
            store.simulateDemoStale()
            rig.clock.advance(ms)
            XCTAssertEqual(store.sessions.map(\.id), cards.map(\.id))
            XCTAssertTrue(store.sessions.compactMap(\.prompt).isEmpty)
            XCTAssertEqual(store.waitingReason, "Mac 上的 Herdr 没有回应，正在重试")
            chat.draft = "等待恢复"
            chat.send(.submit)
            rig.clock.advance(11_000)
            XCTAssertEqual(chat.items.last?.delivery, .queued)
            XCTAssertFalse(store.isOnline)
            store.simulateDemoStale(false)
            rig.clock.advance(ms)
            XCTAssertTrue(store.isOnline)
            XCTAssertNil(store.waitingReason)
            XCTAssertEqual(store.sessions.compactMap(\.prompt), cards.compactMap(\.prompt))
            rig.clock.advance(ms)
            XCTAssertEqual(chat.items.filter { $0.text == "等待恢复" }.count, 1)
            XCTAssertNil(chat.items.last?.delivery)
            XCTAssertEqual(rig.disk.saves, 0)
        }
    }
}

extension Core2Tests {
    private func multiCard() throws -> SessionCard {
        let event = HostMessage.decode(#"""
        {"type":"inbox","sessions":[
          {"id":"term_a","agent":"codex","title":"发布","folder":"Atlas","state":"needs_you",
           "stateAt":1234,"feed":"ready","turn":"idle",
           "prompt":{"id":"p","fp":"f","kind":"choice","title":"Pick fruit","multi":true,
                     "options":[{"id":"1","label":"[ ] apple","role":"neutral","checked":false},
                                {"id":"2","label":"[✔] pear","role":"neutral","checked":true},
                                {"id":"3","label":"[ ] peach","role":"neutral","checked":false},
                                {"id":"submit","label":"Submit","role":"accept"}],
                     "freeText":false,"assurance":"checked"}}
        ],"usage":[]}
        """#)
        return try XCTUnwrap(event?.sessions?.first)
    }

    func testApprovalNoteAndWarningDecodeAndCompareIndependently() throws {
        let event = HostMessage.decode(#"""
        {"type":"inbox","sessions":[
          {"id":"term_a","agent":"codex","title":"构建","folder":"Atlas","state":"needs_you",
           "stateAt":1234,"feed":"ready",
           "prompt":{"id":"p","fp":"f","kind":"approval","title":"运行测试？","detail":"swift test",
                     "note":"检查搜索结果。","warning":"会覆盖上次的报告。",
                     "options":[],"freeText":false,"assurance":"checked"}}
        ],"usage":[]}
        """#)
        let prompt = try XCTUnwrap(event?.sessions?.first?.prompt)
        XCTAssertEqual(prompt.detail, "swift test")
        XCTAssertEqual(prompt.note, "检查搜索结果。")
        XCTAssertEqual(prompt.warning, "会覆盖上次的报告。")
        XCTAssertEqual(try JSONDecoder().decode(Prompt.self, from: JSONEncoder().encode(prompt)), prompt)
        var changed = prompt
        changed.note = nil
        XCTAssertNotEqual(changed, prompt)
        changed = prompt
        changed.warning = nil
        XCTAssertNotEqual(changed, prompt)
        let legacy = try XCTUnwrap(multiCard().prompt)
        XCTAssertNil(legacy.note)
        XCTAssertNil(legacy.warning)
    }

    func testTickableLabelsAndMainTurnSurviveWireAndCache() throws {
        var card = try multiCard()
        let prompt = try XCTUnwrap(card.prompt)
        XCTAssertEqual(prompt.multi, true)
        XCTAssertEqual(prompt.options.map(\.checked), [false, true, false, nil])
        XCTAssertEqual(prompt.options.map(\.text), ["apple", "pear", "peach", "Submit"])
        XCTAssertEqual(prompt.options.first?.label, "[ ] apple")
        XCTAssertEqual(card.turn, .idle)
        for box in ["[ ]", "[x]", "[X]", "[✓]", "[✔]", "☐", "☑", "☒"] {
            let label = "\(box)   名称 [x]"
            var option = Prompt.Option(id: "a", label: label, role: .neutral, checked: true)
            XCTAssertEqual(option.text, "名称 [x]")
            option.checked = nil
            XCTAssertEqual(option.text, label)
        }
        card.turn = .working
        let data = try JSONEncoder().encode(card)
        XCTAssertEqual(try JSONDecoder().decode(SessionCard.self, from: data), card)
        var json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        json["turn"] = nil
        func decode() throws -> SessionCard {
            try JSONDecoder().decode(SessionCard.self, from: JSONSerialization.data(withJSONObject: json))
        }
        XCTAssertNil(try decode().turn)
        json["turn"] = 1
        XCTAssertNil(try decode().turn)
        json["turn"] = "future"
        XCTAssertEqual(try decode().turn, .idle)
        json["agent"] = "shell"
        json["turn"] = "working"
        XCTAssertNil(try decode().turn)
    }

    @MainActor func testMultiAnswerIsOneActionWithoutQueueOrReplay() throws {
        let rig = Rig()
        let store = try rig.online()
        let card = try multiCard()
        let prompt = try XCTUnwrap(card.prompt)
        let socket = rig.current
        socket.inbox([card])
        let reply = store.answer(prompt, in: card.id, with: .options(["3", "1"]))
        XCTAssertEqual(reply.state, .sending)
        let request = try XCTUnwrap(socket.sent("answer").first)
        XCTAssertEqual(socket.sent("answer").count, 1)
        let nonce = try XCTUnwrap(request.nonce)
        let wire = try XCTUnwrap(request.encoded())
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(wire.utf8)) as? [String: Any])
        XCTAssertEqual(json["options"] as? [String], ["3", "1"])
        XCTAssertEqual(json["id"] as? String, card.id)
        XCTAssertEqual(json["prompt"] as? String, prompt.id)
        XCTAssertEqual(json["fp"] as? String, prompt.fp)
        XCTAssertNil(json["option"])
        XCTAssertNil(json["text"])
        socket.closed?(nil)
        let offline = store.answer(prompt, in: card.id, with: .options(["2"]))
        guard case .rejected = offline.state else { return XCTFail("An offline answer cannot wait in a queue") }
        XCTAssertEqual(rig.disk.record?.outbox.count, 0)
        rig.current.welcome()
        XCTAssertEqual(rig.current.sent("outcome").flatMap { $0.nonces ?? [] }, [nonce])
        rig.current.result(request)
        XCTAssertEqual(reply.state, .done)
        rig.clock.advance(5_000)
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
    }

    @MainActor func testSeveralChoicesOnlyAllowsTickableIDsAndKeepsSingleStepAnswers() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = try multiCard()
        rig.current.inbox([card])
        var prompt = try XCTUnwrap(card.prompt)
        for ids in [["1", "1"], ["2", "submit"], ["other"]] {
            guard case .rejected = store.answer(prompt, in: rig.id, with: .options(ids)).state else {
                return XCTFail("Invalid options accepted")
            }
        }
        prompt.multi = nil
        guard case .rejected = store.answer(prompt, in: rig.id, with: .options(["1"])).state else {
            return XCTFail("No multi-select flag")
        }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        prompt.multi = true
        _ = store.answer(prompt, in: rig.id, with: .option("2"))
        let step = try XCTUnwrap(rig.current.sent("answer").first)
        XCTAssertEqual(step.option, "2")
        XCTAssertNil(step.options)
        rig.current.result(step)
        prompt.id = "after-toggle"
        prompt.fp = "after-toggle-fp"
        card.prompt = prompt
        rig.current.inbox([card])
        guard case .rejected = store.answer(prompt, in: rig.id, with: .options([])).state else {
            return XCTFail("Codex requires a choice or words")
        }
        XCTAssertEqual(rig.current.sent("answer").count, 1)
        card.agent = .agy
        rig.current.inbox([card])
        let empty = store.answer(prompt, in: rig.id, with: .options([]))
        let request = try XCTUnwrap(rig.current.sent("answer").last)
        XCTAssertEqual(request.options, [])
        rig.current.result(request, "rejected")
        XCTAssertEqual(empty.state, .rejected("请求已变化"))
    }
}

extension Core2Tests {
    @MainActor func testDraftObservationChangesOnlyWhenMembershipChanges() throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        @MainActor final class Change { var fired = false }
        func observeDrafts() -> Change {
            let change = Change()
            _ = withObservationTracking {
                (store.drafts, store.sessions, store.storageIssue)
            } onChange: {
                MainActor.assumeIsolated { change.fired = true }
            }
            return change
        }
        let first = observeDrafts()
        chat.draft = "请"
        XCTAssertTrue(first.fired)
        XCTAssertEqual(store.drafts, [rig.id])
        let second = observeDrafts()
        chat.draft += "检查"
        chat.draft += "一下"
        rig.clock.advance(400)
        XCTAssertFalse(second.fired)
        XCTAssertEqual(rig.disk.record?.drafts[rig.id], "请检查一下")
        chat.send(.submit)
        XCTAssertTrue(second.fired)
        XCTAssertTrue(store.drafts.isEmpty)
        let request = try XCTUnwrap(rig.current.sent("send").last)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: request.nonce,
                                     status: "rejected", code: "changed", message: "会话已改变"))
        XCTAssertTrue(store.drafts.isEmpty)
        XCTAssertTrue(chat.putBack(try XCTUnwrap(request.nonce)))
        XCTAssertEqual(store.drafts, [rig.id])
        chat.send(.submit)
        XCTAssertTrue(store.drafts.isEmpty)
        chat.draft = "编辑后清空"
        chat.draft = ""
        XCTAssertTrue(store.drafts.isEmpty)
    }

    @MainActor func testDraftSetRestoresWithoutOpeningSessionsAndIsolatesDemo() throws {
        let rig = Rig()
        rig.disk.record = PhoneRecord(address: rig.address, drafts: [rig.id: "笔记", "term_b": "草稿", "term_c": ""])
        let store = rig.make()
        XCTAssertEqual(store.drafts, [rig.id, "term_b"])
        store.startDemo(latency: .milliseconds(40), state: .full)
        XCTAssertEqual(store.drafts, ["term_slow"])
        XCTAssertFalse(store.conversation("term_slow").draft.isEmpty)
        XCTAssertNil(rig.disk.record?.drafts["term_slow"])
        store.endDemo()
        XCTAssertEqual(store.drafts, [rig.id, "term_b"])
        XCTAssertEqual(store.conversation(rig.id).draft, "笔记")
        rig.current.welcome()
        let pending = store.launch(.codex, like: nil, text: "第一条")
        let request = try XCTUnwrap(rig.current.sent("launch").last)
        rig.current.emit(HostMessage(type: "result", id: "new", nonce: request.nonce,
                                     status: "delivered", code: "not_sent"))
        XCTAssertTrue(pending.notSent)
        XCTAssertEqual(store.drafts, [rig.id, "term_b", "new"])
        store.forget()
        XCTAssertTrue(store.drafts.isEmpty)
    }

    /// UX07: whoever scrolls up is told when the older messages did not come.
    @MainActor func testOlderMessagesSayWhetherTheyCame() async throws {
        let rig = Rig()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g1", cursor: "1", items: [FeedItem(id: "i9", kind: .assistant)], hasMore: true, turn: .idle))
        Task { @MainActor in rig.clock.advance(12_000) }
        let late = await chat.loadOlder()
        XCTAssertFalse(late, "No answer in twelve seconds")
        XCTAssertEqual(rig.current.sent("feed.before").count, 1)
        let socket = rig.current
        socket.onWrite = { [weak socket] message in
            guard message.type == "feed.before" else { return }
            socket?.emit(HostMessage(type: "error", id: message.id, nonce: message.nonce, code: "gone"))
        }
        let refused = await chat.loadOlder()
        XCTAssertFalse(refused)
        socket.onWrite = { [weak socket] message in
            guard message.type == "feed.before" else { return }
            socket?.emit(HostMessage(type: "feed.page", id: message.id, gen: "g1", items: [FeedItem(id: "i1", kind: .assistant)], hasMore: false, nonce: message.nonce))
        }
        let came = await chat.loadOlder()
        XCTAssertTrue(came)
        XCTAssertEqual(chat.items.map(\.id), ["i1", "i9"])
        let nothing = await chat.loadOlder()
        XCTAssertTrue(nothing, "There is no more, and that is no failure")
    }

    /// In the morning: one has finished in the night, one was only taken up again. Both are new here.
    @MainActor func testAResultOfTheNightIsNewWhenItIsFirstSeen() throws {
        let rig = Rig()
        let store = try rig.online()
        let before = rig.clock.now.linkMilliseconds
        store.scene(.background)
        rig.clock.advance(8 * 3_600_000)
        store.scene(.active)
        var night = rig.card("term_b"), old = rig.card("term_c")
        night.state = .done
        night.lastAt = before + 3_600_000
        old.state = .done
        old.lastAt = before - 3_600_000
        rig.current.welcome()
        rig.current.inbox([rig.card(), night, old])
        XCTAssertEqual(store.sessions.count, 3)
        XCTAssertTrue(store.isUnread(night.id))
        XCTAssertFalse(store.isUnread(old.id))
        XCTAssertFalse(store.isUnread(rig.id))
    }

    @MainActor func testOpeningAndReceivingFeedDoesNotMarkRead() throws {
        let rig = Rig()
        let store = try rig.online()
        var card = rig.card()
        card.lastItem = "next"
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id))
        store.conversation(card.id).open()
        store.focus = nil
        rig.current.snapshot(card.id, items: [FeedItem(id: "next", kind: .assistant)])
        XCTAssertTrue(store.isUnread(card.id))
        card.lastItem = "later"
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id))
        XCTAssertEqual(rig.disk.record?.read[card.id], "i1")
        store.markRead(card.id)
        XCTAssertFalse(store.isUnread(card.id))
    }
}

extension Core2Tests {
    @MainActor func testDemoStatesPreserveNormalAndHaveIndependentInboxes() throws {
        let rig = Rig()
        let store = rig.make()
        XCTAssertEqual(Set(DemoState.allCases.map(\.rawValue)), ["normal", "full", "calm", "empty"])
        store.startDemo(latency: .milliseconds(40))
        rig.clock.advance(40)
        let normal = store.sessions
        XCTAssertFalse(try XCTUnwrap(normal.first?.prompt?.note).isEmpty)
        XCTAssertEqual(normal.filter { $0.state == .needsYou }.count, 4)
        XCTAssertEqual(normal.map(\.id), ["term_p1", "term_p2", "term_p3", "term_p4", "term_work",
                                         "term_crew", "term_done", "term_slow", "term_shell"])
        XCTAssertEqual(normal.first { $0.id == "term_work" }?.turn, .working)
        XCTAssertEqual(normal.first { $0.id == "term_crew" }?.turn, .idle)
        XCTAssertNil(normal.first { $0.id == "term_shell" }?.turn)
        store.startDemo(latency: .milliseconds(40), state: .full)
        rig.clock.advance(40)
        XCTAssertEqual(Array(store.sessions.prefix(normal.count)).map(\.id), normal.map(\.id))
        XCTAssertEqual(store.drafts.count, 1)
        store.startDemo(latency: .milliseconds(40), state: .calm)
        rig.clock.advance(80)
        XCTAssertTrue(store.isOnline)
        XCTAssertEqual(store.sessions.count, 2)
        XCTAssertTrue(store.sessions.allSatisfy { $0.state == .done && $0.prompt == nil && $0.turn == .idle })
        XCTAssertTrue(store.drafts.isEmpty)
        store.startDemo(latency: .milliseconds(40), state: .empty)
        rig.clock.advance(10_100)
        XCTAssertTrue(store.isOnline)
        XCTAssertTrue(store.sessions.isEmpty)
        XCTAssertTrue(store.drafts.isEmpty)
        let launch = store.launch(.claude, like: nil, text: "从这里开始")
        rig.clock.advance(40)
        XCTAssertEqual(launch.state, .done)
        XCTAssertEqual(store.sessions.count, 1)
        XCTAssertEqual(store.sessions.first?.turn, .working)
        XCTAssertEqual(rig.disk.saves, 0)
    }

    @MainActor func testDemoFullPromptsAndSubmittingSeveralChoices() throws {
        let rig = Rig()
        let store = rig.make()
        store.startDemo(latency: .milliseconds(300), state: .full)
        rig.clock.advance(300)
        func prompt(_ id: String) throws -> Prompt {
            try XCTUnwrap(store.sessions.first { $0.id == id }?.prompt)
        }
        let command = try prompt("term_command")
        XCTAssertEqual(command.kind, .approval)
        XCTAssertFalse(try XCTUnwrap(command.note).isEmpty)
        XCTAssertEqual(command.detail?.components(separatedBy: "\n").count, 14)
        let patch = try prompt("term_diff")
        XCTAssertEqual(patch.kind, .approval)
        XCTAssertFalse(try XCTUnwrap(patch.warning).isEmpty)
        let diff = try XCTUnwrap(patch.diff)
        XCTAssertEqual(diff.components(separatedBy: "\n").count, 40)
        let file = try XCTUnwrap(Diff.parse(diff).first)
        XCTAssertEqual(file.additions, 18)
        XCTAssertEqual(file.deletions, 18)
        XCTAssertEqual(file.hunks.first?.isTruncated, false)
        let plan = try prompt("term_plan")
        XCTAssertEqual(plan.kind, .plan)
        let markdown = try XCTUnwrap(plan.detail)
        XCTAssertLessThanOrEqual(markdown.utf8.count, 4096)
        XCTAssertEqual(markdown.components(separatedBy: "\n").count, 60)
        XCTAssertTrue(markdown.contains("```shell"))
        let id = "term_multi"
        let multi = try prompt(id)
        XCTAssertEqual(multi.multi, true)
        XCTAssertEqual(multi.options.map(\.checked), [false, true, false, false])
        let toggle = store.answer(multi, in: id, with: .option("2"))
        rig.clock.advance(300)
        XCTAssertEqual(toggle.state, .done)
        let next = try prompt(id)
        XCTAssertNotEqual(next.fp, multi.fp)
        XCTAssertEqual(next.options[1].checked, false)
        XCTAssertEqual(next.options[1].text, multi.options[1].text)
        let answer = store.answer(next, in: id, with: .options(["1", "3"]))
        XCTAssertEqual(answer.state, .sending)
        rig.clock.advance(300)
        XCTAssertEqual(answer.state, .done)
        let card = try XCTUnwrap(store.sessions.first { $0.id == id })
        XCTAssertNil(card.prompt)
        XCTAssertEqual(card.turn, .working)
        let chat = store.conversation(id)
        chat.open()
        rig.clock.advance(300)
        let question = try XCTUnwrap(chat.items.last?.questions?.first)
        XCTAssertTrue(question.multi)
        XCTAssertEqual(question.answer, "代码格式、无障碍检查")
    }

    @MainActor func testLongDemoPagesContainThreeHundredDistinctItems() async throws {
        let rig = Rig()
        let store = rig.make()
        store.startDemo(latency: .milliseconds(40), state: .full)
        rig.clock.advance(80)
        let chat = store.conversation("term_long")
        chat.open()
        rig.clock.advance(40)
        XCTAssertEqual(chat.items.count, 60)
        for page in 2...5 {
            XCTAssertTrue(chat.hasMore)
            Task { @MainActor in rig.clock.advance(40) }
            await chat.loadOlder()
            XCTAssertEqual(chat.items.count, page * 60)
        }
        XCTAssertFalse(chat.hasMore)
        XCTAssertEqual(Set(chat.items.map(\.id)).count, 300)
        XCTAssertEqual(chat.items.last?.id, store.sessions.first { $0.id == chat.id }?.lastItem)
        let times = chat.items.compactMap(\.at)
        XCTAssertEqual(times, times.sorted())
        let text = chat.items.filter { $0.kind == .assistant }.compactMap(\.text).joined(separator: "\n")
        for sample in ["```swift", "```python", "```shell", "```json", "| --- |", "\n  - ", "Packages/AtlasSearch/Tests/",
                       "杭州", "West Lake"] {
            XCTAssertTrue(text.contains(sample), "Missing \(sample)")
        }
    }

    @MainActor func testDemoTypingOnlyWhileRunningAndOpen() throws {
        for ms in [40, 300, 600] {
            let rig = Rig()
            let store = rig.make()
            store.startDemo(latency: .milliseconds(ms), state: .full)
            rig.clock.advance(ms)
            let id = "term_work"
            func newest() -> String? { store.sessions.first { $0.id == id }?.lastItem }
            let initial = try XCTUnwrap(newest())
            rig.clock.advance(7_000)
            XCTAssertEqual(newest(), initial)
            let chat = store.conversation(id)
            chat.open()
            rig.clock.advance(ms)
            let lines = chat.live
            let count = chat.items.count
            rig.clock.advance(3_000)
            XCTAssertNotEqual(chat.live, lines)
            XCTAssertEqual(chat.items.count, count + 1)
            XCTAssertNotEqual(newest(), initial)
            XCTAssertEqual(newest(), chat.items.last?.id)
            rig.clock.advance(3_000)
            XCTAssertEqual(chat.items.count, count + 2)
            let last = newest()
            let latestLines = chat.live
            store.conversation("term_done").open()
            rig.clock.advance(7_000)
            XCTAssertEqual(newest(), last)
            chat.open()
            rig.clock.advance(ms)
            XCTAssertEqual(chat.items.last?.id, last)
            XCTAssertEqual(chat.live, latestLines)
            rig.clock.advance(3_000)
            XCTAssertNotEqual(newest(), last)
            let stop = store.stop(id)
            rig.clock.advance(ms)
            XCTAssertEqual(stop.state, .done)
            XCTAssertEqual(store.sessions.first { $0.id == id }?.turn, .idle)
            let stopped = newest()
            rig.clock.advance(7_000)
            XCTAssertEqual(newest(), stopped)
            XCTAssertTrue(chat.live.isEmpty)
        }
    }
}

extension Core2Tests {
    @MainActor func testPageCursorBelongsToThePageThatWasApplied() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id), socket = rig.current
        chat.open()
        socket.snapshot(rig.id, items: [.init(id: "anchor", kind: .user)], more: true)
        let newer = FeedItem(id: "already", kind: .assistant, text: "new")
        socket.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "delta", items: [newer], turn: .working))
        socket.onWrite = { [weak socket, weak chat] request in
            guard request.type == "feed.before" else { return }
            var page = HostMessage(type: "feed.page", id: request.id, gen: request.gen, cursor: "page",
                                   items: [.init(id: "first", kind: .assistant), .init(id: "already", kind: .assistant, text: "old"),
                                           .init(id: "third", kind: .user)], hasMore: true, nonce: "wrong")
            socket?.emit(page)
            page.nonce = request.nonce
            page.gen = "old"
            socket?.emit(page)
            XCTAssertEqual(chat?.request.cursor, "delta")
            page.gen = request.gen
            socket?.emit(page)
        }
        await chat.loadOlder()
        XCTAssertEqual(chat.saved?.cursor, "page")
        XCTAssertEqual(chat.saved?.items.map(\.id), ["first", "already", "third", "anchor"])
        XCTAssertEqual(chat.items[1], newer)
        socket.onWrite = { [weak socket] request in
            guard request.type == "feed.before" else { return }
            socket?.emit(HostMessage(type: "feed.page", id: request.id, gen: request.gen, items: [], hasMore: true, nonce: request.nonce))
        }
        await chat.loadOlder()
        XCTAssertEqual(chat.request.cursor, "page")
        socket.onWrite = { [weak chat] request in if request.type == "feed.before" { chat?.close() } }
        await chat.loadOlder()
        let nonce = try XCTUnwrap(socket.sent("feed.before").last?.nonce)
        chat.open()
        socket.emit(HostMessage(type: "feed.page", id: rig.id, gen: "g1", cursor: "late", items: [], hasMore: false, nonce: nonce))
        XCTAssertEqual(chat.request.cursor, "page")
    }

    @MainActor func testAnOlderPhonesFeedIsShownButAsksForPicturesOnce() throws {
        let rig = Rig()
        let feed = try JSONDecoder().decode(SavedFeed.self, from: Data(#"{"gen":"g","cursor":"c","items":[{"id":"x","kind":"user","text":""}],"turn":"idle","hasMore":false}"#.utf8))
        rig.disk.snapshot = InboxCache(address: rig.address, sessions: [rig.card()], feeds: [rig.id: feed])
        rig.disk.record = PhoneRecord(address: rig.address, focus: rig.id)
        let store = rig.make(), chat = store.conversation(rig.id)
        XCTAssertEqual(chat.items, feed.items)
        XCTAssertEqual(rig.current.sent("hello").first?.open, FeedRequest(id: rig.id))
        let cached = try JSONDecoder().decode(SavedFeed.self, from: JSONEncoder().encode(chat.saved))
        XCTAssertNil(Conversation(id: rig.id, store: store, draft: "", feed: cached, locals: []).request.cursor)
        rig.current.welcome()
        rig.current.snapshot(rig.id, items: [.init(id: "x", kind: .user, pictures: [.init(w: 3, h: 2)])])
        let snapshot = InboxCache(address: rig.address, sessions: [rig.card()], feeds: [rig.id: try XCTUnwrap(chat.saved)])
        let fresh = try XCTUnwrap(JSONDecoder().decode(InboxCache.self, from: snapshot.encoded()).feeds[rig.id])
        let restored = Conversation(id: rig.id, store: store, draft: "", feed: fresh, locals: [])
        XCTAssertEqual(restored.items.first?.pictures, [.init(w: 3, h: 2)])
        XCTAssertEqual(restored.request, FeedRequest(id: rig.id, gen: "g1", cursor: "c1"))
    }
}

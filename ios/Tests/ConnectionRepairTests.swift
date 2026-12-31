import SwiftUI
import XCTest
@testable import HerdrLink

private final class HandoffNode: NodeDriver {
    let available = true
    var reply: (@MainActor (NodeSnapshot) -> Void)?
    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void) {
        if action != .stop { self.reply = reply }
    }
    @MainActor func running() throws {
        let answer = try XCTUnwrap(reply)
        reply = nil
        answer(NodeSnapshot(state: "running", id: "nFixture", owner: 71))
    }
}

@MainActor final class ConnectionRepairTests: XCTestCase {
    private func upload(_ rig: Rig, _ store: AppStore) throws {
        let mac = rig.current
        mac.emit(HostMessage(type: "welcome", features: ["web", "files", "inbox.refresh"]))
        mac.inbox([rig.card()])
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce,
                             port: 43210, ticket: String(repeating: "a", count: 48)))
        let file = Attachment(id: UUID().uuidString, name: "test.pdf", kind: "application/pdf", size: 1, at: rig.clock.now.linkMilliseconds)
        let copy = try FileDesk.draft(file.name)
        try Data([0]).write(to: copy)
        XCTAssertTrue(store.attach(file, from: copy, to: rig.id))
        XCTAssertTrue(store.desk.isBusy)
        XCTAssertEqual(mac.sent("file.put").count, 1)
    }

    func testPullKeepsUploadAndCountsOnlyTheRequestedInbox() throws {
        let first = Rig(), second = Rig()
        let macs = Macs(MacShelf(folders: { [] }, make: { $0 == MacShelf.first ? first.make() : second.make() }))
        try macs.pair(first.address)
        try upload(first, macs.front)
        try macs.add("100.95.2.4")
        second.current.closed?(nil)
        second.current.closed?(nil)
        let app = AppModel(store: macs, options: LaunchOptions([])), mac = first.current
        let pull = InboxRefresh(macs)
        app.reconnect()
        XCTAssertFalse(mac.ended)
        XCTAssertTrue(macs.front.desk.isBusy)
        XCTAssertTrue(macs.front.canAnswer)
        XCTAssertEqual(second.sockets.count, 3)
        let nonce = try XCTUnwrap(mac.sent("inbox.refresh").last?.nonce)
        mac.inbox([first.card()])
        mac.emit(HostMessage(type: "inbox", sessions: [first.card()], usage: [], nonce: "unrelated"))
        XCTAssertEqual(pull.result(expired: true), .failed)
        mac.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true, nonce: nonce))
        XCTAssertEqual(pull.result(expired: true), .failed)
        mac.emit(HostMessage(type: "inbox", sessions: [first.card()], usage: [], nonce: nonce))
        XCTAssertEqual(pull.result(), .partial, "The second Mac was already disconnected at the pull")
        XCTAssertEqual(pull.result(expired: true), .partial)
        second.current.inbox()
        XCTAssertEqual(pull.result(), .answered)
        let next = InboxRefresh(macs)
        app.reconnect()
        mac.emit(HostMessage(type: "inbox", sessions: [first.card()], usage: [], nonce: nonce))
        XCTAssertEqual(next.result(expired: true), .failed)
        XCTAssertEqual(mac.sent("file.put").count, 1)
        XCTAssertTrue(macs.front.desk.isBusy)
    }

    func testFileOnlyHandoffWaitsTwoAndAHalfSeconds() throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        try upload(rig, store)
        let mac = rig.current
        rig.path.changed?()
        rig.clock.advance(2499)
        XCTAssertFalse(mac.ended)
        XCTAssertFalse(store.accepts)
        rig.clock.advance(1)
        XCTAssertTrue(mac.ended)
        XCTAssertEqual(rig.sockets.count, 2)
    }

    func testFirstMinuteAfterLossCapsForegroundGaps() throws {
        let rig = Rig(), store = try rig.online()
        rig.path.changed?()
        rig.clock.advance(2500)
        let start = rig.clock.now
        for delay in [500, 1000, 2000] + Array(repeating: 3000, count: 19) {
            let count = rig.sockets.count
            rig.current.closed?(nil)
            rig.clock.advance(delay - 1)
            XCTAssertEqual(rig.sockets.count, count)
            rig.clock.advance(1)
            XCTAssertEqual(rig.sockets.count, count + 1)
        }
        XCTAssertEqual(rig.clock.now.timeIntervalSince(start), 60.5)
        let last = rig.current
        last.closed?(nil)
        rig.clock.advance(15_249)
        XCTAssertTrue(last === rig.current)
        rig.clock.advance(1)
        XCTAssertFalse(last === rig.current)
        rig.current.closed?(nil)
        let waiting = rig.current
        rig.path.changed?()
        XCTAssertFalse(waiting === rig.current)
        rig.current.welcome()
        XCTAssertTrue(store.accepts)
    }

    func testNewLineWaitsForItsOwnRouteAndRoundTrip() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.inbox(rtt: 25)
        XCTAssertEqual(store.link, .online(.init(kind: .direct, rtt: 25)))
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertEqual(store.link, .online(.init(kind: .unknown, rtt: 0)))
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], route: "", rtt: 0))
        XCTAssertEqual(store.link, .online(.init(kind: .unknown, rtt: 0)))
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], route: "relay", rtt: 540))
        XCTAssertEqual(store.link, .online(.init(kind: .relay, rtt: 540)))
    }

    func testFullDialsKeepTheirWholeDeadline() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.closed?(nil)
        for gap in [500, 1000, 2000, 3000] {
            let socket = rig.current
            rig.clock.advance(11_999)
            XCTAssertFalse(socket.ended)
            rig.clock.advance(1)
            XCTAssertTrue(socket.ended)
            rig.clock.advance(gap - 1)
            XCTAssertTrue(socket === rig.current)
            rig.clock.advance(1)
            XCTAssertFalse(socket === rig.current)
        }
        rig.current.welcome()
        XCTAssertTrue(store.accepts)
    }

    func testReadyNodeDoesNotCutAProvenFallback() throws {
        let rig = Rig(), driver = HandoffNode()
        let suite = UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let phone = PhoneSettings(defaults: defaults)
        phone.connectionWay = .builtIn
        rig.disk.record = PhoneRecord(embeddedID: "nFixture", address: rig.address)
        let socket: (TunnelRoute) -> TestChannel = { way in
            let mac = TestChannel()
            mac.tunnelRoute = way
            rig.sockets.append(mac)
            return mac
        }
        let store = AppStore(clock: rig.clock, path: rig.path, disk: rig.disk, phone: phone, driver: driver,
                             externalAvailable: { true }, makeEmbedded: { _, owner in socket(.builtIn(owner: owner, session: 1)) },
                             jitter: { 0 }, factory: { _ in socket(.external) })
        try driver.running()
        rig.current.closed?(nil)
        try upload(rig, store)
        let mac = rig.current
        rig.clock.advance(2000)
        XCTAssertTrue(store.node.sleeping)
        rig.path.changed?()
        mac.emit(HostMessage(type: "pong", t: try XCTUnwrap(mac.sent("ping").last?.t)))
        XCTAssertTrue(store.accepts)
        try driver.running()
        XCTAssertFalse(mac.ended)
        XCTAssertTrue(store.desk.isBusy)
        XCTAssertEqual(store.usingWay, .external)
        mac.closed?(nil)
        XCTAssertEqual(store.attemptingWay, .builtIn)
    }

    func testMatchingPageBeforePongFinishesWithoutRetry() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id), mac = rig.current
        chat.open()
        mac.snapshot(rig.id, items: [.init(id: "anchor", kind: .user)], more: true)
        mac.onWrite = { message in
            guard message.type == "feed.before" else { return }
            rig.path.changed?()
            var page = HostMessage(type: "feed.page", id: rig.id, gen: "different", cursor: "older",
                                   items: [.init(id: "old", kind: .assistant)], hasMore: false, nonce: message.nonce)
            mac.emit(page)
            XCTAssertEqual(chat.request.cursor, "c1")
            page.gen = message.gen
            mac.emit(page)
            XCTAssertFalse(store.accepts)
            mac.emit(HostMessage(type: "pong", t: mac.sent("ping").last?.t))
            rig.clock.advance(12_000)
        }
        let loaded = await chat.loadOlder()
        mac.onWrite = nil
        XCTAssertTrue(loaded)
        XCTAssertEqual(chat.items.map(\.id), ["old", "anchor"])
        XCTAssertEqual(chat.request.cursor, "older")
        XCTAssertEqual(mac.sent("feed.before").count, 1)
    }

    func testRefusalGuideLeavesFiveSecondHandshakeAlone() throws {
        let rig = Rig(), store = rig.make(), app = AppModel(store: store, options: LaunchOptions([]))
        try store.pair(rig.address)
        rig.current.closed?(403)
        rig.clock.advance(1500)
        rig.current.closed?(403)
        guard case .refused = store.link else { return XCTFail("Expected two refusals") }
        rig.clock.advance(4000)
        app.reconnect(store)
        let allowed = rig.current
        XCTAssertTrue(store.isDialing)
        rig.clock.advance(4000)
        XCTAssertEqual(store.linkWait, .connecting)
        app.reconnect(store)
        rig.clock.advance(1000)
        allowed.welcome()
        XCTAssertFalse(store.isDialing)
        XCTAssertFalse(allowed.ended)
        XCTAssertTrue(store.accepts)
        XCTAssertEqual(rig.sockets.count, 3)
    }

    func testSlowReturnAndHandoffNameTheMacOnlyAfter400ms() throws {
        let rig = Rig(), store = try rig.online()
        let macs = Macs(store)
        store.rename(to: "甲")
        func caption() -> String? { LinkNotice.progress(macs, current: store)?.text }
        store.scene(.background)
        store.scene(.inactive)
        store.scene(.active)
        let ping = try XCTUnwrap(rig.current.sent("ping").last?.t)
        rig.clock.advance(399)
        XCTAssertNil(caption())
        rig.clock.advance(1)
        XCTAssertEqual(caption(), "正在检查与甲的连接")
        rig.current.inbox()
        rig.current.emit(HostMessage(type: "pong", t: ping - 1))
        XCTAssertEqual(caption(), "正在检查与甲的连接")
        XCTAssertFalse(store.canAnswer)
        rig.current.emit(HostMessage(type: "pong", t: ping))
        XCTAssertNil(caption())
        XCTAssertTrue(store.canAnswer)

        rig.path.changed?()
        rig.clock.advance(399)
        XCTAssertNil(caption())
        rig.clock.advance(1)
        XCTAssertEqual(caption(), "正在检查与甲的连接")
        rig.clock.advance(2100)
        XCTAssertEqual(caption(), "正在连接甲")
        rig.current.welcome()
        XCTAssertEqual(caption(), "正在更新甲的会话")
        XCTAssertFalse(store.canAnswer)
        rig.current.inbox()
        XCTAssertTrue(store.canAnswer)
        XCTAssertNil(caption())
        rig.path.changed?()
        rig.current.emit(HostMessage(type: "pong", t: rig.current.sent("ping").last?.t))
        rig.clock.advance(400)
        XCTAssertNil(caption())
    }

    func testSlowFirstInboxCountsTimeAlreadySpentConnecting() throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.clock.advance(320)
        rig.current.welcome()
        rig.clock.advance(79)
        XCTAssertNil(store.linkWait)
        rig.clock.advance(1)
        XCTAssertEqual(store.linkWait, .sessions)
        rig.current.inbox()
        XCTAssertNil(store.linkWait)
        rig.path.changed?()
        store.scene(.background)
        rig.clock.advance(500)
        XCTAssertNil(store.linkWait)
    }

    func testPullNamesTheLiveMacWhileTheOtherSleeps() throws {
        let a = Rig(), b = Rig()
        let macs = Macs(MacShelf(folders: { [] }, make: { $0 == MacShelf.first ? a.make() : b.make() }))
        try macs.pair(a.address)
        macs.front.rename(to: "甲")
        a.current.emit(.init(type: "welcome", features: ["inbox.refresh"]))
        a.current.inbox()
        let other = try macs.add("100.95.2.4")
        other.rename(to: "乙")
        b.current.inbox()
        b.current.closed?(nil)
        b.clock.advance(2000)
        let pull = InboxRefresh(macs)
        macs.refresh()
        let nonce = try XCTUnwrap(a.current.sent("inbox.refresh").last?.nonce)
        a.current.inbox()
        XCTAssertEqual(pull.result(), .pending)
        a.current.emit(.init(type: "inbox", sessions: [], usage: [], nonce: nonce))
        XCTAssertEqual(pull.result(), .partial)
        XCTAssertEqual(pull.confirmation, "已和甲核对过")
        XCTAssertTrue(other.isDialing)
        XCTAssertTrue(LinkNotice.progress(macs, current: nil)?.text.hasPrefix("正在重新连接乙，内容截至") == true)
        XCTAssertNil(LinkNotice.progress(macs, current: macs.front))
        b.current.inbox()
        XCTAssertEqual(pull.result(), .answered)
        XCTAssertNil(LinkNotice.progress(macs, current: nil))
    }

    func testPairingAndRecoveryUseThePhonePage() {
        let ready = PhoneNetwork.ready("100.96.1.1")
        let lost = LinkStory(link: .waiting(since: .now), phone: ready, isFirst: true)
        let refused = LinkStory(link: .refused(""), phone: ready)
        for text in [LinkStory.setup, lost.steps.joined(), refused.steps.joined()] {
            for word in ["在 Herdr 里打开", "手机", "iPhone", "Enter", "Y"] {
                XCTAssertTrue(text.contains(word), word)
            }
            XCTAssertFalse(text.contains("授权这台 iPhone"))
        }
        XCTAssertTrue(LinkStory.setup.contains("按 C"))
        XCTAssertTrue(lost.steps.joined().contains("继续接入"))
        XCTAssertTrue(lost.steps.joined().contains("热点"))
        XCTAssertFalse(lost.text.contains("没有问题"))
    }
}

/// The journal is ready first. The inbox can be released at any point in the node startup.
@MainActor private final class SplitDisk: CoreDisk {
    let saved: PhoneRecord
    var finish: ((InboxCache?) -> Void)?
    init(_ saved: PhoneRecord) { self.saved = saved }
    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        finish = { [saved] in receive(saved, $0) }
    }
    func load(prepare: @escaping @MainActor (PhoneRecord) -> Void, _ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        prepare(saved)
        load(receive)
    }
    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void) { completion(true) }
    func withdraw(_ record: PhoneRecord) -> Bool { true }
    func cache(_ snapshot: InboxCache) {}
    func flush() {}
    func erase() throws {}
}

extension ConnectionRepairTests {
    func testApprovedNodeStartsBeforeEmptyOrFullCacheButHelloAndUpdatesWait() throws {
        let suite = UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let phone = PhoneSettings(defaults: defaults)
        phone.connectionWay = .builtIn
        for count in [0, InboxCache.maxSessions] {
            let rig = Rig(), driver = HandoffNode(), channel = TestChannel()
            let disk = SplitDisk(PhoneRecord(embeddedID: "nFixture", address: rig.address))
            let old = (0..<count).map { rig.card("old\($0)") }
            let rows = (0..<InboxCache.maxItems).map { FeedItem(id: "item\($0)", kind: .assistant, text: "旧") }
            let feed = SavedFeed(gen: "g", cursor: "last", items: rows, hasMore: true, turn: .idle)
            let cache = InboxCache(address: rig.address, sessions: old, inboxAt: rig.clock.now,
                                   feeds: Dictionary(uniqueKeysWithValues: old.map { ($0.id, feed) }))
            var order: [String] = []
            let store = AppStore(clock: rig.clock, path: rig.path, disk: disk, phone: phone, driver: driver,
                                 externalAvailable: { false }, makeEmbedded: { _, owner in
                order.append("socket")
                channel.tunnelRoute = .builtIn(owner: owner, session: 1)
                return channel
            }, factory: { _ in XCTFail("No fallback"); return TestChannel() })
            try driver.running()
            order.append("node")
            store.restored = { order.append("restored") }
            XCTAssertTrue(store.isRestoring)
            XCTAssertTrue(store.sessions.isEmpty)
            XCTAssertFalse(store.isConnected)
            XCTAssertTrue(channel.writes.isEmpty)
            channel.onWrite = { [weak channel, weak store] message in
                guard message.type == "hello", let store else { return }
                XCTAssertFalse(store.isRestoring)
                XCTAssertEqual(store.sessions, old)
                if let first = old.first { XCTAssertEqual(store.conversation(first.id).items, rows) }
                order.append("hello")
                channel?.inbox([rig.card("fresh")])
                order.append("fresh")
            }
            order.append("cache")
            disk.finish?(count == 0 ? nil : cache)
            XCTAssertEqual(order, ["node", "cache", "restored", "socket", "hello", "fresh"])
            XCTAssertEqual(store.sessions.map(\.id), ["fresh"])
            XCTAssertTrue(store.canAnswer)
        }
    }

    func testOnlyApprovedValidPairingsPrepareEarly() throws {
        let suite = UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let phone = PhoneSettings(defaults: defaults)
        phone.connectionWay = .builtIn
        let rig = Rig()
        for saved in [PhoneRecord(address: rig.address), PhoneRecord(embeddedID: "nFixture", address: "")] {
            let driver = HandoffNode(), disk = SplitDisk(saved)
            let store = AppStore(clock: rig.clock, path: rig.path, disk: disk, phone: phone, driver: driver, factory: { _ in TestChannel() })
            XCTAssertTrue(store.isRestoring)
            XCTAssertNil(driver.reply)
        }
    }

    func testSecondApprovalKeepsExternalAdviceUntilBothBuiltInWelcomes() throws {
        let suite = UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let phone = PhoneSettings(defaults: defaults)
        phone.connectionWay = .builtIn
        let a = Rig(), b = Rig(), first = HandoffNode(), second = HandoffNode()
        a.disk.record = PhoneRecord(embeddedID: "nFixture", address: a.address)
        let macs = Macs(MacShelf(folders: { [] }, make: { name in
            let rig = name == MacShelf.first ? a : b
            let socket: () -> TestChannel = {
                let channel = TestChannel()
                rig.sockets.append(channel)
                return channel
            }
            return AppStore(clock: rig.clock, path: rig.path, disk: rig.disk, phone: phone, driver: rig === a ? first : second,
                            externalAvailable: { true }, makeEmbedded: { _, owner in
                let channel = socket()
                channel.tunnelRoute = .builtIn(owner: owner, session: 1)
                return channel
            }, factory: { _ in socket() })
        }))
        try first.running()
        a.current.welcome()
        macs.front.rename(to: "甲")
        let other = try macs.add("100.95.2.4")
        other.rename(to: "乙")
        try second.running()
        b.current.emit(.init(type: "welcome", features: ["node.allow"]))
        XCTAssertEqual(macs.affected, "甲、乙")
        XCTAssertEqual(macs.needsExternal, ["乙"])
        XCTAssertTrue(other.offersApproval)
        XCTAssertFalse(macs.front.offersApproval)
        XCTAssertTrue(b.current.sent("node.allow").isEmpty)
        other.confirmNode(try XCTUnwrap(other.node.candidate))
        b.current.emit(.init(type: "node.allowed", nonce: other.node.pending, stableID: "nFixture"))
        XCTAssertFalse(other.offersApproval)
        XCTAssertEqual(macs.needsExternal, ["乙"])
        b.current.welcome()
        XCTAssertTrue(macs.needsExternal.isEmpty)
        XCTAssertEqual(a.sockets.count, 1)
        XCTAssertFalse(a.current.ended)
    }
}

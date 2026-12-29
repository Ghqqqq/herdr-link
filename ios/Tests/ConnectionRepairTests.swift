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
        XCTAssertEqual(pull.result(), .pending)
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
        rig.clock.advance(4000)
        app.reconnect(store)
        rig.clock.advance(1000)
        allowed.welcome()
        XCTAssertFalse(allowed.ended)
        XCTAssertTrue(store.accepts)
        XCTAssertEqual(rig.sockets.count, 3)
    }
}

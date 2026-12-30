import XCTest
@testable import HerdrLink

@MainActor private final class SnagMemory: SnagStore {
    var saved: [Snag] = []
    var writes = 0
    func load(_ receive: @escaping @MainActor ([Snag]) -> Void) { receive(saved) }
    func save(_ notes: [Snag]) { writes += 1; saved = notes }
}

final class SnagTests: XCTestCase {
    @MainActor func testPassesAndGestures() {
        let clock = ManualClock(), disk = SnagMemory()
        let s = Snags(clock: clock, store: disk)
        s.pass(900) // launch
        s.pass(249)
        for _ in 0..<4 { s.pass(35, tracking: true) }
        s.pass(34, tracking: true)
        s.pass(0)
        clock.advance(20_000)
        XCTAssertTrue(s.notes.isEmpty)
        XCTAssertEqual(disk.writes, 0)
        for ms in [250.0, 251.0] {
            s.pass(ms)
            for duration in [34.1, 36, 37, 38, 39, 40] { s.pass(duration, tracking: true) }
            s.pass(0)
        }
        XCTAssertEqual(s.notes.map(\.kind), [.hang, .scroll])
        XCTAssertEqual(s.notes.map(\.ms), [251, 40])
        XCTAssertEqual(s.notes.map(\.n), [2, 12])
        s.scene(.background)
        for _ in 0..<10 { s.pass(999, tracking: true) }
        s.scene(.active)
        s.pass(990)
        XCTAssertEqual(s.notes.map(\.ms), [251, 40])
    }

    @MainActor func testStartAndReturn() {
        for extra in [-1, 0, 1] {
            let clock = ManualClock(), disk = SnagMemory(), rig = Rig()
            let mac = rig.make()
            let s = Snags(clock: clock, store: disk, launchedAt: clock.now.linkMilliseconds - 1000)
            clock.advance(500 + extra)
            s.drawn()
            s.path(false)
            clock.advance(20_000)
            s.path(true)
            clock.advance(3500)
            s.fresh(mac)
            s.scene(.background)
            clock.advance(20_000)
            s.scene(.active)
            clock.advance(400 + extra)
            s.drawn()
            clock.advance(4600)
            s.fresh(mac)
            XCTAssertEqual(s.notes.map(\.stage), extra < 0 ? [] : [.drawn, .fresh])
            XCTAssertEqual(s.notes.map(\.n), extra < 0 ? [] : [2, 2])
            XCTAssertEqual(s.notes.map(\.ms), extra < 0 ? [] : [1500 + extra, 5000 + extra])
        }
    }

    @MainActor func testOpenAndReconnect() {
        let rig = Rig(), clock = rig.clock
        let mac = rig.make(), chat = mac.conversation(rig.id)
        let s = Snags(clock: clock, store: SnagMemory())
        s.fresh(mac)
        for extra in [-1, 0, 1] {
            s.lost(mac, reason: .timeout)
            s.open(chat)
            clock.advance(500 + extra)
            s.shown(chat, rows: 40)
            s.pass(0)
            s.path(false)
            clock.advance(30_000)
            s.path(true)
            clock.advance(1500)
            s.rows(chat, count: 201)
            clock.advance(3000)
            s.fresh(mac)
            if extra < 0 { XCTAssertTrue(s.notes.isEmpty) }
        }
        XCTAssertEqual(s.notes.map(\.stage), [.cached, .fresh, .timeout])
        XCTAssertEqual(s.notes.map(\.n), [2, 2, 2])
        XCTAssertEqual(s.notes.map(\.ms), [501, 2001, 5001])
        XCTAssertEqual(s.notes.map(\.size), [.s, .l, nil])
        s.lost(mac, reason: .disconnected)
        s.open(chat)
        s.scene(.background)
        clock.advance(60_000)
        s.scene(.active)
        s.fresh(mac)
        s.rows(chat, count: 200)
        XCTAssertEqual(s.notes.count, 3)
    }

    @MainActor func testSendActAndTap() {
        let clock = ManualClock()
        let s = Snags(clock: clock, store: SnagMemory())
        for extra in [-1, 0, 1] {
            s.begin("a", action: .answer)
            s.begin("b", agent: .claude, terminal: true)
            clock.advance(5000 + extra)
            s.finish("a")
            clock.advance(5000)
            s.finish("b")
            if extra < 0 { XCTAssertTrue(s.notes.isEmpty) }
        }
        XCTAssertEqual(s.notes.map(\.kind), [.act, .send])
        XCTAssertEqual(s.notes.map(\.ms), [5001, 10001])
        XCTAssertEqual(s.notes.map(\.n), [2, 2])
        XCTAssertEqual(s.notes.last?.link, .terminal)
        for action in [Snag.Stage.stop, .launch, .close, .engine, .history] {
            s.begin("a", action: action)
            s.finish("a", unknown: true)
            XCTAssertEqual(s.notes.last?.stage, action)
        }
        s.begin("a")
        s.finish("a", failed: true, code: "busy")
        XCTAssertEqual(s.notes.last?.code, .busy)
        s.begin("b")
        s.finish("b", unknown: true)
        XCTAssertEqual(s.notes.last?.stage, .unknown)
        s.tap(.moving)
        s.tap(.moving)
        XCTAssertEqual(s.notes.last?.n, 2)
        s.button(1)
        clock.advance(2001)
        s.button(1)
        s.button(1)
        XCTAssertEqual(s.notes.last?.stage, .moving)
        clock.advance(2000)
        s.button(1)
        XCTAssertEqual(s.notes.last?.stage, .repeated)
        XCTAssertEqual(s.notes.last?.ms, 2000)
    }

    @MainActor func testSuspendedTimeAndOptOut() {
        let clock = ManualClock(), disk = SnagMemory()
        let s = Snags(clock: clock, store: disk)
        s.begin("a")
        s.begin("b", action: .launch)
        s.path(false)
        clock.advance(12000)
        s.scene(.background)
        s.path(true)
        clock.advance(12000)
        s.tap(.answered)
        s.scene(.active)
        s.finish("a")
        s.finish("b")
        XCTAssertTrue(s.notes.isEmpty)
        s.tap(.checking)
        clock.advance(9999)
        XCTAssertEqual(disk.writes, 0)
        clock.advance(1)
        XCTAssertEqual(disk.writes, 1)
        s.tap(.renewed)
        s.scene(.background)
        XCTAssertEqual(disk.saved, s.notes)
        s.enabled = false
        s.scene(.active)
        s.tap(.checking)
        clock.advance(60_000)
        XCTAssertTrue(disk.saved.isEmpty)
        XCTAssertTrue(s.notes.isEmpty)
        XCTAssertEqual(disk.writes, 3)
    }

    @MainActor func testNoStringsAndRealSendAndOpenHooks() throws {
        let rig = Rig(), mac = try rig.online(), disk = SnagMemory()
        let s = Snags(clock: rig.clock, store: disk)
        let all = Macs(mac)
        all.snags = s
        var card = rig.card()
        card.title = "PRIVATE"
        card.folder = "PRIVATE"
        card.fallback = .reopen
        rig.current.inbox([card])
        let chat = mac.conversation(rig.id)
        chat.open()
        rig.clock.advance(2100)
        rig.current.snapshot(rig.id, items: [.init(id: "PRIVATE", kind: .assistant, text: "PRIVATE")])
        chat.draft = "PRIVATE"
        XCTAssertTrue(chat.send(.submit))
        let command = try XCTUnwrap(rig.current.sent("send").last)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command.nonce, status: "rejected",
                                     code: "PRIVATE", message: "PRIVATE", screen: ["PRIVATE"], draft: "PRIVATE"))
        XCTAssertEqual(s.notes.map(\.kind), [.open, .send])
        XCTAssertEqual(s.notes.last?.code, .unknown)
        XCTAssertEqual(s.notes.last?.agent, .codex)
        XCTAssertEqual(s.notes.last?.link, .terminal)
        let prompt = Prompt(id: "PRIVATE", fp: "PRIVATE", kind: .menu, title: "PRIVATE", options: [], freeText: false, assurance: .checked)
        let decisions = Decisions(store: all)
        _ = decisions.nudge(prompt, at: .init(session: "PRIVATE", place: .inbox))
        XCTAssertEqual(s.notes.last?.kind, .tap)
        let bytes = try JSONEncoder().encode(s.notes)
        XCTAssertFalse(String(decoding: bytes, as: UTF8.self).contains("PRIVATE"))
        XCTAssertTrue(SnagFile.decode(Data("broken".utf8)).isEmpty)
        XCTAssertTrue(SnagFile.decode(Data(#"[{"kind":"tap","stage":"PRIVATE","at":42,"ms":0}]"#.utf8)).isEmpty)
    }

    @MainActor func testActionsAndStaleInboxUseFixedStages() async throws {
        let rig = Rig(), mac = try rig.online(), socket = rig.current, all = Macs(mac)
        let s = Snags(clock: rig.clock, store: SnagMemory())
        all.snags = s
        let prompt = Prompt(id: "PRIVATE", fp: "PRIVATE", kind: .text, title: "PRIVATE", options: [], freeText: true, assurance: .checked)
        var card = rig.card(), working = rig.card("term_b")
        card.state = .needsYou
        card.prompt = prompt
        working.state = .working
        working.turn = .working
        socket.inbox([card, working])
        socket.onWrite = { [weak socket] message in
            guard let socket else { return }
            if message.type == "ping" { socket.emit(HostMessage(type: "pong", t: message.t)) }
            if message.type == "history.list" {
                socket.emit(HostMessage(type: "error", nonce: message.nonce, status: "unknown", code: "PRIVATE", message: "PRIVATE"))
            }
        }
        _ = mac.answer(prompt, in: rig.id, with: .text("PRIVATE"))
        _ = mac.stop(working)
        _ = mac.launch(.claude, like: rig.id)
        _ = mac.close(working, working: true)
        mac.setEngine(EngineChoice(model: "PRIVATE"), for: card) { _ in }
        for kind in ["answer", "stop", "launch", "close", "engine.set"] {
            let request = try XCTUnwrap(socket.sent(kind).first)
            socket.emit(HostMessage(type: "result", id: request.id, nonce: request.nonce, status: "unknown",
                                    code: "PRIVATE", message: "PRIVATE", screen: ["PRIVATE"], draft: "PRIVATE"))
        }
        _ = await mac.history("PRIVATE", .codex, after: "PRIVATE")
        XCTAssertEqual(s.notes.map(\.stage), [.answer, .stop, .launch, .close, .engine, .history])
        socket.emit(HostMessage(type: "inbox", stale: true, message: "PRIVATE"))
        rig.clock.advance(5001)
        socket.inbox([card])
        XCTAssertEqual(s.notes.last?.stage, .unavailable)
        let bytes = try JSONEncoder().encode(s.notes)
        XCTAssertFalse(String(decoding: bytes, as: UTF8.self).contains("PRIVATE"))
    }

    @MainActor func testIdleAndOnlyFirstOfferingMac() throws {
        let one = Rig(), two = Rig(), a = try one.online(), b = two.make()
        try b.pair("100.95.2.4")
        let all = Macs(MacShelf(folders: { [MacShelf.first, "HerdrLink2-mac-2"] }, make: { $0 == MacShelf.first ? a : b }))
        let clock = ManualClock(), touch = clock.now.addingTimeInterval(1.75)
        let s = Snags(clock: clock, store: SnagMemory(), rest: { clock.now.timeIntervalSince(touch) })
        all.snags = s
        let welcome = HostMessage(type: "welcome", features: ["trouble.put"])
        two.current.emit(welcome)
        one.current.emit(welcome)
        all.face(b)
        s.tap(.renewed)
        clock.advance(4749)
        XCTAssertTrue(one.current.sent("trouble.put").isEmpty)
        clock.advance(1)
        let batch = try XCTUnwrap(one.current.sent("trouble.put").first)
        XCTAssertTrue(two.current.sent("trouble.put").isEmpty)
        two.current.result(batch)
        XCTAssertEqual(s.notes.count, 1)
        one.current.emit(HostMessage(type: "error", nonce: batch.nonce, code: "busy"))
        XCTAssertEqual(s.notes.count, 1)
        s.path(false)
        clock.advance(60_000)
        XCTAssertEqual(one.current.sent("trouble.put").count, 1)
        s.path(true)
        clock.advance(3000)
        XCTAssertEqual(one.current.sent("trouble.put").count, 2)
        one.current.result(try XCTUnwrap(one.current.sent("trouble.put").last))
        XCTAssertTrue(s.notes.isEmpty)
        XCTAssertTrue(two.current.sent("trouble.put").isEmpty)
    }

    @MainActor func testBatchUsesMacTimeWithoutChangingLocalNotes() throws {
        let rig = Rig(), mac = try rig.online(), all = Macs(mac)
        let clock = ManualClock(), disk = SnagMemory()
        let s = Snags(clock: clock, store: disk)
        all.snags = s
        let local = clock.now.linkMilliseconds
        rig.current.emit(HostMessage(type: "welcome", serverAt: local - 600_000, features: ["trouble.put"]))
        s.tap(.checking)
        clock.advance(10_000)
        let first = try XCTUnwrap(rig.current.sent("trouble.put").first)
        XCTAssertEqual(first.items?.first?.at, local - 600_000)
        XCTAssertEqual(s.notes.first?.at, local)
        XCTAssertEqual(disk.saved, s.notes)
        rig.current.closed?(nil)
        let next = rig.current
        next.emit(HostMessage(type: "welcome", serverAt: local + 600_000, features: ["trouble.put"]))
        next.inbox()
        clock.advance(3000)
        let replay = try XCTUnwrap(next.sent("trouble.put").first)
        XCTAssertEqual(replay.nonce, first.nonce)
        XCTAssertEqual(replay.items, first.items)
        next.result(replay)
        s.tap(.renewed)
        clock.advance(3000)
        XCTAssertEqual(next.sent("trouble.put").last?.items?.first?.at, local + 13_000 + 600_000)
    }

    @MainActor func testInvalidDropsOnlyMatchingBatchAndDrainsNext() throws {
        let rig = Rig(), mac = try rig.online(), all = Macs(mac)
        let clock = ManualClock(), s = Snags(clock: clock, store: SnagMemory())
        all.snags = s
        let socket = rig.current
        socket.emit(HostMessage(type: "welcome", features: ["trouble.put"]))
        s.tap(.checking)
        clock.advance(3000)
        let rejected = try XCTUnwrap(socket.sent("trouble.put").first)
        s.tap(.renewed)
        socket.emit(HostMessage(type: "result", nonce: "wrong_nonce", status: "rejected", code: "invalid"))
        XCTAssertEqual(s.notes.count, 2)
        let invalid = HostMessage(type: "result", nonce: rejected.nonce, status: "rejected", code: "invalid")
        socket.emit(invalid)
        XCTAssertEqual(s.notes.map(\.stage), [.renewed])
        clock.advance(3000)
        let next = try XCTUnwrap(socket.sent("trouble.put").last)
        XCTAssertNotEqual(next.nonce, rejected.nonce)
        XCTAssertEqual(next.items, s.notes)
        socket.emit(invalid)
        XCTAssertEqual(s.notes.count, 1)
        socket.result(next)
        clock.advance(60_000)
        XCTAssertTrue(s.notes.isEmpty)
        XCTAssertEqual(socket.sent("trouble.put").count, 2)
    }

    @MainActor func testBusyRetriesThreeTimesThenWaitsForReconnect() throws {
        let rig = Rig(), mac = try rig.online(), all = Macs(mac)
        let clock = ManualClock(), s = Snags(clock: clock, store: SnagMemory())
        all.snags = s
        let socket = rig.current, welcome = HostMessage(type: "welcome", features: ["trouble.put"])
        socket.emit(welcome)
        s.tap(.checking)
        clock.advance(3000)
        let first = try XCTUnwrap(socket.sent("trouble.put").first)
        let busy = HostMessage(type: "error", nonce: first.nonce, code: "busy")
        for attempt in 1...3 {
            socket.emit(busy)
            socket.emit(busy)
            s.path(false)
            s.path(true)
            s.scene(.background)
            s.scene(.active)
            s.fresh(mac)
            clock.advance(59_999)
            XCTAssertEqual(socket.sent("trouble.put").count, attempt)
            clock.advance(1)
            XCTAssertEqual(socket.sent("trouble.put").count, attempt + 1)
            XCTAssertEqual(socket.sent("trouble.put").last?.items, first.items)
            XCTAssertEqual(socket.sent("trouble.put").last?.nonce, first.nonce)
        }
        socket.emit(busy)
        s.tap(.answered)
        s.scene(.background)
        s.scene(.active)
        s.fresh(mac)
        clock.advance(120_000)
        XCTAssertEqual(socket.sent("trouble.put").count, 4)
        XCTAssertEqual(s.notes.count, 2)
        socket.closed?(nil)
        let next = rig.current
        next.emit(welcome)
        next.inbox()
        clock.advance(3000)
        let retry = try XCTUnwrap(next.sent("trouble.put").first)
        XCTAssertEqual(retry.items, first.items)
        XCTAssertEqual(retry.nonce, first.nonce)
        next.emit(HostMessage(type: "result", nonce: retry.nonce, status: "rejected", code: "busy"))
        clock.advance(60_000)
        XCTAssertEqual(next.sent("trouble.put").count, 2)
        next.result(retry)
        XCTAssertEqual(s.notes.map(\.stage), [.answered])
    }

    @MainActor func testDemoAndPhoneSetting() {
        let name = UUID().uuidString
        let defaults = UserDefaults(suiteName: name)!
        defer { defaults.removePersistentDomain(forName: name) }
        let phone = PhoneSettings(defaults: defaults)
        XCTAssertTrue(phone.recordsSnags)
        let clock = ManualClock(), disk = SnagMemory()
        let s = Snags(clock: clock, store: disk)
        phone.snags = s
        s.demo = true
        s.tap(.answered)
        clock.advance(60_000)
        XCTAssertEqual(disk.writes, 0)
        s.demo = false
        s.tap(.answered)
        clock.advance(10_000)
        XCTAssertEqual(disk.saved.count, 1)
        phone.recordsSnags = false
        XCTAssertTrue(disk.saved.isEmpty)
        XCTAssertFalse(PhoneSettings(defaults: defaults).recordsSnags)
    }

    @MainActor func testOldMacAgeCountAndMinuteBoundary() throws {
        let rig = Rig(), mac = try rig.online(), disk = SnagMemory()
        let clock = ManualClock(), s = Snags(clock: clock, store: disk)
        let all = Macs(mac)
        all.snags = s
        s.tap(.checking)
        clock.advance(59_999)
        s.tap(.checking)
        XCTAssertEqual(s.notes.first?.n, 2)
        clock.advance(1)
        s.tap(.checking)
        XCTAssertEqual(s.notes.count, 2)
        for _ in 0..<405 { clock.advance(60_000); s.tap(.checking) }
        XCTAssertEqual(s.notes.count, 400)
        XCTAssertTrue(rig.sockets.allSatisfy { $0.sent("trouble.put").isEmpty })
        clock.advance(7 * 86_400_000 + 10_001)
        XCTAssertTrue(s.notes.isEmpty)
        XCTAssertTrue(disk.saved.isEmpty)
    }

    @MainActor func testBatchSurvivesLossAndNewEqualEvents() throws {
        let rig = Rig(), clock = rig.clock, disk = SnagMemory()
        let mac = rig.make(), all = Macs(mac)
        let s = Snags(clock: clock, store: disk)
        all.snags = s
        for _ in 0..<50 { s.tap(.moving); clock.advance(60_000) }
        s.tap(.moving)
        try mac.pair(rig.address)
        let welcome = HostMessage(type: "welcome", features: ["trouble.put"])
        rig.current.emit(welcome)
        rig.current.inbox()
        clock.advance(2999)
        XCTAssertTrue(rig.current.sent("trouble.put").isEmpty)
        clock.advance(1)
        let before = try XCTUnwrap(rig.current.sent("trouble.put").first)
        XCTAssertEqual(before.items?.count, 50)
        rig.current.closed?(nil)
        let next = rig.current
        next.emit(welcome)
        next.inbox()
        clock.advance(3000)
        let after = try XCTUnwrap(next.sent("trouble.put").first)
        XCTAssertEqual(before.items, after.items)
        next.result(after)
        XCTAssertEqual(s.notes.count, 1)
        s.scene(.background)
        let last = try XCTUnwrap(next.sent("trouble.put").last)
        XCTAssertEqual(last.items?.count, 1)
        s.scene(.active)
        s.tap(.moving)
        next.result(last)
        next.result(last)
        XCTAssertEqual(s.notes.count, 1)
        clock.advance(3000)
        next.result(try XCTUnwrap(next.sent("trouble.put").last))
        XCTAssertTrue(s.notes.isEmpty)
    }
}

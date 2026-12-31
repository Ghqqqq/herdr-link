import XCTest
import SwiftUI
@testable import HerdrLink

@MainActor private final class TestStage: Backstage {
    var interrupted: ((Bool) -> Void)?
    var powerChanged: (() -> Void)?
    var failed: (() -> Void)?
    var isSparing = false
    var plays = false, borrows = 0, canPlay = true, canBorrow = true
    private(set) var over: (@MainActor () -> Void)?
    func borrow(over: @escaping @MainActor () -> Void) -> Bool { guard canBorrow else { return false }; self.over = over; borrows += 1; return true }
    func giveBack() { over = nil }
    func play() -> Bool { plays = canPlay; return canPlay }
    func hush() { plays = false }
    /// The half minute of the system is over.
    func lapse() { over?() }
}

@MainActor private final class TestBoard: NoticeBoard {
    var opened: ((SessionID) -> Void)?
    var asked = 0
    var shown: [Notice] = []
    var denies = false
    func ask() async { asked += 1 }
    func isDenied() async -> Bool { denies }
    var posts = 0
    var restored: [SessionID: NoticeEvent] = [:]
    var holdRestore = false
    var finishRestore: (() -> Void)?
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void) {
        if holdRestore { finishRestore = { [restored] in receive(restored) } }
        else { receive(restored) }
    }
    func post(_ notice: Notice) { posts += 1; shown.removeAll { $0.id == notice.id }; shown.append(notice) }
    func remove(_ ids: [SessionID]) { shown.removeAll { ids.contains($0.id) } }
    func clear() { shown = [] }
}

@MainActor final class AwakeTests: XCTestCase {
    private var kept: [Any] = []

    private func card(_ rig: Rig, _ state: SessionCard.State, prompt: String? = nil) -> SessionCard {
        var card = rig.card()
        card.state = state
        card.turn = state == .working ? .working : .idle
        if let prompt { card.prompt = Prompt(id: prompt, fp: "f" + prompt, kind: .approval, title: "Bash command", detail: "rm -r build", options: [.init(id: "1", label: "Yes", role: .accept)], freeText: false, assurance: .checked) }
        return card
    }

    private func online(_ state: SessionCard.State, stage: TestStage) throws -> (Rig, Macs) {
        let rig = Rig(), store = rig.make(), macs = Macs(store)
        macs.awake = Awake(stage: stage, clock: rig.clock)
        kept += [rig, macs]
        try store.pair(rig.address)
        rig.current.welcome()
        rig.current.inbox([card(rig, state)])
        // The Mac answers every knock at once.
        answer(rig.current)
        return (rig, macs)
    }

    private func answer(_ line: TestChannel) {
        line.onWrite = { [weak line] in if $0.type == "ping" { line?.emit(HostMessage(type: "pong", t: $0.t)) } }
    }

    // MARK: The connection

    /// An hour somewhere else while Claude works: nothing was missed, and nobody has to wait.
    func testWhileSomethingRunsNothingIsMissed() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        macs.scene(.background)
        XCTAssertTrue(stage.plays)
        stage.lapse()
        rig.clock.advance(3_600_000)
        XCTAssertTrue(rig.current === line, "The same line all the time")
        XCTAssertFalse(line.ended)
        XCTAssertLessThanOrEqual(line.sent("ping").count, 121, "Twice a minute is enough where nobody looks")
        var news = card(rig, .working)
        news.preview = "neu"
        line.inbox([news])
        XCTAssertEqual(macs.sessions.first?.preview, "neu")
        macs.scene(.active)
        XCTAssertFalse(stage.plays)
        XCTAssertTrue(macs.accepts, "It has just answered")
        XCTAssertEqual(rig.sockets.count, 1)
    }

    func testBackgroundTaskKeepsTheLineAfterTheReply() throws {
        let stage = TestStage(), (rig, macs) = try online(.done, stage: stage), line = rig.current
        var reply = card(rig, .done)
        reply.background = 1
        line.inbox([reply])
        macs.scene(.background)
        stage.lapse()
        rig.clock.advance(620_000)
        XCTAssertTrue(stage.plays)
        XCTAssertFalse(line.ended)
        XCTAssertFalse(reply.canStopTurn)
    }

    /// Starting the sound can take seconds, so it does not hold up the way out. Then it may turn out that there is none.
    func testASoundThatDoesNotComeLeavesTheHalfMinute() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        macs.scene(.background)
        XCTAssertNil(macs.awake?.lingers)
        stage.failed?()
        XCTAssertFalse(stage.plays)
        XCTAssertEqual(macs.awake?.lingers, Awake.moment)
        XCTAssertFalse(line.ended, "What is left of the half minute still counts")
        stage.lapse()
        XCTAssertTrue(line.ended)
        XCTAssertTrue(macs.awake?.isOver == true)
        stage.failed?()
        macs.scene(.active)
        XCTAssertFalse(macs.awake?.isAway == true)
    }

    func testASoundThatDoesNotComeWithoutAnyTime() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        stage.canBorrow = false
        macs.scene(.background)
        XCTAssertFalse(line.ended)
        stage.failed?()
        XCTAssertTrue(line.ended, "Nothing is left to go on with")
    }

    func testWithoutAReasonItLetsGo() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage)
        macs.scene(.background)
        XCTAssertTrue(stage.plays, "Often the next thing begins soon")
        rig.clock.advance(20_000)
        XCTAssertFalse(rig.current.ended)
        rig.clock.advance(600_000)
        XCTAssertFalse(stage.plays)
        XCTAssertTrue(rig.current.ended, "A line that nobody serves would only cost time later")
        macs.scene(.active)
        XCTAssertEqual(rig.sockets.count, 2)
    }

    func testTheEndOfTheWorkStartsTheClockAndNewWorkStopsIt() throws {
        let stage = TestStage(), clock = ManualClock(), awake = Awake(stage: stage, clock: clock)
        var ends = 0
        awake.ended = { ends += 1 }
        awake.leave(isWanted: true)
        clock.advance(3_600_000)
        XCTAssertTrue(stage.plays)
        awake.change(isWanted: false)
        clock.advance(500_000)
        awake.change(isWanted: true)
        clock.advance(3_600_000)
        XCTAssertTrue(stage.plays)
        awake.change(isWanted: false)
        clock.advance(600_000)
        XCTAssertFalse(stage.plays)
        XCTAssertEqual(ends, 1)
        // Too late: the system has the app now. Coming back begins anew.
        awake.comeBack()
        awake.leave(isWanted: true)
        XCTAssertTrue(stage.plays)
    }

    func testWhenItMayNotOrCanNot() {
        for problem in 1..<3 {
            let stage = TestStage(), clock = ManualClock(), awake = Awake(stage: stage, clock: clock)
            var ends = 0
            awake.ended = { ends += 1 }
            if problem == 1 { stage.isSparing = true }
            if problem == 2 { stage.canPlay = false }
            awake.leave(isWanted: true)
            XCTAssertEqual(awake.lingers, 25, "What the system gives to everybody")
            stage.lapse()
            XCTAssertEqual(ends, 1)
        }
    }

    /// A call comes in. Afterwards it goes on, however long it took.
    func testAPhoneCall() {
        let stage = TestStage(), clock = ManualClock(), awake = Awake(stage: stage, clock: clock)
        var ends = 0
        awake.ended = { ends += 1 }
        awake.leave(isWanted: true)
        stage.lapse()
        stage.interrupted?(false)
        XCTAssertEqual(stage.borrows, 2)
        stage.interrupted?(true)
        XCTAssertNil(awake.lingers)
        stage.interrupted?(false)
        stage.lapse()
        XCTAssertEqual(ends, 1, "The system stops it now, and the lines are closed")
        stage.interrupted?(true)
        XCTAssertNil(awake.lingers)
        XCTAssertTrue(stage.plays)
        // It does not get the sound back: that is the end.
        stage.interrupted?(false)
        stage.canPlay = false
        stage.interrupted?(true)
        XCTAssertEqual(ends, 2)
        stage.canPlay = true
        stage.interrupted?(true)
        XCTAssertFalse(stage.plays)
    }

    /// Nothing from the system at all: then it is over at once, and says so.
    func testWithoutAnyTime() {
        let stage = TestStage(), clock = ManualClock(), awake = Awake(stage: stage, clock: clock)
        var ends = 0
        awake.ended = { ends += 1 }
        stage.canPlay = false
        stage.canBorrow = false
        awake.leave(isWanted: true)
        XCTAssertEqual(ends, 1)
        awake.comeBack()
        stage.canPlay = true
        awake.leave(isWanted: true)
        stage.interrupted?(false)
        XCTAssertEqual(ends, 2)
    }

    func testWithoutAnyTimeTheLineEndsAtOnce() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        stage.canPlay = false
        stage.canBorrow = false
        macs.scene(.background)
        XCTAssertTrue(rig.current.ended)
        macs.scene(.active)
        XCTAssertEqual(rig.sockets.count, 2)
    }

    /// The Mac sleeps. The phone does not knock all night.
    func testAMacThatCannotBeReachedIsNoReason() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        rig.onStart = { }
        macs.scene(.background)
        rig.current.closed?(nil)
        XCTAssertFalse(macs.isBusy)
        let before = rig.sockets.count
        for _ in 0..<60 { rig.clock.advance(60_000); rig.current.closed?(nil) }
        XCTAssertLessThan(rig.sockets.count - before, 28)
        XCTAssertGreaterThan(rig.sockets.count - before, 8, "But it does try")
    }

    /// Lost for a moment behind other apps, it comes back by itself, and a message that waited goes out.
    /// Nothing else does: no answer, no key and no start.
    func testAShortBreakBehindOtherApps() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), chat = macs.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        macs.terminal(rig.id).open(cols: 60, rows: 20)
        rig.current.closed?(nil)
        chat.draft = "geht noch raus"
        XCTAssertTrue(chat.send(.submit))
        macs.scene(.background)
        XCTAssertTrue(stage.plays, "The line may be back in a moment")
        rig.clock.advance(1000)
        answer(rig.current)
        rig.current.welcome()
        rig.current.inbox([card(rig, .idle)])
        rig.clock.advance(1000)
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["geht noch raus"])
        XCTAssertFalse(macs.accepts, "Nobody stands in front of it")
        XCTAssertTrue(rig.current.sent("term.open").isEmpty)
        for type in ["answer", "launch", "stop", "close", "engine.set", "term.text", "term.key", "rename", "look.set"] {
            XCTAssertFalse(macs.front.write(PhoneMessage(type: type, id: rig.id)), type)
        }
        macs.scene(.active)
        XCTAssertTrue(macs.accepts)
        XCTAssertEqual(rig.current.sent("term.open").count, 1)
    }

    /// Coming back: nothing is taken before the Mac has answered the question of this moment.
    func testTheWayBackAsksFirst() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        var asked: [Int64] = []
        line.onWrite = { if $0.type == "ping", let t = $0.t { asked.append(t) } }
        macs.scene(.background)
        rig.clock.advance(30_500)
        XCTAssertEqual(asked.count, 1)
        macs.scene(.inactive)
        XCTAssertEqual(asked.count, 2, "While the app still flies in")
        XCTAssertFalse(macs.accepts)
        macs.scene(.active)
        XCTAssertEqual(asked.count, 2)
        line.emit(HostMessage(type: "pong", t: asked[0]))
        XCTAssertFalse(macs.accepts, "That was an old one")
        line.emit(HostMessage(type: "pong", t: asked[1]))
        XCTAssertTrue(macs.accepts)
        XCTAssertEqual(rig.sockets.count, 1)
    }

    /// The answer comes before the app stands in front. Even then it takes nothing earlier.
    func testAnEarlyAnswerOpensNothingEarly() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.scene(.background)
        macs.scene(.inactive)
        XCTAssertFalse(macs.accepts)
        macs.scene(.active)
        XCTAssertTrue(macs.accepts)
        // Only looked at in the list of apps, and gone again.
        macs.scene(.background)
        macs.scene(.inactive)
        macs.scene(.background)
        rig.clock.advance(3_600_000)
        XCTAssertEqual(rig.sockets.count, 1)
        XCTAssertTrue(stage.plays)
    }

    /// The line was still being made when the user came back. Its answer may have been lying there for long.
    func testAHalfMadeLineProvesNothing() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.scene(.background)
        rig.current.closed?(nil)
        rig.clock.advance(1000)
        let half = rig.current
        macs.scene(.inactive)
        XCTAssertTrue(half.ended)
        XCTAssertFalse(rig.current === half)
        half.welcome()
        half.inbox([card(rig, .working)])
        macs.scene(.active)
        XCTAssertFalse(macs.accepts)
        rig.current.welcome()
        rig.current.inbox([card(rig, .working)])
        XCTAssertTrue(macs.accepts)
    }

    /// On its way back, and gone again before the Mac has answered. What was sent meanwhile goes on.
    func testAMessageAcrossAnAbandonedReturn() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(rig.id)
        macs.scene(.background)
        line.onWrite = nil
        macs.scene(.inactive)
        macs.scene(.active)
        chat.draft = "wartet"
        XCTAssertTrue(chat.send(.submit))
        rig.clock.advance(1000)
        XCTAssertTrue(line.sent("send").isEmpty, "The Mac has not answered yet")
        macs.scene(.background)
        rig.clock.advance(1000)
        XCTAssertEqual(line.sent("send").map(\.text), ["wartet"])
        XCTAssertFalse(line.ended)
    }

    /// The Mac answers while the app still flies in, and then it does not come. Nothing asks for the message again.
    func testAnAnswerOnAnAbandonedReturn() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(rig.id)
        macs.scene(.background)
        line.onWrite = nil
        macs.scene(.active)
        chat.draft = "wartet"
        XCTAssertTrue(chat.send(.submit))
        answer(line)
        macs.scene(.background)
        macs.scene(.inactive)
        rig.clock.advance(1000)
        XCTAssertEqual(line.sent("send").count, 1)
        // Before its fate is known the sound is gone for a moment, and with it the timer that asks.
        stage.interrupted?(false)
        rig.clock.advance(5000)
        macs.scene(.background)
        stage.interrupted?(true)
        rig.clock.advance(1000)
        XCTAssertFalse(line.sent("outcome").isEmpty)
        XCTAssertEqual(line.sent("send").count, 1)
    }

    /// Sent, the line lost, and sent once more while the app comes back. The disk is slow. As long as the
    /// message has not left again the Mac does not know it, and its word about it would be wrong.
    func testNobodyAsksForWhatHasNotLeftYet() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), chat = macs.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        chat.draft = "einmal"
        XCTAssertTrue(chat.send(.submit))
        rig.clock.advance(500)
        let nonce = try XCTUnwrap(rig.current.sent("send").first?.nonce)
        macs.scene(.background)
        rig.current.closed?(nil)
        rig.clock.advance(600)
        macs.scene(.inactive)
        rig.disk.holdWrites = true
        answer(rig.current)
        rig.current.welcome()
        rig.current.inbox([card(rig, .idle)])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        macs.scene(.active)
        rig.disk.holdWrites = false
        while !rig.disk.writes.isEmpty { rig.disk.writes.removeFirst()(true) }
        XCTAssertTrue(rig.current.sent("outcome").isEmpty)
        XCTAssertEqual(rig.current.sent("send").map(\.nonce), [nonce])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
        XCTAssertEqual(chat.items.last?.delivery, .delivered)
    }

    /// The same for an answer, when the Mac loses its terminals for a moment.
    func testNobodyAsksForAnAnswerThatHasNotLeftYet() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), asking = card(rig, .needsYou, prompt: "p1"), prompt = try XCTUnwrap(asking.prompt)
        rig.current.inbox([asking])
        rig.disk.holdWrites = true
        let pending = macs.front.answer(prompt, in: rig.id, with: .option("1"))
        rig.current.emit(HostMessage(type: "inbox", sessions: [asking], usage: [], stale: true))
        rig.current.inbox([asking])
        rig.disk.holdWrites = false
        while !rig.disk.writes.isEmpty { rig.disk.writes.removeFirst()(true) }
        XCTAssertTrue(rig.current.sent("outcome").isEmpty)
        let sent = try XCTUnwrap(rig.current.sent("answer").first)
        XCTAssertEqual(rig.current.sent("answer").count, 1)
        rig.current.result(sent)
        XCTAssertEqual(pending.state, Pending.State.done)
    }

    /// The sound goes and comes while the app is on its way back, and then it does not come.
    func testACallOnTheWayBack() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(rig.id)
        for text in ["eins", "zwei"] { chat.draft = text; XCTAssertTrue(chat.send(.submit)) }
        rig.clock.advance(500)
        macs.scene(.background)
        macs.scene(.inactive)
        stage.interrupted?(false)
        line.result(try XCTUnwrap(line.sent("send").first))
        rig.clock.advance(500)
        XCTAssertEqual(line.sent("send").map(\.text), ["eins"])
        stage.interrupted?(true)
        macs.scene(.background)
        rig.clock.advance(500)
        XCTAssertEqual(line.sent("send").map(\.text), ["eins", "zwei"])
    }

    /// Started by a notice for a session that the phone does not know yet: it does not go back first.
    func testAStartByANotice() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store), now = Date()
        kept += [rig, app]
        var news = rig.card()
        news.lastItem = "i5"
        rig.current.inbox([news])
        store.focus = rig.id
        app.show("later", now: now)
        app.restored(ReturnPoint(session: rig.id, terminal: false, at: now), now: now)
        XCTAssertNil(app.router.route.session)
        XCTAssertNil(store.focus)
        XCTAssertTrue(store.isUnread(rig.id))
        rig.current.inbox([news, rig.card("later")])
        app.openTarget()
        XCTAssertEqual(app.router.route.session, "later")
        // Without one it goes back to where it was.
        let other = AppModel(store: store)
        kept.append(other)
        store.focus = rig.id
        other.restored(ReturnPoint(session: rig.id, terminal: false, at: now), now: now)
        XCTAssertEqual(other.router.route.session, rig.id)
    }

    /// The defaults of the Mac may have changed while nobody could ask for them.
    func testTheDefaultsAreAskedForInFront() async throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.scene(.background)
        rig.current.closed?(nil)
        rig.clock.advance(1000)
        answer(rig.current)
        rig.current.emit(HostMessage(type: "welcome", features: ["look"]))
        rig.current.inbox([card(rig, .working)])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertTrue(rig.current.sent("look.get").isEmpty)
        macs.scene(.active)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(rig.current.sent("look.get").count, 1)
    }

    /// A Mac that loses its terminals and finds them again, all night long.
    func testAMacThatComesAndGoesIsNoNews() async throws {
        let stage = TestStage(), (rig, macs) = try online(.needsYou, stage: stage), app = AppModel(store: macs, options: LaunchOptions([]))
        kept.append(app)
        let known = card(rig, .needsYou, prompt: "p1")
        var bare = known
        bare.prompt = nil
        rig.current.inbox([known])
        for _ in 0..<10 { await Task.yield() }
        app.sceneChanged(.background)
        for _ in 0..<7 {
            rig.clock.advance(900_000)
            rig.current.emit(HostMessage(type: "inbox", sessions: [bare], usage: [], stale: true))
            for _ in 0..<10 { await Task.yield() }
            XCTAssertTrue(macs.front.isUnsure)
            rig.current.inbox([known])
            for _ in 0..<10 { await Task.yield() }
        }
        XCTAssertTrue(stage.plays)
        rig.clock.advance(960_000)
        XCTAssertFalse(stage.plays)
        // What it only remembered does not become true because the line ends.
        macs.scene(.active)
        rig.current.welcome()
        rig.current.emit(HostMessage(type: "inbox", sessions: [bare], usage: [], stale: true))
        rig.current.closed?(nil)
        XCTAssertTrue(macs.front.isUnsure)
    }

    /// The last message is settled without a word about the session. Then nothing is left to wait for.
    func testTheLastMessageEndsTheReason() throws {
        let stage = TestStage(), (rig, macs) = try online(.idle, stage: stage), chat = macs.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        XCTAssertFalse(macs.isBusy)
        chat.draft = "eins"
        XCTAssertTrue(chat.send(.submit))
        rig.clock.advance(1000)
        XCTAssertTrue(macs.isBusy)
        let isNoticed = expectation(description: "seen")
        withObservationTracking { _ = macs.isBusy } onChange: { isNoticed.fulfill() }
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last), "rejected")
        wait(for: [isNoticed], timeout: 1)
        XCTAssertFalse(macs.isBusy)
    }

    /// Pages rest. Only a file that belongs to a message still needs their way to the Mac.
    func testPagesRestBehindOtherApps() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.scene(.background)
        rig.current.closed?(nil)
        rig.clock.advance(1000)
        answer(rig.current)
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "commands"]))
        rig.current.inbox([card(rig, .working)])
        XCTAssertTrue(rig.current.sent("web.open").isEmpty)
        XCTAssertFalse(macs.front.write(PhoneMessage(type: "web.file", id: rig.id)))
        XCTAssertFalse(macs.front.write(PhoneMessage(type: "web.watch", on: true)))
        XCTAssertTrue(macs.front.write(PhoneMessage(type: "web.watch", on: false)))
        macs.scene(.active)
        XCTAssertEqual(rig.current.sent("web.open").count, 1)
    }

    /// Opened while the Mac was still being asked. Its commands are fetched as soon as it has answered.
    func testCommandsAreFetchedAfterTheReturn() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        line.emit(HostMessage(type: "welcome", features: ["commands"]))
        macs.scene(.background)
        line.onWrite = nil
        macs.scene(.active)
        macs.conversation(rig.id).open()
        XCTAssertTrue(line.sent("commands.list").isEmpty)
        line.emit(HostMessage(type: "pong", t: line.sent("ping").last?.t))
        XCTAssertEqual(line.sent("commands.list").count, 1)
    }

    /// Only looking at the list of apps does not give the terminal more time.
    func testATerminalRestsAfterItsTime() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.terminal(rig.id).open(cols: 60, rows: 20)
        for _ in 0..<3 {
            macs.scene(.background)
            rig.clock.advance(9000)
            macs.scene(.inactive)
        }
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
    }

    /// Something held the app up on its way. What was answered before that is old.
    func testALongWayBackAsksAgain() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        macs.scene(.background)
        let before = line.sent("ping").count
        macs.scene(.inactive)
        rig.clock.advance(20_000)
        line.onWrite = nil
        macs.scene(.active)
        XCTAssertEqual(line.sent("ping").count, before + 2)
        XCTAssertFalse(macs.accepts)
        line.emit(HostMessage(type: "pong", t: line.sent("ping").last?.t))
        XCTAssertTrue(macs.accepts)
    }

    /// The line died while nobody was looking. A new one is there after the shortest wait.
    func testNoAnswerOnTheWayBack() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        rig.current.onWrite = nil
        macs.scene(.background)
        macs.scene(.inactive)
        macs.scene(.active)
        rig.clock.advance(2600)
        XCTAssertFalse(macs.accepts)
        XCTAssertEqual(rig.sockets.count, 2)
        rig.current.welcome()
        rig.current.inbox([card(rig, .working)])
        XCTAssertTrue(macs.accepts)
    }

    /// A call takes the sound away over several beats. The line goes, and comes again with the sound.
    func testACallTakesTheLineAndGivesItBack() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        macs.scene(.background)
        stage.interrupted?(false)
        rig.clock.advance(24_000)
        XCTAssertFalse(line.ended)
        rig.clock.advance(2000)
        XCTAssertTrue(line.ended, "The system stops the app now")
        rig.clock.advance(60_000)
        XCTAssertEqual(rig.sockets.count, 1)
        stage.interrupted?(true)
        XCTAssertEqual(rig.sockets.count, 2)
        answer(rig.current)
        rig.current.welcome()
        rig.current.inbox([card(rig, .working)])
        rig.clock.advance(3_600_000)
        XCTAssertFalse(rig.current.ended)
        XCTAssertEqual(rig.sockets.count, 2)
    }

    /// The charger is pulled out, or the user saves power.
    func testItSparesTheBattery() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.scene(.background)
        stage.powerChanged?()
        XCTAssertTrue(stage.plays)
        stage.isSparing = true
        stage.powerChanged?()
        XCTAssertFalse(stage.plays)
        XCTAssertTrue(rig.current.ended)
        // That was it, until somebody comes back.
        stage.isSparing = false
        stage.powerChanged?()
        stage.interrupted?(true)
        XCTAssertFalse(stage.plays)
        macs.scene(.active)
        macs.scene(.background)
        XCTAssertTrue(stage.plays)
    }

    /// Somebody could be asked for days, and work can be stuck.
    func testWithoutAnyNewsItLetsGo() {
        let stage = TestStage(), clock = ManualClock(), awake = Awake(stage: stage, clock: clock)
        var ends = 0
        awake.ended = { ends += 1 }
        awake.leave(isWanted: true)
        for _ in 0..<5 { clock.advance(7_000_000); awake.change(isWanted: true) }
        XCTAssertTrue(stage.plays)
        // Another Mac that comes and goes is no news.
        for _ in 0..<5 { clock.advance(1_460_000); awake.change(isWanted: true, hasNews: false) }
        XCTAssertFalse(stage.plays)
        XCTAssertEqual(ends, 1)
        awake.change(isWanted: true)
        XCTAssertFalse(stage.plays)
    }

    /// Switched off, in the demo and without a Mac it is as if there was nothing.
    func testWhereItHasNoBusiness() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.awake?.isAllowed = { false }
        macs.scene(.background)
        XCTAssertEqual(stage.borrows, 0)
        rig.clock.advance(3100)
        XCTAssertTrue(rig.current.ended)
        macs.scene(.active)
        macs.awake?.isAllowed = { true }
        macs.startDemo(latency: .zero)
        macs.scene(.background)
        XCTAssertEqual(stage.borrows, 0)
        macs.scene(.active)
        macs.endDemo()
        macs.forget()
        macs.scene(.background)
        XCTAssertEqual(stage.borrows, 0)
    }

    /// On the Mac a terminal has the size of the phone, for as long as somebody looks at it.
    func testATerminalRestsAndComesBack() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage)
        macs.terminal(rig.id).open(cols: 60, rows: 20)
        XCTAssertEqual(rig.current.sent("term.open").count, 1)
        macs.scene(.background)
        rig.clock.advance(10_000)
        XCTAssertTrue(rig.current.sent("term.close").isEmpty)
        rig.clock.advance(16_000)
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
        macs.scene(.active)
        XCTAssertEqual(rig.current.sent("term.open").count, 2)
    }

    // MARK: The open conversation behind other apps

    func testFeedRestsAtThreeSecondsAndReopensOnTheReturnPong() throws {
        let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(chat.id, items: [.init(id: "i1", kind: .assistant)])
        let start = line.writes.count
        macs.scene(.background)
        rig.clock.advance(2_000)
        XCTAssertEqual(line.writes.count, start)
        macs.scene(.active)
        rig.clock.advance(1_000)
        XCTAssertFalse(chat.isStale)
        XCTAssertTrue(line.sent("feed.close").isEmpty)
        XCTAssertEqual(line.sent("feed.open").count, 1)

        macs.scene(.background)
        rig.clock.advance(2_999)
        XCTAssertTrue(line.sent("feed.close").isEmpty)
        rig.clock.advance(1)
        XCTAssertEqual(line.sent("feed.close").map(\.id), [chat.id])
        XCTAssertFalse(macs.front.subscribed(chat))
        XCTAssertTrue(chat.isStale)
        rig.clock.advance(1_000)
        line.onWrite = nil
        macs.scene(.inactive)
        let check = try XCTUnwrap(line.sent("ping").last?.t)
        line.emit(.init(type: "pong", t: check - 1))
        XCTAssertEqual(line.sent("feed.open").count, 1)
        XCTAssertEqual(chat.items.map(\.id), ["i1"])
        line.emit(.init(type: "pong", t: check))
        XCTAssertEqual(line.sent("feed.open").last, PhoneMessage(type: "feed.open", id: chat.id, gen: "g1", cursor: "c1", limit: 60))
        XCTAssertFalse(macs.accepts)
        line.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [.init(id: "i2", kind: .assistant)], turn: .working))
        XCTAssertEqual(chat.items.map(\.id), ["i1", "i2"])
        XCTAssertFalse(chat.isStale)
        macs.scene(.active)
        XCTAssertEqual(line.sent("feed.open").count, 2)
    }

    func testReturnPongDuringPowerSavingGraceOnlyOpensTheFeed() throws {
        let stage = TestStage(), (rig, macs) = try online(.working, stage: stage), line = rig.current
        stage.isSparing = true
        macs.conversation(rig.id).open()
        line.snapshot(rig.id)
        macs.scene(.background)
        rig.clock.advance(4_000)
        XCTAssertFalse(stage.plays)
        XCTAssertEqual(line.sent("feed.close").count, 1)
        line.onWrite = nil
        macs.scene(.inactive)
        XCTAssertEqual(line.sent("feed.open").count, 1)
        line.emit(.init(type: "pong", t: try XCTUnwrap(line.sent("ping").last?.t)))
        XCTAssertEqual(line.sent("feed.open").last?.cursor, "c1")
        XCTAssertFalse(macs.delivers)
        XCTAssertFalse(macs.accepts)
        macs.scene(.active)
        XCTAssertEqual(line.sent("feed.open").count, 2)
    }

    func testAnOwnerChangeDuringGraceStillClosesTheSubscription() throws {
        let rig = Rig(), store = try rig.online(), line = rig.current, chat = store.conversation(rig.id)
        store.lingers = { 25 }
        chat.open()
        line.snapshot(chat.id, items: [.init(id: "i1", kind: .assistant)])
        store.scene(.background)
        rig.clock.advance(1_000)
        var replacement = rig.card()
        replacement.key = "other"
        line.inbox([replacement])
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertTrue(line.sent("feed.close").isEmpty)
        rig.clock.advance(2_000)
        XCTAssertEqual(line.sent("feed.close").map(\.id), [chat.id])
        XCTAssertEqual(line.sent("feed.open").count, 1)
        answer(line)
        store.scene(.active)
        XCTAssertEqual(line.sent("feed.open").last, PhoneMessage(type: "feed.open", id: chat.id, limit: 60))
    }

    func testTenMinutesOfBusyFeedAway() throws {
        let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current, chat = macs.conversation(rig.id)
        var open = false, sent = 0, bytes = 0, full = 0
        line.onWrite = { [weak line] message in
            if message.type == "ping" { line?.emit(.init(type: "pong", t: message.t)) }
            if message.type == "feed.open" { open = true }
            if message.type == "feed.close" { open = false }
        }
        chat.open()
        line.snapshot(chat.id)
        macs.scene(.background)
        // The same fake host produces one row per second, after that second's timers.
        for n in 1...600 {
            rig.clock.advance(1_000)
            let text = #"{"type":"feed.delta","id":"term_a","gen":"g1","cursor":"c\#(n+1)","items":[{"id":"i\#(n)","kind":"assistant","text":"working"}],"turn":"working"}"#
            full += text.utf8.count
            guard open else { continue }
            bytes += text.utf8.count
            sent += 1
            line.emit(try XCTUnwrap(HostMessage.decode(text)))
        }
        XCTAssertEqual(full, 83_186)
        XCTAssertEqual(sent, 2)
        XCTAssertEqual(bytes, 270)
        XCTAssertEqual(chat.request.cursor, "c3")
        XCTAssertEqual(line.sent("feed.close").count, 1)
        XCTAssertTrue(macs.isBusy)
        XCTAssertFalse(line.ended)
        macs.scene(.inactive)
        XCTAssertTrue(open)
        XCTAssertEqual(line.sent("feed.open").last?.cursor, "c3")
    }

    func testAnHourAwayKeepsBothDuoColumnsAndTheUnreadEnd() throws {
        for reader in ["automatic", "above", "end"] {
            let automatic = reader == "automatic"
            let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current, chat = macs.conversation(rig.id)
            let router = Router(store: macs)
            router.adapt(to: .pair)
            let rows = (1...239).map { FeedItem(id: "older\($0)", kind: .assistant) } + [FeedItem(id: "i1", kind: .assistant)]
            line.snapshot(chat.id, items: rows, more: true)
            if !automatic { router.engage() }
            XCTAssertFalse(macs.isUnread(chat.id))
            let place = ReadingPlace(gen: "g1", item: "older3", spot: .init(row: "older3", depth: 12, height: 80), mark: "i1")
            if reader == "above" {
                router.shows(end: false, of: chat.id)
                router.keep(place, of: chat.id)
            }
            router.isBehind = true
            macs.scene(.background)
            rig.clock.advance(3_600_000)
            XCTAssertTrue(macs.isBusy)
            var done = card(rig, .done)
            done.lastItem = "end"
            done.preview = "做完了"
            line.inbox([done])
            router.markVisible()
            XCTAssertFalse(macs.isBusy)
            XCTAssertTrue(macs.isUnread(chat.id))
            XCTAssertEqual(macs.sessions.first?.preview, done.preview)
            macs.scene(.active)
            router.isBehind = false
            router.markVisible()
            XCTAssertEqual(router.route.stack, [.inbox, .session])
            XCTAssertEqual(router.route.session, chat.id)
            XCTAssertEqual(router.isAutomatic, automatic)
            XCTAssertTrue(macs.isUnread(chat.id))
            XCTAssertEqual(chat.items, rows)
            XCTAssertEqual(line.sent("feed.open").last?.cursor, "c1")
            line.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c3",
                            items: [.init(id: "more", kind: .assistant), .init(id: "end", kind: .assistant)], turn: .idle))
            XCTAssertEqual(chat.items.map(\.id), rows.map(\.id) + ["more", "end"])
            XCTAssertNil(chat.newsOnReturn)
            router.markVisible()
            XCTAssertEqual(macs.isUnread(chat.id), reader != "end")
            if automatic { router.engage() }
            if reader == "above" {
                XCTAssertEqual(router.places[chat.id], place)
                router.shows(end: true, of: chat.id)
            }
            XCTAssertFalse(macs.isUnread(chat.id))
        }
    }

    func testBackgroundReconnectAndChangedOwnerCannotReopenTheOldFeed() throws {
        for changed in [false, true] {
            let (rig, macs) = try online(.working, stage: TestStage()), original = rig.current, chat = macs.conversation(rig.id)
            var owner = card(rig, .working)
            owner.key = "first"
            original.inbox([owner])
            chat.open()
            original.snapshot(chat.id, items: [.init(id: "old", kind: .assistant)])
            macs.scene(.background)
            rig.clock.advance(4_000)
            original.closed?(nil)
            let replacement = rig.current
            XCTAssertFalse(original === replacement)
            XCTAssertNil(try XCTUnwrap(replacement.sent("hello").first).open)
            replacement.welcome()
            if changed { owner.key = "other" }
            replacement.inbox([owner])
            rig.path.changed?()
            replacement.emit(.init(type: "pong", t: try XCTUnwrap(replacement.sent("ping").last?.t)))
            XCTAssertTrue(replacement.sent("feed.open").isEmpty)
            macs.scene(.inactive)
            let check = try XCTUnwrap(replacement.sent("ping").last?.t)
            macs.scene(.background)
            replacement.emit(.init(type: "pong", t: check))
            XCTAssertTrue(replacement.sent("feed.open").isEmpty, "An abandoned return")
            macs.scene(.active)
            replacement.emit(.init(type: "pong", t: try XCTUnwrap(replacement.sent("ping").last?.t)))
            XCTAssertEqual(replacement.sent("feed.open").count, 1)
            let request = try XCTUnwrap(replacement.sent("feed.open").last)
            XCTAssertEqual(request.id, chat.id)
            XCTAssertEqual(request.gen, changed ? nil : "g1")
            XCTAssertEqual(request.cursor, changed ? nil : "c1")
            if changed {
                XCTAssertTrue(chat.items.isEmpty)
                replacement.snapshot(chat.id, items: [.init(id: "new", kind: .assistant)], gen: "g2")
                XCTAssertEqual(chat.items.map(\.id), ["new"])
            }
        }
    }

    func testOnlyTheConversationStillInTheWindowReturns() throws {
        let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current
        let first = macs.conversation(rig.id), next = macs.conversation("term_b")
        line.inbox([card(rig, .working), rig.card(next.id)])
        first.open()
        line.snapshot(first.id, items: [.init(id: "i1", kind: .assistant)])
        macs.scene(.background)
        rig.clock.advance(4_000)
        next.open()
        first.close()
        line.snapshot(first.id, gen: "late")
        XCTAssertEqual(line.sent("feed.open").map(\.id), [first.id])
        XCTAssertEqual(line.sent("feed.close").map(\.id), [first.id])
        macs.scene(.active)
        XCTAssertEqual(line.sent("feed.open").map(\.id), [first.id, next.id])
        XCTAssertNil(line.sent("feed.open").last?.cursor)
        line.snapshot(next.id, items: [.init(id: "other", kind: .assistant)], gen: "g2")
        XCTAssertEqual(next.items.map(\.id), ["other"])
        XCTAssertEqual(first.items.map(\.id), ["i1"])
    }

    func testAProbeCannotKeepTheFeedOpenOrWakeItInTheBackground() throws {
        let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(chat.id, items: [.init(id: "i1", kind: .assistant)])
        macs.scene(.background)
        rig.clock.advance(2_500)
        line.onWrite = nil
        rig.path.changed?()
        let probe = try XCTUnwrap(line.sent("ping").last?.t)
        rig.clock.advance(500)
        XCTAssertEqual(line.sent("feed.close").map(\.id), [chat.id])
        line.emit(.init(type: "pong", t: probe))
        line.snapshot(chat.id, gen: "late")
        XCTAssertTrue(chat.isStale)
        XCTAssertEqual(chat.items.map(\.id), ["i1"])
        var other = card(rig, .working)
        other.key = "new"
        line.inbox([other])
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(line.sent("feed.open").count, 1)
        answer(line)
        macs.scene(.active)
        XCTAssertEqual(line.sent("feed.open").last, PhoneMessage(type: "feed.open", id: chat.id, limit: 60))
    }

    func testLatePageCannotMoveTheCursorAcrossFeedRest() async throws {
        let (rig, macs) = try online(.working, stage: TestStage()), line = rig.current, chat = macs.conversation(rig.id)
        chat.open()
        line.snapshot(chat.id, items: [.init(id: "i1", kind: .user)], more: true)
        var late = HostMessage(type: "feed.page", id: chat.id, gen: "g1", cursor: "late", items: [.init(id: "old", kind: .user)], hasMore: false)
        line.onWrite = { [weak line] request in
            guard request.type == "feed.before" else { return }
            late.nonce = request.nonce
            macs.scene(.background)
            rig.clock.advance(4_000)
            XCTAssertTrue(chat.isStale)
            line?.emit(late)
        }
        let arrived = await chat.loadOlder()
        XCTAssertFalse(arrived)
        XCTAssertNotNil(late.nonce)
        answer(line)
        macs.scene(.active)
        XCTAssertEqual(line.sent("feed.open").last?.cursor, "c1")
        line.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [], turn: .working))
        line.emit(late)
        XCTAssertEqual(chat.items.map(\.id), ["i1"])
        XCTAssertEqual(chat.request.cursor, "c2")
        XCTAssertTrue(chat.hasMore)
        line.onWrite = { [weak line] request in
            if request.type == "feed.before" {
                var page = late
                page.nonce = request.nonce
                line?.emit(page)
            }
        }
        let retried = await chat.loadOlder()
        XCTAssertTrue(retried)
        XCTAssertEqual(chat.items.map(\.id), ["old", "i1"])
    }

    // MARK: Notices

    private func herald(_ rig: Rig, _ choice: Herald.Choice = .waiting) -> (TestBoard, Herald) {
        let board = TestBoard(), herald = Herald(board: board, clock: rig.clock)
        herald.choice = { choice }
        return (board, herald)
    }

    func testSomebodyWaits() throws {
        let rig = Rig(), (board, herald) = herald(rig)
        herald.follow([card(rig, .working)])
        herald.follow([card(rig, .needsYou, prompt: "p0")])
        rig.clock.advance(5000)
        XCTAssertTrue(board.shown.isEmpty, "The app is in front and says it itself")
        herald.leave([card(rig, .needsYou, prompt: "p0")])
        herald.follow([card(rig, .needsYou, prompt: "p0")])
        rig.clock.advance(5000)
        XCTAssertTrue(board.shown.isEmpty, "That one was in sight")
        herald.follow([card(rig, .working)])
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        rig.clock.advance(1000)
        XCTAssertTrue(board.shown.isEmpty)
        rig.clock.advance(2000)
        XCTAssertEqual(board.shown.map(\.title), ["测试"])
        XCTAssertTrue(board.shown.first?.text.contains("rm -r build") == true, board.shown.first?.text ?? "")
        XCTAssertEqual(board.posts, 1)
        // The same request again is no news, also when its words are missing for a moment.
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        herald.follow([card(rig, .needsYou)])
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        rig.clock.advance(5000)
        XCTAssertEqual(board.posts, 1)
        XCTAssertEqual(board.shown.count, 1)
        herald.follow([card(rig, .needsYou, prompt: "p2")])
        XCTAssertTrue(board.shown.isEmpty, "The old question is over")
        rig.clock.advance(3000)
        XCTAssertEqual(board.shown.count, 1)
        XCTAssertEqual(board.posts, 2)
        herald.follow([card(rig, .working)])
        XCTAssertTrue(board.shown.isEmpty, "Answered on the Mac")
    }

    /// A Mac that cannot see its own terminals tells what it remembers. Nobody is woken for that.
    func testWhatAMacOnlyRemembers() throws {
        let rig = Rig(), (board, herald) = herald(rig)
        herald.leave([card(rig, .working)])
        herald.follow([card(rig, .needsYou, prompt: "p1")]) { _ in false }
        rig.clock.advance(5000)
        XCTAssertEqual(board.posts, 0)
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts, 1)
        // The Mac has started its helper again: the same question with a new time, then without its words.
        var again = card(rig, .needsYou, prompt: "p1")
        again.stateAt = 50
        herald.follow([again])
        again.prompt = nil
        herald.follow([again])
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts, 1)
        XCTAssertEqual(board.shown.count, 1)
    }

    /// Its words come a little later than the state.
    func testAQuestionWithoutItsWords() throws {
        let rig = Rig(), (board, herald) = herald(rig)
        herald.leave([card(rig, .working)])
        herald.follow([card(rig, .needsYou)])
        rig.clock.advance(1000)
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        // The helper on the Mac starts again meanwhile: the same words, another time.
        var again = card(rig, .needsYou, prompt: "p1")
        again.stateAt = 70
        herald.follow([again])
        rig.clock.advance(1500)
        XCTAssertEqual(board.shown.map(\.text.isEmpty), [false])
        XCTAssertTrue(board.shown[0].text.contains("rm -r build"))
        herald.follow([card(rig, .needsYou, prompt: "p2")])
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts, 2)
        // It has finished meanwhile. Nobody asked to hear of that, but nobody waits any more either.
        herald.follow([card(rig, .done)])
        XCTAssertTrue(board.shown.isEmpty)
    }

    /// Started on the Mac while the phone was in the pocket. It waits already when the phone hears of it.
    func testANewSessionThatWaits() throws {
        let rig = Rig(), (board, herald) = herald(rig, .all)
        var other = card(rig, .needsYou, prompt: "p1"), old = card(rig, .done)
        other.id = "term_b"
        old.id = "term_c"
        herald.leave([card(rig, .working)])
        herald.follow([card(rig, .working), other, old])
        rig.clock.advance(3000)
        XCTAssertEqual(board.shown.map(\.id), ["term_b"], "Nobody waited for the end of the third")
        herald.follow([card(rig, .working)])
        XCTAssertTrue(board.shown.isEmpty, "Closed on the Mac")
    }

    func testWhatIsOverAtOnceIsNoNews() throws {
        let rig = Rig(), (board, herald) = herald(rig)
        herald.leave([card(rig, .working)])
        herald.follow([card(rig, .needsYou, prompt: "p1")])
        rig.clock.advance(500)
        herald.follow([card(rig, .working)])
        rig.clock.advance(5000)
        XCTAssertEqual(board.posts, 0)
        herald.follow([card(rig, .needsYou, prompt: "p2")])
        herald.comeBack()
        rig.clock.advance(5000)
        XCTAssertEqual(board.posts, 0)
    }

    func testReturnKeepsOtherNoticesAcrossTwoLeavings() {
        let rig = Rig(), (board, herald) = herald(rig)
        var questions = ["a", "b", "c"].map { id in
            var waiting = card(rig, .needsYou, prompt: id)
            waiting.id = id
            return waiting
        }
        herald.leave([])
        herald.follow(questions)
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts, 3)
        herald.comeBack()
        XCTAssertEqual(Set(board.shown.map(\.id)), ["a", "b", "c"])
        herald.leave(questions)
        herald.follow(questions)
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts, 3)
        XCTAssertEqual(board.shown.count, 3)
        herald.comeBack()
        questions[0].state = .working
        questions.removeLast()
        herald.follow(questions) { _ in false }
        XCTAssertEqual(board.shown.count, 3, "An unconfirmed list cannot settle a request")
        herald.follow(questions)
        XCTAssertEqual(board.shown.map(\.id), ["b"], "Answered and closed on the Mac while in front")
        questions[1].prompt?.fp = "next"
        herald.follow(questions)
        XCTAssertTrue(board.shown.isEmpty)
    }

    func testOneTapReadsOnlyOneOfThreeAndBackFindsTheOldestOther() async throws {
        let (rig, macs) = try online(.working, stage: TestStage())
        let (board, herald) = herald(rig)
        let app = AppModel(store: macs, herald: herald)
        app.herald.choice = { .all }
        app.sceneChanged(.active)
        app.router.open("term_a")
        app.sceneChanged(.background)
        var questions = ["term_a", "term_b", "term_c"].enumerated().map { index, id in
            var waiting = card(rig, .needsYou)
            waiting.prompt = Prompt(id: id, fp: id, kind: .text, title: "?", options: [], freeText: true, assurance: .bound)
            waiting.id = id
            waiting.key = id
            waiting.stateAt = [30, 10, 20][index]
            waiting.lastItem = nil
            return waiting
        }
        rig.current.inbox(questions)
        for _ in 0..<10 { await Task.yield() }
        rig.clock.advance(2500)
        XCTAssertEqual(board.posts, 3)
        let retained = board.shown.first { $0.id == "term_c" }
        XCTAssertEqual(retained?.buttons, [.write])
        XCTAssertEqual(retained?.target?.prompt, "term_c")
        XCTAssertNotNil(retained?.mac)
        board.opened?("term_b")
        app.sceneChanged(.active)
        XCTAssertEqual(app.router.route.session, "term_b")
        XCTAssertEqual(Set(board.shown.map(\.id)), ["term_a", "term_c"])
        XCTAssertEqual(app.router.otherWaits(than: "term_b"), ["term_c", "term_a"])
        app.router.backToInbox()
        XCTAssertNil(app.router.route.session)
        XCTAssertEqual(app.router.wantsQuestion, "term_c")
        XCTAssertEqual(board.shown.count, 2)
        app.sceneChanged(.background)
        app.sceneChanged(.active)
        questions[0].state = .working
        questions[0].prompt = nil
        rig.current.inbox(questions)
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(board.posts, 3)
        XCTAssertEqual(board.shown, [try XCTUnwrap(retained)])
        app.router.open("term_c")
        XCTAssertTrue(board.shown.isEmpty)
        XCTAssertEqual(app.router.otherWaits(than: "term_c"), ["term_b"], "Reading is not answering")
    }

    func testIconLaunchRestoresQuestionsAndEndsUntilConfirmed() async throws {
        let rig = Rig(), mac = try rig.online(), (board, herald) = herald(rig, .all)
        let owner = try XCTUnwrap(mac.ownerForNotice())
        herald.owner = { _ in owner }
        var waiting = card(rig, .needsYou, prompt: "p"), done = card(rig, .done)
        waiting.key = "one"
        done.key = "two"
        done.end = "e"
        done.id = "term_b"
        herald.leave([rig.card(), rig.card("term_b")])
        var running = done
        running.state = .working
        running.end = nil
        herald.follow([running])
        herald.follow([waiting, done])
        rig.clock.advance(2500)
        XCTAssertEqual(board.posts, 2)
        for notice in board.shown { board.restored[notice.id] = try XCTUnwrap(notice.event) }
        let cold = Rig()
        cold.disk.record = rig.disk.record
        cold.disk.snapshot = InboxCache(address: cold.address, sessions: [cold.card()], inboxAt: cold.clock.now)
        cold.disk.holdLoad = true
        let app = AppModel(store: Macs(cold.make()), herald: Herald(board: board, clock: cold.clock))
        app.sceneChanged(.active)
        cold.disk.finishLoad?()
        cold.current.welcome()
        cold.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(board.shown.count, 2, "A cached or stale list proves nothing")
        cold.current.inbox([waiting, done])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(board.shown.count, 2, "Opening the inbox reads neither")
        app.sceneChanged(.background)
        app.sceneChanged(.active)
        done.end = "another"
        cold.current.inbox([waiting, done])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(board.shown.map(\.id), [waiting.id])
        cold.current.inbox([])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertTrue(board.shown.isEmpty)
        XCTAssertEqual(board.posts, 2)
    }

    func testLateRestorationCannotRepeatAQuestionOrUndoARead() {
        let rig = Rig(), board = TestBoard()
        let waiting = card(rig, .needsYou, prompt: "p")
        let event = NoticeEvent(isEnd: false, prompt: "p", fp: "fp")
        board.holdRestore = true
        board.restored = [waiting.id: event, "other": event]
        let herald = Herald(board: board, clock: rig.clock)
        herald.read("other")
        herald.leave([])
        herald.follow([waiting])
        rig.clock.advance(2500)
        board.finishRestore?()
        rig.clock.advance(2500)
        XCTAssertEqual(board.posts, 0)
        var next = waiting
        next.id = "other"
        herald.follow([waiting, next])
        rig.clock.advance(2500)
        XCTAssertEqual(board.shown.map(\.id), ["other"])
    }

    func testOldConversationOnScreenCannotReadANewerNotice() {
        let rig = Rig(), board = TestBoard(), waiting = card(rig, .needsYou, prompt: "next")
        board.holdRestore = true
        board.shown = [Notice(id: rig.id, title: "测试", text: "在等你")]
        board.restored = [rig.id: NoticeEvent(isEnd: false, prompt: "next", fp: "fnext")]
        let herald = Herald(board: board, clock: rig.clock)
        herald.read(rig.id, seeing: card(rig, .needsYou, prompt: "old"))
        board.finishRestore?()
        XCTAssertEqual(board.shown.count, 1)
        herald.read(rig.id, seeing: waiting)
        XCTAssertTrue(board.shown.isEmpty)
    }

    func testFirstMacCannotWithdrawAnotherMacsNoticeDuringDiscovery() async throws {
        let a = Rig(), b = Rig(), board = TestBoard()
        let first = try a.online()
        b.disk.record = PhoneRecord(address: "100.95.2.4")
        let second = AppStore(clock: b.clock, path: b.path, disk: b.disk, scope: "m2.", jitter: { 0 }) { _ in
            let socket = TestChannel()
            b.sockets.append(socket)
            return socket
        }
        var discover: (([String]) -> Void)?
        let macs = Macs(MacShelf(folders: { [] }, discover: { discover = $0 }) { $0 == MacShelf.first ? first : second })
        let id = "m2." + a.id
        board.shown = [Notice(id: id, title: "测试", text: "在等你")]
        board.restored = [id: NoticeEvent(isEnd: false, mac: try XCTUnwrap(second.ownerForNotice()))]
        let app = AppModel(store: macs, herald: Herald(board: board, clock: a.clock))
        app.sceneChanged(.active)
        XCTAssertEqual(board.shown.count, 1)
        discover?([MacShelf.first, "HerdrLink2-mac-2"])
        b.current.welcome()
        b.current.inbox([card(b, .needsYou, prompt: "p")])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertEqual(board.shown.count, 1)
        XCTAssertEqual(app.router.otherWaits(than: a.id), [id])
        b.current.inbox([])
        for _ in 0..<10 { await Task.yield() }
        XCTAssertTrue(board.shown.isEmpty)
    }

    func testInboxAnswerAndExplicitReadWithdrawOnlyTheirOwnNotices() async throws {
        let rig = Rig(), mac = try rig.online(), (board, herald) = herald(rig, .all)
        var question = card(rig, .needsYou, prompt: "p"), done = card(rig, .done)
        question.key = "one"
        done.id = "term_b"
        done.lastItem = "new"
        herald.leave([rig.card(), rig.card(done.id)])
        herald.follow([question, done])
        rig.clock.advance(2500)
        XCTAssertEqual(board.posts, 2)
        rig.current.inbox([question, done])
        let app = AppModel(store: Macs(mac), herald: herald)
        app.sceneChanged(.active)
        XCTAssertEqual(board.shown.count, 2)
        app.router.read(done.id)
        XCTAssertEqual(board.shown.map(\.id), [question.id])
        app.decisions.answer(try XCTUnwrap(question.prompt), on: question, with: .option("1"))
        rig.current.result(try XCTUnwrap(rig.current.sent("answer").last))
        for _ in 0..<10 { await Task.yield() }
        XCTAssertTrue(board.shown.isEmpty, "The answer receipt arrived before the next inbox")
        XCTAssertTrue(app.router.otherWaits(than: done.id).isEmpty)
    }

    func testTheEndOnlyWhenItIsWanted() async throws {
        for choice in Herald.Choice.allCases {
            let rig = Rig(), (board, herald) = herald(rig, choice)
            var done = card(rig, .done)
            done.preview = "Alles **fertig**"
            done.stateAt = 9
            herald.leave([card(rig, .working)])
            herald.follow([done])
            rig.clock.advance(3000)
            // By default it only stands in the list.
            let isListed = choice == .all || choice == .trouble
            XCTAssertEqual(board.shown.map(\.voice), isListed ? [choice == .all ? .sound : .quiet] : [])
            // One more round that was too short to be seen.
            done.stateAt = 20
            herald.follow([done])
            rig.clock.advance(3000)
            XCTAssertEqual(board.posts, isListed ? 2 : 0)
            herald.follow([card(rig, .needsYou, prompt: "p")])
            XCTAssertTrue(board.shown.isEmpty)
            rig.clock.advance(3000)
            XCTAssertEqual(board.shown.count, choice == .none ? 0 : 1)
            await herald.ask()
            XCTAssertEqual(board.asked, choice == .none ? 0 : 1)
            board.denies = true
            let isDenied = await herald.isDenied()
            XCTAssertEqual(isDenied, choice != .none)
        }
    }

    func testANoticeOpensItsSession() throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        kept += [rig, app]
        app.show("later")
        XCTAssertNil(app.router.route.session)
        app.show(rig.id)
        XCTAssertEqual(app.router.route.session, rig.id)
        rig.current.inbox([rig.card(), rig.card("later")])
        app.openTarget()
        XCTAssertEqual(app.router.route.session, rig.id, "Only the last tap counts")
        app.router.back(whole: true)
        let now = Date()
        app.show("last", now: now)
        rig.current.inbox([rig.card(), rig.card("later"), rig.card("last")])
        app.show("later", now: now)
        XCTAssertEqual(app.router.route.session, "later")
        // It never came, and then nobody expects it any more.
        app.show("gone", now: now.addingTimeInterval(-40))
        rig.current.inbox([rig.card(), rig.card("later"), rig.card("gone")])
        app.openTarget()
        XCTAssertEqual(app.router.route.session, "later")
    }

    /// The tap comes before the app stands in front, and it was away so long that nothing is open any more.
    func testATapAfterALongTime() throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), left = Date()
        kept += [rig, app]
        app.router.open(rig.id)
        app.sceneChanged(.inactive, now: left)
        app.sceneChanged(.background, now: left)
        let later = left.addingTimeInterval(20_000)
        app.sceneChanged(.inactive, now: later)
        app.show(rig.id, now: later)
        XCTAssertNil(app.router.route.session, "Not before it is there")
        app.sceneChanged(.active, now: later)
        XCTAssertEqual(app.router.route.session, rig.id)
    }

    /// Its terminal covers the conversation in which the question stands.
    func testATapBehindATerminal() throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        kept += [rig, app]
        app.router.open(rig.id, terminal: true)
        XCTAssertTrue(app.router.route.showsTerminal)
        app.sceneChanged(.background)
        app.show(rig.id)
        app.sceneChanged(.active)
        XCTAssertEqual(app.router.route.session, rig.id)
        XCTAssertFalse(app.router.route.showsTerminal)
    }

    /// The tap leads away from what stood there, and a session that came meanwhile is new.
    func testATapReadsOnlyItsOwn() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        kept += [rig, app]
        app.router.open(rig.id)
        app.sceneChanged(.background)
        var news = rig.card(), other = rig.card("term_b"), third = rig.card("term_c")
        news.lastItem = "i8"
        other.lastItem = "j1"
        third.lastItem = "k1"
        rig.current.inbox([news, other, third])
        app.show("term_b")
        // The Mac has to answer before another conversation can be asked for.
        answer(rig.current)
        app.sceneChanged(.active)
        XCTAssertEqual(app.router.route.session, "term_b")
        rig.current.snapshot("term_b", items: [FeedItem(id: "j1", kind: .assistant)])
        app.router.markVisible()
        XCTAssertTrue(store.isUnread(rig.id))
        XCTAssertFalse(store.isUnread("term_b"))
        XCTAssertTrue(store.isUnread("term_c"))
    }

    /// What opens by itself while nobody looks was not read.
    func testNothingIsReadBehindOtherApps() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        kept += [rig, app]
        var news = rig.card()
        news.state = .done
        news.lastItem = "i7"
        app.sceneChanged(.background)
        rig.current.inbox([news])
        app.router.open(rig.id)
        app.router.markVisible()
        XCTAssertTrue(store.isUnread(news.id))
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i7", kind: .assistant)])
        app.sceneChanged(.active)
        XCTAssertFalse(store.isUnread(news.id))
    }

    /// The last picture before the app stands in front: the way back has begun already.
    func testTheWayBackBeginsEarly() throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        kept += [rig, app]
        app.sceneChanged(.inactive)
        XCTAssertTrue(app.canAct, "Something lies above it for a moment")
        app.sceneChanged(.background)
        XCTAssertTrue(app.isBehind)
        rig.clock.advance(4000)
        XCTAssertTrue(rig.current.ended)
        app.sceneChanged(.inactive)
        XCTAssertEqual(rig.sockets.count, 2)
        XCTAssertTrue(app.isBehind)
        app.sceneChanged(.active)
        XCTAssertEqual(rig.sockets.count, 2)
        XCTAssertFalse(app.isBehind)
    }
}

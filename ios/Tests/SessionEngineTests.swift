import XCTest
@testable import HerdrLink

/// Another model or effort for a session that runs.
@MainActor final class SessionEngineTests: XCTestCase {
    private let comet = EngineChoice(model: "comet", label: "Comet 3", effort: "high")
    private let models = [EngineModel(model: "comet", label: "Comet 3", efforts: ["low", "high", "max"], effort: "high"),
                          EngineModel(model: "pebble", label: "Pebble 1", efforts: ["low", "high"], effort: "low")]

    private func turn() async { try? await Task.sleep(for: .milliseconds(30)) }

    private func rig(_ change: (inout SessionCard) -> Void = { _ in }) async throws -> (Rig, AppModel, SessionCard) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["engine"]))
        var card = rig.card()
        card.key = "k"
        card.engine = SessionEngine(model: "comet", label: "Comet 3", effort: "high")
        change(&card)
        rig.current.inbox([card])
        return (rig, AppModel(store: store), card)
    }

    private func answer(_ rig: Rig, _ status: String?, _ code: String? = nil, engine: SessionEngine? = nil) async {
        rig.current.emit(HostMessage(type: "result", id: "term_a", engine: engine, nonce: rig.current.sent("engine.set").last?.nonce, status: status, code: code))
        await turn()
    }

    func testWhatTheMacSaysAboutASession() throws {
        func card(_ engine: String) -> SessionCard? {
            HostMessage.decode("""
            {"type":"inbox","sessions":[{"id":"term_a","agent":"claude","title":"t","folder":"f","state":"idle","stateAt":1,"feed":"none","engine":\(engine)}],"usage":[]}
            """)?.sessions?.first
        }
        XCTAssertEqual(card(#"{"model":"comet","label":"Comet 3","effort":"high"}"#)?.engine?.value.words(), "Comet 3 · high")
        XCTAssertEqual(card(#"{"effort":"high"}"#)?.engine?.value.words(), "high")
        XCTAssertEqual(card(#"{"effort":"high","next":{"effort":"max"}}"#)?.engine?.waiting?.effort, "max")
        XCTAssertNil(card(#"{"model":"comet","effort":"high","next":{"effort":"high"}}"#)?.engine?.waiting, "It is that already")
        for strange in ["3", #""x""#, #"{"model":4,"next":[]}"#] {
            XCTAssertNotNil(card(strange), "Never at the cost of the inbox")
            XCTAssertEqual(card(strange)?.engine?.value.isEmpty, true)
        }
    }

    func testOnlyWhatIsDifferentIsSent() {
        XCTAssertEqual(EngineChoice(model: "comet", effort: "max").change(from: comet), EngineChoice(effort: "max"))
        XCTAssertEqual(EngineChoice(model: "pebble", effort: "high").change(from: comet), EngineChoice(model: "pebble", effort: "high"))
        XCTAssertEqual(comet.change(from: comet), EngineChoice(model: "comet", effort: "high"), "Takes a waiting one back")
    }

    func testAWaitingModelWithoutLevelsHasNoEffort() {
        let next = EngineChoice(model: "dust", label: "Dust")
        let current = SessionEngine(model: "comet", effort: "high", next: next)
        XCTAssertEqual(current.waiting, next)
        XCTAssertEqual(next.over(comet).words(), "Dust")
        XCTAssertEqual(EngineChoice(effort: "low").over(comet).words(), "Comet 3 · low")
    }

    func testAChoiceGoesOutAndCountsWhenTheMacSaysSo() async throws {
        let (rig, app, card) = try await rig()
        app.tuning.choose(comet.picking(models[1]), for: card)
        let sent = try XCTUnwrap(rig.current.sent("engine.set").first)
        XCTAssertEqual([sent.id, sent.agent?.rawValue, sent.key, sent.model, sent.effort], ["term_a", "codex", "k", "pebble", "high"])
        XCTAssertNotNil(app.tuning.sending["term_a"])
        XCTAssertEqual(app.store.sessions[0].engine?.model, "comet", "Not before the Mac has said it")
        await answer(rig, "delivered", engine: SessionEngine(model: "pebble", label: "Pebble 1", effort: "high"))
        XCTAssertNil(app.tuning.sending["term_a"])
        XCTAssertEqual(app.store.sessions[0].engine?.value.words(), "Pebble 1 · high")
        // The present one, and nothing waits: nothing to do.
        app.tuning.choose(app.store.sessions[0].engine!.value, for: app.store.sessions[0])
        XCTAssertEqual(rig.current.sent("engine.set").count, 1)
    }

    func testOneThatWaitsCanFailLater() async throws {
        let (rig, app, card) = try await rig { $0.state = .working }
        app.tuning.show("term_a")
        app.tuning.choose(EngineChoice(model: "comet", effort: "max"), for: card)
        await answer(rig, "queued", engine: SessionEngine(model: "comet", label: "Comet 3", effort: "high", next: EngineChoice(effort: "max")))
        XCTAssertEqual(app.store.sessions[0].engine?.waiting?.words(), "Comet 3 · max")
        rig.current.onWrite = { [weak socket = rig.current] in if $0.type == "ping" { socket?.emit(HostMessage(type: "pong", t: $0.t)) } }
        rig.clock.advance(120_000)
        XCTAssertNil(app.tuning.problems["term_a"], "A long turn is no failure")
        await answer(rig, "rejected", "draft", engine: SessionEngine(model: "comet", label: "Comet 3", effort: "high"))
        XCTAssertEqual(app.tuning.problems["term_a"]?.reason, "Mac 的输入框里有没发的文字，先处理它")
        app.tuning.again(app.store.sessions[0])
        XCTAssertEqual(rig.current.sent("engine.set").count, 2)
        // A later tap counts, and the answer to the earlier one says nothing any more.
        let earlier = rig.current.sent("engine.set").last?.nonce
        app.tuning.choose(EngineChoice(model: "comet", effort: "low"), for: app.store.sessions[0])
        rig.current.emit(HostMessage(type: "result", nonce: earlier, status: "rejected", code: "replaced"))
        await turn()
        XCTAssertNil(app.tuning.problems["term_a"])
        XCTAssertEqual(app.tuning.sending["term_a"]?.effort, "low")
    }

    /// When it counts says the Mac: Claude changes in the middle of a turn, others at its end.
    func testTheMacSaysWhenItCounts() async throws {
        let (rig, app, card) = try await rig { $0.state = .working }
        func queued(_ message: String?) async {
            app.tuning.choose(EngineChoice(model: "comet", effort: app.tuning.times["term_a"] == nil ? "max" : "low"), for: card)
            XCTAssertNil(app.tuning.times["term_a"], "Not what was said about the one before")
            rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("engine.set").last?.nonce, status: "queued", message: message))
            await turn()
        }
        await queued("等 Mac 上空出来就立即生效。")
        XCTAssertEqual(app.tuning.times["term_a"], "等 Mac 上空出来就立即生效")
        await queued("这一轮结束后生效。")
        XCTAssertEqual(app.tuning.times["term_a"], "这一轮结束后生效")
        await queued(nil)
        XCTAssertNil(app.tuning.times["term_a"], "Then the neutral words stand there")
    }

    func testTheLevelsHaveNames() {
        XCTAssertEqual(["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"].map(EngineWords.effort), ["不想", "极浅", "浅", "中", "深", "更深", "最深", "极限"])
        XCTAssertEqual(EngineWords.both("xhigh"), "更深 xhigh")
        XCTAssertEqual(EngineWords.both("persistent"), "persistent", "One that nobody here knows")
    }

    func testSilenceIsLookedInto() async throws {
        for (now, isWrong) in [("max", false), ("high", true)] {
            let (rig, app, card) = try await rig()
            app.tuning.show("term_a")
            app.tuning.choose(EngineChoice(model: "comet", effort: "max"), for: card)
            await answer(rig, "unknown")
            let question = try XCTUnwrap(rig.current.sent("engine.list").last)
            XCTAssertEqual(question.id, "term_a")
            XCTAssertNil(question.kind)
            rig.current.emit(HostMessage(type: "engine", id: "term_a", models: models, current: SessionEngine(model: "comet", label: "Comet 3", effort: now), nonce: question.nonce))
            await turn()
            XCTAssertEqual(app.store.sessions[0].engine?.effort, now)
            XCTAssertEqual(app.tuning.problems["term_a"] != nil, isWrong)
        }
    }

    func testLostConfirmationAfterClosingThePanelIsStillUnconfirmed() async throws {
        let (rig, app, card) = try await rig()
        app.tuning.show(card.id)
        app.tuning.choose(EngineChoice(model: "comet", effort: "max"), for: card)
        app.tuning.close()
        rig.current.closed?(nil)
        await turn()
        XCTAssertEqual(app.toaster.toast?.text, "还没确认换成没有，连上后会再看一次")
        XCTAssertNil(app.tuning.problems[card.id]?.wanted)
        var current = card
        current.engine?.effort = "max"
        rig.current.welcome()
        rig.current.inbox([current])
        XCTAssertEqual(app.store.sessions.first?.engine?.effort, "max")
        XCTAssertTrue(rig.current.sent("engine.set").isEmpty)
    }

    func testVerificationNeedsTheRequestedValueFromThisReply() async throws {
        for value in [nil, SessionEngine(), SessionEngine(model: "comet")] {
            let (rig, app, card) = try await rig()
            app.tuning.show(card.id)
            app.tuning.choose(EngineChoice(model: "comet", effort: "max"), for: card)
            await answer(rig, "unknown")
            let question = try XCTUnwrap(rig.current.sent("engine.list").last)
            rig.current.emit(HostMessage(type: "engine", id: card.id, models: models, current: value, nonce: question.nonce))
            await turn()
            XCTAssertEqual(app.tuning.problems[card.id]?.reason, "还没确认换成没有，连上后会再看一次")
            XCTAssertNil(app.tuning.problems[card.id]?.wanted)
            XCTAssertNil(app.toaster.toast)
        }
    }

    func testWhereItIsShown() async throws {
        let (rig, app, card) = try await rig()
        XCTAssertTrue(app.tuning.isOffered(card))
        var other = card
        other.agent = .shell
        XCTAssertFalse(app.tuning.isOffered(other))
        other = card
        other.engine = nil
        XCTAssertTrue(app.tuning.isOffered(other), "There is still something to choose")
        rig.current.closed?(nil)
        XCTAssertFalse(app.tuning.isOffered(other), "Nothing is known")
        XCTAssertTrue(app.tuning.isOffered(card), "The last value")
        let (_, older, same) = try await self.rig()
        older.store.forget()
        XCTAssertFalse(older.tuning.isOffered(same))
    }
}

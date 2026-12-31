import SwiftUI
import XCTest
@testable import HerdrLink

final class CloseNoteTests: XCTestCase {
    private func card(_ state: SessionCard.State, agent: AgentKind = .claude, running: Int = 0, waiting: Int = 0) -> SessionCard {
        var card = SessionCard(id: "a", agent: agent, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready)
        if running + waiting > 0 { card.crew = CrewCounts(running: running, waiting: waiting, done: 3, failed: 0) }
        return card
    }

    func testTheWordsSayWhatReallyHappens() {
        let record = "对话记录会留在 Mac 上，以后在“接着以前的”里就能找到。"
        for state in [SessionCard.State.done, .idle, .stopped] {
            XCTAssertEqual(CloseNote(card(state)).text, record)
            XCTAssertFalse(CloseNote(card(state)).stopsWork)
        }
        XCTAssertEqual(CloseNote(card(.working)).sentences, ["它还在工作，关闭后会马上停下。", record])
        XCTAssertEqual(CloseNote(card(.needsYou)).sentences, ["它在等你回答，还没有做完，关闭后工作就停在这里。", record])
        XCTAssertEqual(CloseNote(card(.working, running: 2, waiting: 1)).sentences, ["它还在工作，关闭后会马上停下。", "后台的 3 个 worker 也会停下。", record])
        // The session itself rests, but not its workers.
        let resting = CloseNote(card(.done, running: 2))
        XCTAssertEqual(resting.sentences.first, "后台还有 2 个 worker 在跑，关闭后会一起停下。")
        XCTAssertTrue(resting.stopsWork)
        for state in [SessionCard.State.shell, .idle, .working] {
            let shell = CloseNote(card(state, agent: .shell))
            XCTAssertEqual(shell.text, "这个终端里还在运行的东西会一起停下。", "No promise about a record")
            XCTAssertTrue(shell.stopsWork)
        }
        for state in [SessionCard.State.working, .needsYou] { XCTAssertTrue(CloseNote(card(state)).stopsWork) }
    }

    func testTheMessage() throws {
        let text = try XCTUnwrap(PhoneMessage(type: "close", id: "term_a", nonce: "n", key: "k", working: true, agent: .claude).encoded())
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: AnyHashable])
        XCTAssertEqual(json, ["type": "close", "id": "term_a", "nonce": "n", "key": "k", "working": true, "agent": "claude"])
    }

    func testTheButtonCanBeRead() {
        for dark in [true, false] { for more in [true, false] {
            XCTAssertGreaterThanOrEqual(Contrast.ratio(Tone.Role.bad.value(dark: dark, more: more), Tone.Role.ground.value(dark: dark, more: more)), 4.5)
        } }
    }
}

@MainActor final class CloseTests: XCTestCase {
    private func turn() async { for _ in 0..<12 { await Task.yield() }; try? await Task.sleep(for: .milliseconds(20)) }

    private func card(_ rig: Rig, _ id: String = "term_a", _ state: SessionCard.State = .idle, key: String? = "k1", agent: AgentKind = .codex) -> SessionCard {
        var card = rig.card(id)
        card.agent = agent
        card.state = state
        card.turn = state == .working ? .working : .idle
        card.key = key
        return card
    }

    private func start(_ cards: (Rig) -> [SessionCard]) throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.inbox(cards(rig))
        return (rig, AppModel(store: store))
    }

    func testBackgroundCountIsCheckedAgainBeforeClosingOneSession() throws {
        let (rig, app) = try start { [self.card($0)] }
        var current = app.store.sessions[0]
        for count in [2, 3] {
            let seen = current
            current.background = count
            rig.current.inbox([current])
            let refused = app.store.front.close(seen, working: CloseNote(seen).stopsWork)
            XCTAssertEqual(refused.code, "changed")
            XCTAssertTrue(rig.current.sent("close").isEmpty)
        }
        current.mac = "B"
        let note = CloseNote(current)
        XCTAssertEqual(note.place, "Codex 在 Atlas，B")
        XCTAssertTrue(note.text.contains("后台还有 3 个任务，关闭后可能会中断"))
        app.actions.close(current, stopsWork: note.stopsWork, from: .inbox)
        XCTAssertEqual(rig.current.sent("close").map(\.working), [false])
    }

    func testItNamesTheCardAndWhatWasSaid() throws {
        let (rig, app) = try start { [self.card($0), self.card($0, "term_b", .working), self.card($0, "term_s", .shell, key: nil, agent: .shell)] }
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
        app.actions.close(app.store.sessions[1], stopsWork: true, from: .inbox)
        app.actions.close(app.store.sessions[2], stopsWork: true, from: .inbox)
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
        let sent = rig.current.sent("close")
        XCTAssertEqual(sent.map(\.id), ["term_a", "term_b", "term_s"], "Once each")
        XCTAssertEqual(sent.map(\.working), [false, true, true])
        XCTAssertEqual(sent.map(\.agent), [.codex, .codex, .shell])
        XCTAssertEqual(sent.map(\.key), ["k1", "k1", nil])
        XCTAssertEqual(app.actions.closing, ["term_a", "term_b", "term_s"])
        XCTAssertFalse(app.actions.canClose(app.store.sessions[0]))
    }

    /// Between the words on the screen and the tap the session went on.
    func testWhatHasChangedMeanwhileIsNotClosed() async throws {
        let (rig, app) = try start { [self.card($0)] }
        let seen = app.store.sessions[0]
        rig.current.inbox([card(rig, "term_a", .working)])
        app.actions.close(seen, stopsWork: false, from: .inbox)
        await turn()
        XCTAssertTrue(rig.current.sent("close").isEmpty)
        XCTAssertEqual(app.toaster.toast?.text, "它刚刚又开始工作了，没有关闭")
        XCTAssertTrue(app.actions.closing.isEmpty)
        rig.current.inbox([card(rig, "term_a", .idle, key: "k2")])
        app.actions.close(seen, stopsWork: false, from: .inbox)
        await turn()
        XCTAssertTrue(rig.current.sent("close").isEmpty, "Another conversation runs there now")
        XCTAssertEqual(app.toaster.toast?.text, "这个会话刚刚变了，请再看一眼")
    }

    func testRefusedAndUnknown() async throws {
        let (rig, app) = try start { [self.card($0)] }
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
        var answer = HostMessage(type: "result", id: "term_a", nonce: rig.current.sent("close")[0].nonce, status: "rejected", code: "busy", message: "它又开始工作了，没有关闭。")
        rig.current.emit(answer)
        await turn()
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertEqual(app.toaster.toast?.text, "它又开始工作了，没有关闭。")
        XCTAssertFalse(app.actions.wasClosedHere("term_a"), "When it ends now, that is news again")
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
        answer.nonce = rig.current.sent("close")[1].nonce
        answer.status = "unknown"
        rig.current.emit(answer)
        await turn()
        XCTAssertEqual(app.toaster.toast?.text, "不确定有没有关闭，请看一眼列表")
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertTrue(app.actions.wasClosedHere("term_a"))
    }

    func testTheRowStaysUntilTheListHasChanged() async throws {
        let (rig, app) = try start { [self.card($0), self.card($0, "term_b")] }
        app.router.open("term_a")
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .session)
        rig.current.emit(HostMessage(type: "result", id: "term_a", nonce: rig.current.sent("close")[0].nonce, status: "delivered"))
        await turn()
        XCTAssertEqual(app.actions.closing, ["term_a"])
        let old = app.store.sessions
        rig.current.inbox([card(rig, "term_b")])
        app.actions.follow(app.store.sessions)
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertTrue(app.router.leaveIfGone(since: old))
        XCTAssertNil(app.router.route.session)
        XCTAssertTrue(app.actions.wasClosedHere("term_a"))
        XCTAssertFalse(app.actions.wasClosedHere("term_b"), "That one was closed on the Mac")
        XCTAssertNil(app.toaster.toast)
    }

    /// The Mac may have done it before the connection went. Asking is allowed, doing it again is not.
    func testALostConnectionNeverClosesTwice() async throws {
        for (status, isGone) in [("delivered", true), ("rejected", false)] {
            let (rig, app) = try start { [self.card($0)] }
            app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
            let nonce = try XCTUnwrap(rig.current.sent("close")[0].nonce)
            rig.current.closed?(nil)
            await turn()
            XCTAssertEqual(app.actions.closing, ["term_a"], "Nobody knows yet")
            rig.current.welcome()
            rig.current.inbox(isGone ? [] : [card(rig)])
            app.actions.follow(app.store.sessions)
            XCTAssertTrue(rig.current.sent("close").isEmpty)
            XCTAssertEqual(rig.current.sent("outcome").flatMap { $0.nonces ?? [] }, [nonce])
            rig.current.emit(HostMessage(type: "result", nonce: nonce, status: status, code: isGone ? nil : "gone", message: isGone ? nil : "没有送达"))
            await turn()
            XCTAssertTrue(app.actions.closing.isEmpty, status)
            XCTAssertEqual(app.toaster.toast?.text, isGone ? nil : "没有送达")
            XCTAssertTrue(rig.sockets.flatMap { $0.sent("close") }.count == 1)
        }
    }

    func testNothingIsClosedWithoutTheMac() async throws {
        let (rig, app) = try start { [self.card($0)] }
        rig.current.closed?(nil)
        XCTAssertFalse(app.actions.canClose(app.store.sessions[0]))
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .inbox)
        await turn()
        XCTAssertTrue(app.actions.closing.isEmpty)
        XCTAssertNotNil(app.toaster.toast)
        rig.current.welcome()
        rig.current.inbox([card(rig)])
        XCTAssertTrue(rig.sockets.allSatisfy { $0.sent("close").isEmpty }, "It does not wait for the connection")
    }

    /// What the user has written goes nowhere else.
    func testMessagesWaitAndBecomeLeftovers() async throws {
        let (rig, app) = try start { [self.card($0), self.card($0, "term_b")] }
        let chat = app.store.conversation("term_a")
        app.router.open("term_a")
        rig.current.snapshot("term_a")
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .session)
        chat.draft = "one more thing"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "and a draft"
        XCTAssertTrue(rig.current.sent("send").isEmpty, "Not into a session that is going")
        rig.current.emit(HostMessage(type: "result", id: "term_a", nonce: rig.current.sent("close")[0].nonce, status: "delivered"))
        rig.current.inbox([card(rig, "term_b")])
        await turn()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(app.store.leftovers.map(\.id), ["term_a"])
        XCTAssertEqual(app.store.leftovers.first?.texts, ["one more thing", "and a draft"])
        XCTAssertEqual(app.store.conversation("term_b").draft, "")
    }

    func testARefusalLetsTheMessagesGoOn() async throws {
        let (rig, app) = try start { [self.card($0)] }
        app.router.open("term_a")
        rig.current.snapshot("term_a")
        app.actions.close(app.store.sessions[0], stopsWork: false, from: .session)
        app.store.conversation("term_a").draft = "go on"
        app.store.conversation("term_a").send(.submit)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.emit(HostMessage(type: "result", id: "term_a", nonce: rig.current.sent("close")[0].nonce, status: "rejected", code: "changed", message: "x"))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["go on"])
    }

    func testTheDemoCloses() async throws {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "0"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        for id in ["term_done", "term_work", "term_shell"] {
            let card = try XCTUnwrap(app.store.sessions.first { $0.id == id }, id)
            app.actions.close(card, stopsWork: CloseNote(card).stopsWork, from: .inbox)
            for _ in 0..<100 where app.store.sessions.contains(where: { $0.id == id }) { try await Task.sleep(for: .milliseconds(20)) }
            XCTAssertFalse(app.store.sessions.contains { $0.id == id }, id)
        }
    }
}

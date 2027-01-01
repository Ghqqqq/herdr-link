import XCTest
@testable import HerdrLink

@MainActor final class LifecycleTests: XCTestCase {
    private func turn() async { try? await Task.sleep(for: .milliseconds(35)) }

    private func history(_ rig: Rig, access: LaunchAccess = .ask) async throws -> AppModel {
        let store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["history", "look"]))
        await turn()
        let look = MacLook(items: [], defaults: ["claude": .init(access: access == .full ? .ask : .full), "codex": .init(access: access)])
        rig.current.emit(HostMessage(type: "look", look: look, nonce: try XCTUnwrap(rig.current.sent("look.get").last?.nonce)))
        await turn()
        let app = AppModel(store: store)
        app.launches.choose(access, for: .codex, on: store)
        return app
    }

    private func answer(_ rig: Rig, open: Bool = false) async throws -> PastChat {
        let chat = PastChat(ref: "h_old", agent: .codex, title: "Garden", at: 1, folder: "Atlas", open: open ? rig.id : nil)
        rig.current.emit(HostMessage(type: "history", chats: [chat], nonce: try XCTUnwrap(rig.current.sent("history.list").last?.nonce)))
        await turn()
        return chat
    }

    func testHistoryUsesTheRowsAccess() async throws {
        for access in [LaunchAccess.ask, .full] {
            for filter in [AgentKind.codex, nil] {
                let rig = Rig(), app = try await history(rig, access: access)
                app.history.show(in: .inbox, only: filter)
                await turn()
                let chat = try await answer(rig)
                app.history.open(chat, app: app)
                await turn()
                XCTAssertEqual(rig.current.sent("launch").last?.access, access)
            }
        }
    }

    func testPaneChangedDuringHistory() async throws {
        for before in [true, false] {
            let rig = Rig(), app = try await history(rig)
            var card = rig.card()
            card.key = "old"
            rig.current.inbox([card])
            app.history.show(in: .inbox)
            await turn()
            card.key = "other"
            if before { rig.current.inbox([card]) }
            let chat = try await answer(rig, open: true)
            if !before { rig.current.inbox([card]) }
            app.history.open(chat, app: app)
            await turn()
            XCTAssertNil(app.router.route.session)
            XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["h_old"])
        }
    }

    func testHistoryChecksTheSampledOpenKey() async throws {
        let rig = Rig(), app = try await history(rig)
        var card = rig.card()
        card.key = "different"
        rig.current.inbox([card])
        app.history.show(in: .inbox)
        await turn()
        let chat = PastChat(ref: "h_old", agent: .codex, title: "Garden", at: 1, folder: "Atlas", open: rig.id, openKey: "sampled")
        rig.current.emit(HostMessage(type: "history", chats: [chat], nonce: try XCTUnwrap(rig.current.sent("history.list").last?.nonce)))
        await turn()
        app.history.open(chat, app: app)
        await turn()
        XCTAssertNil(app.router.route.session)
        XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["h_old"])
    }

    func testUnclearCloseWarnsOnlyForThatRecipient() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        var card = rig.card()
        card.key = "old"
        rig.current.inbox([card])
        app.actions.close(card, stopsWork: false, from: .inbox)
        let first = try XCTUnwrap(rig.current.sent("close").last)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: first.nonce, status: "rejected", code: "unavailable"))
        await turn()
        let note = CloseNote(card, unclear: app.actions.needsCloseWarning(card))
        XCTAssertTrue(note.stopsWork)
        XCTAssertTrue(note.text.contains("停下"))
        var other = card
        other.key = "new"
        XCTAssertFalse(app.actions.needsCloseWarning(other))
        XCTAssertEqual(rig.current.sent("close").count, 1)
        app.actions.close(card, stopsWork: note.stopsWork, from: .inbox)
        XCTAssertEqual(rig.current.sent("close").map(\.working), [false, true])
    }

    func testCarefulFirstTaskWaits() throws {
        for kind in [AgentKind.claude, .codex, .agy] {
            for text in ["/logout", "/exit", "hello", "/exit/file", "/tmp/logout"] {
                let rig = Rig(), app = AppModel(store: try rig.online())
                app.launches.draft = text
                let careful = ["/logout", "/exit"].contains(text)
                let reason = app.launches.start(kind, in: .home, app: app)
                XCTAssertEqual(reason != nil, careful)
                XCTAssertEqual(rig.current.sent("launch").isEmpty, careful)
                if careful { XCTAssertEqual(app.launches.draft, text) }
            }
        }
    }

    func testFirstTaskConfirmationIsForOneDraft() throws {
        for kind in [AgentKind.claude, .codex, .agy] {
            let rig = Rig(), app = AppModel(store: try rig.online())
            let launches = app.launches
            launches.draft = "/logout"
            let cancelled = try XCTUnwrap(launches.question(kind, on: launches.mac))
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
            XCTAssertEqual(launches.draft, "/logout")
            launches.draft = "/exit"
            XCTAssertNotNil(launches.start(kind, in: .home, confirmed: cancelled, app: app))
            XCTAssertTrue(rig.current.sent("launch").isEmpty)
            let yes = try XCTUnwrap(launches.question(kind, on: launches.mac))
            XCTAssertNil(launches.start(kind, in: .home, confirmed: yes, app: app))
            XCTAssertEqual(rig.current.sent("launch").map(\.text), ["/exit"])
        }
    }

    func testClippedFolderChanges() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online())
        let suffix = "…" + String(repeating: "花", count: 199)
        func card(_ key: String) throws -> SessionCard {
            try JSONDecoder().decode(SessionCard.self, from: Data("""
            {"id":"term_a","agent":"shell","title":"t","folder":"花","path":"\(suffix)","folderKey":"\(key)","state":"shell","stateAt":1}
            """.utf8))
        }
        let old = try card("folder_first"), new = try card("folder_other")
        let folder = Launches.Folder(old)
        XCTAssertTrue(Launches.isThere(folder, [old]))
        XCTAssertFalse(Launches.isThere(folder, [new]))
        rig.current.inbox([new])
        XCTAssertNotNil(app.launches.start(.codex, in: folder, app: app))
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        app.launches.chose()
        app.launches.draft = "draft"
        XCTAssertNil(app.launches.start(.codex, in: Launches.Folder(new), app: app))
        let order = try XCTUnwrap(rig.current.sent("launch").last)
        XCTAssertEqual(order.folderKey, "folder_other")
        rig.current.emit(HostMessage(type: "result", id: order.ref, nonce: order.nonce, status: "rejected", code: "folder_gone"))
        await turn()
        XCTAssertTrue(app.launches.mustChoose)
        XCTAssertEqual(app.launches.draft, "draft")
        XCTAssertNil(app.router.route.session)
    }

    func testClearedRoundAndStateChange() throws {
        let rig = Rig(), store = try rig.online()
        var card = rig.card()
        card.key = "owner"
        card.crew = CrewCounts(running: 1, waiting: 0, done: 0, failed: 1)
        rig.current.inbox([card])
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        var worker = Worker(id: "a", name: "A", backend: .codex, task: "t", state: .failed, startedAt: 1, roundAt: 1, endedAt: 2, round: 1)
        var running = worker
        running.id = "b"
        running.state = .running
        running.endedAt = nil
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: [worker, running]))
        store.clear(try XCTUnwrap(chat.crew), in: rig.id)
        XCTAssertEqual(store.withoutCleared(card).crew?.failed, 0)
        worker.state = .stopped
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: [worker, running]))
        XCTAssertEqual(store.listed(chat.crew, in: rig.id)?.workers.count, 2)
        store.clear(try XCTUnwrap(chat.crew), in: rig.id)
        XCTAssertEqual(store.withoutCleared(card).crew?.failed, 1)
        worker.state = .failed
        worker.round = 2
        worker.endedAt = 3
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: [worker, running]))
        XCTAssertEqual(store.withoutCleared(card).crew, card.crew)
        store.clear(try XCTUnwrap(chat.crew), in: rig.id)
        XCTAssertEqual(store.withoutCleared(card).crew?.failed, 0)
        worker.round = 3
        worker.endedAt = 4
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: [worker, running]))
        XCTAssertEqual(store.withoutCleared(card).crew, card.crew)
    }

    func testSixtyVisibleCompletions() throws {
        let rig = Rig(), store = try rig.online()
        var card = rig.card()
        card.crew = CrewCounts(running: 0, waiting: 0, done: 61, failed: 0)
        rig.current.inbox([card])
        let workers = (0..<60).map { Worker(id: String($0), name: "A", backend: .codex, task: "t", state: .done, startedAt: 1, roundAt: 1, endedAt: 2, round: 1) }
        let crew = CrewState(run: nil, workers: workers, confirmedAt: rig.clock.now)
        store.clear(crew, in: rig.id)
        XCTAssertTrue(store.listed(crew, in: rig.id)?.workers.isEmpty == true)
        XCTAssertEqual(store.withoutCleared(card).crew?.done, 0, "The one that is only counted has ended as well")
    }
}

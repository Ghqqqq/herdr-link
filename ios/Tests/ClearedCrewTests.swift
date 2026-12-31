import XCTest
@testable import HerdrLink

/// Settled workers that the user took out of the list.
@MainActor final class ClearedCrewTests: XCTestCase {
    private func worker(_ id: String, _ state: Worker.State, round: Int = 1, ended: Int64? = 100) -> Worker {
        Worker(id: id, name: id.capitalized, backend: .codex, task: "t", state: state, startedAt: 1, roundAt: 1,
               endedAt: state == .running || state == .waiting ? nil : ended, round: round)
    }

    private func crew(_ workers: Worker...) -> CrewState { CrewState(run: nil, workers: workers, confirmedAt: Date()) }

    private func card(_ rig: Rig, key: String? = "k1", was: String? = nil, counts: CrewCounts? = nil) -> SessionCard {
        var card = rig.card()
        card.key = key
        card.was = was
        card.crew = counts
        return card
    }

    private func start(_ rig: Rig, key: String? = "k1") throws -> AppStore {
        let store = try rig.online()
        rig.current.inbox([card(rig, key: key)])
        return store
    }

    private func names(_ store: AppStore, _ crew: CrewState) -> [String] { store.listed(crew, in: "term_a")?.workers.map(\.id) ?? [] }

    func testOnlySettledOnesGo() throws {
        let rig = Rig(), store = try start(rig)
        let all = crew(worker("run", .running), worker("wait", .waiting), worker("done", .done), worker("failed", .failed), worker("stopped", .stopped), worker("odd", .unknown))
        XCTAssertEqual(names(store, all).count, 6)
        store.clear(all, in: "term_a")
        XCTAssertEqual(names(store, all), ["run", "wait", "odd"])
        let listed = try XCTUnwrap(store.listed(all, in: "term_a"))
        XCTAssertEqual(CrewWords.headline(listed), "1 个在跑，1 个在等，1 个状态未知", "The odd one is nobody's guess")
        XCTAssertEqual(CrewWords.hidden(all, listed: listed), "已隐藏 3 个，含 1 个没做完")
        // The pages of all of them stay.
        XCTAssertEqual(all.workers.count, 6)
        let settled = crew(worker("done", .done), worker("failed", .failed))
        XCTAssertEqual(names(store, settled), [], "Nothing is left, and the strip goes")
    }

    func testRestoreTheLastRowsAfterRestart() throws {
        let rig = Rig(), store = try start(rig)
        let all = crew(worker("a", .done), worker("b", .failed), worker("c", .stopped))
        store.clear(all, in: rig.id)
        let again = rig.make()
        rig.current.welcome()
        let counts = CrewCounts(running: 0, waiting: 0, done: 1, failed: 1)
        let next = card(rig, key: "k2", was: "k1", counts: counts)
        rig.current.inbox([next])
        let listed = try XCTUnwrap(again.listed(all, in: rig.id))
        XCTAssertTrue(listed.workers.isEmpty)
        XCTAssertEqual(CrewWords.hidden(all, listed: listed), "已隐藏 3 个，含 1 个没做完")
        again.restoreCrew(in: rig.id)
        XCTAssertEqual(names(again, all), ["a", "b", "c"])
        XCTAssertNil(CrewWords.hidden(all, listed: try XCTUnwrap(again.listed(all, in: rig.id))))
        XCTAssertEqual(again.withoutCleared(next).crew, counts)
        XCTAssertTrue(rig.disk.record?.cleared?.isEmpty == true)
    }

    func testOneComesBackWhenItWorksAgain() throws {
        let rig = Rig(), store = try start(rig)
        store.clear(crew(worker("a", .done), worker("b", .done), worker("c", .failed)), in: "term_a")
        for state in [Worker.State.running, .waiting] {
            XCTAssertEqual(names(store, crew(worker("a", state), worker("b", .done))), ["a"], "In the same round")
        }
        // Done again it is an ordinary row, by its round or by its end.
        XCTAssertEqual(names(store, crew(worker("a", .done, round: 2, ended: 200), worker("b", .done), worker("c", .failed))), ["a"])
        XCTAssertEqual(names(store, crew(worker("a", .done, ended: 200), worker("b", .done))), ["a"])
        // Cleared once more it is gone, and the others stay away.
        let next = crew(worker("a", .done, round: 2, ended: 200), worker("b", .done), worker("c", .failed), worker("d", .running))
        store.clear(next, in: "term_a")
        XCTAssertEqual(names(store, next), ["d"])
        XCTAssertEqual(store.cleared["k1"]?.workers.count, 3)
        // Who is no longer in the crew is forgotten.
        store.clear(crew(worker("e", .done)), in: "term_a")
        XCTAssertEqual(store.cleared["k1"]?.workers.keys.sorted(), ["e"])
    }

    func testASingleOne() throws {
        let rig = Rig(), store = try start(rig)
        let all = crew(worker("a", .done), worker("b", .failed), worker("c", .running))
        store.clear(all, in: "term_a", only: "b")
        XCTAssertEqual(names(store, all), ["a", "c"])
        store.clear(all, in: "term_a", only: "c")
        XCTAssertEqual(names(store, all), ["a", "c"], "It is running")
        store.clear(all, in: "term_a", only: "a")
        XCTAssertEqual(names(store, all), ["c"], "The first one stays away")
    }

    func testAnotherConversationStartsWithEverybody() throws {
        let rig = Rig(), store = try start(rig)
        let all = crew(worker("a", .done))
        store.clear(all, in: "term_a")
        XCTAssertEqual(names(store, all), [])
        rig.current.inbox([card(rig, key: "k2")])
        XCTAssertEqual(names(store, all), ["a"], "After /clear")
        // The same conversation under its final key.
        rig.current.inbox([card(rig, key: "k3", was: "k1")])
        XCTAssertEqual(names(store, all), [])
        store.clear(crew(worker("a", .done), worker("b", .done)), in: "term_a")
        XCTAssertEqual(store.cleared.keys.sorted(), ["k3"])
    }

    func testARestartAndAnotherMac() throws {
        let rig = Rig(), store = try start(rig)
        let all = crew(worker("a", .done), worker("b", .running))
        store.clear(all, in: "term_a")
        let again = rig.make()
        rig.current.welcome()
        rig.current.inbox([card(rig)])
        XCTAssertEqual(names(again, all), ["b"])
        again.forget()
        XCTAssertTrue(again.cleared.isEmpty)
        XCTAssertNil(rig.disk.record)
        // Records from before can be read.
        XCTAssertNil(try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(PhoneRecord(address: "100.64.0.1"))).cleared)
    }

    func testTheMemoryIsBounded() throws {
        let rig = Rig(), store = try start(rig)
        for number in 0..<60 {
            rig.clock.advance(1)
            rig.current.inbox([card(rig, key: "n\(number)")])
            store.clear(crew(worker("a", .done)), in: "term_a")
        }
        XCTAssertEqual(store.cleared.count, ClearedCrew.most)
        XCTAssertNotNil(store.cleared["n59"])
        XCTAssertNil(store.cleared["n0"], "The oldest goes first")
        XCTAssertEqual(rig.disk.record?.cleared?.count, ClearedCrew.most)
    }

    func testHiddenFailureNeedsTheCurrentRoster() throws {
        let rig = Rig(), store = try start(rig)
        let counts = CrewCounts(running: 1, waiting: 0, done: 0, failed: 1)
        let shown = card(rig, counts: counts)
        rig.current.inbox([shown])
        let chat = store.conversation(rig.id)
        store.open(chat)
        rig.current.snapshot(rig.id)
        let old = crew(worker("a", .failed), worker("b", .running))
        rig.current.emit(HostMessage(type: "crew", id: rig.id, workers: old.workers))
        store.clear(old, in: rig.id, only: "a")
        XCTAssertEqual(store.withoutCleared(shown).crew?.failed, 0)
        store.close(chat)
        XCTAssertEqual(store.withoutCleared(shown).crew?.failed, 0, "Hidden is hidden, also when the conversation is closed")
        var running = shown
        running.crew = CrewCounts(running: 2, waiting: 0, done: 0, failed: 0)
        rig.current.inbox([running])
        rig.current.inbox([shown])
        XCTAssertEqual(store.withoutCleared(shown).crew?.failed, 1)
    }

    /// The inbox knows numbers only. What runs and waits is never touched.
    func testTheNumbersOfTheInbox() throws {
        let rig = Rig(), store = try start(rig)
        let counts = CrewCounts(running: 2, waiting: 1, done: 3, failed: 1)
        rig.current.inbox([card(rig, counts: counts)])
        XCTAssertEqual(store.withoutCleared(store.sessions[0]).crew, counts)
        store.clear(crew(worker("a", .done), worker("b", .done), worker("c", .failed), worker("d", .running)), in: "term_a")
        XCTAssertEqual(store.withoutCleared(store.sessions[0]).crew, CrewCounts(running: 2, waiting: 1, done: 1, failed: 0))
        XCTAssertEqual(store.sessions[0].crew, counts, "As the Mac has sent them")
        let line = Words.activity({ var card = store.sessions[0]; card.state = .working; return card }())
        XCTAssertEqual(line, "2 个 worker 在跑，1 个在等主会话，1 个没做完")
    }
}

import XCTest
@testable import HerdrLink

/// The list of an assistant, what it shows while the work goes on, and the time between two runs.
@MainActor final class LivePlanTests: XCTestCase {
    private func steps(_ states: FeedItem.Step.State...) -> [FeedItem.Step] {
        states.enumerated().map { .init(title: "Step \($0.offset + 1)", state: $0.element) }
    }

    private func window(_ states: FeedItem.Step.State...) -> [Int] {
        let window = PlanWindow(states.map { .init(title: "", state: $0) })
        return [window.done] + window.shown + [-window.later]
    }

    func testWhatALongListShows() {
        XCTAssertEqual(window(.running, .pending, .pending, .pending), [0, 0, 1, 2, 3, 0])
        XCTAssertEqual(window(.done, .running, .pending), [0, 0, 1, 2, 0], "One that is done needs no line that counts it")
        XCTAssertEqual(window(.done, .skipped, .running, .pending), [2, 2, 3, 0])
        XCTAssertEqual(window(.done, .failed, .done, .running), [2, 1, 3, 0], "What failed stays in sight")
        XCTAssertEqual(window(.running, .pending, .pending, .pending, .pending), [0, 0, 1, 2, 3, 4, 0], "“1 more” would take as much room")
        XCTAssertEqual(window(.done, .done, .done, .pending, .pending, .pending, .pending, .pending, .pending), [3, 3, 4, 5, 6, -2])
        XCTAssertEqual(window(.done, .done), [2, 0])
        XCTAssertEqual(window(), [0, 0])
        // Every step is somewhere, also in a list out of order.
        for count in 1...12 {
            for now in 0..<count {
                var list = (0..<count).map { FeedItem.Step(title: "", state: $0 < now ? .done : .pending) }
                list[now].state = .running
                let window = PlanWindow(list)
                XCTAssertEqual(window.done + window.shown.count + window.later, count)
                XCTAssertTrue(window.shown.contains(now))
                XCTAssertLessThanOrEqual(window.shown.count, 6)
            }
        }
    }

    func testWords() {
        XCTAssertEqual(FeedWords.list(steps(.done, .skipped, .running, .pending)), "任务清单，做完 2/4")
        XCTAssertEqual(FeedWords.list(steps(.done, .done)), "任务清单，2 步都做完了")
        XCTAssertEqual(FeedWords.list(steps(.done, .failed)), "任务清单，2 步，1 步没做成")
        XCTAssertEqual(FeedWords.live(["a", "b", "c"], waits: false, activity: "x"), ["a", "b", "c"])
        XCTAssertEqual(FeedWords.live(["row 3"], waits: true, activity: "在等：Build"), ["在等：Build", "row 3"])
        XCTAssertEqual(FeedWords.live([], waits: true, activity: nil), [])
    }

    func testAListInTheFeedIsALineAndNotAPlan() throws {
        let text = #"{"id":"2:steps","kind":"plan","state":"ok","text":"- [x] A","steps":[{"title":"A","state":"done"},{"title":"B","state":"soon"}]}"#
        let item = try JSONDecoder().decode(FeedItem.self, from: Data(text.utf8))
        XCTAssertEqual(item.steps, [.init(title: "A", state: .done), .init(title: "B", state: .pending)])
        XCTAssertEqual(try JSONDecoder().decode(FeedItem.self, from: JSONEncoder().encode(item)), item)
        for odd in [#""steps":[]"#, #""steps":"all""#, #""steps":[1]"#] {
            let plain = try JSONDecoder().decode(FeedItem.self, from: Data(#"{"id":"p","kind":"plan","text":"1. A",\#(odd)}"#.utf8))
            XCTAssertNil(plain.steps)
            XCTAssertEqual(plain.text, "1. A")
        }
        XCTAssertEqual(FeedRow.build([item]), [.plan(item)])
    }

    private func start(_ rig: Rig) throws -> (AppStore, Conversation) {
        let store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: [FeedItem(id: "a", kind: .assistant, text: "ok")], gen: "g1")
        return (store, chat)
    }

    func testTheListComesWithTheLiveLine() throws {
        let rig = Rig(), (store, chat) = try start(rig)
        defer { withExtendedLifetime(store) {} }
        let list = steps(.done, .running)
        func say(_ turn: Turn) { rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: UUID().uuidString, items: [], turn: turn)) }
        func live(_ lines: [String], _ steps: [FeedItem.Step]?, waits: Bool? = nil) {
            rig.current.emit(HostMessage(type: "live", id: rig.id, lines: lines, steps: steps, waits: waits))
        }
        live(["late"], list)
        XCTAssertTrue(chat.live.isEmpty && chat.liveSteps.isEmpty, "Nothing runs")
        say(.working)
        live(["正在运行命令 3 秒", "row 3"], list)
        XCTAssertEqual(chat.liveSteps, list)
        // The run is over, the work is not. The record says idle again and again.
        say(.idle)
        live(["row 4"], list, waits: true)
        say(.idle)
        XCTAssertEqual(chat.live, ["row 4"])
        XCTAssertEqual(chat.liveSteps, list)
        XCTAssertTrue(chat.liveWaits)
        say(.working)
        live(["正在生成"], steps(.done, .done))
        XCTAssertFalse(chat.liveWaits)
        say(.idle)
        XCTAssertTrue(chat.live.isEmpty && chat.liveSteps.isEmpty)
        // The wait can also end without another run.
        live(["row 5"], list, waits: true)
        live([], nil)
        XCTAssertTrue(chat.live.isEmpty && chat.liveSteps.isEmpty && !chat.liveWaits)
        live(["row 6"], list, waits: true)
        rig.current.emit(HostMessage(type: "feed.none", id: rig.id, reason: .noRecord))
        XCTAssertTrue(chat.live.isEmpty && chat.liveSteps.isEmpty && !chat.liveWaits)
    }

    func testBetweenTwoRuns() {
        var card = SessionCard(id: "term_a", agent: .agy, title: "", folder: "x", state: .working, stateAt: 1, activity: "在等：Build", feed: .ready)
        card.turn = .idle
        XCTAssertFalse(card.waitsForTask, "Workers run, not a command")
        card.background = 1
        XCTAssertTrue(card.waitsForTask)
        XCTAssertEqual(Words.activity(card), "在等：Build")
        XCTAssertEqual(Words.state(card), "进行中")
        XCTAssertFalse(card.canStopTurn)
        card.state = .done
        XCTAssertFalse(card.waitsForTask)
        XCTAssertEqual(Words.activity(card), "后台还有 1 个任务")
    }
}

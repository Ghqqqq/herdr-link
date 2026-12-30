import SwiftUI
import XCTest
@testable import HerdrLink

/// Finding something that was said: the words, the wire, and every way a search can end.
@MainActor final class FindTests: XCTestCase {
    private var rig: Rig!
    private var store: AppStore!
    private var chat: Conversation!
    private let find = ChatFind()

    private func start(_ features: [String] = ["feed.find"], items: [FeedItem] = [], more: Bool = true) throws {
        rig = Rig()
        store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: features))
        chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: items, more: more)
        find.chat = chat
        find.isOpen = true
    }

    private func until(_ what: String, _ isTrue: () -> Bool, line: UInt = #line) async throws {
        for _ in 0..<200 where !isTrue() { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(isTrue(), what, line: line)
    }

    private var asked: [PhoneMessage] { rig.current.sent("feed.find") }

    private func answer(_ ids: [String], next: String? = nil, to request: PhoneMessage? = nil) {
        guard let request = request ?? asked.last else { return XCTFail("Nobody has asked") }
        var message = HostMessage(type: "feed.found", id: rig.id, gen: request.gen, nonce: request.nonce)
        message.hits = ids.map { FoundText(item: $0, role: "assistant", at: 1, text: "Die \($0)", marks: [[0, 3]]) }
        message.next = next
        rig.current.emit(message)
    }

    // MARK: Words

    func testWordsWithoutCaseAndWidth() throws {
        let item = OutcomeTests.said("a", "第一行\n缓存从 30 秒改成 ６０ 秒，Cache 命中率更高。")
        let hit = try XCTUnwrap(FindText.hit(item, ["cache", "60"]))
        XCTAssertFalse(hit.text.contains("\n"))
        let text = hit.text as NSString
        XCTAssertEqual((hit.marks ?? []).map { text.substring(with: NSRange(location: $0[0], length: $0[1])) }, ["６０", "Cache"])
        XCTAssertNil(FindText.hit(item, ["cache", "missing"]), "All of the words")
        XCTAssertNil(FindText.hit(OutcomeTests.run("t", "cache"), ["cache"]), "No commands")
        XCTAssertNil(FindText.hit(item, []))
    }

    func testAFarPlaceIsShownWithItsNeighbours() throws {
        let long = String(repeating: "很长的开头。", count: 300) + "这里说到了断桥，" + String(repeating: "还有别的。", count: 300)
        let hit = try XCTUnwrap(FindText.hit(OutcomeTests.said("a", long), ["断桥"]))
        XCTAssertLessThanOrEqual(hit.text.count, 161)
        XCTAssertTrue(hit.text.hasPrefix("…") && hit.text.hasSuffix("…") && hit.text.contains("断桥"))
        XCTAssertEqual(FindText.depth(["断桥"], in: long), 0.545, accuracy: 0.01)
        XCTAssertEqual(FindText.depth(["nobody"], in: long), 0)
        XCTAssertEqual(FindText.depth(["x"], in: ""), 0)
    }

    /// Marks count in UTF-16. One that does not fit must not end the app.
    func testMarks() {
        func strong(_ text: String, _ marks: [[Int]]?) -> [String] {
            let shown = FindText.shown(FoundText(item: "a", role: "user", at: nil, text: text, marks: marks))
            XCTAssertEqual(String(shown.characters), text)
            return shown.runs.filter { $0.inlinePresentationIntent == .stronglyEmphasized }.map { String(shown[$0.range].characters) }
        }
        XCTAssertEqual(strong("🌙 月亮和 cache", [[3, 2], [7, 5]]), ["月亮", "cache"])
        XCTAssertEqual(strong("abc", [[2, 9], [-1, 2], [3, 1], [1], [0, 0], [Int.max, Int.max]]), [])
        XCTAssertEqual(strong("abc", nil), [])
        // Half of a moon is the moon.
        XCTAssertEqual(strong("🌙", [[1, 1]]), ["🌙"])
    }

    // MARK: Wire

    func testTheWire() throws {
        let json = #"{"type":"feed.found","id":"t","gen":"g","nonce":"n","hits":[{"item":"i","role":"user","at":1790000000000,"text":"a b","marks":[[0,1]]}],"next":"x"}"#
        let message = try XCTUnwrap(HostMessage.decode(json))
        XCTAssertEqual(message.hits, [FoundText(item: "i", role: "user", at: 1_790_000_000_000, text: "a b", marks: [[0, 1]])])
        XCTAssertEqual(message.next, "x")
        let sent = try XCTUnwrap(PhoneMessage(type: "feed.detail", item: "i", after: "x", page: true).encoded())
        XCTAssertTrue(sent.contains(#""page":true"#) && sent.contains(#""after":"x""#), sent)
        XCTAssertFalse(try XCTUnwrap(PhoneMessage(type: "feed.detail").encoded()).contains("page"))
    }

    // MARK: A search

    func testNewestFirstUntilThereIsEnough() async throws {
        try start()
        find.query = "Die  "
        XCTAssertTrue(asked.isEmpty, "Not for every letter")
        try await until("asked") { asked.count == 1 }
        XCTAssertEqual(asked[0].query, "Die")
        XCTAssertNil(asked[0].after)
        XCTAssertFalse(find.isGoingBack)
        XCTAssertEqual(asked[0].gen, "g1")
        // Nothing yet, but there is older text: it goes on by itself.
        answer([], next: "n1")
        try await until("goes on") { asked.count == 2 }
        XCTAssertEqual(asked[1].after, "n1")
        XCTAssertEqual(find.phase, .searching)
        XCTAssertTrue(find.isGoingBack, "It says that it is still looking, not that there is nothing")
        answer((0..<12).map { "h\($0)" }, next: "n2")
        try await until("third") { asked.count == 3 }
        XCTAssertEqual(find.hits.count, 12, "What was found can be read while it goes on")
        answer((10..<22).map { "h\($0)" }, next: "n3")
        try await until("enough") { find.phase == .enough }
        XCTAssertEqual(find.hits.map(\.item), (0..<22).map { "h\($0)" })
        // Only the reader asks for more.
        XCTAssertEqual(asked.count, 3)
        find.reached(find.hits[2])
        XCTAssertEqual(find.phase, .enough)
        find.reached(find.hits[21])
        try await until("more") { asked.count == 4 }
        XCTAssertEqual(asked[3].after, "n3")
        answer(["last"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.count, 23)
        find.more()
        XCTAssertEqual(find.phase, .done)
    }

    func testNothingFound() async throws {
        try start()
        find.query = "nobody"
        find.now()
        try await until("asked") { asked.count == 1 }
        answer([])
        try await until("done") { find.phase == .done }
        XCTAssertTrue(find.hits.isEmpty)
        XCTAssertFalse(find.isLocal)
        find.query = ""
        XCTAssertEqual(find.phase, .resting)
    }

    /// Another word ends the search before it, and a late answer to the old one says nothing.
    func testAnotherWord() async throws {
        try start()
        find.query = "one"
        find.now()
        try await until("asked") { asked.count == 1 }
        let old = asked[0]
        find.query = "two"
        try await until("asked again") { asked.count == 2 }
        answer(["old"], to: old)
        try await Task.sleep(for: .milliseconds(30))
        XCTAssertTrue(find.hits.isEmpty)
        answer(["new"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.map(\.item), ["new"])
    }

    func testStopAndGoOn() async throws {
        try start()
        find.query = "Die"
        find.now()
        try await until("asked") { asked.count == 1 }
        answer(["a"], next: "n1")
        try await until("goes on") { asked.count == 2 }
        find.stop()
        XCTAssertEqual(find.phase, .stopped)
        // What was on its way is not lost, but nothing more is asked for.
        answer(["b"], next: "n2")
        try await until("nobody waits") { !chat.loading && find.hits.count == 2 }
        try await Task.sleep(for: .milliseconds(30))
        XCTAssertEqual(find.phase, .stopped)
        XCTAssertEqual(asked.count, 2)
        find.more()
        try await until("asked where it stopped") { asked.last?.after == "n2" && asked.last?.query == "Die" }
        answer(["c"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.map(\.item), ["a", "b", "c"])
        // Closing the panel ends it as well, and keeps what was found.
        find.query = "Other"
        find.now()
        try await until("asked") { asked.last?.query == "Other" }
        find.isOpen = false
        XCTAssertEqual(find.phase, .stopped)
        XCTAssertEqual(asked.last?.query, "", "The Mac need not hold its place")
        try await until("nobody waits") { !chat.loading }
    }

    /// The connection goes and comes back. It goes on where it was.
    func testTheMacIsAwayForAMoment() async throws {
        try start()
        find.query = "Die"
        find.now()
        try await until("asked") { asked.count == 1 }
        answer(["a"], next: "n1")
        try await until("goes on") { asked.count == 2 }
        rig.current.closed?(nil)
        try await until("away") { find.phase == .away }
        XCTAssertEqual(find.hits.map(\.item), ["a"])
        XCTAssertFalse(find.isLocal)
        rig.current.emit(HostMessage(type: "welcome", features: ["feed.find"]))
        rig.current.inbox([rig.card()])
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: [], turn: .idle))
        find.returned()
        try await until("asked where it was") { asked.last?.after == "n1" }
        answer(["b"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.map(\.item), ["a", "b"])
    }

    func testAnotherRecord() async throws {
        try start()
        find.query = "Die"
        find.now()
        try await until("asked") { asked.count == 1 }
        answer((0..<20).map { "h\($0)" }, next: "n1")
        try await until("enough") { find.phase == .enough }
        // The Mac does not know this place any more: once more from the newest.
        find.more()
        try await until("more") { asked.count == 2 }
        rig.current.emit(HostMessage(type: "error", nonce: asked[1].nonce, code: "gone"))
        try await until("again") { asked.count == 3 }
        XCTAssertNil(asked[2].after)
        // The list does not get shorter meanwhile, and what has come since stands above.
        answer(["new", "h0", "h1"], next: "m1")
        try await until("goes on") { asked.count == 4 }
        XCTAssertEqual(find.hits.map(\.item), ["new"] + (0..<20).map { "h\($0)" })
        answer((2..<19).map { "h\($0)" } + ["older"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.map(\.item), ["new"] + (0..<19).map { "h\($0)" } + ["older"])
        rig.current.snapshot(rig.id, items: [], gen: "g2")
        find.renewed()
        try await until("the new record") { asked.last?.gen == "g2" }
    }

    func testTheMacDoesNotAnswer() async throws {
        try start()
        find.query = "Die"
        find.now()
        try await until("asked") { asked.count == 1 }
        rig.clock.advance(12_000)
        // The clock of the connection may have found out as well that nobody is there.
        try await until("failed") { find.phase == .failed || find.phase == .away }
        find.more()
        XCTAssertEqual(find.phase, .searching)
    }

    /// An older Mac, and none at all: what is on the phone can be looked through.
    func testOnlyWhatIsOnThePhone() async throws {
        let items = [OutcomeTests.asked("1", "缓存多久？"), OutcomeTests.said("2", "缓存 30 秒"), OutcomeTests.run("3", "缓存"), OutcomeTests.said("4", "别的")]
        try start([], items: items)
        find.query = "缓存"
        try await until("done") { find.phase == .done }
        XCTAssertTrue(find.isLocal)
        XCTAssertEqual(find.hits.map(\.item), ["2", "1"])
        XCTAssertTrue(asked.isEmpty)

        try start(items: items)
        rig.current.closed?(nil)
        find.query = "缓存 秒"
        try await until("away") { find.phase == .away }
        XCTAssertTrue(find.isLocal)
        XCTAssertEqual(find.hits.map(\.item), ["2"])
    }

    // MARK: Around

    func testAroundAMessage() async throws {
        try start()
        let work = Task { try await chat.around("old") }
        try await until("asked") { !rig.current.sent("feed.around").isEmpty }
        let request = try XCTUnwrap(rig.current.sent("feed.around").last), before = chat.items
        XCTAssertEqual(request.item, "old")
        let items = [OutcomeTests.asked("q"), OutcomeTests.said("old"), OutcomeTests.asked("n")]
        rig.current.emit(HostMessage(type: "feed.around", id: rig.id, gen: "g1", items: items, nonce: request.nonce, item: "old"))
        let found = try await work.value
        XCTAssertEqual(found, items)
        XCTAssertEqual(chat.items, before, "The conversation stays as it is")
        let gone = Task { try await chat.around("nobody") }
        try await until("asked") { rig.current.sent("feed.around").count == 2 }
        rig.current.emit(HostMessage(type: "error", nonce: rig.current.sent("feed.around")[1].nonce, code: "gone"))
        do { _ = try await gone.value; XCTFail("Found") } catch { guard case LinkIssue.outdated = error else { return XCTFail("\(error)") } }
    }

    // MARK: The jump

    /// A tap leads to the words, also far above what is laid out and deep in a long message. A new message then leaves the place alone.
    func testAJumpToTheWords() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        let long = String(repeating: "一段很长的回复。\n\n", count: 160)
        let items = (0..<120).map { $0 == 20 ? OutcomeTests.said("a20", long + "断桥在这里。" + long) : OutcomeTests.said("a\($0)", "回复 \($0)") }
        rig.current.snapshot(rig.id, items: items)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertFalse(keeper.isReading)
        for (id, depth) in [("a7", 0.0), ("a20", FindText.depth(["断桥"], in: items[20].text ?? "")), ("a118", 0)] {
            memory.found = FoundPlace(item: id, depth: depth)
            for _ in 0..<150 where keeper.measured[id] == nil { try await Task.sleep(for: .milliseconds(20)) }
            try await Task.sleep(for: .milliseconds(600))
            XCTAssertNil(memory.found)
            let frame = try XCTUnwrap(keeper.measured[id], id), scroll = try XCTUnwrap(keeper.viewport)
            let words = frame.minY + frame.height * depth - scroll.contentOffset.y - scroll.adjustedContentInset.top
            XCTAssertGreaterThan(words, -10, id)
            XCTAssertLessThan(words, scroll.bounds.height - 40, id)
        }
    }
}

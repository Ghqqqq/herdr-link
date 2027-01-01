import SwiftUI
import XCTest
@testable import HerdrLink

/// What a second look at the reading side has found.
@MainActor final class ReadRepairTests: XCTestCase {
    private typealias Make = OutcomeTests
    /// A conversation does not hold its store.
    private var store: AppStore!

    private func start(_ features: [String] = [], items: [FeedItem] = [], more: Bool = false) throws -> (Rig, Conversation) {
        let rig = Rig()
        store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: features))
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id, items: items, more: more)
        return (rig, chat)
    }

    private func until(_ what: String, _ isTrue: () -> Bool, line: UInt = #line) async throws {
        for _ in 0..<300 where !isTrue() { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(isTrue(), what, line: line)
    }

    private func delta(_ rig: Rig, _ items: [FeedItem], _ turn: Turn = .working) {
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: UUID().uuidString, items: items, turn: turn))
    }

    /// `later`: so long after now on the clock of the Mac.
    private func at(_ rig: Rig, _ item: FeedItem, later: Int64 = 0) -> FeedItem {
        var item = item
        item.at = rig.clock.now.linkMilliseconds + later
        return item
    }

    // MARK: Files

    /// An older Mac cuts a long patch. What did not arrive is not another file.
    func testAnotherFileIsNeverShownUnderThisName() {
        let body = "--- a/src/A.swift\n+++ b/src/A.swift\n@@ -1 +1 @@\n-old\n+new\n"
        func diff(_ path: String) -> DiffRows? {
            let page = ShownPage(BodyPage(body: body, diff: true, truncated: true), number: 1, only: path)
            if case .diff(let diff) = page.content { return diff } else { return nil }
        }
        XCTAssertEqual(diff("~/work/src/A.swift")?.rows.count, 2)
        XCTAssertEqual(diff("~/work/src/B.swift")?.rows.count, 0)
        XCTAssertEqual(diff("~/work/src/B.swift")?.source, "")
        XCTAssertEqual(diff("~/work/src/B.swift")?.added, 0)
    }

    /// Both are changes of one file. Nobody knows whether they are the same change.
    func testAnotherChangeOfTheFileMakesNothingGood() {
        let steps = [Make.edit("1", "~/a.swift", 3, 1, .failed), Make.run("2"), Make.edit("3", "~/a.swift", 3, 1), Make.run("4")]
        XCTAssertEqual(FeedWords.failures(steps), "1 个失败")
        XCTAssertTrue(FeedWords.retried(steps).isEmpty)
        XCTAssertEqual(FeedWords.failures([Make.run("1", "make", .failed), Make.run("2", "make")]), "重试后都成功", "The same command is the same")
    }

    /// Delivered in the middle of the turn, but the record never names it. It stands between the changes and parts nothing.
    func testAMessageWithoutARecordDoesNotCutTheTurn() throws {
        let (rig, chat) = try start()
        rig.current.snapshot(rig.id, items: [at(rig, Make.asked("u"))])
        rig.clock.advance(1_000)
        delta(rig, [at(rig, Make.edit("a", "~/a.swift"))])
        rig.clock.advance(1_000)
        chat.draft = "也看看缓存"
        XCTAssertTrue(chat.send(.submit))
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        delta(rig, [at(rig, Make.edit("b", "~/b.swift"), later: 90_000), at(rig, Make.said("r"), later: 90_000)], .idle)
        XCTAssertEqual(chat.items.map(\.kind), [.user, .edit, .user, .edit, .assistant], "It stands where it was sent")
        XCTAssertEqual(TurnChanges(chat.items, through: "r", hasMore: false).files.map(\.path), ["~/a.swift", "~/b.swift"])
        let deck = FeedDeck(chat.items)
        XCTAssertEqual(deck.openTurn, TurnEnd(files: 2, isWhole: true))
        XCTAssertTrue(deck.turns.isEmpty)
        // The next one has a record. Then all of it is one end.
        delta(rig, [at(rig, Make.asked("u2"), later: 95_000)])
        XCTAssertEqual(FeedDeck(chat.items).turns, ["r": TurnEnd(files: 2, isWhole: true)])
    }

    /// `/usage` is in no record. It stays where it was sent, however the rows around it come back.
    func testACommandWithoutARecordKeepsItsPlace() throws {
        let (rig, chat) = try start(["commands"])
        func rows(_ names: ClosedRange<Int>, later: Int64 = 0) -> [FeedItem] { names.map { at(rig, Make.run("s\($0)"), later: later + Int64($0)) } }
        func place(_ note: String, line: UInt = #line) {
            let all = chat.items, commands = all.indices.filter { all[$0].isCommand }
            XCTAssertEqual(commands.map { all[$0].text }, ["/usage", "/status"], note, line: line)
            XCTAssertEqual(commands.last.map { $0 - (commands.first ?? 0) }, 1, note, line: line)
            let sent = commands.compactMap { all[$0].at }
            XCTAssertTrue(all[..<(commands.first ?? 0)].allSatisfy { $0.at.map { $0 < sent[0] } ?? true }, note, line: line)
            XCTAssertTrue(all[((commands.last ?? 0) + 1)...].allSatisfy { $0.at.map { $0 >= sent[1] } ?? true }, note, line: line)
        }
        let before = rows(1...40)
        rig.current.snapshot(rig.id, items: before)
        rig.clock.advance(1_000)
        for text in ["/usage", "/status"] {
            let item = OutgoingItem(id: rig.id, text: text, mode: .submit, madeAt: rig.clock.now.linkMilliseconds, agent: .codex, isCommand: true)
            store.enqueue(item)
            rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        }
        XCTAssertEqual(chat.items.suffix(2).map(\.text), ["/usage", "/status"])
        // The work goes on below them, also with a step that has no time.
        var untimed = Make.run("none")
        untimed.at = nil
        let after = rows(41...120, later: 1_000)
        delta(rig, [untimed])
        delta(rig, Array(after.prefix(30)))
        place("news")
        delta(rig, Array(after.dropFirst(30)))
        // Away and back: only the last rows were kept, and the commands come from what was sent.
        delta(rig, rows(121...320, later: 1_000))
        chat.close()
        XCTAssertEqual(chat.items.count, 200)
        chat.open()
        place("back")
        // A new look at the Mac, with rows from before and after.
        rig.current.snapshot(rig.id, items: before.suffix(5) + [untimed] + after)
        place("snapshot")
        // The next start of the app.
        store = try rig.online()
        let next = store.conversation(rig.id)
        next.open()
        rig.current.snapshot(rig.id, items: before.suffix(5) + after + [untimed])
        XCTAssertEqual(next.items.filter(\.isCommand).count, 2)
        XCTAssertFalse(next.items.suffix(20).contains(where: \.isCommand), "They are not at the end")
    }

    /// The same without a record, but the assistant was at rest: this one does begin a turn, also when it is over.
    func testAMessageFromRestBeginsATurn() throws {
        let (rig, chat) = try start()
        rig.current.snapshot(rig.id, items: [at(rig, Make.asked("u")), at(rig, Make.edit("a", "~/a.swift")), at(rig, Make.said("r"))])
        rig.clock.advance(1_000)
        chat.draft = "也看看缓存"
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(FeedDeck(chat.items).turns, ["r": TurnEnd(files: 1, isWhole: true)])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        delta(rig, [at(rig, Make.edit("b", "~/b.swift"), later: 90_000), at(rig, Make.said("r2"), later: 90_000)], .idle)
        XCTAssertEqual(chat.items.map(\.kind), [.user, .edit, .assistant, .user, .edit, .assistant])
        XCTAssertEqual(FeedDeck(chat.items).turns, ["r": TurnEnd(files: 1, isWhole: true)])
        XCTAssertEqual(FeedDeck(chat.items).openTurn, TurnEnd(files: 1, isWhole: true))
        XCTAssertEqual(TurnChanges(chat.items, through: "r2", hasMore: false).files.map(\.path), ["~/b.swift"])
    }

    // MARK: Finding

    private func found(_ rig: Rig, _ ids: [String], next: String? = nil) {
        guard let request = rig.current.sent("feed.find").last else { return XCTFail("Nobody has asked") }
        var message = HostMessage(type: "feed.found", id: rig.id, gen: request.gen, nonce: request.nonce)
        message.hits = ids.map { FoundText(item: $0, role: "assistant", at: 1, text: $0, marks: []) }
        message.next = next
        rig.current.emit(message)
    }

    /// The hits of other words are gone at once, and a stop and going on do not bring them back.
    func testHitsOfOtherWordsAreGone() async throws {
        let (rig, chat) = try start(["feed.find"]), find = ChatFind()
        find.chat = chat
        find.isOpen = true
        find.query = "eins"
        find.now()
        try await until("asked") { rig.current.sent("feed.find").count == 1 }
        found(rig, ["old"])
        try await until("done") { find.phase == .done }
        XCTAssertEqual(find.hits.map(\.item), ["old"])
        find.query = "eins "
        XCTAssertEqual(find.hits.map(\.item), ["old"], "A blank asks for nothing else")
        find.query = "zwei"
        XCTAssertTrue(find.hits.isEmpty, "Nobody can touch them any more")
        try await until("asked again") { rig.current.sent("feed.find").last?.query == "zwei" }
        found(rig, [], next: "n1")
        try await until("goes on") { rig.current.sent("feed.find").last?.after == "n1" }
        find.stop()
        found(rig, [], next: "n2")
        try await until("nobody waits") { !chat.loading }
        try await Task.sleep(for: .milliseconds(30))
        find.more()
        try await until("goes on again") { rig.current.sent("feed.find").last?.after == "n2" }
        found(rig, [])
        try await until("done") { find.phase == .done }
        XCTAssertTrue(find.hits.isEmpty)
    }

    /// More on the phone than one list has: it goes on from there, and only then that is all.
    func testManyHitsOnThePhone() async throws {
        let (_, chat) = try start(items: (0..<450).map { Make.said("a\($0)", "缓存 \($0)") }), find = ChatFind()
        find.chat = chat
        find.isOpen = true
        find.query = "缓存"
        find.now()
        try await until("some") { !find.hits.isEmpty && find.phase != .searching }
        XCTAssertEqual(find.hits.first?.item, "a449")
        XCTAssertTrue(find.hits.count == 450 || find.phase != .done, "\(find.hits.count) of 450 are not all")
        for _ in 0..<4 where find.phase != .done {
            find.more()
            try await until("more") { find.phase != .searching }
        }
        XCTAssertEqual(find.hits.map(\.item), (0..<450).reversed().map { "a\($0)" })
        XCTAssertEqual(find.phase, .done)
    }

    // MARK: Rows

    /// Whatever comes in which order, with lines that somebody has opened: the changed tail is like the whole record.
    func testKeptLinesAgreeWithTheWholeRecord() {
        var seed: UInt64 = 0xBEEF
        func pick(_ bound: Int) -> Int {
            seed = seed &* 6_364_136_223_846_793_005 &+ 1
            return Int((seed >> 32) % UInt64(bound))
        }
        func item(_ id: String) -> FeedItem {
            switch pick(16) {
            case 0: return Make.said(id, pick(3) == 0 ? "" : "x")
            case 1: return Make.asked(id)
            case 2...8: return Make.run(id, "c\(pick(4))")
            default: return Make.edit(id, "file\(pick(3))")
            }
        }
        for round in 0..<400 {
            var items = (0..<pick(12)).map { item("\(round)-\($0)") }
            let kept = Set((0..<3).map { _ in "\(round)-\(pick(24))" })
            var deck = FeedDeck(items, kept: kept)
            for step in 0..<20 {
                var first = items.count
                switch pick(5) {
                case 0 where !items.isEmpty:
                    // One of the last is another one now, or only its state is.
                    first = max(0, items.count - 1 - pick(9))
                    if pick(2) == 0 { items[first].state = .running } else { items[first] = item(items[first].id) }
                case 1 where items.count > 4:
                    first = items.count - 1 - pick(4)
                    items.removeSubrange(first...)
                default: items += (0...pick(3)).map { item("\(round)-\(12 + step * 4 + $0)") }
                }
                deck.replaceTail(from: first, with: items) {}
                guard deck == FeedDeck(items, kept: kept) else { return XCTFail("Different in round \(round), step \(step), kept \(kept)") }
            }
        }
    }

    /// The report's own case: five older steps before one that is open, and the last of the five ends.
    func testAnOpenStepStaysWhenOlderOnesAreBeforeIt() {
        var items = [Make.run("1"), Make.edit("2", "a"), Make.run("3"), Make.edit("4", "b"), Make.run("5", nil, .running), Make.edit("x", "c")]
        var deck = FeedDeck(items, kept: ["x"])
        XCTAssertEqual(deck.rows.count, 6)
        items[4].state = .ok
        deck.replaceTail(from: 4, with: items) {}
        XCTAssertEqual(deck.rows.count, 6)
        XCTAssertEqual(deck, FeedDeck(items, kept: ["x"]))
    }

    /// A long run with an open line is known to stay as it is. One more step does not go through all of it.
    func testOneMoreStepBesideAnOpenLineIsCheap() {
        func seconds(_ count: Int) -> TimeInterval {
            var items = (0..<count).map { $0 % 2 == 0 ? Make.run("s\($0)") : Make.edit("s\($0)", "f") }, deck = FeedDeck(items, kept: ["s1"])
            return (0..<7).map { round in
                let start = Date()
                for step in 0..<100 {
                    let n = count + round * 100 + step
                    items.append(n % 2 == 0 ? Make.run("s\(n)") : Make.edit("s\(n)", "f"))
                    deck.replaceTail(from: items.count - 1, with: items) {}
                }
                return Date().timeIntervalSince(start)
            }.min() ?? 0
        }
        let few = seconds(1_000), many = seconds(32_000)
        print("READ one more step", few, many)
        XCTAssertLessThan(many, max(0.0005, few) * 8)
    }

    /// One command that is open, and a second one comes: its output stays. The same for a change.
    func testWhatIsOpenAloneStaysOpenInAGroup() {
        let memory = FeedMemory(), run = Make.run("a", more: true), edit = Make.edit("e", "a.swift")
        memory.toggle("group-a", steps: [run])
        XCTAssertTrue(memory.isOpen("group-a"))
        XCTAssertTrue(memory.isOpen("step-a"))
        memory.toggle("e", steps: [edit])
        XCTAssertTrue(memory.isOpen("e"))
        XCTAssertTrue(memory.isOpen("step-e"))
        // Closed alone it is closed in a group as well.
        memory.toggle("group-a", steps: [run])
        XCTAssertFalse(memory.isOpen("group-a"))
        XCTAssertFalse(memory.isOpen("step-a"))
        // The second of two changes was open. A third one makes one line of them, and that is open because of it.
        let two = [Make.edit("x", "x.swift", more: true), Make.edit("y", "y.swift", more: true)]
        memory.toggle("y", steps: [two[1]])
        XCTAssertTrue(memory.isOpen("step-y"))
        memory.toggle("y", steps: two + [Make.edit("z", "z.swift", more: true)])
        XCTAssertFalse(memory.isOpen("y"))
        // A group opens with its steps closed.
        memory.toggle("group-b", steps: [Make.run("b"), Make.run("c")])
        XCTAssertFalse(memory.isOpen("step-b"))
    }

    // MARK: My last sentence

    /// What waits for the end of the turn is not what this turn is about.
    func testAWaitingMessageIsNotTheLastSentence() async throws {
        let (rig, chat) = try start(["send.next"], items: (0..<60).map { Make.run("t\($0)") }, more: true)
        delta(rig, [])
        chat.draft = "然后写说明"
        XCTAssertTrue(chat.sendLater())
        XCTAssertEqual(chat.items.last?.waits, true)
        XCTAssertFalse(chat.hasUser)
        XCTAssertNil(FeedDeck(chat.items).lastAsk)
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.before" else { return }
            socket?.emit(.init(type: "feed.page", id: request.id, gen: request.gen, items: [Make.asked("ask")], hasMore: false, nonce: request.nonce))
        }
        let place = await chat.findQuestion()
        XCTAssertEqual(place, .found)
        XCTAssertEqual(rig.current.sent("feed.before").count, 1)
        let deck = FeedDeck(chat.items)
        XCTAssertEqual(deck.lastAsk.map { deck.rows[$0].id }, "ask")
    }

    /// Alone and with nothing older there is no last sentence.
    func testOnlyAWaitingMessage() throws {
        let (rig, chat) = try start(["send.next"], items: [Make.run("t")])
        delta(rig, [])
        chat.draft = "然后写说明"
        XCTAssertTrue(chat.sendLater())
        XCTAssertFalse(chat.canJumpToQuestion)
    }

    // MARK: Pages

    /// The rest of a long line, on a page that has a second file: the line goes on, not the heading.
    func testTheRestOfALineBesideASecondFile() {
        let body = "rest\n-old\n--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-x\n+y\n"
        let page = ShownPage(BodyPage(body: body, diff: true, from: .init(file: "a.js", old: 7, new: 7, line: 9), cut: true), number: 2, goingOn: "+")
        guard case .diff(let diff) = page.content else { return XCTFail("No diff") }
        XCTAssertEqual(diff.rows.map(\.kind), [.file, .added, .deleted, .file, .deleted, .added])
        XCTAssertEqual(diff.rows.map(\.isMore), [false, true, false, false, false, false])
        XCTAssertEqual(diff.rows.map(\.number), [nil, nil, 7, nil, 1, 1])
        XCTAssertEqual(diff.source, body)
    }

    // MARK: The jump

    /// Hundreds of short lines and then a dense one. A part of the letters is not the same part of the height.
    /// A second message holds only what stands before the word, so its height is the true place of it.
    func testAJumpIntoAnUnevenMessage() async throws {
        let short = (1...300).map { "\($0)" }, dense = String(repeating: "这一段很长，没有换行。", count: 600)
        for kind in [FeedItem.Kind.user, .assistant] {
            let gap = kind == .user ? "\n" : "\n\n", before = short.joined(separator: gap)
            let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
            pane.isShown = true
            app.router.open(rig.id)
            let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
            let long = FeedItem(id: "long", kind: kind, text: before + gap + "钥匙在这里" + gap + dense), part = FeedItem(id: "part", kind: kind, text: before)
            rig.current.snapshot(rig.id, items: [part, long] + (0..<6).map { Make.said("a\($0)", "回复 \($0)") })
            let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
            defer { window.isHidden = true }
            if kind == .user { memory.toggle("ask-part") }
            try await until("laid out") { keeper.height(of: "part") > 2_000 && keeper.height(of: "long") > 0 }
            memory.found = FoundPlace(item: "long", depth: FindText.depth(["钥匙"], in: long.text ?? ""), words: ["钥匙"])
            try await Task.sleep(for: .milliseconds(1_400))
            let frame = try XCTUnwrap(keeper.measured["long"]), scroll = try XCTUnwrap(keeper.viewport)
            // The bubble of a message by the user has some room of its own, and a key below the words.
            let place = frame.minY + keeper.height(of: "part") - (kind == .user ? 52 : 0) - scroll.contentOffset.y - scroll.adjustedContentInset.top
            XCTAssertGreaterThan(place, 0, "\(kind)")
            XCTAssertLessThan(place, scroll.bounds.height - 80, "\(kind)")
        }
    }

    /// What is seen comes first, then an address behind a link, then what is left out here.
    func testTheWordsInAText() {
        let link = MarkdownPages.page("Siehe [配置](https://example.com/cache-keys) und 钥匙").blocks
        guard case .paragraph(let text)? = link.first?.kind else { return XCTFail("No text") }
        XCTAssertEqual(FoundWords.place(["钥匙"], in: text), .init(letter: 13))
        XCTAssertEqual(FoundWords.place(["CACHE-KEYS"], in: text), .init(letter: 6, isBehind: true))
        XCTAssertEqual(FoundWords.place(["cache-keys", "钥匙"], in: text), .init(letter: 13))
        XCTAssertNil(FoundWords.place(["nobody"], in: text))
        XCTAssertEqual(FoundWords.place(["nobody"], in: text, of: "somebody and nobody"), .init(isBehind: true))
        XCTAssertNil(FoundWords.place([], in: text, of: "x"))
        // Twenty lines of one letter are as high as each other, and code moves sideways.
        let lines = (0..<20).map { _ in "x" }.joined(separator: "\n")
        XCTAssertEqual(FoundWords.point(of: 20, in: lines, .body, size: CGSize(width: 300, height: 540), breaks: true).y, 270, accuracy: 8)
        XCTAssertGreaterThan(FoundWords.point(of: 90, in: String(repeating: "x", count: 100), .code, size: CGSize(width: 800, height: 20), breaks: false).x, 500)
    }

    func testWordsThatAreLeftOut() {
        func hidden(_ text: String) -> Reading? { FoundWords.hidden(["钥匙"], in: MarkdownPages.page(text), of: text) }
        let code = "```swift\n" + (1...60).map { $0 == 50 ? "let 钥匙 = 1" : "let x\($0) = 1" }.joined(separator: "\n") + "\n```\n"
        let table = "| a | b |\n|---|---|\n" + (1...200).map { "| \($0) | \($0 == 190 ? "钥匙" : "x") |\n" }.joined()
        let long = (1...700).map { "\($0)" }.joined(separator: "\n\n") + "\n\n钥匙"
        XCTAssertEqual(hidden(code)?.title, "代码")
        XCTAssertEqual(hidden(code)?.words, ["钥匙"])
        XCTAssertEqual(hidden("> " + code.replacingOccurrences(of: "\n", with: "\n> "))?.title, "代码")
        XCTAssertEqual(hidden(table)?.title, "表格")
        XCTAssertEqual(hidden(long)?.kind, .words(long))
        XCTAssertNil(hidden(code + "\nUnd die 钥匙"), "It can be seen below")
        XCTAssertNil(hidden("[x](https://example.com/钥匙)"))
        XCTAssertNil(hidden("nobody"))
    }

    private func views<View: UIView>(_ kind: View.Type, below view: UIView?) -> [View] {
        (view?.subviews ?? []).flatMap { ($0 as? View).map { [$0] } ?? views(kind, below: $0) }
    }

    /// A search result opens near the top. After scrolling far past it, wrapping keeps the line at the top.
    func testChangingWrapKeepsTheVisibleRow() async throws {
        let rows = (1...260).map { "Row \($0) " + String(repeating: "wide ", count: 20) }
        let markdown = "| Key | Value |\n|---|---|\n" + rows.map { "| \($0) | ok |" }.joined(separator: "\n")
        guard case .table(let table) = MarkdownPages.blocks(markdown)[0].kind else { return XCTFail("No table") }
        for style in [TextReader.Style.table(table), .code("swift"), .output, .code("diff")] {
            let source = style == .table(table) ? table.full.text : rows.joined(separator: "\n")
            func reader(_ wraps: Bool) -> TextReader {
                TextReader(source: source, style: style, wraps: wraps, quote: { _ in }, words: ["Row 12 "])
            }
            let window = try feedWindow(EmptyView())
            defer { window.isHidden = true }
            let host = UIHostingController(rootView: reader(false))
            window.rootViewController = host
            try await until("shown") {
                guard let view = self.views(TextReader.ReaderView.self, below: window).first else { return false }
                return view.text.bounds.height > 0 && view.target == nil
            }
            let view = try XCTUnwrap(views(TextReader.ReaderView.self, below: window).first)
            let text = view.text
            func position() throws -> CGRect {
                let range = (text.text as NSString).range(of: "Row 180 ")
                let offset = try XCTUnwrap(range.location == NSNotFound ? nil : range.location)
                let start = try XCTUnwrap(text.position(from: text.beginningOfDocument, offset: offset))
                return text.caretRect(for: start)
            }
            UIView.performWithoutAnimation { text.scrollRangeToVisible((text.text as NSString).range(of: "Row 180 ")) }
            text.layoutIfNeeded()
            text.contentOffset.y = try position().minY + 2
            XCTAssertGreaterThan(text.contentOffset.y, text.bounds.height)
            for wraps in [true, false] {
                host.rootView = reader(wraps)
                try await until("wrap changed") { view.wraps == wraps }
                window.layoutIfNeeded()
                try await Task.sleep(for: .milliseconds(100))
                if case .table = style { XCTAssertEqual(text.text.contains("Key：Row 180 "), wraps) }
                let line = try position()
                XCTAssertLessThan(abs(line.minY - text.contentOffset.y), line.height, "Row 180 stays at the top")
            }
        }
    }

    /// A long message from before what is on the phone: there as well the words are on the screen.
    func testALongMessageFromBefore() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), chat = app.store.conversation(rig.id), memory = FeedMemory()
        rig.current.emit(HostMessage(type: "welcome", features: ["feed.find"]))
        chat.open()
        rig.current.snapshot(rig.id, items: [Make.said("a")])
        memory.find.query = "钥匙"
        let long = (1...200).map { "\($0)" }.joined(separator: "\n\n") + "\n\n钥匙在这里\n\n" + String(repeating: "这一段很长，没有换行。", count: 300)
        let hit = FoundText(item: "old", role: "assistant", at: nil, text: "钥匙", marks: nil)
        let window = try feedWindow(AroundPanel(hit: hit, chat: chat, memory: memory).environment(app).environment(app.pane(.session)))
        defer { window.isHidden = true }
        try await until("asked") { rig.current.sent("feed.around").last != nil }
        let request = try XCTUnwrap(rig.current.sent("feed.around").last)
        rig.current.emit(HostMessage(type: "feed.around", id: rig.id, gen: "g1", items: [Make.asked("q"), Make.said("old", long), Make.asked("n")], nonce: request.nonce, item: "old"))
        func words() -> CGRect? { views(FeedProbe.ProbeView.self, below: window).first { $0.isBehind == false }.map { $0.convert($0.bounds, to: window) } }
        try await until("on the screen") { words().map { $0.minY > 40 && $0.maxY < window.bounds.height - 40 } == true }
        XCTAssertNil(memory.reading)
    }

    /// A long line of code moves to the words. Code that is not all here opens where they are.
    func testAJumpIntoCode() async throws {
        let wide = "```\n" + String(repeating: "x", count: 150) + "钥匙\n```", code = "```\n" + (1...400).map { $0 == 300 ? String(repeating: " ", count: 150) + "钥匙" : "line \($0)" }.joined(separator: "\n") + "\n```"
        for text in [wide, code] {
            let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
            pane.isShown = true
            app.router.open(rig.id)
            let chat = app.store.conversation(rig.id), memory = FeedMemory()
            rig.current.snapshot(rig.id, items: [Make.said("code", text)] + (0..<6).map { Make.said("a\($0)", "回复 \($0)") })
            let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
            defer { window.isHidden = true }
            try await until("laid out") { memory.keeper.height(of: "code") > 0 }
            memory.found = FoundPlace(item: "code", depth: 0, words: ["钥匙"])
            if text == wide {
                try await until("moves sideways") { self.views(UIScrollView.self, below: memory.keeper.viewport).contains { $0.contentOffset.x > 400 } }
                XCTAssertNil(memory.reading)
            } else {
                // However somebody has left it: here the lines do not break.
                let key = "readerWraps.code", wraps = UserDefaults.standard.object(forKey: key)
                UserDefaults.standard.removeObject(forKey: key)
                defer { UserDefaults.standard.set(wraps, forKey: key) }
                try await until("opens") { memory.reading?.words == ["钥匙"] }
                window.rootViewController = UIHostingController(rootView: ReaderPanel(reading: try XCTUnwrap(memory.reading), chat: chat) { _ in }.environment(app))
                try await until("shown") { !self.views(TextReader.ReaderView.self, below: window).isEmpty }
                try await Task.sleep(for: .milliseconds(300))
                let reader = try XCTUnwrap(views(TextReader.ReaderView.self, below: window).first), words = reader.text
                let range = (words.text as NSString).range(of: "钥匙")
                let start = try XCTUnwrap(words.position(from: words.beginningOfDocument, offset: range.location)), end = try XCTUnwrap(words.position(from: start, offset: 2))
                let place = words.convert(words.firstRect(for: try XCTUnwrap(words.textRange(from: start, to: end))), to: window)
                XCTAssertTrue(window.bounds.contains(place), "\(place) is not in \(window.bounds)")
            }
        }
    }
}

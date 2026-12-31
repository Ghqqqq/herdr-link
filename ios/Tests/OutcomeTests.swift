import SwiftUI
import XCTest
@testable import HerdrLink

/// How a long turn ended: one line, then what went wrong and the last steps.
final class OutcomeTests: XCTestCase {
    static func run(_ id: String, _ sub: String? = nil, _ state: FeedItem.State = .ok, more: Bool? = nil) -> FeedItem {
        FeedItem(id: id, kind: .tool, state: state, label: "运行 swift", sub: sub ?? "swift test --filter \(id)", tool: .run, more: more)
    }

    static func edit(_ id: String, _ path: String, _ add: Int = 1, _ del: Int = 0, _ state: FeedItem.State? = .ok,
                     op: FeedItem.File.Operation = .update, more: Bool? = true) -> FeedItem {
        FeedItem(id: id, kind: .edit, state: state, label: "x", files: [.init(path: path, add: add, del: del, op: op)], more: more)
    }

    static func said(_ id: String, _ text: String = "好了") -> FeedItem { FeedItem(id: id, kind: .assistant, text: text) }
    static func asked(_ id: String, _ text: String = "再看看") -> FeedItem { FeedItem(id: id, kind: .user, text: text) }

    /// A command, a change, a command, …
    static func mixed(_ count: Int, files: Int = 4) -> [FeedItem] {
        (0..<count).map { $0 % 2 == 0 ? run("s\($0)") : edit("s\($0)", "~/work/File\($0 / 2 % files).swift") }
    }

    func testAlternatingCommandsAndChangesFoldLikeCommands() {
        XCTAssertEqual(FeedRow.build((0..<60).map { Self.run("c\($0)") } + [Self.said("r")]).count, 2)
        XCTAssertEqual(FeedRow.build(Self.mixed(60) + [Self.said("r")]).count, 2)
    }

    // MARK: Rows

    /// A few lines stay as they are. The fifth folds them, and the row is as high as the four before it.
    func testFewLinesStayLines() {
        let steps = [Self.run("a"), Self.edit("b", "one"), Self.edit("c", "two"), Self.run("d"), Self.edit("e", "three"), Self.run("f")]
        XCTAssertEqual(FeedRow.build(Array(steps.prefix(4))).map(\.id), ["group-a", "b", "c", "group-d"])
        let folded = FeedRow.build(Array(steps.prefix(5)))
        // The first row keeps its place.
        XCTAssertEqual(folded.map(\.id), ["group-a"])
        XCTAssertEqual(folded[0].items.map(\.id), ["a", "b", "c", "d", "e"])
        // The third change in a row takes one line again, so there are fewer lines and nothing is folded.
        XCTAssertEqual(FeedRow.build([Self.edit("1", "a"), Self.edit("2", "b"), Self.run("3"), Self.edit("4", "a"), Self.edit("5", "b")]).count, 1)
        XCTAssertEqual(FeedRow.build([Self.run("0"), Self.edit("1", "a"), Self.edit("2", "b"), Self.edit("3", "c"), Self.run("4")]).map(\.id), ["group-0", "1", "group-4"])
        // Words between them are no neighbours.
        XCTAssertEqual(FeedRow.build([Self.run("a"), Self.edit("b", "x"), Self.said("t"), Self.run("c"), Self.edit("d", "x"), Self.run("e")]).count, 6)
        XCTAssertEqual(FeedRow.build([Self.edit("b", "x"), Self.run("c"), Self.edit("d", "x"), Self.run("e"), Self.edit("f", "x")]).map(\.id), ["b"])
    }

    /// Only while nothing was said after it the newest steps stay in sight.
    func testTheNewestStepsStayUntilSomethingIsSaid() {
        func isLast(_ items: [FeedItem]) -> Bool? {
            for row in FeedRow.build(items) { if case .work(let work) = row { return work.isLast } }
            return nil
        }
        let steps = Self.mixed(8)
        XCTAssertEqual(isLast(steps), true)
        XCTAssertEqual(isLast(steps + [Self.said("r")]), false)
        XCTAssertEqual(isLast(steps + [Self.asked("u")]), false)
        var waiting = Self.asked("local")
        waiting.nonce = "n"
        waiting.delivery = .queued
        XCTAssertEqual(isLast(steps + [waiting]), true, "A message that waits on the phone says nothing about the work")
        XCTAssertEqual(isLast(steps + [waiting, Self.said("r")]), false)
    }

    /// Every step of a long turn, one after the other, like the whole record.
    func testTheChangedTailAgreesWithTheWholeRecord() {
        var seed: UInt64 = 0xFEED
        func pick(_ bound: Int) -> Int {
            seed = seed &* 6_364_136_223_846_793_005 &+ 1
            return Int((seed >> 32) % UInt64(bound))
        }
        func item(_ id: String) -> FeedItem {
            var row: FeedItem
            switch pick(24) {
            case 0: row = Self.said(id, pick(3) == 0 ? "" : "x")
            case 1: row = Self.asked(id)
            case 2:
                row = Self.asked(id)
                row.nonce = id
                row.delivery = .queued
            case 3: row = FeedItem(id: id, kind: .worker, worker: .init(id: "w", name: "w", event: pick(2) == 0 ? .started : .finished))
            case 4...13: row = Self.run(id, "c\(pick(4))", pick(4) == 0 ? .failed : .ok)
            default: row = Self.edit(id, "file\(pick(3))", 1, 0, pick(5) == 0 ? .failed : .ok)
            }
            row.at = pick(3) == 0 ? nil : Int64(pick(500)) * 60_000
            return row
        }
        var items: [FeedItem] = [], deck = FeedDeck(), folded = 0
        for step in 0..<6_000 {
            var first = items.count
            switch pick(8) {
            case 0 where !items.isEmpty:
                first = max(0, items.count - 1 - pick(12))
                items[first] = item(items[first].id)
            case 1 where items.count > 30:
                first = items.count - 1 - pick(20)
                items.removeSubrange(first...)
            case 2:
                first = max(0, items.count - pick(3))
                items.insert(item("i\(step)"), at: first)
            default: items.append(item("i\(step)"))
            }
            if items.count > 90 { items.removeAll(); first = 0 }
            deck.replaceTail(from: first, with: items) {}
            let whole = FeedDeck(items)
            guard deck == whole else { return XCTFail("Different at step \(step)") }
            for row in deck.rows { if case .work = row { folded += 1 } }
        }
        XCTAssertGreaterThan(folded, 1_000)
    }

    func testOneMoreStepIsCheap() {
        var items = (0..<5_000).map { $0 % 2 == 0 ? Self.run("s\($0)") : Self.edit("s\($0)", "f\($0 % 9)") }
        var deck = FeedDeck(items), visits = 0
        for step in 0..<40 {
            items.append(step % 2 == 0 ? Self.run("n\(step)") : Self.edit("n\(step)", "x"))
            deck.replaceTail(from: items.count - 1, with: items) { visits += 1 }
        }
        XCTAssertEqual(visits, 40)
        XCTAssertEqual(deck, FeedDeck(items))

        // The newest step begins and ends. The others are not even copied for it.
        func seconds(_ count: Int, _ item: (Int) -> FeedItem) -> TimeInterval {
            var items = (0..<count).map(item), deck = FeedDeck(items)
            return (0..<7).map { _ in
                let start = Date()
                for _ in 0..<100 {
                    items[count - 1].state = items[count - 1].state == .ok ? .running : .ok
                    deck.replaceTail(from: count - 1, with: items) {}
                }
                return Date().timeIntervalSince(start)
            }.min() ?? 0
        }
        for item in [{ Self.run("s\($0)") }, { $0 % 2 == 0 ? Self.run("s\($0)") : Self.edit("s\($0)", "x") }] {
            let few = seconds(1_000, item), many = seconds(32_000, item)
            print("FEED newest step", few, many)
            XCTAssertLessThan(many, max(0.0005, few) * 8)
        }
    }

    // MARK: Words

    func testTheLineSaysHowItEnded() {
        var steps = Self.mixed(60)
        XCTAssertEqual(FeedWords.work(steps), "60 步，改了 4 个文件")
        XCTAssertNil(FeedWords.failures(steps))
        // An early failure, and the same command again with success.
        steps[2] = Self.run("s2", "swift test", .failed)
        XCTAssertEqual(FeedWords.failures(steps), "1 个失败")
        steps[40] = Self.run("s40", "swift test")
        XCTAssertEqual(FeedWords.failures(steps), "重试后都成功")
        XCTAssertEqual(FeedWords.retried(steps), ["s2"])
        steps[50] = Self.run("s50", "swift build", .failed)
        XCTAssertEqual(FeedWords.failures(steps), "1 个失败")
        // One that was not made does not count as a file.
        steps[1] = Self.edit("s1", "~/work/Other.swift", 1, 0, .failed)
        XCTAssertEqual(FeedWords.work(steps), "60 步，改了 4 个文件")
        XCTAssertEqual(FeedWords.failures(steps), "2 个失败")
        steps[51] = Self.edit("s51", "~/work/Other.swift")
        XCTAssertEqual(FeedWords.work(steps), "60 步，改了 5 个文件")
        // The file is the same. Nobody knows whether the change is, so its failure stays in the count.
        XCTAssertEqual(FeedWords.failures(steps), "2 个失败")
        XCTAssertEqual(FeedWords.work([Self.run("a"), Self.edit("b", "x", 1, 0, .failed)]), "2 步")
    }

    /// Two long commands can begin alike and be cut in the same place.
    func testCutCommandsAreNotTheSame() {
        let long = String(repeating: "x", count: 200)
        XCTAssertEqual(FeedWords.failures([Self.run("a", long, .failed), Self.run("b", long)]), "1 个失败")
        XCTAssertEqual(FeedWords.failures([Self.run("a", "make", .failed), Self.run("b", "make")]), "重试后都成功")
        XCTAssertEqual(FeedWords.failures([Self.run("b", "make"), Self.run("a", "make", .failed)]), "1 个失败", "Worked before, not now")
    }

    // MARK: An open group

    func testAnOpenGroupShowsFailuresAndTheLastSteps() {
        var steps = Self.mixed(60)
        steps[4] = Self.run("s4", "swift build", .failed)
        steps[58] = Self.run("s58", "swift test", .failed)
        let window = StepWindow(steps, from: StepWindow.start(steps))
        XCTAssertEqual(window.failures.map(\.id), ["s4"])
        XCTAssertEqual(window.earlier, 57)
        XCTAssertEqual(window.shown.map(\.id), ["s57", "s58", "s59"])
        // The key opens the full order.
        let all = StepWindow(steps, from: StepWindow.start(steps, before: "s57"))
        XCTAssertEqual(all.earlier, 0)
        XCTAssertTrue(all.failures.isEmpty)
        XCTAssertEqual(all.shown.map(\.id), steps.map(\.id))
    }

    /// More steps come below. What is open stays where it is.
    func testAnOpenGroupStandsStillWhileItGrows() {
        let steps = Self.mixed(30), start = StepWindow.start(Array(steps.prefix(12)))
        XCTAssertEqual(start, "s9")
        let window = StepWindow(steps, from: start)
        XCTAssertEqual(window.earlier, 9)
        XCTAssertEqual(window.shown.first?.id, "s9")
        // A small group shows everything, also later.
        XCTAssertEqual(StepWindow.start(Array(steps.prefix(6))), "s0")
        XCTAssertEqual(StepWindow(steps, from: "s0").shown.count, 30)
        // Another record: the group begins again.
        XCTAssertEqual(StepWindow(steps, from: "gone").shown.count, 3)
        XCTAssertEqual(StepWindow([], from: nil).shown.count, 0)
    }

    func testAThousandStepsComeInParts() {
        var steps = Self.mixed(1_000)
        for index in stride(from: 0, to: 400, by: 20) { steps[index].state = .failed }
        var start = StepWindow.start(steps), window = StepWindow(steps, from: start)
        XCTAssertEqual(window.failures.map(\.id), ["s300", "s320", "s340", "s360", "s380"])
        start = StepWindow.start(steps, before: start)
        window = StepWindow(steps, from: start)
        XCTAssertEqual(window.shown.count, 63)
        XCTAssertEqual(window.earlier, 937)
        for _ in 0..<20 { start = StepWindow.start(steps, before: start) }
        XCTAssertEqual(StepWindow(steps, from: start).earlier, 0)
    }

    // MARK: Files of a turn

    func testFilesOfATurn() {
        let items = [Self.asked("u0"), Self.edit("old", "~/work/Old.swift"), Self.said("r0"), Self.asked("u1"),
                     Self.edit("1", "/Users/anna/work/a/index.ts", 3, 1), Self.run("t"), Self.edit("2", "~/work/b/index.ts", 5, 0, op: .create),
                     Self.edit("3", "~/work/a/index.ts", 2, 2), Self.edit("4", "~/work/c.swift", 9, 9, .failed), Self.edit("5", "~/work/c.swift", 9, 9, .cancelled),
                     Self.edit("6", "~/work/d.swift", 9, 9, .running), Self.edit("7", "~/work/e.swift", 0, 4, op: .delete), Self.said("r1"),
                     Self.asked("u2"), Self.edit("next", "~/work/New.swift")]
        let changes = TurnChanges(items, through: "r1", hasMore: true)
        XCTAssertTrue(changes.isWhole)
        XCTAssertEqual(changes.files.map(\.id), ["~/work/a/index.ts", "~/work/b/index.ts", "~/work/e.swift"])
        XCTAssertEqual(changes.files[0].steps.map(\.item.id), ["1", "3"])
        XCTAssertEqual([changes.files[0].added, changes.files[0].deleted], [5, 3])
        XCTAssertEqual(changes.files.map(\.remark), [nil, "新文件", "已删除"])
        XCTAssertEqual(changes.facts, "3 个文件，新增 10 行，删除 7 行")
        // The key below the reply says the same number.
        let deck = FeedDeck(items)
        XCTAssertEqual(deck.turns["r1"], TurnEnd(files: 3, isWhole: true))
        XCTAssertEqual(deck.turns["r0"], TurnEnd(files: 1, isWhole: true))
        XCTAssertEqual(deck.turns.count, 2)
        XCTAssertEqual(deck.openTurn, TurnEnd(files: 1, isWhole: true))
    }

    func testAPartOfATurnSaysSo() {
        let items = [Self.edit("1", "a.swift"), Self.said("r"), Self.asked("u"), Self.said("x")]
        XCTAssertFalse(TurnChanges(items, through: "r", hasMore: true).isWhole)
        XCTAssertTrue(TurnChanges(items, through: "r", hasMore: false).isWhole)
        let end = FeedDeck(items).turns["r"]
        XCTAssertEqual(end, TurnEnd(files: 1, isWhole: false))
        XCTAssertEqual(end.map { TurnChanges.key($0, hasMore: true) }, "至少改了 1 个文件")
        XCTAssertEqual(end.map { TurnChanges.key($0, hasMore: false) }, "改了 1 个文件")
        XCTAssertNil(FeedDeck(items).openTurn)
        XCTAssertTrue(TurnChanges(items, through: "nobody", hasMore: false).files.isEmpty)
    }

    /// One change of several files belongs to each of them.
    func testAChangeOfSeveralFiles() {
        var both = Self.edit("1", "a.swift", 1, 0)
        both.files?.append(.init(path: "./b.swift", add: 4, del: 0, op: .create))
        let changes = TurnChanges([both, Self.edit("2", "b.swift", 2, 1)], through: "2", hasMore: false)
        XCTAssertEqual(changes.files.map(\.id), ["a.swift", "b.swift"])
        XCTAssertEqual(changes.files[1].steps.map(\.item.id), ["1", "2"])
        XCTAssertEqual(changes.files[1].added, 6)
        XCTAssertEqual(Set(changes.files.flatMap(\.steps).map(\.id)).count, 3)
    }

    func testWhichFilesHaveAPage() {
        func page(_ path: String, _ op: FeedItem.File.Operation = .update) -> String? {
            TurnChanges([Self.edit("1", path, op: op)], through: "1", hasMore: false).files.first?.page?.path
        }
        XCTAssertEqual(page("~/work/a.swift"), "~/work/a.swift")
        XCTAssertEqual(page("src/a.swift"), "./src/a.swift")
        XCTAssertEqual(page("~/work/app/[id] #2/页面 100%.tsx"), "~/work/app/[id] #2/页面 100%.tsx")
        XCTAssertNil(page("~/work/a.swift", .delete))
        XCTAssertNil(page("~/work/model.bin"))
        XCTAssertNil(page("~/work/Makefile"))
    }
}

// MARK: - On the screen

extension OutcomeTests {
    @MainActor private func screen(_ items: [FeedItem], turn: Turn = .working) async throws -> (rig: Rig, app: AppModel, chat: Conversation, memory: FeedMemory, window: UIWindow) {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory()
        rig.current.snapshot(rig.id, items: items)
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "t", items: [], turn: turn))
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        try await Task.sleep(for: .milliseconds(700))
        return (rig, app, chat, memory, window)
    }

    /// Every step from the fifth line on leaves the height of the page, and with it every line above, as it was.
    @MainActor func testStepsDoNotMoveThePage() async throws {
        let steps = Self.mixed(40), (rig, _, chat, memory, window) = try await screen([Self.asked("u"), Self.said("i", "先看看。")] + steps.prefix(4))
        defer { window.isHidden = true }
        let scroll = try XCTUnwrap(memory.keeper.viewport)
        var heights: [CGFloat] = [scroll.contentSize.height]
        for (index, step) in steps.enumerated().dropFirst(4) {
            // It begins, and it ends one way or the other.
            for state in [FeedItem.State.running, [.ok, .failed, .cancelled][index % 3]] {
                var step = step
                step.state = state
                rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: step.id, items: [step], turn: .working))
                try await Task.sleep(for: .milliseconds(20))
                window.layoutIfNeeded()
                heights.append(scroll.contentSize.height)
            }
        }
        XCTAssertEqual(chat.items.count, 42)
        XCTAssertEqual(try XCTUnwrap(heights.max()), try XCTUnwrap(heights.min()), accuracy: 0.5, "\(heights)")
        let running = memory.keeper.height(of: "group-s0")
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "r", items: [Self.said("r")], turn: .idle))
        try await Task.sleep(for: .milliseconds(500))
        // Something was said: now it is one line.
        XCTAssertLessThan(memory.keeper.height(of: "group-s0"), running / 3)
        XCTAssertGreaterThan(memory.keeper.height(of: "group-s0"), 30)
    }

    @MainActor func testAdjacentTargetsAndTheSingleCompactLine() async throws {
        let steps = Self.mixed(3), (_, _, _, memory, window) = try await screen(steps + [Self.said("reply")], turn: .idle)
        defer { window.isHidden = true }
        let frames = try ["group-s0", "s1", "group-s2"].map { try XCTUnwrap(memory.keeper.measured[$0]) }
        XCTAssertEqual(frames[0].height, 34, accuracy: 0.5)
        for (one, two) in zip(frames, frames.dropFirst()) {
            XCTAssertGreaterThanOrEqual(two.midY - one.midY, Size.touch - 0.5)
        }
    }

    /// The line below the last reply becomes a part of the conversation with the next message. Nothing moves for it.
    @MainActor func testTheKeyStaysWhenTheNextMessageIsWritten() async throws {
        let items = [Self.asked("u"), Self.edit("e", "~/a.swift"), Self.said("r")]
        let (rig, app, chat, memory, window) = try await screen(items, turn: .idle)
        defer { window.isHidden = true }
        XCTAssertEqual(memory.dealer.latest(chat), TurnEnd(files: 1, isWhole: true))
        let before = memory.keeper.height(of: "r")
        chat.draft = "还有一件事"
        XCTAssertTrue(chat.send(.submit))
        try await Task.sleep(for: .milliseconds(500))
        let after = memory.keeper.height(of: "r")
        XCTAssertGreaterThan(after, before + 20, "The line belongs to the reply now")
        // It goes on working, but this end stays an end.
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "w", items: [], turn: .working))
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(memory.keeper.height(of: "r"), after, accuracy: 0.5)
        XCTAssertNotNil(app.store.card(rig.id))
    }

    /// A message that waits in the middle of a turn ends nothing.
    @MainActor func testAWaitingMessageIsNoEnd() async throws {
        let (rig, _, chat, memory, window) = try await screen([Self.asked("u"), Self.edit("e", "~/a.swift"), Self.said("r")], turn: .working)
        defer { window.isHidden = true }
        let before = memory.keeper.height(of: "r")
        chat.draft = "还有一件事"
        XCTAssertTrue(chat.send(.submit))
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        try await Task.sleep(for: .milliseconds(500))
        XCTAssertEqual(memory.keeper.height(of: "r"), before, accuracy: 0.5)
    }

    /// Whoever has opened a line reads it. More steps come below and fold nothing away.
    @MainActor func testAnOpenLineIsKept() {
        let dealer = FeedDealer(), rig = Rig()
        guard let store = try? rig.online() else { return XCTFail("No store") }
        let chat = store.conversation(rig.id), steps = Self.mixed(12)
        chat.open()
        rig.current.snapshot(rig.id, items: Array(steps.prefix(4)))
        XCTAssertEqual(dealer.deck(chat).rows.count, 4)
        dealer.keep("s1")
        for step in steps.dropFirst(4) {
            rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: step.id, items: [step], turn: .working))
            _ = dealer.deck(chat)
        }
        XCTAssertEqual(dealer.deck(chat).rows.count, 12)
        XCTAssertEqual(dealer.deck(chat), FeedDeck(chat.items, kept: ["s1"]))
        // The next run of steps folds as always.
        let more = [Self.said("t")] + (0..<8).map { $0 % 2 == 0 ? Self.run("m\($0)") : Self.edit("m\($0)", "x") }
        rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "m", items: more, turn: .working))
        XCTAssertEqual(dealer.deck(chat).rows.count, 14)
    }

    /// Unfolded, and older rows come in above. The page hears late that it is narrower, while only some rows have their new places.
    @MainActor func testOlderRowsAfterAFoldKeepThePlace() async throws {
        let keeper = FeedKeeper()
        let window = try feedWindow(ScrollView { VStack(spacing: 0) { FeedProbe(keeper: keeper).frame(width: 0, height: 0); Color.clear.frame(height: 8_000) } })
        defer { window.isHidden = true }
        for _ in 0..<50 where keeper.viewport == nil { try await Task.sleep(for: .milliseconds(10)) }
        let scroll = try XCTUnwrap(keeper.viewport)
        func rows(_ shift: CGFloat) { for (n, row) in ["a18", "a21", "a24"].enumerated() { keeper.place(row, at: CGRect(x: 20, y: 894 + 785 * CGFloat(n) + shift, width: 300, height: 178)) } }
        keeper.hold()
        scroll.contentOffset.y = 1_850
        rows(0)
        for _ in 0..<50 where !keeper.isReading { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(keeper.spot?.row, "a21")
        keeper.willMoveRows()
        // A frame says nothing about the bounds. The next movement does.
        scroll.frame.size.width -= 9
        rows(785.5)
        XCTAssertEqual(scroll.contentOffset.y, 1_850 + 785.5, accuracy: 1, "The words at the top have stayed there")
    }
}

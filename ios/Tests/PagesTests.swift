import SwiftUI
import XCTest
@testable import HerdrLink

/// Long outputs and diffs, one page after the other.
@MainActor final class PagesTests: XCTestCase {
    /// A diff of two files, the first with one enormous hunk.
    private static let patch: [String] = {
        var lines = ["diff --git a/src/缓存.py b/src/缓存.py", "--- a/src/缓存.py", "+++ b/src/缓存.py", "@@ -10,400 +10,500 @@ class Cache:"]
        for n in 0..<100 { lines += [" 第 \(n) 行", "-old \(n)", "+新 \(n)", "+-- \(n)", " same", " same"] }
        lines += ["@@ -900,2 +1000,2 @@", " a", "--- not a file", "+++ x", "--- a/b.txt", "+++ b/b.txt", "@@ -1,2 +1,2 @@", " eins", "-zwei", "+drei"]
        return lines
    }()

    private struct Seen: Equatable { var path: String; var kind: Diff.Line.Kind; var old: Int?; var new: Int?; var text: String }

    private static func seen(_ files: [Diff.File]) -> [Seen] {
        files.flatMap { file in file.hunks.flatMap { hunk in hunk.lines.map { Seen(path: file.path, kind: $0.kind, old: $0.oldNumber, new: $0.newNumber, text: $0.text) } } }
    }

    /// Wherever a page is cut, its lines have the same numbers and belong to the same file as in the whole diff.
    func testEveryPageOfADiffCanBeDrawnAlone() {
        let whole = Self.seen(Diff.parse(Self.patch.joined(separator: "\n") + "\n"))
        XCTAssertEqual(whole.count, 606)
        // Where the Mac is before each line, counted by hand.
        var starts: [BodyPage.Start] = [], file = "src/缓存.py", old = 10, new = 10
        for (index, line) in Self.patch.enumerated() {
            starts.append(.init(file: file, old: old, new: new, line: index + 1))
            switch index {
            case 0...3, 609, 610: break
            case 604: (old, new) = (900, 1_000)
            case 608: (file, old, new) = ("b.txt", 1, 1)
            default:
                if !line.hasPrefix("+") { old += 1 }
                if !line.hasPrefix("-") { new += 1 }
            }
        }
        XCTAssertEqual(Self.patch[608], "--- a/b.txt")
        for size in 1...620 {
            var pages: [Seen] = []
            for at in stride(from: 0, to: Self.patch.count, by: size) {
                let lines = Self.patch[at..<min(Self.patch.count, at + size)].joined(separator: "\n")
                pages += Self.seen(Diff.parse(lines + "\n", from: at == 0 ? nil : starts[at]))
            }
            guard pages == whole else { return XCTFail("Pages of \(size) lines: \(pages.first { !whole.contains($0) }.map { "\($0)" } ?? "something is missing")") }
        }
    }

    /// A line that is longer than a page goes on over there, with its colour and without a second number.
    func testALineLongerThanAPage() {
        let first = ShownPage(BodyPage(body: "@@ -1,2 +1,2 @@\n same\n+aaaa", diff: true, next: "2", cut: true), number: 1)
        XCTAssertEqual(first.opens, "+")
        XCTAssertEqual(first.note, "有一行很长，分在两页")
        let second = ShownPage(BodyPage(body: "bbbb", diff: true, next: "3", from: .init(file: "a", old: 2, new: 2, line: 3), cut: true), number: 2, goingOn: first.opens)
        XCTAssertEqual(second.opens, "+", "Still the same line")
        let third = ShownPage(BodyPage(body: "cc\n-old\n", diff: true, from: .init(file: "a", old: 2, new: 2, line: 3), cut: true), number: 3, goingOn: second.opens)
        guard case .diff(let diff) = third.content else { return XCTFail("No diff") }
        XCTAssertEqual(diff.rows.map(\.text), ["cc", "old"])
        XCTAssertEqual(diff.rows.map(\.kind), [.added, .deleted])
        XCTAssertEqual(diff.rows.map(\.isMore), [true, false])
        XCTAssertEqual(diff.rows.map(\.number), [nil, 2])
        XCTAssertEqual(third.source, "cc\n-old\n", "Copied as it came")
        XCTAssertNil(third.opens)
        XCTAssertNil(ShownPage(BodyPage(body: "x\n", diff: false, next: "2"), number: 1).opens)
        XCTAssertNil(ShownPage(BodyPage(body: "x", diff: false), number: 1).opens)
    }

    func testAPageThatBeginsAtAHeader() {
        let start = BodyPage.Start(file: "src/a.py", old: 5, new: 6, line: 90)
        let files = Diff.parse("--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-x\n+y\n", from: start)
        XCTAssertEqual(files.map(\.path), ["b.txt"])
        XCTAssertEqual(files[0].hunks.count, 1)
        XCTAssertEqual(Diff.parse("@@ -40 +50 @@\n-x\n+y\n", from: start).map(\.path), ["src/a.py"])
        XCTAssertEqual(Diff.parse("@@ -40 +50 @@\n-x\n+y\n", from: start)[0].hunks.map(\.newStart), [50])
        XCTAssertEqual(Diff.parse("diff --git a/c b/c\n--- a/c\n+++ b/c\n@@ -1 +1 @@\n-x\n+y\n", from: start).map(\.path), ["c"])
        XCTAssertTrue(Diff.parse("", from: start).isEmpty)
    }

    func testWhatAPageSaysAboutItself() {
        let start = BodyPage.Start(file: "~/work/src/Cache.swift", old: 120, new: 131, line: 4_001)
        let diff = ShownPage(BodyPage(body: " a\n-b\n+c\n+d\n", diff: true, next: "n", from: start), number: 2)
        XCTAssertEqual(diff.facts, "Cache.swift，第 131–133 行", "As the file is now, without the numbers of deleted lines")
        XCTAssertEqual(ShownPage(BodyPage(body: "-b\n-c\n", diff: true, next: "n", from: start), number: 2).facts, "Cache.swift，第 120–121 行")
        XCTAssertNil(diff.note)
        let both = ShownPage(BodyPage(body: Self.patch.joined(separator: "\n"), diff: true, next: "n"), number: 1)
        XCTAssertEqual(both.facts, "缓存.py，第 10–1001 行，还有 1 个文件")
        XCTAssertGreaterThan(DiffLine.gutter(DiffRows("@@ -1 +98765 @@\n+x\n"), column: 8), DiffLine.gutter(DiffRows("@@ -1 +9 @@\n+x\n"), column: 8))
        let output = ShownPage(BodyPage(body: "\none\ntwo\n\n", diff: false, truncated: true, from: start), number: 3)
        XCTAssertEqual(output.facts, "第 4001–4004 行")
        XCTAssertEqual(output.source, "\none\ntwo\n", "Empty lines count, or the numbers would be wrong")
        XCTAssertNotNil(output.note)
        XCTAssertNotNil(ShownPage(BodyPage(body: "x", diff: false, next: "n", cut: true), number: 1).note)
    }

    /// Of a change of several files only the one that was asked for, and only that is copied.
    func testOneFileOfSeveral() {
        let raw = Self.patch.joined(separator: "\n") + "\n"
        let one = DiffRows(raw, only: "~/work/atlas/b.txt")
        XCTAssertEqual(one.rows.map(\.text), ["eins", "zwei", "drei"])
        XCTAssertEqual(one.source, "--- a/b.txt\n+++ b/b.txt\n@@ -1,2 +1,2 @@\n eins\n-zwei\n+drei\n")
        XCTAssertEqual(one.parts, [.init(path: "b.txt", numbers: 1...2)])
        // One that is not in it: nothing, and never another one under its name.
        for path in ["other.txt", "xb.txt", "~/work/atlas/c.txt"] {
            let none = DiffRows(raw, only: path)
            XCTAssertTrue(none.rows.isEmpty && none.parts.isEmpty && none.source.isEmpty, path)
        }
        // Two with the same end. The whole path tells them apart, and without it nobody can.
        let twins = "--- a/x/b.txt\n+++ b/x/b.txt\n@@ -1 +1 @@\n-a\n+x\n--- a/y/b.txt\n+++ b/y/b.txt\n@@ -1 +1 @@\n-a\n+y\n"
        XCTAssertEqual(DiffRows(twins, only: "~/work/y/b.txt").rows.map(\.text), ["a", "y"])
        XCTAssertEqual(DiffRows(twins, only: "b.txt").parts, [])
        // The short header is the file in the outer folder, although the other one ends just like it.
        let nested = "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-a\n+outer\n--- a/x/b.txt\n+++ b/x/b.txt\n@@ -1 +1 @@\n-a\n+inner\n"
        for (root, whole) in [("~/work/", nested), ("", nested.replacingOccurrences(of: "a/", with: "/w/").replacingOccurrences(of: "b/", with: "/w/"))] {
            let paths = [root + "b.txt", root + "x/b.txt"]
            XCTAssertEqual(paths.map { DiffRows(whole, only: $0, among: paths).rows.map(\.text) }, [["a", "outer"], ["a", "inner"]])
            // Only the first one has come.
            XCTAssertEqual(DiffRows(whole.components(separatedBy: "\n").prefix(5).joined(separator: "\n"), only: paths[1], among: paths).rows, [])
        }
    }

    func testBeginningAndTrueEnd() {
        let page = (1...900).map { "line \($0)" }.joined(separator: "\n"), end = (1...40).map { "end \($0)" }.joined(separator: "\n")
        let preview = OutputText.Preview(page, end: end)
        XCTAssertEqual(preview.head, "line 1\nline 2\nline 3")
        XCTAssertTrue(preview.tail.hasSuffix("end 39\nend 40"))
        XCTAssertEqual(preview.tail.split(separator: "\n").count, 9)
        XCTAssertTrue(preview.isLong && preview.isCut)
        XCTAssertEqual(OutputText.Preview(page, end: "1 failed").tail, "1 failed")
        // Without an end nothing pretends to be one.
        XCTAssertEqual(OutputText.Preview(page, end: nil).tail, "")
        XCTAssertEqual(OutputText.Preview(page, end: nil).head.split(separator: "\n").count, 12)
    }

    // MARK: Turning

    private let item = FeedItem(id: "t", kind: .tool, state: .ok, label: "运行 swift", sub: "swift build", tool: .run, more: true)

    /// A conversation does not hold its store.
    private var store: AppStore!

    private func start(_ features: [String]) throws -> (Rig, Conversation) {
        let rig = Rig()
        store = try rig.online()
        let chat = store.conversation(rig.id)
        rig.current.emit(HostMessage(type: "welcome", features: features))
        chat.open()
        rig.current.snapshot(rig.id, items: [item, OutcomeTests.edit("e", "a.swift")])
        return (rig, chat)
    }

    private func until(_ what: String, _ isTrue: () -> Bool, line: UInt = #line) async throws {
        for _ in 0..<200 where !isTrue() { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(isTrue(), what, line: line)
    }

    /// Five pages of an output.
    private func serve(_ rig: Rig, failing: Set<Int> = []) {
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.detail" else { return }
            XCTAssertEqual(request.page, true)
            let number = Int(request.after ?? "1") ?? 0
            if failing.contains(number) { socket?.emit(HostMessage(type: "error", nonce: request.nonce, code: "gone")); return }
            var answer = HostMessage(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce, item: request.item, body: "page \(number)\n", diff: false, truncated: false)
            answer.next = number < 5 ? "\(number + 1)" : nil
            answer.from = .init(line: number)
            answer.tail = number == 1 ? "the end" : nil
            socket?.emit(answer)
        }
    }

    func testForwardsAndBackWithTwoPagesInMemory() async throws {
        let (rig, chat) = try start(["feed.detail.pages"]), turner = PageTurner(PagedText(item: item))
        serve(rig)
        XCTAssertNil(turner.page)
        turner.turn(to: 1, in: chat)
        try await until("first") { turner.page?.number == 1 }
        XCTAssertEqual(turner.tail, "the end")
        for number in 2...5 {
            XCTAssertTrue(turner.hasNext)
            turner.turn(to: number, in: chat)
            try await until("page \(number)") { turner.page?.number == number }
            XCTAssertEqual(turner.page?.source, "page \(number)")
            XCTAssertLessThanOrEqual(turner.held, 2)
        }
        XCTAssertFalse(turner.hasNext)
        XCTAssertEqual(turner.count, 5)
        XCTAssertEqual(turner.tail, "the end", "The end stays at hand")
        turner.turn(to: 6, in: chat)
        XCTAssertEqual(turner.phase, .resting)
        // The page before is still here. The one before that is asked for again.
        let asked = rig.current.sent("feed.detail").count
        turner.turn(to: 4, in: chat)
        XCTAssertEqual(turner.page?.number, 4)
        XCTAssertEqual(rig.current.sent("feed.detail").count, asked)
        turner.turn(to: 3, in: chat)
        try await until("third") { turner.page?.number == 3 }
        XCTAssertEqual(rig.current.sent("feed.detail").last?.after, "3")
        XCTAssertLessThanOrEqual(turner.held, 2)
        turner.turn(to: 4, in: chat)
        XCTAssertEqual(turner.page?.number, 4)
    }

    /// The row has the first page already. It is there without a connection, and it is one of the two.
    func testTheFirstPageOfTheRow() async throws {
        let (rig, chat) = try start(["feed.detail.pages"])
        serve(rig)
        let raw = try await chat.page(of: item), turner = PageTurner(PagedText(item: item, first: ShownPage(raw, number: 1)))
        turner.turn(to: 1, in: chat)
        XCTAssertEqual(turner.page?.number, 1)
        for number in 2...4 {
            turner.turn(to: number, in: chat)
            try await until("page \(number)") { turner.page?.number == number }
            XCTAssertLessThanOrEqual(turner.held, 2)
        }
        XCTAssertEqual(rig.current.sent("feed.detail").count, 4)
        turner.turn(to: 3, in: chat)
        try await until("third") { turner.page?.number == 3 }
        turner.turn(to: 2, in: chat)
        try await until("second") { turner.page?.number == 2 }
        rig.current.closed?(nil)
        turner.turn(to: 1, in: chat)
        XCTAssertEqual(turner.page?.number, 1)
    }

    /// The body has changed meanwhile: from its beginning, and it says so.
    func testAnotherBody() async throws {
        let (rig, chat) = try start(["feed.detail.pages"])
        serve(rig, failing: [3])
        let old = ShownPage(BodyPage(body: "page of before\n", diff: false, next: "2"), number: 1), turner = PageTurner(PagedText(item: item, first: old))
        turner.turn(to: 2, in: chat)
        try await until("second") { turner.page?.number == 2 }
        turner.turn(to: 3, in: chat)
        try await until("again") { turner.restarted && turner.page?.number == 1 }
        XCTAssertEqual(turner.page?.source, "page 1", "Not the one of before")
        XCTAssertEqual(turner.phase, .resting)
        turner.turn(to: 2, in: chat)
        try await until("second") { turner.page?.number == 2 }
        XCTAssertFalse(turner.restarted)
    }

    func testWithoutAConnectionThePageStays() async throws {
        let (rig, chat) = try start(["feed.detail.pages"]), turner = PageTurner(PagedText(item: item))
        serve(rig)
        turner.turn(to: 1, in: chat)
        try await until("first") { turner.page?.number == 1 }
        rig.current.closed?(nil)
        turner.turn(to: 2, in: chat)
        try await until("failed") { if case .failed(2, _) = turner.phase { return true } else { return false } }
        XCTAssertEqual(turner.page?.number, 1)
    }

    /// An older Mac: one answer, as before.
    func testAnOlderMac() async throws {
        let (rig, chat) = try start([]), turner = PageTurner(PagedText(item: item)), memory = FeedMemory()
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.detail" else { return }
            XCTAssertNil(request.page)
            socket?.emit(HostMessage(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce, item: request.item, body: "a\nb", diff: false, truncated: true))
        }
        turner.turn(to: 1, in: chat)
        try await until("all of it") { turner.page != nil }
        XCTAssertFalse(turner.hasNext)
        XCTAssertEqual(turner.page?.isPart, true)
        memory.load(item, from: chat)
        try await until("in the row") { memory.detail(item, in: chat) == .output("a\nb", OutputText.Preview("a\nb"), isPart: true) }
    }

    /// Of a long change of several files only the pages with the one that was asked for, wherever they are.
    func testThePagesOfOneFile() async throws {
        func head(_ name: String, _ lines: Int) -> String { "--- a/\(name).txt\n+++ b/\(name).txt\n@@ -0,0 +1,\(lines) @@\n" }
        let bodies = [head("a", 1) + "+a1\n" + head("b", 2) + "+b1\n", "+b2\n" + head("c", 2) + "+c1\n", "+c2\n", head("d", 1) + "+d1\n"]
        let files = ["a", "b", "c", "d"]
        let (rig, chat) = try start(["feed.detail.pages"])
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.detail" else { return }
            let number = Int(request.after ?? "1") ?? 0
            var answer = HostMessage(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce, item: request.item, body: bodies[number - 1], diff: true, truncated: number == 4)
            answer.next = number < 4 ? "\(number + 1)" : nil
            answer.from = .init(file: files[number - 1] + ".txt", old: 1, new: number == 1 ? 1 : 2, line: number * 5)
            socket?.emit(answer)
        }
        func pages(of path: String) async throws -> (texts: [[String]], asked: Int, isPart: Bool, last: PageTurner) {
            let turner = PageTurner(PagedText(item: item, path: path)), before = rig.current.sent("feed.detail").count
            var texts: [[String]] = []
            for number in 1...4 {
                turner.turn(to: number, in: chat)
                try await until("page \(number) of \(path)") { if case .turning = turner.phase { return false } else { return true } }
                guard let page = turner.page, page.number == number, case .diff(let diff) = page.content else { break }
                XCTAssertEqual(diff.parts.map(\.path), [path])
                texts.append(diff.rows.map(\.text))
                guard turner.hasNext else { break }
            }
            return (texts, rig.current.sent("feed.detail").count - before, turner.page?.isPart == true, turner)
        }
        var found = try await pages(of: "a.txt")
        XCTAssertEqual(found.texts, [["a1"]])
        XCTAssertEqual(found.asked, 1, "Another file stands behind it, so nothing more is asked for")
        XCTAssertEqual(found.last.count, 1)
        found = try await pages(of: "b.txt")
        XCTAssertEqual(found.texts, [["b1"], ["b2"]])
        XCTAssertEqual(found.last.count, 2)
        // It has ended just where a page does. The next one has nothing of it, and what was there stays.
        found = try await pages(of: "c.txt")
        XCTAssertEqual(found.texts, [["c1"], ["c2"]])
        XCTAssertEqual(found.last.page?.number, 2)
        XCTAssertEqual(found.last.count, 2)
        found.last.turn(to: 1, in: chat)
        try await until("back") { found.last.page?.number == 1 }
        XCTAssertTrue(found.last.hasNext)
        found.last.turn(to: 2, in: chat)
        try await until("forwards") { found.last.page?.number == 2 }
        XCTAssertFalse(found.last.hasNext)
        // Three pages come before it, and it is the one that the Mac has not kept to its end.
        found = try await pages(of: "d.txt")
        XCTAssertEqual(found.texts, [["d1"]])
        XCTAssertEqual(found.asked, 4)
        XCTAssertTrue(found.isPart)
        XCTAssertEqual(found.last.count, 1)
        found = try await pages(of: "e.txt")
        XCTAssertTrue(found.texts.isEmpty)
        XCTAssertNil(found.last.page, "It says that this did not come")
    }

    /// In the row a short body is what it was. Of a long one only the first page is fetched.
    func testInTheRow() async throws {
        let (rig, chat) = try start(["feed.detail.pages"]), memory = FeedMemory()
        serve(rig)
        memory.load(item, from: chat)
        try await until("long") { if case .long(let page)? = memory.detail(item, in: chat) { return page.tail == "the end" } else { return false } }
        XCTAssertEqual(rig.current.sent("feed.detail").count, 1)
        rig.current.onWrite = { [weak socket = rig.current] request in
            socket?.emit(HostMessage(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce, item: request.item, body: "@@ -1 +1 @@\n-a\n+b\n", diff: true, truncated: false))
        }
        let edit = chat.items[1]
        memory.load(edit, from: chat)
        try await until("short") { if case .diff(let diff, false)? = memory.detail(edit, in: chat) { return diff.rows.count == 2 } else { return false } }
    }

    func testAnOpenToolReloadsEvenWhenOnlyItsOutputChanged() async throws {
        let (rig, chat) = try start(["feed.detail.pages"]), memory = FeedMemory()
        var output = "first"
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.detail" else { return }
            socket?.emit(HostMessage(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce, item: request.item,
                                     body: output, diff: false, truncated: false))
        }
        let window = try feedWindow(DetailView(item: item, chat: chat, memory: memory))
        defer { window.isHidden = true }
        try await until("first") { memory.detail(item, in: chat) == .output("first", OutputText.Preview("first"), isPart: false) }
        let first = FeedMemory.key(item, in: chat)
        rig.current.emit(HostMessage(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [chat.items[1]], turn: .idle))
        XCTAssertEqual(FeedMemory.key(item, in: chat), first)
        output = "latest"
        rig.current.emit(HostMessage(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c3", items: [item], turn: .idle))
        XCTAssertNotEqual(FeedMemory.key(item, in: chat), first)
        XCTAssertEqual(memory.detail(item, in: chat), .output("first", OutputText.Preview("first"), isPart: false), "Nothing blinks meanwhile")
        try await until("latest") { memory.detail(item, in: chat) == .output("latest", OutputText.Preview("latest"), isPart: false) }
        memory.load(item, from: chat)
        XCTAssertEqual(rig.current.sent("feed.detail").count, 2)
    }

    func testAnOlderToolRequestCannotReplaceTheNewResult() async throws {
        let (rig, chat) = try start([]), memory = FeedMemory()
        memory.load(item, from: chat)
        try await until("first request") { rig.current.sent("feed.detail").count == 1 }
        let old = try XCTUnwrap(rig.current.sent("feed.detail").first)
        var changed = item
        changed.state = .failed
        chat.rebuildDeltas = true
        rig.current.emit(HostMessage(type: "feed.delta", id: chat.id, gen: "g1", cursor: "c2", items: [changed], turn: .idle))
        XCTAssertNil(memory.detail(changed, in: chat))
        memory.load(changed, from: chat)
        try await until("second request") { rig.current.sent("feed.detail").count == 2 }
        let new = try XCTUnwrap(rig.current.sent("feed.detail").last)
        rig.current.emit(HostMessage(type: "feed.detail", id: chat.id, gen: "g1", nonce: new.nonce, item: item.id, body: "failed", diff: false, truncated: false))
        let latest = FeedMemory.Detail.output("failed", OutputText.Preview("failed"), isPart: false)
        try await until("updated") { memory.detail(changed, in: chat) == latest }
        rig.current.emit(HostMessage(type: "error", nonce: old.nonce, code: "gone"))
        try await until("both finished") { !chat.loading }
        await Task.yield()
        XCTAssertEqual(memory.detail(changed, in: chat), latest)
    }

    /// A page of an answer that nobody waits for is dropped, and nothing else waits for it.
    func testClosingEndsTheWait() async throws {
        let (_, chat) = try start(["feed.detail.pages"]), turner = PageTurner(PagedText(item: item))
        turner.turn(to: 1, in: chat)
        try await until("asked") { chat.loading }
        turner.stop()
        try await until("nobody waits") { !chat.loading }
    }
}

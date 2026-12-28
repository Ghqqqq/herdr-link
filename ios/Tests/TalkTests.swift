import SwiftUI
import XCTest
@testable import HerdrLink

/// Rules of the conversation, the composer and the crew. All texts are invented.
final class TalkTests: XCTestCase {
    private func tool(_ kind: FeedItem.Tool, _ label: String? = nil, _ sub: String? = nil, state: FeedItem.State = .ok, id: String = UUID().uuidString, more: Bool? = nil) -> FeedItem {
        FeedItem(id: id, kind: .tool, state: state, label: label, sub: sub, tool: kind, more: more)
    }

    private func edit(_ id: String, _ path: String, _ add: Int = 1, _ del: Int = 0, op: FeedItem.File.Operation = .update) -> FeedItem {
        FeedItem(id: id, kind: .edit, state: .ok, label: "x", files: [.init(path: path, add: add, del: del, op: op)])
    }

    private func worker(_ id: String, _ event: FeedItem.WorkerEvent.Event, sub: String? = nil, text: String? = nil) -> FeedItem {
        FeedItem(id: id, kind: .worker, text: text, label: "Fermi", sub: sub, worker: .init(id: "w", name: "Fermi", event: event))
    }

    // MARK: Paths

    func testHomeFolders() {
        XCTAssertEqual(PathWords.home("/Users/anna/work/a.swift"), "~/work/a.swift")
        XCTAssertEqual(PathWords.home("cd /Users/anna && ls \"/Users/anna/My Files\""), "cd ~ && ls \"~/My Files\"")
        XCTAssertEqual(PathWords.home("P=/Users/anna.b/x:/Users/anna.b/y"), "P=~/x:~/y")
        // Not a home of this Mac.
        for text in ["/Volumes/Old/Users/anna/x", "/Users/Shared/x", "/Users/", "https://a.b/Users/anna", "no path"] { XCTAssertEqual(PathWords.home(text), text) }
    }

    func testPathParts() {
        XCTAssertEqual(PathWords.parts("/Users/anna/.notes/plans/quiet-otter.md"), .init(name: "quiet-otter.md", folder: "~/.notes/plans"))
        XCTAssertEqual(PathWords.parts("Search.swift"), .init(name: "Search.swift", folder: ""))
        XCTAssertEqual(PathWords.parts("./Sources/"), .init(name: "Sources", folder: ""))
        XCTAssertEqual(PathWords.parts("/tmp"), .init(name: "tmp", folder: "/"))
        XCTAssertEqual(PathWords.parts("~"), .init(name: "~", folder: ""))
        XCTAssertEqual(PathWords.folders("~/work/atlas/Sources/Search"), ["~/work/atlas/Sources/Search", "…/atlas/Sources/Search", "…/Sources/Search", "…/Search"])
        XCTAssertEqual(PathWords.folders("docs"), ["docs"])
    }

    func testShortPathsKeepTheName() {
        XCTAssertEqual(PathWords.short("~/a/b.swift"), "~/a/b.swift")
        XCTAssertEqual(PathWords.short("/Users/anna/work/atlas/Sources/Search/Cache.swift"), "…/Sources/Search/Cache.swift")
        let long = PathWords.short("/Users/anna/x/AppearanceColorSchemePickerViewController.swift")
        XCTAssertEqual(long.count, 30)
        XCTAssertTrue(long.hasPrefix("Appearance") && long.hasSuffix("Controller.swift".suffix(15)), long)
    }

    func testWhatIsAPath() {
        for text in ["/tmp/a", "~/Library/Application Support/Atlas/index.db", "Sources/Search/Cache.swift", "docs/search.md:12", "./build.zsh"] { XCTAssertTrue(PathWords.isPath(text), text) }
        for text in ["swift test --filter a/b", "~/bin/tool -x", "feature/search-offline", "https://a.b/c.html", "a/b", "and/or", "// note.x", "cat ~/a.txt", "s/a/b.c/g;"] {
            XCTAssertFalse(PathWords.isPath(text), text)
        }
    }

    // MARK: Output

    func testOutputWithoutCodes() {
        XCTAssertEqual(OutputText.clean("\u{1b}[1;32m✔ ok\u{1b}[0m\r\nnext"), "✔ ok\nnext")
        XCTAssertEqual(OutputText.clean("10%\r50%\r100%\ndone"), "100%\ndone")
        XCTAssertEqual(OutputText.clean("\u{1b}]0;title\u{7}\u{1b}]8;;http://a.b\u{1b}\\link\u{1b}]8;;\u{1b}\\"), "link")
        XCTAssertEqual(OutputText.clean("a\tb\nabcdefgh\tc"), "a       b\nabcdefgh        c")
        XCTAssertEqual(OutputText.clean("错误x\u{8}\u{8}过"), "错过")
        XCTAssertEqual(OutputText.clean("\n\n  one\n\ntwo\n \n"), "  one\n\ntwo")
        XCTAssertEqual(OutputText.clean("cut \u{1b}["), "cut ")
        XCTAssertEqual(OutputText.clean(""), "")
        XCTAssertEqual(OutputText.clean("\n \n"), "")
    }

    func testOutputPreview() {
        let short = OutputText.Preview("a\nb")
        XCTAssertEqual(short.head, "a\nb")
        XCTAssertFalse(short.isCut)
        let long = OutputText.Preview((1...100).map(String.init).joined(separator: "\n"))
        XCTAssertEqual(long.head, "1\n2\n3")
        XCTAssertEqual(long.hidden, 88)
        XCTAssertTrue(long.tail.hasPrefix("92\n") && long.tail.hasSuffix("\n100"))
        // Three more lines are shown instead of a gap.
        XCTAssertEqual(OutputText.Preview((1...15).map(String.init).joined(separator: "\n")).hidden, 0)
        let wide = OutputText.Preview(String(repeating: "x", count: 5000))
        XCTAssertEqual(wide.head.count, 221)
        XCTAssertTrue(wide.isCut)
    }

    // MARK: Code

    private func pieces(_ code: String, _ language: String?, _ kind: Syntax.Kind) -> [String] {
        let bytes = Array(code.utf8), spans = Syntax.spans(code, language: language)
        // Nothing is lost and nothing is shown twice.
        XCTAssertEqual(spans.reduce(0) { $0 + $1.range.count }, bytes.count)
        XCTAssertEqual(String(decoding: spans.flatMap { bytes[$0.range] }, as: UTF8.self), code)
        return spans.filter { $0.kind == kind }.map { String(decoding: bytes[$0.range], as: UTF8.self) }
    }

    func testSyntax() {
        let swift = "let a = \"中文 \\\" b\" // note\nfunc go(for x: Int) { .default }"
        XCTAssertEqual(pieces(swift, "swift", .string), ["\"中文 \\\" b\""])
        XCTAssertEqual(pieces(swift, "swift", .comment), ["// note"])
        XCTAssertEqual(pieces(swift, "swift", .keyword), ["let", "func", "for"])
        XCTAssertEqual(pieces("x = '''a\nb''' # c\nreturn None", "python", .string), ["'''a\nb'''"])
        XCTAssertEqual(pieces("fn a<'a>(x: &'a str) -> char { 'x' }", "rust", .string), ["'x'"])
        XCTAssertEqual(pieces("cd ~/a && FOO=1 swift test | tail -3 # end", "bash", .keyword), ["cd", "swift", "tail"])
        XCTAssertEqual(pieces("echo \"$#\" 'a\\'", "sh", .string), ["\"$#\"", "'a\\'"])
        XCTAssertEqual(pieces("{\"a\": \"b\", \"c\": true}", "json", .string), ["\"b\""])
        XCTAssertEqual(pieces("on: x # y\nurl: http://a#b", "yaml", .comment), ["# y"])
        XCTAssertEqual(pieces("`a\n${b}` // c", "ts", .string), ["`a\n${b}`"])
        XCTAssertEqual(pieces("see http://a.b // c", "go", .comment), ["// c"])
        XCTAssertEqual(pieces("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b", nil, .added), ["+b"])
        XCTAssertEqual(pieces("just words", "nonsense", .plain), ["just words"])
        // Unfinished pieces end with the text.
        for code in ["\"open", "/* open", "'''", "`", "\\", "'"] { for name in ["swift", "python", "ts", "rust", "sh", "json", "go"] { _ = pieces(code, name, .string) } }
    }

    func testCodeCanBeRead() {
        for dark in [true, false] {
            for more in [true, false] {
                let ground = Tone.Role.surface.value(dark: dark, more: more)
                for ink in [Tone.Role.ink, Tone.Role.tint, Tone.Role.quiet, Tone.Role.add, Tone.Role.bad] {
                    XCTAssertGreaterThanOrEqual(Contrast.ratio(ink.value(dark: dark, more: more), ground), 4.5)
                }
            }
        }
    }

    func testSyntaxIsFast() {
        let code = String(repeating: "let value = \"text\" // note\nif value == nil { return }\n", count: 1100)
        let start = Date()
        _ = Syntax.spans(code, language: "swift")
        XCTAssertLessThan(Date().timeIntervalSince(start), 0.5)
    }

    func testLongCodeIsCut() {
        let short = CodeText("a\nb", language: nil), long = CodeText((1...80).map(String.init).joined(separator: "\n"), language: nil)
        XCTAssertEqual(short.hidden, 0)
        XCTAssertEqual(long.lines, 80)
        XCTAssertEqual(long.hidden, 80 - CodeText.limit)
        XCTAssertTrue(String(long.text.characters).hasSuffix("\n\(CodeText.limit)"))
    }

    // MARK: Markdown

    func testFileLinksBecomeNames() {
        let source = MarkdownSource.plainLinks
        XCTAssertEqual(source("改好 [Cache.swift](/Users/anna/a/Cache.swift:42)。"), "改好 `Cache.swift:42`。")
        XCTAssertEqual(source("[`a.ts`](src/a.ts#L7) [b.ts:3](b.ts:3)"), "`a.ts:7` `b.ts:3`")
        XCTAssertEqual(source("see [the notes](docs/notes.md)"), "see the notes")
        // Pages and pictures can be opened on the phone, so they stay links.
        XCTAssertEqual(source("![](shots/a.png)"), "[a.png](macfile://page?path=shots/a.png)")
        XCTAssertEqual(source("[top](#top)"), "top")
        for text in ["[a](https://a.b/c)", "[a](http://localhost:5173)", "[a](mailto:a@b.c)", "`[a](b.swift)`", "```\n[a](b.swift)\n```", "[a] (b)", "a[0](1", "[ ] task"] { XCTAssertEqual(source(text), text) }
        XCTAssertEqual(source("```\n[a](b.c)\n```\n[a.c](b/a.c)"), "```\n[a](b.c)\n```\n`a.c`")
    }

    func testMarkdownForTheScreen() {
        func words(_ block: MarkdownPages.Block) -> String {
            switch block.kind {
            case .paragraph(let text), .heading(_, let text): return String(text.characters).replacingOccurrences(of: "\u{2060}", with: "")
            default: return ""
            }
        }
        XCTAssertEqual(words(MarkdownPages.blocks("In `/Users/anna/a/b.swift` now")[0]), "In ~/a/b.swift now")
        XCTAssertEqual(words(MarkdownPages.blocks("In /Users/anna/a/b.swift now")[0]), "In ~/a/b.swift now")
        guard case .table(let table) = MarkdownPages.blocks("| a | b |\n|---|---|\n| 1<br>2 |\n| 1 | 2 | 3 |")[0].kind else { return XCTFail("No table") }
        XCTAssertEqual(table.header.count, 2)
        XCTAssertEqual(table.rows.map(\.count), [2, 2])
        XCTAssertEqual(String(table.rows[0][0].characters), "1\n2")
        XCTAssertNil(table.source)
    }

    /// Review 2: 4,000 columns and 15,000 rows with one cell each, in 61 KB.
    func testAnEnormousTableIsPlainText() {
        let source = String(repeating: "|a", count: 4_000) + "|\n" + String(repeating: "|-", count: 4_000) + "|\n" + String(repeating: "|b\n", count: 15_000)
        XCTAssertLessThan(source.utf8.count, 64 * 1024)
        let start = Date()
        let page = MarkdownPages.page(source)
        XCTAssertLessThan(Date().timeIntervalSince(start), 3)
        guard case .code(let code) = page.blocks[0].kind else { return XCTFail("Still a table") }
        XCTAssertTrue(code.isCut)
        // What is laid out is small, whatever arrives.
        XCTAssertLessThan(code.text.characters.count, CodeText.limit * (CodeText.columns + 2))
        XCTAssertFalse(TableText.fits(columns: 41, rows: 1))
        XCTAssertFalse(TableText.fits(columns: 40, rows: 100))
        XCTAssertTrue(TableText.fits(columns: 4, rows: 900))
    }

    func testALongTableShowsItsBeginning() {
        guard case .table(let table) = MarkdownPages.blocks("| 名称 | b |\n|---|---|\n" + (1...300).map { "| row \($0) | x |" }.joined(separator: "\n"))[0].kind else { return XCTFail("No table") }
        XCTAssertEqual(table.rows.count, TableText.cells / 2)
        XCTAssertEqual(table.total, 300)
        XCTAssertEqual(table.source?.split(separator: "\n").count, 301)
        XCTAssertTrue(table.source?.hasSuffix("row 300  x") == true)
    }

    func testAMessageOfTinyPiecesIsBounded() {
        func count(_ blocks: [MarkdownPages.Block]) -> Int {
            blocks.reduce(0) { sum, block in
                switch block.kind {
                case .quote(let inside): return sum + 1 + count(inside)
                case .list(let items): return sum + 1 + items.count
                default: return sum + 1
                }
            }
        }
        for piece in ["- a\n", "a\n\n", "> - a\n", "> a\n\n", "1. a\n\n", "# a\n"] {
            let text = String(repeating: piece, count: 64 * 1024 / piece.utf8.count), start = Date()
            let page = MarkdownPages.page(text)
            XCTAssertTrue(page.isCut, piece)
            XCTAssertLessThanOrEqual(count(page.blocks), MarkdownPages.most, piece)
            XCTAssertLessThan(Date().timeIntervalSince(start), 3, piece)
        }
        XCTAssertFalse(MarkdownPages.page(String(repeating: "- a\n", count: 300)).isCut)
        for text in [String(repeating: "<br>", count: 16_000), String(repeating: "[", count: 60_000) + "](x)", String(repeating: "**a** ", count: 10_000)] {
            let start = Date()
            _ = MarkdownPages.page(text)
            XCTAssertLessThan(Date().timeIntervalSince(start), 3)
        }
    }

    /// Review 20: nothing of a Mac stays after it was forgotten, also not from
    /// work that ends later.
    @MainActor func testCachesEndWithTheMac() async {
        let old = "- one\n- two \(UUID())"
        _ = MarkdownPages.page(old)
        _ = DiffRows.parsed("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+\(UUID())\n")
        XCTAssertTrue(MarkdownPages.isKept(old))
        Purge.run()
        XCTAssertFalse(MarkdownPages.isKept(old))
        let texts = (0..<400).map { "# \($0) \(UUID())\n\n" + String(repeating: "word `code` ", count: 200) }
        let epoch = Purge.epoch
        let work = Task { await MarkdownPages.prepare(texts, since: epoch) }
        try? await Task.sleep(for: .milliseconds(20))
        Purge.run()
        await work.value
        XCTAssertEqual(texts.filter(MarkdownPages.isKept).count, 0)
        // Work that was ordered before and begins after.
        await MarkdownPages.prepare(["# late"], since: epoch)
        _ = MarkdownPages.page("# late", since: epoch)
        XCTAssertFalse(MarkdownPages.isKept("# late"))
    }

    /// Second review, 14: a detail is asked for, the Mac is forgotten, then the
    /// answer arrives. Through the real store, with the demo as the Mac.
    @MainActor func testALateDetailIsNotKept() async throws {
        let store = AppStore(disk: TestDisk())
        store.startDemo(latency: .milliseconds(150))
        func until(_ isTrue: () -> Bool) async throws {
            for _ in 0..<200 where !isTrue() { try await Task.sleep(for: .milliseconds(20)) }
            XCTAssertTrue(isTrue())
        }
        try await until { store.sessions.contains { $0.id == "term_done" } }
        let chat = store.conversation("term_done")
        chat.open()
        try await until { !chat.isStale && chat.items.contains { $0.id == "edit" } }
        let item = try XCTUnwrap(chat.items.first { $0.id == "edit" })
        let diff = try await chat.detail(item).body

        // The answer in time is kept.
        let first = FeedMemory()
        first.load(item, from: chat)
        try await until { if case .diff? = first.detail(item, in: chat) { return true } else { return false } }
        XCTAssertTrue(DiffRows.isKept(diff))

        let second = FeedMemory()
        second.load(item, from: chat)
        Purge.run()
        XCTAssertFalse(DiffRows.isKept(diff))
        try await until { if case .diff? = second.detail(item, in: chat) { return true } else { return false } }
        XCTAssertFalse(DiffRows.isKept(diff), "Private text came back")
        store.endDemo()
    }

    /// Storing and emptying at the same moment, many times.
    @MainActor func testStoringAndForgettingAreOneAfterTheOther() async {
        let cache = PrivateCache<Int>("talk test", limit: 10_000)
        for round in 0..<400 {
            let epoch = Purge.epoch
            let work = Task.detached { for n in 0..<40 { cache.keep(n, for: "\(round) \(n)", since: epoch) } }
            if round % 2 == 0 { await Task.yield() }
            Purge.run()
            await work.value
            XCTAssertTrue((0..<40).allSatisfy { cache["\(round) \($0)"] == nil }, "round \(round)")
        }
        cache.keep(1, for: "now", since: Purge.epoch)
        XCTAssertEqual(cache["now"], 1)
        Purge.register("talk test") {}
    }

    func testQuotesHaveBlocks() {
        guard case .quote(let blocks) = MarkdownPages.blocks("x\n\n> ### 标题\n> - 一\n> - 二\n>\n> > 里面\n\ny")[1].kind else { return XCTFail("No quote") }
        XCTAssertEqual(blocks.count, 3)
        guard case .heading = blocks[0].kind, case .list(let items) = blocks[1].kind, case .quote = blocks[2].kind else { return XCTFail("Not parsed") }
        XCTAssertEqual(items.count, 2)
        guard case .quote(let one) = MarkdownPages.blocks("> **a** b")[0].kind, case .paragraph(let text) = one[0].kind else { return XCTFail("No quote") }
        XCTAssertEqual(String(text.characters), "a b")
    }

    func testColumnsShareTheWidth() {
        XCTAssertEqual(ColumnsLayout.fit([50, 60], into: 300, floor: 80), [50, 60])
        XCTAssertEqual(ColumnsLayout.fit([50, 400], into: 300, floor: 80), [50, 250])
        XCTAssertEqual(ColumnsLayout.fit([50, 130, 400], into: 350, floor: 80), [50, 130, 170])
        for width in [40, 120, 250, 330, 700] as [CGFloat] {
            let sum = ColumnsLayout.fit([155, 78, 65, 280], into: width, floor: 88).reduce(0, +)
            XCTAssertLessThanOrEqual(sum, max(width, 0) + 0.5)
        }
        XCTAssertEqual(ColumnsLayout.fit([], into: 100, floor: 80), [])
    }

    // MARK: Lines about work

    func testSummariesSayWhatWasDone() {
        let read = { (path: String) in self.tool(.read, "读取 " + (path as NSString).lastPathComponent, path) }
        XCTAssertEqual(FeedWords.summary([tool(.other, "调用工具"), read("~/.notes/plans/quiet-otter.md")]), "看了 quiet-otter.md")
        XCTAssertEqual(FeedWords.summary([read("a/b.swift"), read("c.swift")]), "看了 b.swift 和 c.swift")
        XCTAssertEqual(FeedWords.summary([read("a/b.swift"), read("a/b.swift")]), "看了 b.swift")
        XCTAssertEqual(FeedWords.summary([read("a"), read("b"), read("c")]), "看了 3 个文件")
        XCTAssertEqual(FeedWords.summary([tool(.run, "运行 rg", "rg x"), tool(.run, "运行 git", "git log")]), "运行了 rg、git")
        XCTAssertEqual(FeedWords.summary([tool(.run, "Run the tests", "swift test")]), "Run the tests")
        // Free words come last, because they are cut first.
        XCTAssertEqual(FeedWords.summary([tool(.run, "Run the tests", "swift test"), read("b.swift")]), "看了 b.swift，Run the tests")
        XCTAssertEqual(FeedWords.summary([tool(.run, "A", "a"), tool(.run, "B", "b"), read("b.swift")]), "运行了 2 条命令，看了 b.swift")
        XCTAssertEqual(FeedWords.summary([tool(.web, "查询网页", "https://www.example.com/a/b")]), "看了 example.com")
        XCTAssertEqual(FeedWords.summary([tool(.web, "查询网页", "swift cache")]), "在网上查了 swift cache")
        XCTAssertEqual(FeedWords.summary([tool(.other, "调用工具")]), "用了工具")
        XCTAssertEqual(FeedWords.done(tool(.run, "运行 swift", "swift test", state: .running)), "正在运行 swift")
        XCTAssertTrue(FeedWords.isBare([tool(.other, "调用工具")]))
        XCTAssertFalse(FeedWords.isBare([tool(.other, "调用工具"), tool(.run, "x", "y")]))
        XCTAssertEqual(FeedWords.failures([tool(.run, state: .cancelled)]), "没有运行")
        XCTAssertEqual(FeedWords.failures([tool(.run, state: .failed), tool(.run)]), "1 个失败")
        XCTAssertNil(FeedWords.failures([tool(.run)]))
    }

    func testChanges() {
        let one = FeedWords.change([edit("1", "/Users/anna/a/b.swift", 3, 1)])
        XCTAssertEqual(one, .init(title: "b.swift", folder: "~/a", added: 3, deleted: 1, isFile: true))
        XCTAssertEqual(FeedWords.change([edit("1", "a.swift", op: .create)]).remark, "新文件")
        XCTAssertEqual(FeedWords.change([edit("1", "a.swift"), edit("2", "a.swift")]).remark, "2 次")
        let many = FeedWords.change([edit("1", "a.swift", 2, 2), edit("2", "b.swift", 1, 0)])
        XCTAssertEqual(many.title, "改了 2 个文件")
        XCTAssertFalse(many.isFile)
        XCTAssertEqual(many.added, 3)
    }

    func testRowsOfChangesAndWorkers() {
        let same = FeedRow.build([edit("1", "a.swift"), edit("2", "a.swift")])
        XCTAssertEqual(same.map(\.id), ["1"])
        XCTAssertEqual(FeedRow.build([edit("1", "a.swift"), edit("2", "b.swift")]).map(\.id), ["1", "2"])
        // The third change folds them. The first one keeps its place.
        XCTAssertEqual(FeedRow.build([edit("1", "a"), edit("2", "b"), edit("3", "c"), edit("4", "d")]).map(\.id), ["1"])
        let done = (1...4).map { worker("\($0)", .finished, text: "ok") }
        XCTAssertEqual(FeedRow.build(Array(done.prefix(2))).count, 2)
        guard case .reports(let items)? = FeedRow.build(done).first else { return XCTFail("Not together") }
        XCTAssertEqual(items.count, 4)
        XCTAssertEqual(FeedRow.build([done[0], done[1], worker("9", .message, sub: "x"), done[2]]).count, 4)
    }

    /// Review 19: a thousand tools in a row took ten times as long as 250.
    func testNeighboursAreCollectedOnce() {
        func seconds(_ count: Int) -> TimeInterval {
            let items = (0..<count).map { tool(.run, "x", "y", id: "\($0)") }
            return (0..<5).map { _ in let start = Date(); XCTAssertEqual(FeedRow.build(items).count, 1); return Date().timeIntervalSince(start) }.min() ?? 0
        }
        _ = seconds(500)
        XCTAssertLessThan(seconds(8_000), max(0.0005, seconds(1_000)) * 24)
        // The rows are what they were.
        let mixed = [edit("1", "a"), edit("2", "b"), tool(.run, id: "3"), edit("4", "c"), edit("5", "c"), worker("6", .started), worker("7", .finished), worker("8", .finished), worker("9", .message, sub: "x")]
        XCTAssertEqual(FeedRow.build(mixed).map(\.id), ["1", "2", "group-3", "4", "group-6", "7", "8", "9"])
    }

    func testDeckKeepsPlacesAndTimes() {
        func said(_ id: String, _ kind: FeedItem.Kind, _ minutes: Int64) -> FeedItem { FeedItem(id: id, kind: kind, at: minutes * 60_000, text: "t") }
        let deck = FeedDeck([said("1", .user, 0), said("2", .assistant, 1), tool(.read, id: "3"), tool(.run, id: "4"), said("5", .user, 90), said("6", .assistant, 200), said("7", .user, 210)])
        XCTAssertEqual(deck.rows.count, 6)
        XCTAssertEqual(deck.place(of: "4"), 2)
        XCTAssertNil(deck.place(of: "x"))
        XCTAssertEqual(deck.lastAsk, 5)
        // Only a real pause, and only above a message by the user.
        XCTAssertEqual(deck.times, ["5": 90 * 60_000])
    }

    func testAsks() {
        XCTAssertEqual(FeedWords.ask("[Image #1] [Image #2] 去掉这条线"), .init(pictures: 2, text: "去掉这条线", isLong: false))
        XCTAssertEqual(FeedWords.ask("[Image #1]\n[Image: source: /tmp/a.png]\n看"), .init(pictures: 1, text: "看", isLong: false))
        XCTAssertEqual(FeedWords.ask("[Imagine] x").text, "[Imagine] x")
        XCTAssertTrue(FeedWords.ask(String(repeating: "字", count: 500)).isLong)
        XCTAssertTrue(FeedWords.ask(String(repeating: "a\n", count: 12)).isLong)
    }

    func testPlans() {
        XCTAssertEqual(FeedWords.plan("# 离线搜索\n\n1. 一").title, "计划：离线搜索")
        XCTAssertEqual(FeedWords.plan("# 离线搜索\n\n1. 一").body, "1. 一")
        XCTAssertEqual(FeedWords.plan("# Plan: offline\n\nx").title, "Plan: offline")
        XCTAssertEqual(FeedWords.plan("1. 一").title, "计划")
        let plan = "# Offline search\n\n1. Read the **index** on demand, the first page only\n2. Keep `200` pages on disk"
        XCTAssertTrue(FeedWords.isSamePlan(plan, plan))
        // Read from a screen it has other line ends and no signs: not the same text.
        XCTAssertFalse(FeedWords.isSamePlan(plan, "Offline search\n1. Read the index on demand, the\nfirst page only\n2. Keep 200 pages on disk"))
        // A part of it is not the plan.
        XCTAssertFalse(FeedWords.isSamePlan(plan, "the first page only\n2. Keep 200 pages"))
        // Another plan must never stand on a card that starts this one.
        XCTAssertFalse(FeedWords.isSamePlan(plan, "Offline search\n1. Delete the index\n2. Keep 200 pages on disk"))
        XCTAssertFalse(FeedWords.isSamePlan(plan, ""))
        XCTAssertFalse(FeedWords.isSamePlan("", ""))
    }

    /// Review 16: the same introduction, the same ending, another plan between.
    func testPlansThatDifferInTheMiddle() {
        let start = String(repeating: "Read the index on demand and keep the first page. ", count: 8)
        let end = String(repeating: "Then run all search tests three times. ", count: 8)
        XCTAssertFalse(FeedWords.isSamePlan("\(start)\n\n1. Keep the old table\n\n\(end)", "\(start)\n\n1. Drop the old table\n\n\(end)"))
        XCTAssertTrue(FeedWords.isSamePlan("\(start)\n\n1. Keep the old table\n\n\(end)", "\(start)\n\n1. Keep the old table\n\n\(end)\n"))
        // Signs that are not Markdown carry meaning.
        XCTAssertFalse(FeedWords.isSamePlan("Run rm build/* now", "Run rm build/ now"))
        XCTAssertFalse(FeedWords.isSamePlan("Keep x > 5", "Keep x < 5"))
        XCTAssertFalse(FeedWords.isSamePlan("Set it to -5", "Set it to 5"))
    }

    /// Second review, 10: only line ends and blanks at the very end do not count.
    func testAPlanIsComparedAsText() {
        for (a, b) in [("Set FOO=ab", "Set FOO=a b"), ("+ required", "- required"), ("* a", "- a"), ("a  b", "a b"), ("  a", "a"), ("a\n\nb", "a\nb"), ("a\nb", "a b"),
                       ("**a**", "a"), ("`a`", "a"), ("# a", "a"), ("\na", "a"), ("e\u{301}", "\u{e9}"), ("a\u{2028}b", "a\nb"), ("a\u{a0}", "a"), ("make \\\n  all", "make \\ \n  all")] {
            XCTAssertFalse(FeedWords.isSamePlan(a, b), "\(a.debugDescription) \(b.debugDescription)")
        }
        for (a, b) in [("a\nb", "a\r\nb"), ("a\nb", "a\rb"), ("a\nb\t", "a\nb"), ("a\n\n", "a"), ("a\n\nb", "a\r\n\r\nb\r\n")] {
            XCTAssertTrue(FeedWords.isSamePlan(a, b), "\(a.debugDescription) \(b.debugDescription)")
        }
        XCTAssertFalse(FeedWords.isSamePlan(" \n", "\n"))
    }

    func testSessionsWithoutARecord() {
        var card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: .idle, stateAt: 0, feed: .none)
        XCTAssertTrue(FeedWords.isFresh(card, .noRecord))
        XCTAssertTrue(FeedWords.isFresh(card, .unsupported))
        var busy = card
        busy.state = .working
        busy.stateAt = Date().linkMilliseconds - 5000
        XCTAssertTrue(FeedWords.isFresh(busy, .noRecord))
        busy.stateAt -= 60_000
        XCTAssertFalse(FeedWords.isFresh(busy, .noRecord), "It works, so there is something that cannot be read")
        XCTAssertFalse(FeedWords.isFresh(card, .ambiguous))
        card.lastItem = "x"
        XCTAssertFalse(FeedWords.isFresh(card, .noRecord))
        card.state = .working
        XCTAssertEqual(FeedWords.turn(.idle, card, hasRecord: false), .working)
        XCTAssertEqual(FeedWords.turn(.idle, card, hasRecord: true), .idle)
        // Only the workers are busy.
        card.crew = CrewCounts(running: 2, waiting: 0, done: 0, failed: 0)
        XCTAssertEqual(FeedWords.turn(.idle, card, hasRecord: false), .idle)
        card.turn = .working
        XCTAssertEqual(FeedWords.turn(.idle, card, hasRecord: false), .working)
    }

    func testTimes() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        let now = Date(timeIntervalSince1970: 20 * 86_400 + 40_000)
        func time(_ seconds: Double) -> String { FeedWords.time(Int64(seconds * 1000), now: now, calendar: calendar) }
        XCTAssertEqual(time(20 * 86_400 + 3_660), "1:01")
        XCTAssertEqual(time(19 * 86_400 + 3_660), "昨天 1:01")
        XCTAssertEqual(time(10 * 86_400 + 3_660), "1月11日 1:01")
        XCTAssertEqual(FeedWords.latest(new: 0, waits: false), "回到最新")
        XCTAssertEqual(FeedWords.latest(new: 3, waits: false), "3 条新内容")
        XCTAssertEqual(FeedWords.latest(new: 3, waits: true), "有事等你")
    }

    // MARK: Messages that did not arrive

    private func sent(_ delivery: Delivery, code: String? = nil, recorded: Bool = false, twice: Bool = false, message: String? = nil) -> FeedItem {
        var item = FeedItem(id: "a", kind: .user, text: "t", nonce: "n")
        item.delivery = delivery
        item.deliveryCode = code
        item.recorded = recorded
        item.mayDuplicate = twice
        item.deliveryMessage = message
        return item
    }

    func testAMessageNeverGoesToAnotherProgram() {
        let changed = SendTrouble(sent(.failed("x"), code: "changed", message: "这里换成了别的程序"), recovery: .draftOnly)
        XCTAssertEqual(changed?.reason, "这里换成了别的程序")
        XCTAssertEqual(changed?.steps, [.putBack, .discard])
        // The same assistant with a new conversation: the user decides.
        XCTAssertEqual(SendTrouble(sent(.failed("x"), code: "changed"), recovery: .retarget)?.steps, [.anyway, .putBack, .discard])
        XCTAssertEqual(SendTrouble(sent(.failed("x"), code: "draft"), recovery: .retry)?.steps, [.again(twice: false), .putBack, .terminal])
        XCTAssertEqual(SendTrouble.title(.again(twice: false), code: "draft"), "再试一次")
        XCTAssertEqual(SendTrouble(sent(.unknown, twice: true), recovery: .retry)?.steps, [.again(twice: true), .putBack, .terminal])
        for recovery in [Conversation.Recovery.draftOnly, .retarget] {
            let steps = SendTrouble(sent(.unknown, twice: true), recovery: recovery)?.steps ?? []
            XCTAssertFalse(steps.contains(.again(twice: true)) || steps.contains(.again(twice: false)))
        }
    }

    func testARecordedMessageIsNotOfferedAgain() {
        for delivery in [Delivery.unknown, .failed("x")] {
            let trouble = SendTrouble(sent(delivery, recorded: true, twice: true), recovery: .retry)
            XCTAssertEqual(trouble?.steps, [])
            XCTAssertEqual(trouble?.isQuiet, true)
        }
        for delivery in [Delivery.queued, .sending, .delivered] { XCTAssertNil(SendTrouble(sent(delivery), recovery: nil)) }
    }

    // MARK: Composer

    func testQuotes() {
        XCTAssertEqual(FeedMemory.quoted("a\n\nb\n", before: ""), "> a\n>\n> b\n")
        XCTAssertEqual(FeedMemory.quoted("a", before: "x"), "x\n> a\n")
        XCTAssertEqual(FeedMemory.quoted((1...20).map(String.init).joined(separator: "\n"), before: "").split(separator: "\n").count, 13)
    }

    func testPastedText() {
        XCTAssertEqual(PastedText.clean("a\tb\r\nc\rd\u{0}e"), "a    b\nc\nde")
        XCTAssertEqual(PastedText.clean("中文 😀\nx"), "中文 😀\nx")
        XCTAssertNil(InputRule.issue(PastedText.clean("if x {\n\treturn\n}"), submit: true))
    }

    @MainActor func testKeysOfAHardwareKeyboard() {
        let editor = MessageEditor.EditorView()
        XCTAssertFalse(editor.pressed(.keyboardReturnOrEnter, []), "Nobody listens")
        var sent = 0
        editor.onReturn = { sent += 1 }
        XCTAssertTrue(editor.pressed(.keyboardReturnOrEnter, []))
        XCTAssertTrue(editor.pressed(.keyboardReturnOrEnter, .command))
        XCTAssertTrue(editor.pressed(.keypadEnter, .numericPad))
        XCTAssertEqual(sent, 3)
        XCTAssertTrue(editor.pressed(.keyboardReturnOrEnter, .shift))
        XCTAssertEqual(editor.text, "\n")
        XCTAssertEqual(sent, 3)
        XCTAssertFalse(editor.pressed(.keyboardA, []))
        // Pinyin first.
        editor.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        XCTAssertFalse(editor.pressed(.keyboardReturnOrEnter, []))
        XCTAssertEqual(sent, 3)
    }

    // MARK: For whom a draft is

    private func session(_ agent: AgentKind, _ state: SessionCard.State = .idle, key: String = "k", prompt: Prompt? = nil) -> SessionCard {
        SessionCard(id: "a", agent: agent, title: "t", folder: "f", state: state, stateAt: 0, feed: agent == .shell ? .none : .ready, key: key, prompt: prompt)
    }

    /// Review 3: written for Claude, Claude ends, a shell stands there.
    func testADraftIsOnlyForItsAssistant() {
        func rules(_ card: SessionCard, _ target: DraftTarget) -> ComposerRules {
            ComposerRules(card: card, turn: .idle, draft: "delete the old files", online: true, marked: false, target: target)
        }
        XCTAssertEqual(rules(session(.claude), .same).send, .message)
        for target in [DraftTarget.shell, .otherAgent(.claude), .newConversation] { XCTAssertNil(rules(session(.codex), target).send) }
        // A shell gets nothing, whatever the target says.
        for target in [DraftTarget.same, .shell] {
            XCTAssertNil(rules(session(.shell, .shell), target).send)
            XCTAssertEqual(rules(session(.shell, .shell), target).placeholder, "助手已经退出，这里只剩终端")
        }
        // Not as an answer to the request of somebody else either.
        let prompt = Prompt(id: "p", fp: "f", kind: .text, title: "?", options: [], freeText: true, assurance: .checked)
        XCTAssertEqual(rules(session(.codex, .needsYou, prompt: prompt), .same).send, .answer)
        XCTAssertNil(rules(session(.codex, .needsYou, prompt: prompt), .otherAgent(.claude)).send)
    }

    func testTheComposerSaysForWhomTheDraftIs() {
        func owner(_ target: DraftTarget, _ agent: AgentKind, leftBy: AgentKind? = nil, draft: String = "x") -> DraftOwner? {
            DraftOwner(target, card: session(agent), leftBy: leftBy, draft: draft)
        }
        XCTAssertNil(owner(.same, .claude))
        XCTAssertNil(owner(.otherAgent(.claude), .codex, draft: " \n"))
        XCTAssertEqual(owner(.otherAgent(.claude), .codex)?.sentence, "这段话是写给 Claude Code 的，现在这里是 Codex。")
        XCTAssertEqual(owner(.otherAgent(.claude), .codex)?.action, "发给现在的助手")
        XCTAssertEqual(owner(.newConversation, .claude)?.way, .adopt)
        // From a shell there is no way to send, only to take the words along.
        let shell = owner(.shell, .shell, leftBy: .claude)
        XCTAssertTrue(shell?.sentence.hasPrefix("这段话是写给 Claude Code 的。") == true)
        XCTAssertNotNil(owner(.shell, .shell))
        XCTAssertEqual(shell?.way, .copy)
        XCTAssertTrue(shell?.sentence.contains("不能从这里发") == true)
        XCTAssertEqual(owner(.otherAgent(.claude), .shell)?.way, .copy)
    }

    // MARK: Pinyin and text that comes back

    func testBothSidesOfADraftAreKept() {
        // Nothing happened meanwhile.
        XCTAssertEqual(DraftJoin.merge(stored: "ni", seen: "ni", now: "你"), "你")
        XCTAssertEqual(DraftJoin.merge(stored: "abc", seen: "abc", now: ""), "")
        // Returned text stands in front, a quote behind.
        XCTAssertEqual(DraftJoin.merge(stored: "first task\nni", seen: "ni", now: "你"), "first task\n你")
        XCTAssertEqual(DraftJoin.merge(stored: "ni\n> quote\n", seen: "ni", now: "你好"), "你好\n> quote\n")
        XCTAssertEqual(DraftJoin.merge(stored: "first task", seen: "", now: "n"), "first task\nn")
        // It was sent in the meantime.
        XCTAssertEqual(DraftJoin.merge(stored: "", seen: "hello", now: "hello!"), "!")
        XCTAssertEqual(DraftJoin.merge(stored: "other", seen: "abc", now: "xyz"), "other\nxyz")
    }

    /// Review 10, with the real text view: text comes back while Pinyin is open.
    @MainActor func testReturnedTextSurvivesComposition() {
        final class Box { var draft = ""; var isComposing = false }
        let box = Box(), focus = EditorFocus(), view = MessageEditor.EditorView()
        let coordinator = MessageEditor.Coordinator(text: Binding { box.draft } set: { box.draft = $0 }, focus: focus)
        var waiting: String?
        coordinator.composing = { isComposing in
            box.isComposing = isComposing
            // What the core does when composing ends.
            if !isComposing, let text = waiting { box.draft = box.draft.isEmpty ? text : text + "\n" + box.draft; waiting = nil }
        }
        view.delegate = coordinator
        view.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        coordinator.textViewDidChange(view)
        XCTAssertTrue(focus.isMarked && box.isComposing)
        waiting = "first task"
        view.setMarkedText("nihao", selectedRange: NSRange(location: 5, length: 0))
        coordinator.textViewDidChange(view)
        // A quote of the terminal is written at once.
        box.draft += "\n> quote"
        view.setMarkedText("你好", selectedRange: NSRange(location: 2, length: 0))
        view.unmarkText()
        coordinator.textViewDidChangeSelection(view)
        coordinator.textViewDidChange(view)
        XCTAssertFalse(focus.isMarked || box.isComposing)
        XCTAssertEqual(box.draft, "first task\n你好\n> quote")
        // Another letter before the view shows it.
        view.text = "你好!"
        coordinator.textViewDidChange(view)
        XCTAssertEqual(box.draft, "first task\n你好!\n> quote")
    }

    func testComposerSaysWhereItStands() {
        let card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: .idle, stateAt: 0, feed: .ready)
        func rules(online: Bool = true, gone: Bool = false, turn: Turn = .idle) -> ComposerRules {
            ComposerRules(card: card, turn: turn, draft: "x", online: online, marked: false, gone: gone)
        }
        XCTAssertEqual(rules().placeholder, "回一句")
        XCTAssertEqual(rules(turn: .working).placeholder, "补充一句")
        XCTAssertEqual(rules(online: false).placeholder, "先写好，连上后送出")
        XCTAssertEqual(rules(online: false).send, .message)
        XCTAssertNil(rules(gone: true).send)
    }

    // MARK: Crew

    private func member(_ id: String, _ state: Worker.State, verdict: Worker.Verdict? = nil, round: Int = 1) -> Worker {
        Worker(id: id, name: id, backend: .codex, task: "t", state: state, startedAt: 0, roundAt: 0, round: round, verdict: verdict)
    }

    func testCrewGroups() {
        let crew = CrewState(run: nil, workers: [member("a", .done, verdict: .accepted), member("b", .running), member("c", .failed), member("d", .waiting),
                                                 member("e", .done, verdict: .rework), member("f", .done), member("g", .stopped)], confirmedAt: Date())
        XCTAssertEqual(CrewWords.groups(crew).map { $0.workers.map(\.id) }, [["b"], ["d"], ["c", "g"], ["e", "f", "a"]])
        XCTAssertEqual(CrewWords.headline(crew), "1 个在跑，1 个在等，4 个已完成，1 个没做完")
        XCTAssertEqual(CrewWords.state(member("x", .running, round: 2)), "返工中")
        XCTAssertNil(CrewWords.state(member("x", .running)))
        XCTAssertEqual(CrewWords.state(member("x", .done, verdict: .rework)), "等返工")
        XCTAssertEqual(CrewWords.state(member("x", .done, verdict: .reassigned)), "已转交")
    }

    func testCrewEvents() {
        XCTAssertEqual(CrewWords.event(worker("1", .finished, text: "## 结果\n\n**28 个**图标都换了")), "Fermi 交回：结果")
        XCTAssertEqual(CrewWords.event(worker("1", .finished)), "Fermi 交回了结果")
        XCTAssertEqual(CrewWords.event(worker("1", .message, sub: "改短")), "补充给 Fermi：改短")
        XCTAssertEqual(CrewWords.event(worker("1", .message, text: "要不要保留？")), "Fermi 问主会话：要不要保留？")
        XCTAssertEqual(CrewWords.event(worker("1", .started, sub: "Fermi")), "派出 Fermi")
        XCTAssertEqual(CrewWords.firstLine("- `a` in /Users/anna/x\nb"), "a in ~/x")
        XCTAssertNil(CrewWords.firstLine("---\n\n"))
    }
}

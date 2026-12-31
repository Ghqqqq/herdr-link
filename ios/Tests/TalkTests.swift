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
        XCTAssertEqual(source("改好 [Cache.swift](/Users/anna/a/Cache.swift:42)。"), "改好 [Cache.swift:42](macfile://page?path=/Users/anna/a/Cache.swift&line=42)。")
        XCTAssertEqual(source("[`a.ts`](src/a.ts#L7) [b.ts:3](b.ts:3)"), "[`a.ts:7`](macfile://page?path=src/a.ts&line=7) [b.ts:3](macfile://page?path=b.ts&line=3)")
        XCTAssertEqual(source("see [the notes](docs/notes.md)"), "see [the notes](macfile://page?path=docs/notes.md)")
        // Images stay links too, even with no label.
        XCTAssertEqual(source("![](shots/a.png)"), "[a.png](macfile://page?path=shots/a.png)")
        XCTAssertEqual(source("[top](#top)"), "top")
        for text in ["[a](https://a.b/c)", "[a](http://localhost:5173)", "[a](mailto:a@b.c)", "`[a](b.swift)`", "```\n[a](b.swift)\n```", "[a] (b)", "a[0](1", "[ ] task"] { XCTAssertEqual(source(text), text) }
        XCTAssertEqual(source("```\n[a](b.c)\n```\n[a.c](b/a.c)"), "```\n[a](b.c)\n```\n[a.c](macfile://page?path=b/a.c)")
    }

    func testMarkdownSourceTitlesAndRefusedLinks() {
        let source = MarkdownSource.plainLinks
        XCTAssertEqual(source(#"[src/main.py](backend/src/main.py "Backend")"#),
                       "[src/main.py](macfile://page?path=backend/src/main.py)")
        XCTAssertEqual(source(#"[src/main.py](<backend/src/main.py> 'Backend')"#),
                       "[src/main.py](macfile://page?path=backend/src/main.py)")
        XCTAssertEqual(source(#"[src/main.py](/etc/hosts)"#), "[src/main.py](/etc/hosts)")
        for (sample, wantCode) in [(#"[src/main.py](/etc/hosts)"#, false), (#"[`src/main.py`](/etc/hosts)"#, true)] {
            guard case .paragraph(let text)? = MarkdownPages.blocks(sample).first?.kind else { return XCTFail(sample) }
            XCTAssertEqual(String(text.characters).replacingOccurrences(of: "\u{2060}", with: ""), "src/main.py", sample)
            XCTAssertTrue(text.runs.allSatisfy { $0.link == nil }, sample)
            XCTAssertEqual(text.runs.contains { $0.inlinePresentationIntent?.contains(.code) == true }, wantCode, sample)
        }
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

    func testMarkdownProseAngleBracketsStayVerbatim() {
        for sample in ["Add #include <stdio.h>", "Usage: convert <input.json> <output.csv>"] {
            guard case .paragraph(let text)? = MarkdownPages.blocks(sample).first?.kind else { return XCTFail(sample) }
            XCTAssertEqual(String(text.characters), sample, sample)
            XCTAssertTrue(text.runs.allSatisfy { $0.link == nil }, sample)
        }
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
        XCTAssertEqual(table.rows.count, 8)
        XCTAssertEqual(table.total, 300)
        XCTAssertEqual(table.source?.split(separator: "\n").count, 301)
        XCTAssertTrue(table.source?.hasSuffix("row 300  x") == true)
    }

    func testPreviewTablesKeepTheGridAndLinksPastTheFirstPiece() throws {
        let header = "| 名称 | 位置 |\n|---|---|\n"
        let rows = (1...300).map { "| 项目 \($0) | \($0 == 9 || $0 == 300 ? "[说明](guide.md)" : "ok") |" }
        for count in [9, 300] {
            guard case .table(let table) = MarkdownPages.blocks(header + rows.prefix(count).joined(separator: "\n"))[0].kind else { return XCTFail("No table") }
            XCTAssertEqual(table.gridRows(whole: false)?.count, 8)
            let urls: [URL]
            if count == 9 {
                let grid = try XCTUnwrap(table.gridRows(whole: true))
                XCTAssertEqual(grid.count, 9)
                urls = grid[8][1].runs.compactMap(\.link)
            } else {
                XCTAssertNil(table.gridRows(whole: true))
                let parts = table.full.parts
                XCTAssertTrue(String(try XCTUnwrap(parts.last).characters).contains("项目 300"))
                urls = try XCTUnwrap(parts.last).runs.compactMap(\.link)
            }
            XCTAssertEqual(urls.compactMap { MacFile(url: $0)?.resolved(beside: "docs/report.md")?.path }, ["docs/guide.md"])
        }
    }

    @MainActor func testOriginalCellsAndAddressesInTheTableReader() throws {
        let url = "https://example.org/guide?id=2&step=3", path = "/tmp/build/fixture/Modules/Search/VeryLongFileName.swift"
        let lines = (1...120).map { "| row \($0) | " + ($0 == 120 ? "[参考](\(url))" : $0 == 119 ? "`\(path)`" : "ok") + " |" }
        for count in [2, 120] {
            let source = "| 名称 | 位置 |\n|---|---|\n" + lines.suffix(count).joined(separator: "\n")
            guard case .table(let table) = MarkdownPages.blocks(source)[0].kind,
                  case .table(let opened) = table.whole.kind else { return XCTFail("No table") }
            XCTAssertEqual(table.rows.count, min(8, count))
            XCTAssertEqual(opened.total, count)
            XCTAssertTrue(opened.full.text.contains(path))
            XCTAssertTrue(opened.full.text.contains(url))
            XCTAssertFalse(opened.full.text.contains("\u{2060}"))
            for wraps in [false, true] {
                let text = TextReader(source: opened.full.text, style: .table(opened), wraps: wraps, quote: { _ in }).attributed
                let plain = text.string as NSString, link = plain.range(of: "参考")
                XCTAssertTrue(text.string.contains(path))
                XCTAssertNotEqual(link.location, NSNotFound)
                if link.location != NSNotFound { XCTAssertEqual((text.attribute(.link, at: link.location, effectiveRange: nil) as? URL)?.absoluteString, url) }
                if wraps { XCTAssertTrue(text.string.contains("名称：row 120\n位置：参考")) }
                else { XCTAssertEqual(text.string, table.full.text) }
            }
        }
    }

    @MainActor func testSelectTwoTabbedLinesFromTheThirdBlockAndOneChange() throws {
        func selection(_ source: String, _ language: String?, _ words: String) throws -> String? {
            let view = TextReader.QuotingTextView()
            view.isEditable = false
            view.attributedText = TextReader(source: source, style: .code(language), wraps: false, quote: { _ in }).attributed
            let range = (source as NSString).range(of: words)
            guard range.location != NSNotFound else { XCTFail("Missing selection"); return nil }
            view.selectedRange = range
            return view.text(in: try XCTUnwrap(view.selectedTextRange))
        }
        let two = "\tlet a = 1\n\t\tprint(a)", source = "before\n\(two)\nafter"
        let blocks = MarkdownPages.blocks(["one", "two", source].map { "```swift\n\($0)\n```" }.joined(separator: "\n\n"))
        guard blocks.count == 3, case .code(let code) = blocks[2].kind, case .code(let text, let language) = code.whole.kind else { return XCTFail("No code") }
        XCTAssertEqual(text, source)
        XCTAssertEqual(try selection(text, language, two), two)
        let change = "+\tlet a = 2"
        let diff = DiffRows("@@ -1 +1 @@\n-\tlet a = 1\n\(change)\n")
        XCTAssertEqual(try selection(diff.source, "diff", change), change)
    }

    func testADraftIsCopiedAsItWasWritten() throws {
        let body = "[说明](notes:1) 在 `/Users/anna/a/b.swift`\n\n> 引用\n\n![图](/tmp/a.png)"
        let text = "好了。\n\n:::writing{variant=\"document\" title=\"周报\"}\n\(body)\n:::"
        let page = MarkdownPages.page(text)
        XCTAssertTrue(page.hasDrafts)
        XCTAssertEqual(page.pictures, ["/tmp/a.png"])
        XCTAssertTrue(page.linksMac)
        guard case .draft(let draft, let blocks)? = page.blocks.last?.kind else { return XCTFail("No draft") }
        XCTAssertEqual(draft.text, body)
        XCTAssertEqual(blocks.count, 3)
        XCTAssertFalse(MarkdownPages.page("好了。").hasDrafts)
        XCTAssertNil(FoundWords.hidden(["周报"], in: page, of: text))
        // Nothing may be missing from what is approved.
        XCTAssertFalse(PlanPage.isExact(text))
        let long = MarkdownPages.page(":::writing{title=\"a\"}\n" + String(repeating: "- a\n", count: 3_000) + ":::")
        XCTAssertTrue(long.isCut)
    }

    /// `HL_SHOTS`: a folder for the pictures.
    @MainActor func testADraftOnTheScreen() async throws {
        let folder = ProcessInfo.processInfo.environment["HL_SHOTS"]
        for dark in [false, true] {
            let stage = try Stage(dark: dark)
            stage.show([stage.card(agent: .codex, prompt: nil, state: .done)])
            stage.app.router.open("term_a")
            stage.channel.snapshot("term_a", items: [
                FeedItem(id: "u1", kind: .user, at: 1, text: "总结一下 changelog，准备发给训练侧"),
                FeedItem(id: "i1", kind: .assistant, at: 2, text: """
                可以直接发：

                :::writing{variant="chat_message" id="83621" title="示例项目中规模更新通知"}
                [example-harness](https://example.org) 的 master 分支已完成一次**中规模更新（`47fc363`）**，主要提升长任务的稳定性。

                - **新增工具调用死循环保护**　连续第 3 轮提醒，第 6 轮暂停。
                - **增强错误识别**　覆盖参数格式。

                ```sh
                make check
                ```
                :::

                要不要再短一点？
                """)
            ])
            try await stage.wait(1.2)
            let picture = stage.picture()
            XCTAssertGreaterThan(picture.size.width, 0)
            if let folder { try picture.pngData()?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("draft-\(dark ? "dark" : "light").png")) }
        }
    }

    func testOnlyFailureNoticesCarryKnownReasons() throws {
        func item(_ kind: String, _ notice: String, _ reason: String) throws -> FeedItem {
            try JSONDecoder().decode(FeedItem.self, from: Data(#"{"id":"n","kind":"\#(kind)","notice":"\#(notice)","reason":"\#(reason)","text":"执行出错，请在终端里查看"}"#.utf8))
        }
        let limit = try item("notice", "error", "limit"), temporary = try item("notice", "error", "temporary")
        XCTAssertEqual(FeedWords.failure(limit), "已达到使用限额")
        XCTAssertEqual(FeedWords.failure(temporary), "服务暂时不可用，稍后再试")
        XCTAssertEqual(FeedWords.failure(try item("notice", "error", "other")), "执行出错，请在终端里查看")
        XCTAssertNil(try item("notice", "interrupted", "limit").reason)
        XCTAssertNil(try item("assistant", "error", "limit").reason)
        XCTAssertEqual(try JSONDecoder().decode(FeedItem.self, from: JSONEncoder().encode(limit)), limit)
    }

    func testLiveLinesAndAQuietCommand() {
        XCTAssertEqual(FeedWords.live(["first", "wrapped", "last"], activity: "running"), ["first", "wrapped", "last"])
        XCTAssertEqual(FeedWords.live(["  "], activity: "building"), ["building"])
        XCTAssertEqual(FeedWords.live([], activity: nil), ["正在处理"])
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
        XCTAssertEqual(FeedWords.failures([tool(.run, state: .cancelled)]), "没有完成")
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

    func testOnlyAppliedChangesCountOnTheLineAndInVoiceOver() {
        let applied = edit("done", "work/new.swift", 3, 1)
        for (state, words) in [(FeedItem.State.cancelled, "已取消"), (.running, "等待结果"), (.failed, "没改成")] {
            var deletion = edit("proposal", "work/old.swift", 0, 22, op: .delete)
            deletion.state = state
            let one = FeedWords.change([deletion])
            XCTAssertEqual(one.title, "old.swift")
            XCTAssertEqual(one.added, 0)
            XCTAssertEqual(one.deleted, 0)
            let spoken = FeedWords.spoken(one)
            XCTAssertTrue(spoken.contains(words), spoken)
            XCTAssertFalse(spoken.contains("已删除"), spoken)
            XCTAssertFalse(spoken.contains(" 行"), spoken)
            let mixed = FeedWords.change([deletion, applied])
            XCTAssertEqual(mixed.title, "new.swift")
            XCTAssertEqual(mixed.added, 3)
            XCTAssertEqual(mixed.deleted, 1)
            let summary = FeedWords.spoken(mixed)
            XCTAssertTrue(summary.contains(words), summary)
            XCTAssertTrue(summary.contains("新增 3 行，删除 1 行"), summary)
            var same = applied
            same.state = state
            let twice = FeedWords.change([applied, same])
            XCTAssertNotEqual(twice.remark, "2 次")
            XCTAssertEqual(twice.added, 3)
            XCTAssertTrue(FeedWords.spoken(twice).contains(words))
        }
        var legacy = applied
        legacy.state = nil
        XCTAssertEqual(FeedWords.change([legacy]), FeedWords.change([applied]))
    }

    /// UX06. A line opens only when there is something behind it, and two files with one name are told apart.
    func testChangesSayWhatTheyAre() {
        func edit(_ paths: [String], more: Bool?) -> FeedItem {
            FeedItem(id: paths.joined(), kind: .edit, files: paths.map { .init(path: $0, add: 0, del: 0, op: .update) }, more: more)
        }
        XCTAssertFalse(FeedWords.canOpen([edit(["/Users/anna/work/a.swift"], more: false)]))
        XCTAssertFalse(FeedWords.canOpen([edit(["/Users/anna/work/a.swift"], more: nil)]))
        XCTAssertTrue(FeedWords.canOpen([edit(["/Users/anna/work/a.swift"], more: true)]))
        XCTAssertTrue(FeedWords.canOpen([edit(["/Users/anna/work/a.swift", "/Users/anna/work/b.swift"], more: false)]))
        let one = FeedWords.spoken(FeedWords.change([edit(["/Users/anna/work/one/index.ts"], more: true)]))
        let two = FeedWords.spoken(FeedWords.change([edit(["/Users/anna/work/two/index.ts"], more: true)]))
        XCTAssertNotEqual(one, two)
        XCTAssertTrue(one.hasPrefix("index.ts，在 "), one)
    }

    func testLongChangesBreakIntoPieces() {
        let line = String(repeating: "长", count: 1_500) + "end", raw = "--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n short\n+\(line)\n"
        let diff = DiffRows(raw), pieces = diff.pieces
        XCTAssertEqual(diff.source, raw)
        XCTAssertEqual(pieces.map(\.text), ["short"] + [600, 600, 303].reduce(into: [String]()) { parts, count in
            parts.append(String(line.dropFirst(parts.reduce(0) { $0 + $1.count }).prefix(count)))
        })
        XCTAssertEqual(pieces.map(\.isMore), [false, false, true, true])
        XCTAssertEqual(pieces.map(\.number), [1, 2, nil, nil])
        XCTAssertEqual(pieces.map(\.lineID), [diff.rows[0].id] + Array(repeating: diff.rows[1].id, count: 3))
        XCTAssertEqual(Set(pieces.map(\.id)).count, pieces.count)
        XCTAssertEqual(DiffRows("@@ -1 +1 @@\n-a\n+b\n").pieces.count, 2)
    }

    /// Each kind for itself: whoever wants broken code does not want broken tables.
    func testTheReaderRemembersHowLinesBreak() {
        guard case .table(let table) = MarkdownPages.blocks("| a |\n|---|\n| 1 |")[0].kind else { return XCTFail("No table") }
        let kinds: [Reading.Kind] = [.output("a"), .code("a", language: nil), table.whole.kind, .diff(DiffRows("a"))]
        defer { for kind in kinds { UserDefaults.standard.removeObject(forKey: "readerWraps." + (kind.name ?? "")) } }
        XCTAssertEqual(kinds.map(\.wraps), [true, false, false, false])
        kinds[1].wraps = true
        kinds[0].wraps = false
        XCTAssertEqual(kinds.map(\.wraps), [false, true, false, false])
        XCTAssertTrue(Reading.Kind.words("a").wraps)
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

    func testClippedMessagesKeepTheWarningThroughTheWireAndCache() throws {
        for kind in ["user", "assistant"] {
            let text = String(repeating: "字", count: 21_845)
            let wire = #"{"id":"m","kind":"\#(kind)","text":"\#(text)","clipped":true}"#
            let item = try JSONDecoder().decode(FeedItem.self, from: Data(wire.utf8))
            let old = FeedItem(id: "m", kind: try XCTUnwrap(.init(rawValue: kind)), text: text)
            XCTAssertNotEqual(item, old, "The row must change even if only the flag changed")
            XCTAssertEqual(item.text, text)
            let encoded = try JSONEncoder().encode(item)
            let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
            XCTAssertEqual(fields["clipped"] as? Bool, true)
            XCTAssertEqual(try JSONDecoder().decode(FeedItem.self, from: encoded), item)
            XCTAssertFalse(String(decoding: try JSONEncoder().encode(old), as: UTF8.self).contains("clipped"))
            XCTAssertEqual(FeedWords.copy(text, clipped: item.clipped == true), text + "\n\n（其余内容在 Mac 上）")
            XCTAssertEqual(FeedWords.copy(text, clipped: old.clipped == true), text)
        }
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

    @MainActor func testEditorHeightAfterLargePasteAndEdits() throws {
        let editor = MessageEditor.EditorView()
        editor.font = .systemFont(ofSize: 17)
        let font = try XCTUnwrap(editor.font)
        editor.text = String(repeating: "text\n", count: 4000)
        let inset = editor.textContainerInset.top + editor.textContainerInset.bottom
        XCTAssertEqual(editor.height(for: 320, maxLines: 5), (5 * font.lineHeight + inset).rounded(.up))
        XCTAssertEqual(editor.height(for: 320, maxLines: 3), (3 * font.lineHeight + inset).rounded(.up))
        editor.text = "short"
        let short = editor.height(for: 320, maxLines: 5)
        XCTAssertLessThan(short, 2 * font.lineHeight + inset)
        editor.insertText(String(repeating: " word", count: 12))
        let wide = editor.height(for: 320, maxLines: 5)
        XCTAssertGreaterThan(wide, short)
        XCTAssertGreaterThan(editor.height(for: 80, maxLines: 5), wide)
        editor.font = .systemFont(ofSize: 27)
        XCTAssertGreaterThan(editor.height(for: 80, maxLines: 5), 5 * font.lineHeight + inset)
        editor.text = ""
        let empty = editor.height(for: 80, maxLines: 5)
        editor.setMarkedText("pin yin pin yin pin yin", selectedRange: NSRange(location: 2, length: 0))
        XCTAssertGreaterThan(editor.height(for: 80, maxLines: 5), empty)
        editor.unmarkText()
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

    /// What has come while another conversation was open is there at once. It faded in over an empty page.
    func testOnlyNewsMovesIn() {
        let answer = FeedRow.assistant(FeedItem(id: "a", kind: .assistant, text: "x"))
        let mine = FeedRow.user(FeedItem(id: "l", kind: .user, text: "x", nonce: "n", delivery: .queued), last: true)
        XCTAssertFalse(FeedView.moves(answer, isFollowing: false))
        XCTAssertTrue(FeedView.moves(answer, isFollowing: true))
        XCTAssertTrue(FeedView.moves(mine, isFollowing: false))
        XCTAssertFalse(FeedView.moves(nil, isFollowing: false))
    }

    @MainActor func testASmallExpansionKeepsFollowingTheNewestMessage() throws {
        let memory = FeedMemory(), keeper = memory.keeper
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.first as? UIWindowScene)
        let window = UIWindow(windowScene: scene)
        let scroll = UIScrollView(frame: CGRect(x: 0, y: 0, width: 300, height: 500))
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.contentSize = CGSize(width: 300, height: 2_000)
        window.rootViewController = UIViewController()
        window.rootViewController?.view.addSubview(scroll)
        window.isHidden = false
        defer { window.isHidden = true }
        scroll.addSubview(FeedProbe.ProbeView(keeper))
        XCTAssertEqual(scroll.contentOffset.y, 1_500, accuracy: 1)
        memory.toggle("small")
        scroll.contentSize.height += 48
        XCTAssertFalse(keeper.isReading)
        scroll.contentSize.height += 500
        XCTAssertEqual(scroll.contentOffset.y, 2_048, accuracy: 1)
        keeper.restore(.init(row: "above", depth: 0, height: 100))
        scroll.contentOffset.y = 1_000
        memory.toggle("small")
        scroll.contentSize.height += 48
        XCTAssertEqual(scroll.contentOffset.y, 1_000, accuracy: 1, "A reader who scrolled up stays there")
    }

    /// UX01. The page stands at its place before anything is drawn. Otherwise it jumps while the column still slides.
    @MainActor func testAPlaceIsThereInTheFirstPicture() throws {
        struct Page: View {
            let keeper: FeedKeeper
            var body: some View {
                ScrollView {
                    VStack(spacing: 0) {
                        FeedProbe(keeper: keeper).frame(width: 0, height: 0)
                        ForEach(0..<30, id: \.self) { row in
                            Color.gray.frame(height: 100).onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { keeper.place("r\(row)", at: $0) }
                        }
                    }
                    .coordinateSpace(.named("feed"))
                }
            }
        }
        func offset(_ keeper: FeedKeeper, after change: () -> Void = {}) throws -> CGFloat {
            let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.first as? UIWindowScene), window = UIWindow(windowScene: scene)
            window.frame = CGRect(x: 0, y: 0, width: 300, height: 500)
            window.rootViewController = UIHostingController(rootView: Page(keeper: keeper).ignoresSafeArea())
            window.isHidden = false
            window.layoutIfNeeded()
            CATransaction.flush()
            change()
            defer { window.isHidden = true }
            var views: [UIView] = [window]
            while let view = views.popLast() {
                if let scroll = view as? UIScrollView { return scroll.contentOffset.y + scroll.adjustedContentInset.top }
                views += view.subviews
            }
            return try XCTUnwrap(nil)
        }
        let keeper = FeedKeeper()
        keeper.restore(.init(row: "r7", depth: 30, height: 100))
        XCTAssertEqual(try offset(keeper), 730, accuracy: 1)
        XCTAssertTrue(keeper.isReading)
        let reader = FeedKeeper()
        reader.restore(.init(row: "r7", depth: 30, height: 100))
        XCTAssertEqual(try offset(reader) { reader.request = CGRect(x: 0, y: 2_900, width: 300, height: 100); reader.request = nil }, 730, accuracy: 1,
                       "A request that is settled elsewhere takes nobody away from what he reads")
        XCTAssertEqual(try offset(FeedKeeper()), 2_500, accuracy: 1, "Without a place at the newest message")
    }

    /// UX08. What was sent stays sent, and its pictures do not come along.
    func testAMessageThatIsUsedAgain() {
        XCTAssertEqual(FeedWords.again(hasDraft: false, hasFiles: false), ["修改后重新发送", "原来那条不变"])
        XCTAssertEqual(FeedWords.again(hasDraft: true, hasFiles: true), ["追加到草稿", "原来那条不变，附件要重新选"])
    }

    /// UX08. The limit counts bytes, so the number has to come from the text itself.
    func testComposerCountsWhatStillFits() {
        func rules(_ draft: String) -> ComposerRules { ComposerRules(card: nil, turn: .idle, draft: draft, online: true, marked: false) }
        func han(_ count: Int) -> String { String(repeating: "字", count: count) }
        XCTAssertNil(rules(han(4_900)).rest)
        XCTAssertEqual(rules(han(5_000)).rest, "还能写约 461 字")
        XCTAssertEqual(rules(han(5_460)).rest, "还能写约 1 字")
        XCTAssertEqual(rules(han(5_461)).rest, "已经写满")
        XCTAssertNotNil(rules(han(5_461)).send)
        XCTAssertEqual(rules(han(5_462)).issue, "超出约 1 字，请分段发送")
        XCTAssertNil(rules(han(5_462)).send)
        XCTAssertNil(rules(han(5_462)).rest)
        XCTAssertEqual(rules(String(repeating: "a", count: 16_000)).rest, "还能写约 384 字")
        XCTAssertNil(rules(String(repeating: "a", count: 5_462)).rest, "Letters take less")
        // A family is one character of 25 bytes.
        XCTAssertEqual(rules(String(repeating: "👨‍👩‍👧‍👦", count: 640)).rest, "还能写约 15 字")
        XCTAssertEqual(rules(String(repeating: "👨‍👩‍👧‍👦", count: 660)).issue, "超出约 5 字，请分段发送")
    }

    func testComposerSaysWhereItStands() {
        let card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: .idle, stateAt: 0, feed: .ready)
        func rules(online: Bool = true, gone: Bool = false, turn: Turn = .idle) -> ComposerRules {
            ComposerRules(card: card, turn: turn, draft: "x", online: online, marked: false, gone: gone)
        }
        XCTAssertEqual(rules().placeholder, "回一句")
        XCTAssertEqual(rules(turn: .working).placeholder, "补充一句")
        XCTAssertEqual(rules(online: false).placeholder, "先写好，连上后送出")
        XCTAssertNil(rules().brief)
        XCTAssertEqual(rules(turn: .working).brief, "补一句")
        XCTAssertEqual(rules(online: false).brief, "先写好")
        XCTAssertEqual(rules(online: false).send, .message)
        XCTAssertNil(rules(gone: true).send)
    }

    /// 351 points on the outer screen of the Duo: plus and keyboard key at the left, the send key at the right.
    func testShortcutsMakeRoomForTheWords() {
        let room: CGFloat = 351 - 92 - 48
        XCTAssertGreaterThanOrEqual(ComposerRules.shortcuts(in: room, beside: 51), 2, "Usual text: both")
        XCTAssertEqual(ComposerRules.shortcuts(in: room, beside: 159), 1, "Three letters of 53 points: the command key stays")
        XCTAssertEqual(ComposerRules.shortcuts(in: room, beside: 212), 0)
        XCTAssertEqual(ComposerRules.shortcuts(in: 20, beside: 212), 0)
    }

    // MARK: Crew

    private func member(_ id: String, _ state: Worker.State, verdict: Worker.Verdict? = nil, round: Int = 1) -> Worker {
        Worker(id: id, name: id, backend: .codex, task: "t", state: state, startedAt: 0, roundAt: 0, round: round, verdict: verdict)
    }

    func testCrewGroups() {
        let crew = CrewState(run: nil, workers: [member("a", .done, verdict: .accepted), member("b", .running), member("c", .failed), member("d", .waiting),
                                                 member("e", .done, verdict: .rework), member("f", .done), member("g", .stopped),
                                                 member("h", .running, round: 2), member("i", .running, verdict: .rework, round: 2)], confirmedAt: Date())
        XCTAssertEqual(CrewWords.groups(crew).map { $0.workers.map(\.id) }, [["d"], ["b", "h", "i"], ["c"], ["g"], ["e", "f", "a"]])
        XCTAssertEqual(CrewWords.headline(crew), "3 个在跑，1 个在等，1 个没做完，1 个已停止，3 个已完成")
        XCTAssertEqual(CrewWords.state(crew.workers[7]), "第 2 轮")
        XCTAssertEqual(CrewWords.state(crew.workers[8]), "返工中")
        XCTAssertNil(CrewWords.state(member("x", .running)))
        XCTAssertEqual(CrewWords.state(member("x", .done, verdict: .rework)), "等返工")
        XCTAssertEqual(CrewWords.state(member("x", .done, verdict: .reassigned)), "已转交")
        XCTAssertEqual(Words.crew(CrewCounts(running: 0, waiting: 0, done: 3, failed: 1)), "3 个 worker 已完成，1 个没做完")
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

extension TalkTests {
    @MainActor func testTheCostOfOneMoreItem() throws {
        for length in [1_000, 10_000] {
            let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id), dealer = FeedDealer()
            chat.open()
            rig.current.snapshot(rig.id, items: (0..<length).map { FeedItem(id: "a\($0)", kind: .assistant, text: "One line") })
            _ = dealer.deck(chat)
            var costs: [Int] = []
            for replacement in [false, true] {
                chat.visits = 0
                dealer.visits = 0
                let start = CACurrentMediaTime()
                for i in 0..<10 {
                    let row = FeedItem(id: replacement ? "b9" : "b\(i)", kind: .assistant, text: "Answer \(i)")
                    chat.receive(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "d", items: [row], turn: .working))
                    _ = dealer.deck(chat)
                }
                let ms = (CACurrentMediaTime() - start) * 100
                costs.append((chat.visits + dealer.visits) / 10)
                print("FEED cost \(length) replacement \(replacement) visits \(costs.last!) ms \(ms)")
            }
            XCTAssertLessThanOrEqual(costs.max()!, 12)
            XCTAssertEqual(dealer.deck(chat), FeedDeck(chat.items))

            // One that is delivered, but still waits to be read, stays last.
            chat.draft = "Waiting"
            XCTAssertTrue(chat.send(.submit))
            rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
            _ = dealer.deck(chat)
            let now = rig.clock.now.linkMilliseconds
            for i in 0...1 {
                chat.visits = 0
                dealer.visits = 0
                let row = FeedItem(id: "next", kind: .assistant, at: now + 5_000, text: "Working \(i)")
                chat.receive(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "e", items: [row], turn: .working))
                XCTAssertEqual(dealer.deck(chat), FeedDeck(chat.items))
                XCTAssertEqual(chat.items.last?.text, "Waiting")
                XCTAssertLessThanOrEqual(chat.visits + dealer.visits, 12)
            }
        }
    }

    @MainActor func testTheFirstEightAndAReplacementArePreparedAwayFromTheScreen() async throws {
        Purge.run()
        defer { Purge.run() }
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory()
        rig.current.emit(HostMessage(type: "welcome", features: ["feed.picture"]))
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.picture" else { return }
            socket?.emit(HostMessage(type: "error", nonce: request.nonce, code: "gone"))
        }
        let before = Markdown.parses.counts
        let first = (0..<8).map { FeedItem(id: "a\($0)", kind: .assistant, text: "First **\($0)**") }
        rig.current.snapshot(rig.id, items: first)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        let long = String(repeating: "text ", count: 12_990)
        let old = "[see](~/old.png)\n\n" + long, new = "[now](~/new.jpg)\n\n" + long
        for text in ["First **0**", old, new] {
            let start = CACurrentMediaTime()
            if text != "First **0**" {
                chat.receive(HostMessage(type: "feed.delta", id: rig.id, gen: "g1", cursor: "more",
                                         items: [.init(id: "long", kind: .assistant, text: text)], turn: .idle))
            }
            window.layoutIfNeeded()
            CATransaction.flush()
            for _ in 0..<300 where !MarkdownPages.isKept(text) { try await Task.sleep(for: .milliseconds(10)) }
            XCTAssertTrue(MarkdownPages.isKept(text))
            print("FEED Markdown ready ms \((CACurrentMediaTime() - start) * 1000)")
            if text == old || text == new {
                let expected = text == old ? "~/old.png" : "~/new.jpg"
                for _ in 0..<150 where rig.current.sent("feed.picture").last?.path != expected {
                    try await Task.sleep(for: .milliseconds(10))
                }
                XCTAssertEqual(rig.current.sent("feed.picture").last?.path, expected)
            }
        }
        let after = Markdown.parses.counts
        print("FEED Markdown main \(after.main - before.main) background \(after.background - before.background)")
        XCTAssertEqual(after.main - before.main, 0)
        XCTAssertEqual(after.background - before.background, 10)
        XCTAssertEqual(rig.current.sent("feed.picture").compactMap(\.path), ["~/old.png", "~/new.jpg"])
        XCTAssertEqual(MarkdownPages.cached(new)?.pictures, ["~/new.jpg"])
    }
}

@MainActor func feedWindow(_ root: some View) throws -> UIWindow {
    let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.first as? UIWindowScene)
    let window = UIWindow(windowScene: scene)
    window.frame = CGRect(x: 0, y: 0, width: 370, height: 540)
    window.rootViewController = UIHostingController(rootView: root.ignoresSafeArea())
    window.isHidden = false
    window.layoutIfNeeded()
    CATransaction.flush()
    return window
}

extension TalkTests {
    @MainActor func testOnlyNewWordsEndARestoredReadingPlace() throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        let old = FeedItem(id: "old", kind: .assistant, text: "旧消息")
        let earlier = FeedItem(id: "earlier", kind: .user, text: "更早")
        chat.open()
        for kind in [FeedItem.Kind.assistant, .user, .question, .tool] {
            rig.current.snapshot(chat.id, items: [old])
            chat.close()
            let new = FeedItem(id: "new", kind: kind, text: "新消息")
            chat.receive(.init(type: "feed.peek", id: chat.id, gen: "g1", cursor: "peek", items: [old, new], hasMore: true, turn: .idle))
            chat.open()
            rig.current.snapshot(chat.id, items: [earlier, old, new])
            XCTAssertEqual(chat.newsOnReturn != nil, kind != .tool)
            chat.close()
            chat.open()
            rig.current.snapshot(chat.id, items: [earlier, old, new])
            XCTAssertNil(chat.newsOnReturn)
            rig.current.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: "live", items: [.init(id: "live", kind: .assistant)], turn: .idle))
            XCTAssertNil(chat.newsOnReturn, "Live replies must leave a reader alone")
        }
    }

    @MainActor func testNewsWhileClosedEndsReadingOnTheKeptPage() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        let items = (1...16).map { FeedItem(id: "a\($0)", kind: .user, text: "消息 \($0)") }
        rig.current.snapshot(chat.id, items: items)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        let scroll = try XCTUnwrap(keeper.viewport)
        for _ in 0..<100 where keeper.measured["a3"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        let height = try XCTUnwrap(keeper.measured["a3"]?.height)
        keeper.restore(.init(row: "a3", depth: 0, height: height))
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertTrue(keeper.isReading)
        for kind in [FeedItem.Kind.tool, .assistant] {
            app.router.back()
            pane.isShown = false
            try await Task.sleep(for: .milliseconds(100))
            app.router.open(chat.id)
            pane.isShown = true
            let news = FeedItem(id: kind.rawValue, kind: kind, text: "新消息")
            rig.current.emit(.init(type: "feed.delta", id: chat.id, gen: "g1", cursor: kind.rawValue, items: [news], turn: .idle))
            try await Task.sleep(for: .milliseconds(350))
            XCTAssertEqual(keeper.isReading, kind == .tool)
        }
        XCTAssertEqual(scroll.contentOffset.y + scroll.bounds.height, scroll.contentSize.height + scroll.adjustedContentInset.bottom, accuracy: 1)
    }

    @MainActor func testTheQuestionStaysAtTheTopWhileMoreAnswersArriveAboveIt() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        var items = (0..<45).map { FeedItem(id: "old\($0)", kind: .assistant, text: "Answer \($0)\n\n" + String(repeating: "An earlier part ", count: 10)) }
        items.append(FeedItem(id: "ask", kind: .user, text: "The last question"))
        items += (1...14).map { FeedItem(id: "p\($0)", kind: .assistant, text: "Part \($0) " + String(repeating: "of a long answer ", count: 12)) }
        rig.current.snapshot(rig.id, items: items)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        try await Task.sleep(for: .milliseconds(750))
        memory.jump += 1
        try await Task.sleep(for: .milliseconds(1200))
        let scroll = try XCTUnwrap(keeper.viewport)
        let y = try XCTUnwrap(keeper.measured["ask"]).minY - scroll.contentOffset.y - scroll.adjustedContentInset.top
        XCTAssertTrue(keeper.isReading)
        XCTAssertEqual(y, Space.s, accuracy: 1)
    }

    @MainActor func testTenPagesAndTheWayBack() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        func batch(_ page: Int) -> [FeedItem] {
            (page * 60..<(page + 1) * 60).map { FeedItem(id: "a\($0)", kind: $0 == 0 ? .user : .notice, text: "Line \($0)", notice: .interrupted) }
        }
        rig.current.snapshot(rig.id, items: batch(10), more: true)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        var page = 10
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.before" else { return }
            page -= 1
            socket?.emit(HostMessage(type: "feed.page", id: request.id, gen: request.gen, items: batch(page), hasMore: page > 0, nonce: request.nonce))
        }
        for _ in 0..<10 { await chat.loadOlder() }
        XCTAssertEqual(chat.items.count, 660)
        try await Task.sleep(for: .milliseconds(600))
        let start = CACurrentMediaTime()
        memory.jump += 1
        for _ in 0..<200 where !keeper.isReading || keeper.measured["a0"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        try await Task.sleep(for: .milliseconds(500))
        let scroll = try XCTUnwrap(keeper.viewport)
        func y(_ row: String) throws -> CGFloat { try XCTUnwrap(keeper.measured[row]).minY - scroll.contentOffset.y - scroll.adjustedContentInset.top }
        let here = try y("a0")
        print("FEED jump \(keeper.measured.count) ms \((CACurrentMediaTime() - start) * 1000) top \(here)")
        XCTAssertLessThanOrEqual(keeper.measured.count, 160)
        XCTAssertTrue((-1...50).contains(here))
        try await Task.sleep(for: .milliseconds(400))
        XCTAssertEqual(try y("a0"), here, accuracy: 1)
        // Slide in both directions with a row crossing the top of the screen.
        for _ in 0..<150 where keeper.measured["a159"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        scroll.contentOffset.y += try y("a140") + 7
        for _ in 0..<150 where keeper.measured["a160"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        try await Task.sleep(for: .milliseconds(250))
        XCTAssertNotNil(keeper.measured["a160"])
        XCTAssertEqual(try y("a140"), -7, accuracy: 1)
        XCTAssertLessThanOrEqual(keeper.measured.count, 160)
        let previous = try XCTUnwrap(keeper.measured.min { $0.value.minY < $1.value.minY }?.key)
        let above = try XCTUnwrap(Int(previous.dropFirst()))
        XCTAssertGreaterThan(above, 0)
        let anchor = "a\(above + 5)"
        scroll.contentOffset.y += try y(anchor) + 11
        for _ in 0..<150 where keeper.measured["a\(above - 1)"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        try await Task.sleep(for: .milliseconds(250))
        XCTAssertEqual(try y(anchor), -11, accuracy: 1)
        XCTAssertLessThanOrEqual(keeper.measured.count, 160)
        keeper.toEnd(animated: false)
        try await Task.sleep(for: .milliseconds(600))
        print("FEED end \(keeper.measured.count)")
        XCTAssertLessThanOrEqual(keeper.measured.count, 160)
        XCTAssertFalse(keeper.isReading)
        XCTAssertLessThan(try y("a659"), scroll.bounds.height)
        XCTAssertGreaterThan(try y("a659"), 0)
    }
}

extension TalkTests {
    @MainActor func testTheChangingFeedAgreesWithTheWholeRecord() async throws {
        let a = Rig(), b = Rig(), store = try a.online(), reference = try b.online()
        let chat = store.conversation(a.id), slow = reference.conversation(b.id), dealer = FeedDealer()
        chat.open()
        slow.open()
        slow.rebuildDeltas = true
        var seed: UInt64 = 0xC0FFEE
        func pick(_ bound: Int) -> Int {
            seed = seed &* 6_364_136_223_846_793_005 &+ 1
            return Int((seed >> 32) % UInt64(bound))
        }
        var gen = "first"
        func item(_ name: String) -> FeedItem {
            let at = pick(4) == 0 ? nil : a.clock.now.linkMilliseconds + Int64(pick(15) * 60_000)
            var row = FeedItem(id: name, kind: FeedItem.Kind.allCases[pick(8)], at: at, text: pick(5) == 0 ? "" : "Answer \(pick(10))")
            if row.kind == .edit { row.files = edit(name, "path\(pick(2))").files }
            if row.kind == .worker { row.worker = worker(name, pick(2) == 0 ? .started : .finished).worker }
            return row
        }
        let initial = (0..<20).map { item("first\($0)") }
        for rig in [a, b] { rig.current.snapshot(rig.id, items: initial, gen: gen, more: true) }
        var sends: [OutgoingItem] = []
        for step in 0..<800 {
            let name = "id\(step)"
            let turn: Turn = pick(3) == 0 ? .idle : .working
            func delta(_ rows: [FeedItem]) {
                for rig in [a, b] {
                    rig.current.emit(HostMessage(type: "feed.delta", id: rig.id, gen: gen, cursor: name, items: rows, turn: turn))
                }
            }
            let event = pick(20)
            switch event {
            case 0:
                gen = name
                let fresh = (0..<5).map { item("fresh\(step)-\($0)") }
                for rig in [a, b] { rig.current.snapshot(rig.id, items: fresh, gen: gen, more: true) }
            case 1:
                var older = [item(name), item(name + "a")]
                if let last = chat.items.last(where: { !$0.isLocal }) { older.insert(item(last.id), at: 1) }
                for (rig, conversation) in [(a, chat), (b, slow)] {
                    rig.current.onWrite = { [weak socket = rig.current] request in
                        if request.type == "feed.before" {
                            socket?.emit(HostMessage(type: "feed.page", id: request.id, gen: request.gen, cursor: name,
                                                     items: older, hasMore: true, nonce: request.nonce))
                        }
                    }
                    await conversation.loadOlder()
                    rig.current.onWrite = nil
                }
            case 2:
                let send = OutgoingItem(id: a.id, nonce: name, text: "Prompt \(step)", mode: .submit, madeAt: a.clock.now.linkMilliseconds)
                sends.append(send)
                store.enqueue(send)
                reference.enqueue(send)
            case 3, 4:
                if !sends.isEmpty {
                    let send = sends.removeFirst()
                    let echo = FeedItem(id: name, kind: .user, at: send.madeAt + 1, text: send.text, nonce: pick(2) == 0 ? send.nonce : nil)
                    let early = pick(2) == 1
                    if early { delta([echo]) }
                    for rig in [a, b] {
                        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: send.nonce, status: "delivered"))
                    }
                    if !early, pick(3) != 0 { delta([echo]) }
                }
            case 5...9:
                let recorded = chat.items.filter { !$0.isLocal }
                let index = pick(3) == 0 ? pick(recorded.count) : recorded.count - 1
                delta([item(recorded[index].id)])
            case 10: delta([item(name), item(name), item(name + "x")])
            case 11: delta((0..<6).map { tool(.read, id: name + "-\($0)") })
            case 12: delta((0..<4).map { edit(name + "-\($0)", "file\(pick(2))") })
            case 13: delta((0..<4).map { worker(name + "-\($0)", .finished) })
            default: delta([item(name)])
            }
            guard chat.items == slow.items, chat.saved?.items == slow.saved?.items,
                  dealer.deck(chat) == FeedDeck(slow.items), chat.hasUser == slow.items.contains(where: { $0.kind == .user }) else {
                return XCTFail("The record or its rows differ at step \(step), seed \(seed)")
            }
        }
    }
}

import XCTest
@testable import HerdrLink

extension Core2Tests {
    func testMarkdownBlocksAndStableOffsets() throws {
        let cases: [(String, Markdown.Kind)] = [
            ("普通的文字\n继续写", .paragraph("普通的文字\n继续写")),
            ("## 主题 ##", .heading(level: 2, text: "主题")),
            ("标题\n===", .heading(level: 1, text: "标题")),
            ("> 引用一\n> 引用二", .quote("引用一\n引用二")),
            ("* * *", .rule), ("---", .rule), ("___", .rule),
            ("````swift extra\nlet s = \"`\"\n```\n````", .code(language: "swift", text: "let s = \"`\"\n```")),
            ("~~~\n  尚未写完", .code(language: nil, text: "  尚未写完")),
            ("```sh\r\necho 你好\r\n```", .code(language: "sh", text: "echo 你好")),
            ("<b class=\"x\">重点</b>", .paragraph("<b class=\"x\">重点</b>")),
            ("未完成的 **强调", .paragraph("未完成的 **强调")),
            (#"\*星号\* 和 \[括号\]"#, .paragraph("*星号* 和 [括号]"))
        ]
        for (source, expected) in cases {
            XCTAssertEqual(Markdown.parse(source), [.init(id: 0, kind: expected)])
        }
        let first = "### 中文\n\n> 引用\n\n正在写"
        let before = Markdown.parse(first)
        let after = Markdown.parse(first + "完**重点**：\n\n---")
        XCTAssertEqual(before.map(\.id), [0, "### 中文\n\n".utf8.count, "### 中文\n\n> 引用\n\n".utf8.count])
        XCTAssertEqual(before.map(\.id), after.prefix(3).map(\.id))
        XCTAssertEqual(before.prefix(2), after.prefix(2))
        XCTAssertTrue(Markdown.parse("\n   \n\r\n").isEmpty)
    }

    func testATextForSomebodyElseIsADraft() throws {
        func drafts(_ source: String) -> [Markdown.Draft] {
            Markdown.parse(source).compactMap { if case .draft(let draft) = $0.kind { draft } else { nil } }
        }
        let body = "**更新**完成\n\n- 甲\n- 乙"
        let source = "先看这个。\n:::writing{variant=\"chat_message\" id=\"1\" title=\"第一版 \\\"草稿\\\"\"}\n\(body)\n:::\n\n要改吗？"
        let blocks = Markdown.parse(source)
        XCTAssertEqual(blocks.count, 3)
        XCTAssertEqual(blocks[1], .init(id: "先看这个。\n".utf8.count, kind: .draft(.init(variant: "chat_message", title: "第一版 \"草稿\"", text: body, isComplete: true))))
        XCTAssertEqual(blocks[2].kind, .paragraph("要改吗？"))
        XCTAssertEqual(Markdown.unwrapped(source), "先看这个。\n第一版 \"草稿\"\n\(body)\n\n要改吗？")

        let mail = try XCTUnwrap(drafts("  :::writing{variant='email' subject='周报' recipient=\"a@example.org\"}\r\n你好\r\n  :::\r\n").first)
        XCTAssertEqual(mail, .init(variant: "email", title: "周报", recipient: "a@example.org", text: "你好", isComplete: true))
        XCTAssertEqual(drafts(":::writing\na\n:::\n:::writing{variant=document}\nb\n:::").map(\.name), ["草稿", "文档"])

        // The signs in code belong to the code, on both sides.
        let code = "```md\n:::\n```\n完"
        XCTAssertEqual(drafts(":::writing{id=\"1\"}\n\(code)\n:::").first?.text, code)
        let shown = "```\n:::writing{id=\"1\"}\na\n:::\n```"
        XCTAssertTrue(drafts(shown).isEmpty)
        XCTAssertEqual(Markdown.unwrapped(shown), shown)

        // As it arrives: never the signs, and complete only at the end.
        let whole = ":::writing{variant=\"email\" title=\"标题\"}\n第一行\n第二行\n:::"
        for count in ":::writing".count...whole.count {
            let draft = try XCTUnwrap(drafts(String(whole.prefix(count))).first, "\(count)")
            XCTAssertFalse(draft.text.contains(":"), "\(count)")
            XCTAssertEqual(draft.isComplete, count == whole.count)
        }
        for other in [":::", ":::note\na\n:::", "::writing{a=\"b\"}", ":::writings\na", ":::writing{a=\"b\"} a\nb", ":::writing{a\nb"] {
            XCTAssertTrue(drafts(other).isEmpty, other)
            XCTAssertEqual(Markdown.unwrapped(other), other)
        }
        XCTAssertEqual(RowText.flat(":::writing{variant=\"email\" title=\"**周**报\"}"), "**周**报")
        XCTAssertEqual(RowText.flat(":::writing{variant=\"chat_message\" title=\"很长的标"), "消息")
    }

    func testMarkdownInlineRunsPreserveChineseMarkersAndCode() throws {
        let samples: [(String, String, String, InlinePresentationIntent)] = [
            ("📌**重点**：检查", "📌重点：检查", "重点", .stronglyEmphasized),
            ("中文__重点__，", "中文重点，", "重点", .stronglyEmphasized),
            ("这是*斜体*。", "这是斜体。", "斜体", .emphasized),
            ("~~删除~~。", "删除。", "删除", .strikethrough),
            ("``a`b **c**``", "a`b **c**", "a`b **c**", .code),
            ("***两种***", "两种", "两种", [.stronglyEmphasized, .emphasized]),
            ("**外层 *内层* 外层**", "外层 内层 外层", "内层", [.stronglyEmphasized, .emphasized])
        ]
        for (source, plain, styled, intent) in samples {
            guard case let .paragraph(text) = Markdown.parse(source).first?.kind else { return XCTFail("Paragraph missing") }
            XCTAssertEqual(String(text.characters), plain)
            let run = try XCTUnwrap(text.runs.first { String(text[$0.range].characters) == styled })
            XCTAssertEqual(run.inlinePresentationIntent, intent)
        }
    }

    func testMarkdownListsAndTable() throws {
        let list = "1. 第一\n   - [ ] 进行中\n      * [X] 完成\n   + 普通\n2) 第二"
        guard case let .list(items) = Markdown.parse(list).first?.kind else { return XCTFail("List missing") }
        XCTAssertEqual(items.map(\.depth), [0, 1, 2, 1, 0])
        XCTAssertEqual(items.map(\.checked), [nil, false, true, nil, nil])
        XCTAssertEqual(items.map(\.number), [1, nil, nil, nil, 2])
        XCTAssertEqual(items.map { String($0.text.characters) }, ["第一", "进行中", "完成", "普通", "第二"])
        XCTAssertEqual(Set(items.map(\.id)).count, items.count)

        for table in ["| 类型 | 值 |\n| :--- | ---: |\n| **代码** | `x|y` |\n| 普通 | a\\|b |",
                      "类型 | 值\n--- | ---\n**代码** | `x|y`\n普通 | a\\|b"] {
            guard case let .table(header, rows) = Markdown.parse(table).first?.kind else { return XCTFail("Table missing") }
            XCTAssertEqual(header, ["类型", "值"])
            XCTAssertEqual(rows.map { $0.map { String($0.characters) } }, [["代码", "x|y"], ["普通", "a|b"]])
            XCTAssertEqual(rows.first?.first?.runs.first?.inlinePresentationIntent, .stronglyEmphasized)
            XCTAssertEqual(rows.first?.last?.runs.first?.inlinePresentationIntent, .code)
        }
    }

    func testMarkdownSafeLinks() throws {
        let cases: [(String, String?)] = [
            ("[本地](http://localhost:8080/path?x=1)", "http://localhost:8080/path?x=1"),
            ("localhost:3030/a", "http://localhost:3030/a"),
            ("预览：http://localhost:3000。", "http://localhost:3000"),
            ("URL HTTPS://example.org，下一行", "HTTPS://example.org"),
            ("<http://127.0.0.1:3000/>", "http://127.0.0.1:3000/"),
            ("[文档](https://example.org/a(b))", "https://example.org/a(b)"),
            ("[邮件](mailto:a@example.org)", "mailto:a@example.org"),
            ("https://example.org", "https://example.org"),
            ("[本地](http://localhost.example.org:8080)", "http://localhost.example.org:8080"),
            ("[x](javascript:alert(1))", nil), ("[x](data:text/plain,x)", nil),
            ("[x](file:///etc/hosts)", nil), ("[x](/relative)", nil),
            ("[x](ftp://example.org)", nil), ("`https://example.org`", "https://example.org"), ("`curl https://example.org`", nil),
            ("<a href=\"https://example.org\">HTML</a>", nil)
        ]
        for (source, url) in cases {
            guard case let .paragraph(text) = Markdown.parse(source).first?.kind else { return XCTFail("Paragraph missing") }
            XCTAssertEqual(text.runs.compactMap { $0.link?.absoluteString }, url.map { [$0] } ?? [])
        }
    }

    func testUnifiedDiffPathsKindsAndCounts() throws {
        let cases: [(String, Diff.File.Kind, String?, String?, Int, Int)] = [
            ("diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+新", .created, nil, "new", 1, 0),
            ("--- old\t2026-12-25\n+++ /dev/null\n@@ -1 +0,0 @@\n-旧", .deleted, "old", nil, 0, 1),
            ("diff --git a/d b/d\ndeleted file mode 100644", .deleted, "d", nil, 0, 0),
            ("diff --git a/old name b/new name\nsimilarity index 100%\nrename from old name\nrename to new name",
             .renamed, "old name", "new name", 0, 0),
            ("--- \"a/\\344\\270\\255\"\n+++ \"b/\\344\\270\\255\"\n@@ -1 +1 @@\n-1\n+2", .modified, "中", "中", 1, 1),
            ("--- a/a\r\n+++ b/a\r\n@@ -1 +1 @@\r\n--- abc\r\n+++ xyz\r\n", .modified, "a", "a", 1, 1)
        ]
        for (source, kind, old, new, additions, deletions) in cases {
            let files = Diff.parse(source)
            XCTAssertEqual(files.count, 1)
            let file = try XCTUnwrap(files.first)
            XCTAssertEqual(file.kind, kind)
            XCTAssertEqual(file.oldPath, old)
            XCTAssertEqual(file.newPath, new)
            XCTAssertEqual(file.path, new ?? old)
            XCTAssertEqual(file.additions, additions)
            XCTAssertEqual(file.deletions, deletions)
            XCTAssertTrue(file.hunks.allSatisfy { !$0.isTruncated })
        }
    }

    func testUnifiedDiffHunksLineNumbersAndTruncation() throws {
        let source = """
        --- a/a
        +++ b/a
        @@ -4,3 +8,4 @@ func test
         header
        -旧
        \\ No newline at end of file
        +新
        +多
         end
        @@ -28 +40 @@
        --- abc
        +++ xyz
        \\ No newline at end of file
        --- a/b
        +++ b/b
        @@ -7,3 +7,3 @@
         partial
        +中
        """
        let files = Diff.parse(source)
        XCTAssertEqual(files.map(\.path), ["a", "b"])
        let file = try XCTUnwrap(files.first)
        XCTAssertEqual(file.hunks.count, 2)
        XCTAssertEqual(file.additions, 3)
        XCTAssertEqual(file.deletions, 2)
        let hunk = try XCTUnwrap(file.hunks.first)
        XCTAssertEqual(hunk.header, "@@ -4,3 +8,4 @@ func test")
        XCTAssertEqual([hunk.oldStart, hunk.oldCount, hunk.newStart, hunk.newCount], [4, 3, 8, 4])
        XCTAssertEqual(hunk.additions, 2)
        XCTAssertEqual(hunk.deletions, 1)
        XCTAssertEqual(hunk.lines.map(\.kind), [.context, .deletion, .addition, .addition, .context])
        XCTAssertEqual(hunk.lines.map(\.text), ["header", "旧", "新", "多", "end"])
        XCTAssertEqual(hunk.lines.map(\.oldNumber), [4, 5, nil, nil, 6])
        XCTAssertEqual(hunk.lines.map(\.newNumber), [8, nil, 9, 10, 11])
        XCTAssertEqual(hunk.lines.map(\.noNewline), [false, true, false, false, false])
        XCTAssertEqual(file.hunks.last?.lines.map(\.text), ["-- abc", "++ xyz"])
        XCTAssertEqual(file.hunks.last?.lines.map(\.noNewline), [false, true])
        XCTAssertEqual(files.last?.hunks.first?.isTruncated, true)
        XCTAssertEqual(files.last?.hunks.first?.lines.last?.text, "中")
        XCTAssertTrue(Diff.parse("@@ -9223372036854775807 +1 @@\n-abc").isEmpty)
    }

    func testParsersAtEveryByteOffsetOffMainActor() async {
        let markdown = ":::writing{title=\"甲\"}\n- 乙\n:::\n# 中文📱\n\n**重点**： [预览](http://localhost:8080)\n\n- [x] a\n  - b\n\n|x|y|\n|---|---|\n|`c|d`|a\\|b|\n\n```swift\nlet x = \"`\"\n```\n> ~~a~~\n\n---\n"
        let diff = "diff --git a/中 b/中\n--- a/中\n+++ b/中\n@@ -9,2 +9,2 @@\n 代码\n-旧\n+新📱\n\\ No newline at end of file\ndiff --git a/d b/e\nrename from d\nrename to e"
        let valid = await Task.detached {
            for i in 0...markdown.utf8.count {
                let prefix = String(decoding: markdown.utf8.prefix(i), as: UTF8.self)
                let ids = Markdown.parse(prefix).map(\.id)
                guard ids == ids.sorted(), Set(ids).count == ids.count,
                      ids.allSatisfy({ $0 >= 0 && $0 < prefix.utf8.count }) else { return false }
            }
            for i in 0...diff.utf8.count {
                let prefix = String(decoding: diff.utf8.prefix(i), as: UTF8.self)
                let files = Diff.parse(prefix)
                for file in files {
                    let lines = file.hunks.flatMap(\.lines)
                    guard lines.filter({ $0.kind == .addition }).count == file.additions,
                          lines.filter({ $0.kind == .deletion }).count == file.deletions,
                          Set(lines.map(\.id)).count == lines.count else { return false }
                }
            }
            return true
        }.value
        XCTAssertTrue(valid)
    }

    func testParserBudgets() {
        let paragraph = "### 检查进度\n\n**重点**：解析 Swift `String`，并查看 [文档](https://example.org)。\n\n- [x] 加入测试\n- [ ] 验证结果\n\n"
        let markdown = String(repeating: paragraph, count: 65536 / paragraph.utf8.count + 1)
        let pair = "-let n = 0\n+let n = 1\n"
        let count = 262144 / pair.utf8.count + 1
        let diff = "--- a/file\n+++ b/file\n@@ -1,\(count) +1,\(count) @@\n" + String(repeating: pair, count: count)
        XCTAssertGreaterThanOrEqual(markdown.utf8.count, 65536)
        XCTAssertGreaterThanOrEqual(diff.utf8.count, 262144)
        var markdownTimes: [Double] = []
        var diffTimes: [Double] = []
        for _ in 0..<5 {
            let start = CFAbsoluteTimeGetCurrent()
            let blocks = Markdown.parse(markdown)
            let middle = CFAbsoluteTimeGetCurrent()
            let files = Diff.parse(diff)
            let end = CFAbsoluteTimeGetCurrent()
            markdownTimes.append(1000 * (middle - start))
            diffTimes.append(1000 * (end - middle))
            XCTAssertEqual(blocks.count, 3 * (65536 / paragraph.utf8.count + 1))
            XCTAssertEqual(files.first?.hunks.first?.lines.count, count * 2)
        }
        let md = markdownTimes.sorted()[2]
        let patch = diffTimes.sorted()[2]
        print("Core2 parser median ms (5 runs) Markdown \(md), diff \(patch)")
        XCTAssertLessThan(md, 30)
        XCTAssertLessThan(patch, 50)
    }
}

extension Core2Tests {
    func testTableLimitCountsEvenTheMissingCellsBeforePadding() throws {
        func line(_ n: Int, _ value: String) -> String { String(repeating: "|" + value, count: n) + "|" }
        func table(_ cols: Int, _ rows: Int) -> String {
            line(cols, "x") + "\n" + line(cols, "---") + String(repeating: "\n|y|", count: rows)
        }
        let attack = String(repeating: "|x", count: 4_000) + "\n" + String(repeating: "|-", count: 4_000)
            + String(repeating: "\n|y", count: 15_000) + "|"
        XCTAssertEqual(attack.utf8.count, 61_002)
        // The original ragged grid would allocate 60 million cells.
        for source in [attack, table(41, 1), table(40, 100), table(1, 4_000),
                       table(2, 99) + "\n" + line(40, "z"), table(2, 1) + "\n" + line(41, "z")] {
            let blocks = Markdown.parse(source + "\n\n# 后续")
            XCTAssertEqual(blocks.count, 2)
            guard case let .code(language, text) = blocks.first?.kind else { return XCTFail("Oversized grid retained") }
            XCTAssertNil(language)
            XCTAssertEqual(text, source)
            XCTAssertEqual(blocks.last?.kind, .heading(level: 1, text: "后续"))
        }
        guard case let .table(header, rows) = Markdown.parse(table(40, 99)).first?.kind else {
            return XCTFail("The boundary table is safe")
        }
        XCTAssertEqual(header.count, 40)
        XCTAssertEqual(rows.count, 99)
    }
}

import UIKit
import XCTest
@testable import HerdrLink

/// What Herdr sent, recorded through mac/qa/simhost.zsh, and what Herdr says is
/// on its screen at the same moment (`pane.read source=visible`).
final class TerminalFramesTests: XCTestCase {
    private struct Event: Decodable {
        var cols: Int?, rows: Int?, full: Bool?, bytes: String?
        var check: String?, text: String?, ansi: String?, cursor: [Int]?
    }

    private func events(_ name: String) throws -> [Event] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: name, withExtension: "json"))
        return try JSONDecoder().decode([Event].self, from: Data(contentsOf: url))
    }

    private func trimmed(_ line: String) -> String { String(line.reversed().drop { $0 == " " || $0 == "\u{A0}" }.reversed()) }

    /// Herdr says the same thing in different words in its two answers.
    private func plain(_ cell: TerminalCell) -> TerminalCell {
        var cell = cell
        cell.link = 0
        if cell.isBlank { cell.ink = 0; cell.flags.subtract([.bold, .dim, .italic]); cell.width = 1 }
        if cell.flags.contains(.inverse) {
            cell.flags.remove(.inverse)
            let ink = cell.ink
            cell.ink = cell.back == 0 ? TerminalCell.exactBit : cell.back
            cell.back = ink == 0 ? TerminalCell.exactBit | 0xFF_FFFF : ink
        }
        if cell.back == TerminalCell.exactBit { cell.back = 0 }
        if cell.ink == TerminalCell.exactBit | 0xFF_FFFF || cell.isBlank { cell.ink = 0 }
        return cell
    }

    private func compare(_ name: String, checks expected: Int) throws {
        var grid = TerminalGrid(cols: 80, rows: 24)
        var checks = 0
        for event in try events(name) {
            if let bytes = event.bytes.flatMap({ Data(base64Encoded: $0) }), let cols = event.cols, let rows = event.rows, let full = event.full {
                grid.apply(bytes, cols: cols, rows: rows, full: full)
            }
            guard let check = event.check, let text = event.text, let ansi = event.ansi else { continue }
            checks += 1
            let want = text.components(separatedBy: "\n").map(trimmed)
            for row in 0..<max(want.count, grid.rows) {
                XCTAssertEqual(row < grid.rows ? trimmed(grid.lines[row].text) : "", row < want.count ? want[row] : "", "\(name) \(check) row \(row)")
            }
            if let cursor = event.cursor { XCTAssertEqual(grid.cursor, TerminalPoint(row: cursor[0], col: cursor[1]), "\(name) \(check) cursor") }
            var reference = TerminalGrid(cols: grid.cols, rows: max(grid.rows, want.count) + 1)
            reference.apply(Data(ansi.utf8), cols: reference.cols, rows: reference.rows, full: false)
            for row in 0..<grid.rows {
                let wrong = (0..<grid.cols).filter { plain(grid.lines[row][$0]) != plain(reference.lines[row][$0]) }
                XCTAssertTrue(wrong.isEmpty, "\(name) \(check) row \(row) style of columns \(wrong)")
            }
            XCTAssertFalse(grid.text.joined().unicodeScalars.contains { $0.value < 32 }, "A control character became visible")
        }
        XCTAssertEqual(checks, expected)
    }

    /// Attributes, 256 and true colours, Chinese, emoji, combining marks, tables, addresses, regions, hidden cursor.
    func testScenes() throws { try compare("scenes", checks: 6) }
    func testShellWithScrollbackAndResize() throws { try compare("shell", checks: 11) }
    func testVimLessManTop() throws { try compare("full", checks: 15) }
    /// The size changes between the pictures, the cursor is asked again each time.
    func testResizeInTheMiddle() throws { try compare("resize", checks: 5) }
    func testClaudeCode() throws { try compare("claude", checks: 9) }
    func testCodex() throws { try compare("codex", checks: 5) }

    /// Frames may be cut inside of a sequence or of the bytes of a character.
    func testFramesInPieces() throws {
        for name in ["claude", "shell"] {
            var whole = TerminalGrid(cols: 80, rows: 24), pieces = whole
            for event in try events(name) {
                guard let bytes = event.bytes.flatMap({ Data(base64Encoded: $0) }), let cols = event.cols, let rows = event.rows, let full = event.full else { continue }
                whole.apply(bytes, cols: cols, rows: rows, full: full)
                var start = 0
                while start < bytes.count {
                    let end = min(bytes.count, start + 7)
                    pieces.apply(bytes.subdata(in: start..<end), cols: cols, rows: rows, full: full && start == 0)
                    start = end
                }
                XCTAssertEqual(whole, pieces)
            }
        }
    }

    /// Every kind of character leaves its ink inside of its own cells.
    @MainActor func testEveryKindOfCharacterIsDrawnInItsPlace() throws {
        let ink = TerminalInk(size: 13, scale: 2)
        let characters = ["M", "g", "中", "│", "█", "🦊", "\u{F07C}", "\u{E0A0}", "❯", "⏵", "é", "👩‍💻", "\u{E0B0}", "╭", "⠋", "→"]
        for style in ["", "\u{1B}[1m", "\u{1B}[3m", "\u{1B}[1;3m"] {
            for character in characters {
                var grid = TerminalGrid(cols: 12, rows: 2)
                grid.apply(Data("\(style)\u{1B}[1;5H\(character)\u{1B}[1;9Hx".utf8), cols: 12, rows: 2, full: true)
                let width = ink.x(12), height = ink.cell.height
                let columns = Int(width * 2), rows = Int(height * 2)
                var pixels = [UInt8](repeating: 0, count: columns * rows * 4)
                let context = try XCTUnwrap(CGContext(data: &pixels, width: columns, height: rows, bitsPerComponent: 8, bytesPerRow: columns * 4,
                                                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
                context.translateBy(x: 0, y: CGFloat(rows))
                context.scaleBy(x: 2, y: -2)
                ink.draw(grid.lines[0], in: context, width: width, links: [], chosen: nil)
                func inked(_ range: Range<CGFloat>) -> Int {
                    var count = 0
                    for y in 0..<rows { for x in Int(range.lowerBound * 2)..<min(columns, Int(range.upperBound * 2)) where abs(Int(pixels[(y * columns + x) * 4 + 1]) - 0x1C) > 24 { count += 1 } }
                    return count
                }
                XCTAssertGreaterThan(inked(ink.x(4)..<ink.x(6)), 12, "\(character) is missing")
                XCTAssertGreaterThan(inked(ink.x(8)..<ink.x(9)), 8, "The letter after \(character) is missing")
                XCTAssertEqual(inked(0..<(ink.x(4) - 2)), 0, "\(character) reaches into other cells")
                XCTAssertEqual(inked((ink.x(6) + 2)..<ink.x(8)), 0, "\(character) reaches into other cells")
            }
        }
    }

    @MainActor func testDrawingIsFastAndOnlyWhatChanged() throws {
        // The largest that a screen can show: 120 columns fit into the unfolded Duo at 9 points.
        let canvas = TerminalCanvas(size: 9)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 672, height: 640))
        canvas.frame = window.bounds
        window.addSubview(canvas)
        window.isHidden = false
        canvas.layoutIfNeeded()

        // 120 × 50, every cell filled, colours change every few cells.
        var bytes = "\u{1B}[2J"
        for row in 1...50 {
            bytes += "\u{1B}[\(row);1H"
            for part in 0..<20 { bytes += "\u{1B}[0;38;5;\(16 + (row * 7 + part * 5) % 200)\(part % 5 == 0 ? ";48;5;236" : "")m" + (part % 7 == 3 ? "中文 │" : "ab\(part % 10)xyz") }
        }
        var parts: [(Double, Double)] = []
        func show(_ text: String, full: Bool) -> Double {
            let start = CACurrentMediaTime()
            canvas.show(.init(bytes: Data(text.utf8), cols: 120, rows: 50, full: full))
            canvas.layoutIfNeeded()
            let middle = CACurrentMediaTime()
            for case let row as TerminalRowView in canvas.subviews { row.layer.displayIfNeeded() }
            parts.append(((middle - start) * 1000, (CACurrentMediaTime() - middle) * 1000))
            return (CACurrentMediaTime() - start) * 1000
        }
        _ = show(bytes, full: true)
        var times: [Double] = []
        for round in 0..<21 { times.append(show(bytes.replacingOccurrences(of: "xyz", with: round % 2 == 0 ? "XYZ" : "xyz"), full: true)) }
        times.sort()
        let read = parts.map(\.0).sorted()[11], drawn = parts.map(\.1).sorted()[11]
        print("TERMINAL full frame 120x50 median_ms=\(times[10]) worst_ms=\(times[20]) read_ms=\(read) draw_ms=\(drawn)")
        // Three of them optimised. The usual test build is not optimised.
        XCTAssertLessThan(times[10], 40)

        let before = TerminalRowView.drawings
        _ = show("\u{1B}[10;5Hchanged\u{1B}[12;1H\u{1B}[0m中", full: false)
        XCTAssertEqual(TerminalRowView.drawings - before, 2, "Only the two changed rows are drawn")
        let still = TerminalRowView.drawings
        _ = show("\u{1B}[3;3H", full: false)
        XCTAssertEqual(TerminalRowView.drawings, still, "Moving the cursor draws no row")
        canvas.close()
    }
}

final class TerminalRulesTests: XCTestCase {
    private func grid(_ text: String, cols: Int = 20, rows: Int = 5) -> TerminalGrid {
        var grid = TerminalGrid(cols: cols, rows: rows)
        grid.apply(Data(text.utf8), cols: cols, rows: rows, full: true)
        return grid
    }

    func testUnknownSequencesAreNeverShown() {
        let noise = "a\u{1B}[?1049h\u{1B}[>4;2m\u{1B}[2 q\u{1B}[!p\u{1B}]52;c;aGk=\u{7}\u{1B}]777;notify;x;y\u{1B}\\\u{1B}P+q544e\u{1B}\\\u{1B}_Gi=1;AAAA\u{1B}\\\u{1B}(B\u{1B}=\u{1B}[38;9;1m\u{1B}[99zb\u{85}\u{9B}c\u{1B}[1;2;3;4;5;6;7wd"
        XCTAssertEqual(grid(noise).lines[0].text, "abcd")
    }

    func testMovementsAndErasing() {
        XCTAssertEqual(grid("one\r\ntwo\r\nthree\u{1B}[2;1H\u{1B}[M").text.prefix(3), ["one", "three", ""])
        XCTAssertEqual(grid("one\r\ntwo\u{1B}[1;1H\u{1B}[2L").text.prefix(4), ["", "", "one", "two"])
        XCTAssertEqual(grid("abcdef\u{1B}[1;3H\u{1B}[2P").lines[0].text, "abef")
        XCTAssertEqual(grid("abcdef\u{1B}[1;3H\u{1B}[2@").lines[0].text, "ab  cdef")
        XCTAssertEqual(grid("abcdef\u{1B}[1;3H\u{1B}[2X").lines[0].text, "ab  ef")
        XCTAssertEqual(grid((1...7).map(String.init).joined(separator: "\r\n")).text, ["3", "4", "5", "6", "7"])
        // A wide character that does not fit moves on, and half a one never stays.
        XCTAssertEqual(grid("1234567890123456789中").text.prefix(2), ["1234567890123456789", "中"])
        XCTAssertEqual(grid("中文\u{1B}[1;3H一").lines[0].text, "中一")
    }

    func testWidths() {
        for (character, width) in [("a", 1), ("中", 2), ("，", 2), ("…", 1), ("—", 1), ("│", 1), ("한", 2), ("🦊", 2), ("👩‍💻", 2), ("🇨🇳", 2), ("❤️", 2), ("☀", 1), ("e\u{301}", 1), ("\u{F07C}", 1), ("⏵", 1), ("ｱ", 1)] as [(Character, Int)] {
            XCTAssertEqual(CellWidth.of(character), width, String(character))
        }
        XCTAssertEqual(CellWidth.of(Unicode.Scalar(0x200B)!), 0)
        // One character for new systems, two for old ones, two cells for both.
        XCTAssertEqual("क्ष".reduce(0) { $0 + CellWidth.of($1) }, 2)
    }

    func testRisen() {
        let before = grid("alpha\r\nbeta\r\ngamma\r\ndelta\r\nepsilon", rows: 5)
        XCTAssertEqual(grid("beta\r\ngamma\r\ndelta\r\nepsilon\r\nzeta").risen(from: before), 1)
        XCTAssertEqual(grid("alpha\r\nbeta\r\ngamma\r\ndelta\r\nepsilon!").risen(from: before), 0)
        XCTAssertEqual(grid("one\r\ntwo\r\nthree\r\nfour\r\nfive").risen(from: before), 0)
        XCTAssertTrue(grid("one\r\ntwo\r\nthree\r\nfour\r\nfive").differs(from: before))
        XCTAssertFalse(grid("alpha\r\nbeta\r\ngamma\r\ndelta\r\nepsilon!").differs(from: before))
    }

    func testLinksAcrossRows() throws {
        let screen = grid("see http://localhost:5173/some/path?x=1), and\r\nhttps://example.com/a(b) │\r\nnot@localhost:3000 foo.localhost:3000", cols: 24, rows: 6)
        let found = TerminalLinks.find(in: screen.lines)
        XCTAssertEqual(found.map(\.url.absoluteString), ["http://localhost:5173/some/path?x=1", "https://example.com/a(b)"])
        XCTAssertEqual(found[0].spans.map(\.row), [0, 1])
        XCTAssertTrue(found[0].contains(TerminalPoint(row: 1, col: 2)))
        XCTAssertFalse(found[0].contains(TerminalPoint(row: 0, col: 1)))
        let named = grid("\u{1B}]8;;https://example.com/hidden\u{1B}\\docs\u{1B}]8;;\u{1B}\\ rest")
        XCTAssertEqual(TerminalLinks.find(in: named.lines).first?.url.absoluteString, "https://example.com/hidden")
        XCTAssertEqual(TerminalLinks.find(in: named.lines).first?.spans.first?.cols, 0..<4)
        XCTAssertTrue(TerminalLinks.find(in: grid("\u{1B}]8;;file:///etc/passwd\u{1B}\\x\u{1B}]8;;\u{1B}\\").lines).isEmpty)
    }

    func testSelection() {
        let screen = grid("cd ~/Projects/app-1 && echo 你好世界\r\nshort\r\n│ box │", cols: 24, rows: 5)
        let word = TerminalSelection.word(at: TerminalPoint(row: 0, col: 8), in: screen.lines[0])
        XCTAssertEqual(TerminalSelection.text([(0, screen.lines[0])], word), "~/Projects/app-1")
        // A long line that only wrapped at the edge is one line again.
        let all = TerminalSelection(from: TerminalPoint(row: 0, col: 0), to: TerminalPoint(row: 3, col: 24))
        let rows = (0...3).map { ($0, screen.lines[$0]) }
        XCTAssertEqual(TerminalSelection.text(rows, all), "cd ~/Projects/app-1 && echo 你好世界\nshort\n│ box │")
        XCTAssertEqual(TerminalSelection.word(at: TerminalPoint(row: 2, col: 20), in: screen.lines[2]).from.col, 0)
        XCTAssertEqual(all.columns(in: 1, count: 24), 0..<24)
        XCTAssertNil(all.columns(in: 4, count: 24))
    }

    func testControlKeys() {
        XCTAssertEqual(ControlKey(control: "C")?.rawValue, "ctrl-c")
        XCTAssertEqual(ControlKey(control: "c"), .interrupt)
        XCTAssertEqual(ControlKey(control: "r")?.label, "Ctrl+R")
        XCTAssertEqual(ControlKey(control: "m"), .enter)
        XCTAssertEqual(ControlKey(control: "i"), .tab)
        for wrong in ["中", "1", "é", "["] { XCTAssertNil(ControlKey(control: Character(wrong))) }
        // The names that mac/bridge/terminal.py knows.
        let known = Set(["enter", "esc", "tab", "space", "up", "down", "left", "right", "backspace", "home", "end", "pageup", "pagedown", "shift-tab", "delete"] + "abcdefghijklmnopqrstuvwxyz".map { "ctrl-\($0)" })
        for key in [ControlKey.enter, .esc, .tab, .backtab, .up, .down, .left, .right, .backspace, .delete, .space, .home, .end, .pageup, .pagedown, .interrupt, .clear] { XCTAssertTrue(known.contains(key.rawValue), key.rawValue) }
        for agent in AgentKind.allCases { for hint in ControlHint.hints(for: agent) { XCTAssertNotNil(ControlKey(control: Character(hint.letter))) } }
    }

    // MARK: Colours

    @MainActor func testTextStaysReadable() {
        for index in UInt32(0)..<256 {
            let cell = TerminalCell(code: 97, ink: TerminalCell.paletteBit | index)
            let shown = TerminalInk.colours(of: cell, highContrast: false)
            XCTAssertGreaterThanOrEqual(Contrast.ratio(shown.ink, 0x1B1C30), 4.5, "colour \(index)")
        }
        // Black on white, as Herdr sends inverse text, is softened.
        let inverse = TerminalInk.colours(of: TerminalCell(code: 97, ink: TerminalCell.exactBit, back: TerminalCell.exactBit | 0xFF_FFFF), highContrast: false)
        XCTAssertEqual(inverse.back, 0xE4E6F4)
        XCTAssertEqual(inverse.ink, 0x1B1C30)
    }
}

/// Scrolling, older output, keyboard, selection.
@MainActor final class TerminalCanvasTests: XCTestCase {
    private var canvas: TerminalCanvas!
    private var asked: [Int] = []
    private var wheel: [(Bool, Int)] = []
    private var sizes: [Viewport] = []

    override func setUp() async throws {
        canvas = TerminalCanvas(size: 13)
        canvas.wantsHistory = { [unowned self] in self.asked.append($0) }
        canvas.wheeled = { [unowned self] in self.wheel.append(($0, $1)) }
        canvas.resized = { [unowned self] in self.sizes.append($0) }
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: canvas.ink.cell.height * 20)
        canvas.layoutIfNeeded()
        asked = []; wheel = []
    }

    override func tearDown() async throws { canvas.close() }

    private func show(_ lines: [String], full: Bool = true) {
        canvas.show(.init(bytes: Data(("\u{1B}[H" + lines.map { $0 + "\u{1B}[K" }.joined(separator: "\r\n")).utf8), cols: 46, rows: 20, full: full))
        canvas.layoutIfNeeded()
    }

    private func page(_ first: Int) -> [String] { (first..<(first + 20)).map { "line \($0)" } }
    private var top: String { canvas.accessibilityContent(forLineNumber: 0) ?? "" }

    func testSizeIsToldOnceAndNotForTheKeyboard() {
        XCTAssertEqual(sizes.last?.rows, 20)
        let count = sizes.count
        canvas.covered = 200
        canvas.layoutIfNeeded()
        XCTAssertEqual(sizes.count, count)
    }

    func testKeyboardLeavesTheCursorVisible() {
        show(page(0))
        canvas.covered = canvas.ink.cell.height * 12
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 12")
        XCTAssertEqual(canvas.accessibilityContent(forLineNumber: 7), "line 19")
        // A program with the cursor far above the end.
        canvas.show(.init(bytes: Data("\u{1B}[3;1H".utf8), cols: 46, rows: 20, full: false))
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 2")
        canvas.covered = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 0")
    }

    /// No line is on the screen twice, and none is missing, whatever happens to the size.
    func testEveryLineHasOneView() {
        func check(_ step: String) {
            canvas.layoutIfNeeded()
            let shown = canvas.subviews.compactMap { $0 as? TerminalRowView }.filter { !$0.isHidden }
            XCTAssertEqual(Set(shown.map(\.frame.minY)).count, shown.count, step)
            let bottom = canvas.contentOffset.y + canvas.bounds.height
            for row in shown { XCTAssertTrue(row.frame.maxY > canvas.contentOffset.y && row.frame.minY < bottom, step) }
            XCTAssertGreaterThanOrEqual(shown.count, Int(min(canvas.contentSize.height, canvas.bounds.height - canvas.covered) / canvas.ink.cell.height), step)
        }
        show(page(0)); check("first")
        canvas.showHistory((0..<90).map { "older \($0)" }, hasMore: false, limit: 384); check("history")
        canvas.setFont(8); check("small")
        canvas.setFont(20); check("large")
        canvas.setFont(13); check("normal")
        canvas.frame.size.height *= 1.7; check("taller")
        canvas.covered = 200; check("keyboard")
        show(page(5), full: false); check("moved")
        canvas.covered = 0; check("no keyboard")
        canvas.frame.size.height /= 1.7; check("shorter")
    }

    func testOlderOutputStaysInPlace() {
        show(page(100))
        canvas.showHistory((60..<100).map { "line \($0)" }, hasMore: true, limit: 384)
        XCTAssertEqual(top, "line 100")
        // Reading, 30 lines back.
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y -= canvas.ink.cell.height * 30
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 70")
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        // Five new lines on the Mac: nothing moves, nothing is lost.
        for step in 1...5 { show(page(100 + step), full: false) }
        XCTAssertEqual(top, "line 70")
        // More from the beginning arrives above.
        canvas.showHistory((0..<105).map { "line \($0)" }, hasMore: false, limit: 1152)
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 70")
        canvas.toEnd(animated: false)
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 105")
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 0")
    }

    func testOnlyTheEndReadAgainKeepsTheBeginning() {
        show(page(200))
        canvas.showHistory((0..<200).map { "line \($0)" }, hasMore: false, limit: 1152)
        canvas.showHistory((150..<200).map { "line \($0)" }, hasMore: true, limit: 50)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 0")
    }

    func testOlderReplyKeepsRowsScrolledSinceTheRequest() {
        show(page(484))
        canvas.showHistory((100..<484).map { "line \($0)" }, hasMore: true, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(asked.last, 1152)
        for step in 1...3 { show(page(484 + step), full: false) }
        XCTAssertEqual(canvas.rowAbove?.text, "line 486")
        canvas.showHistory((0..<485).map { "line \($0)" }, hasMore: false, limit: 1152)
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 100")
        XCTAssertEqual(canvas.keepsake.history.suffix(5).map(\.text), (482..<487).map { "line \($0)" })
        XCTAssertTrue(canvas.knowsAbove)
        canvas.showHistory((100..<487).map { "line \($0)" }, hasMore: true, limit: 387)
        XCTAssertEqual(canvas.keepsake.history.suffix(5).map(\.text), (482..<487).map { "line \($0)" })
    }

    func testLongScrollAndUnalignedHistoryReply() {
        show(page(100))
        canvas.showHistory((40..<100).map { "line \($0)" }, hasMore: true, limit: 60)
        canvas.requestHistory(384)
        for step in 1...50 { show(page(100 + step), full: false) }
        canvas.showHistory((0..<100).map { "line \($0)" }, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.keepsake.history.map(\.text), (0..<150).map { "line \($0)" })
        canvas.requestHistory(384)
        show(page(151), full: false)
        canvas.showHistory(["another reading"], hasMore: false, limit: 384)
        XCTAssertEqual(canvas.rowAbove?.text, "line 150")
        XCTAssertFalse(canvas.knowsAbove)
    }

    func testOlderReplyWhileScrolledRowsWaitBehindASelection() {
        show(page(100))
        canvas.showHistory((40..<100).map { "line \($0)" }, hasMore: true, limit: 60)
        canvas.requestHistory(384)
        canvas.choose(TerminalSelection(from: .init(row: 0, col: 0), to: .init(row: 0, col: 8)))
        for step in 1...3 { show(page(100 + step), full: false) }
        XCTAssertEqual(canvas.heldCount, 3)
        canvas.showHistory((0..<101).map { "line \($0)" }, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.selectedText, "line 100")
        canvas.clearSelection()
        XCTAssertEqual(canvas.keepsake.history.map(\.text), (0..<103).map { "line \($0)" })
    }

    /// After a fold every long line breaks elsewhere. Old and new pieces are never mixed.
    func testAnotherWidthStartsAgain() {
        show(page(50))
        canvas.showHistory((0..<50).map { "line \($0)" }, hasMore: false, limit: 384)
        canvas.show(.init(bytes: Data("\u{1B}[Hwide".utf8), cols: 80, rows: 20, full: true))
        canvas.showHistory((20..<50).map { "line \($0)" }, hasMore: false, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 20")
    }

    func testInstallingDeepHistory() {
        let lines = (0..<2048).map { String(10_000 + $0) + String(repeating: "x", count: 115) }
        var times: [Double] = []
        for _ in 0..<3 {
            let view = TerminalCanvas(size: 13)
            view.frame = canvas.frame
            view.layoutIfNeeded()
            view.show(.init(bytes: Data("live".utf8), cols: 120, rows: 20, full: true))
            let before = view.historyCells
            let start = CACurrentMediaTime()
            view.showHistory(lines, hasMore: false, limit: 2048)
            view.layoutIfNeeded()
            times.append((CACurrentMediaTime() - start) * 1000)
            XCTAssertEqual(view.historyCells, before, "Only the live screen is visible")
            view.close()
        }
        print("TERMINAL history 2048x120 first_ms=\(times) median_ms=\(times.sorted()[1])")
        XCTAssertLessThan(times.sorted()[1], 19, "The eager installation took 38.42 ms")

        show(page(2048))
        canvas.showHistory(lines, hasMore: false, limit: 2048)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = canvas.ink.cell.height * 1000
        canvas.layoutIfNeeded()
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        XCTAssertEqual(top, lines[1000])
        canvas.choose(TerminalSelection(from: TerminalPoint(row: -1048, col: 0), to: TerminalPoint(row: -1048, col: 5)))
        let before = canvas.historyCells, offset = canvas.contentOffset
        let start = CACurrentMediaTime()
        canvas.showHistory(lines, hasMore: false, limit: 2048)
        canvas.layoutIfNeeded()
        print("TERMINAL history repeat_ms=\((CACurrentMediaTime() - start) * 1000) extra_cells=\(canvas.historyCells - before)")
        XCTAssertEqual(canvas.historyCells, before)
        XCTAssertEqual(canvas.contentOffset, offset)
        XCTAssertEqual(canvas.selectedText, "11000")
        XCTAssertEqual(top, lines[1000])
        canvas.showHistory(["earlier"] + lines, hasMore: false, limit: 2048)
        canvas.layoutIfNeeded()
        XCTAssertEqual(canvas.selectedText, "11000")
        XCTAssertEqual(top, lines[1000])
        XCTAssertEqual(canvas.historyCells, before)
    }

    func testHistoryKeepsMatchingColouredRows() {
        var grid = TerminalGrid(cols: 46, rows: 20)
        grid.apply(Data("\u{1B}[31m中👩‍💻".utf8), cols: 46, rows: 20, full: true)
        canvas.recall(grid, history: [TerminalCanvas.HistoryLine(grid.lines[0])])
        let lines = ["first", "a\tb", "中👩‍💻   "]
        canvas.showHistory(lines, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.rowAbove, grid.lines[0])
        XCTAssertEqual(canvas.keepsake.history.map { $0.cells.text }, ["first", "a       b", "中👩‍💻"])
        let before = canvas.historyCells
        canvas.showHistory(lines, hasMore: false, limit: 384)
        XCTAssertEqual(canvas.rowAbove, grid.lines[0])
        XCTAssertEqual(canvas.keepsake.history.map(\.text), ["first", "a       b", "中👩‍💻"])
        XCTAssertEqual(canvas.historyCells, before)
    }

    func testOlderOutputArrivingUnderAPageKeepsTheReadingPosition() {
        show(page(500))
        canvas.showHistory((300..<500).map { "line \($0)" }, hasMore: true, limit: 384)
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = canvas.ink.cell.height * 100
        canvas.scrollViewDidEndDragging(canvas, willDecelerate: false)
        XCTAssertEqual(top, "line 400")
        let offset = canvas.contentOffset, places = canvas.placements
        canvas.isSuspended = true
        canvas.showHistory((0..<500).map { "line \($0)" }, hasMore: false, limit: 1152)
        show(page(501), full: false)
        XCTAssertEqual(canvas.contentOffset, offset)
        XCTAssertEqual(canvas.placements, places)
        canvas.isSuspended = false
        XCTAssertEqual(top, "line 400")
        canvas.toEnd(animated: false)
        XCTAssertEqual(top, "line 501")
    }

    func testScrollingIsLocalAndCheap() {
        show(page(2000))
        canvas.showHistory((0..<2000).map { "line \($0) with some more text 中文" }, hasMore: false, limit: 2048)
        asked = []
        canvas.scrollViewWillBeginDragging(canvas)
        var times: [Double] = []
        let end = canvas.contentOffset.y
        for step in 0..<600 {
            let start = CACurrentMediaTime()
            canvas.contentOffset.y = end - CGFloat(step) * 23
            canvas.layoutIfNeeded()
            for case let row as TerminalRowView in canvas.subviews { row.layer.displayIfNeeded() }
            times.append((CACurrentMediaTime() - start) * 1000)
        }
        times.sort()
        print("TERMINAL scroll 600 steps median_ms=\(times[300]) p95_ms=\(times[570]) worst_ms=\(times[599])")
        XCTAssertLessThan(times[570], 8)
        XCTAssertTrue(asked.isEmpty)
        XCTAssertTrue(wheel.isEmpty)
        XCTAssertLessThan(canvas.subviews.filter { $0 is TerminalRowView }.count, 26)
    }

    func testSelectionHoldsThePictureStill() {
        show(page(0))
        canvas.showHistory(["older"], hasMore: false, limit: 384)
        canvas.choose(TerminalSelection(from: TerminalPoint(row: 0, col: 0), to: TerminalPoint(row: 1, col: 4)))
        XCTAssertEqual(canvas.selectedText, "line 0\nline")
        show(page(3), full: false)
        XCTAssertEqual(canvas.selectedText, "line 0\nline")
        XCTAssertEqual(top, "line 0")
        canvas.clearSelection()
        canvas.layoutIfNeeded()
        XCTAssertEqual(top, "line 3")
        canvas.scrollViewWillBeginDragging(canvas)
        canvas.contentOffset.y = 0
        canvas.layoutIfNeeded()
        XCTAssertEqual((0..<5).map { canvas.accessibilityContent(forLineNumber: $0) }, ["older", "line 0", "line 1", "line 2", "line 3"])
    }

    func testThePictureOfAnotherTimeIsNotLive() {
        show(page(0))
        let kept = canvas.keepsake
        let next = TerminalCanvas(size: 13)
        next.recall(kept.grid, history: kept.history)
        next.frame = canvas.frame
        next.layoutIfNeeded()
        XCTAssertEqual(next.accessibilityIdentifier, "terminalLoading")
        XCTAssertEqual(next.accessibilityContent(forLineNumber: 0), "line 0")
        next.show(.init(bytes: Data("\u{1B}[2Jnew".utf8), cols: 46, rows: 20, full: true))
        XCTAssertEqual(next.accessibilityIdentifier, "terminalReady")
        next.close()
    }
}

/// The input behind the keyboard.
@MainActor final class CatcherTests: XCTestCase {
    private var catcher: CatcherView!
    private var log: [String] = []
    private var keyboard: TerminalKeyboard!

    override func setUp() async throws {
        catcher = CatcherView()
        keyboard = TerminalKeyboard()
        catcher.keyboard = keyboard
        catcher.typed = { [unowned self] in self.log.append($0) }
        catcher.pressed = { [unowned self] in self.log.append("<\($0.rawValue)>") }
        catcher.pasted = { [unowned self] in self.log.append("paste:\($0)") }
        catcher.composing = { [unowned self] in self.log.append("[\($0)]") }
        log = []
    }

    func testEveryCharacterGoesOut() {
        for letter in "echo $((1+2))" { catcher.insertText(String(letter)) }
        XCTAssertEqual(log.joined(), "echo $((1+2))")
        catcher.deleteBackward()
        catcher.insertText("\n")
        catcher.insertText("\t")
        XCTAssertEqual(log.suffix(3), ["<backspace>", "<enter>", "<tab>"])
    }

    func testPinyinIsHeldUntilItIsChosen() throws {
        catcher.setMarkedText("n", selectedRange: NSRange(location: 1, length: 0))
        catcher.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        XCTAssertEqual(catcher.text(in: try XCTUnwrap(catcher.markedTextRange)), "ni")
        catcher.insertText("你")
        XCTAssertEqual(log, ["[n]", "[ni]", "[]", "你"])
        XCTAssertNil(catcher.markedTextRange)
        catcher.setMarkedText("abc", selectedRange: NSRange(location: 3, length: 0))
        catcher.unmarkText()
        XCTAssertEqual(log.suffix(2), ["[]", "abc"])
        catcher.setMarkedText("x", selectedRange: NSRange(location: 1, length: 0))
        _ = catcher.resignFirstResponder()
        XCTAssertEqual(log.suffix(1), ["[]"])
    }

    func testHardwareKeys() {
        func meaning(_ code: UIKeyboardHIDUsage, _ characters: String = "", _ plain: String = "", _ flags: UIKeyModifierFlags = [], composes: Bool = false) -> CatcherView.Meaning? {
            CatcherView.meaning(code: code, characters: characters, plain: plain, flags: flags, composes: composes)
        }
        XCTAssertEqual(meaning(.keyboardUpArrow, "UIKeyInputUpArrow", "UIKeyInputUpArrow"), .key(.up))
        XCTAssertEqual(meaning(.keyboardTab, "\t", "\t", .shift), .key(.backtab))
        XCTAssertEqual(meaning(.keyboardC, "\u{3}", "c", .control), .key(.interrupt))
        XCTAssertEqual(meaning(.keyboardR, "\u{12}", "r", .control), .key(ControlKey(rawValue: "ctrl-r")))
        XCTAssertEqual(meaning(.keyboardX, "X", "x", .shift), .text("X"))
        XCTAssertNil(meaning(.keyboardN, "n", "n", composes: true), "Pinyin belongs to the system")
        XCTAssertEqual(meaning(.keyboardC, "\u{3}", "c", .control, composes: true), .key(.interrupt))
        XCTAssertNil(meaning(.keyboardF5, "UIKeyInputF5", "UIKeyInputF5"))
        XCTAssertEqual(meaning(.keyboardC, "c", "c", .command), .copy)
        XCTAssertNil(meaning(.keyboardV, "v", "v", .command), "The system pastes")
        XCTAssertEqual(meaning(.keyboardEqualSign, "=", "=", .command), .size(1))
        // Second review, 6: Return in every form happens once, however long it is held.
        for once in [meaning(.keyboardReturnOrEnter, "\r", "\r"), meaning(.keypadEnter, "\u{3}", "\u{3}"), meaning(.keyboardJ, "\n", "j", .control), meaning(.keyboardM, "\r", "m", .control),
                     meaning(.keyboardC, "\u{3}", "c", .control), meaning(.keyboardX, "x", "x"), meaning(.keyboardTab, "\t", "\t"), meaning(.keyboardEscape), meaning(.keyboardC, "c", "c", .command)] {
            XCTAssertEqual(once?.repeats, false, String(describing: once))
        }
        for held in [UIKeyboardHIDUsage.keyboardUpArrow, .keyboardLeftArrow, .keyboardPageDown, .keyboardDeleteOrBackspace] { XCTAssertEqual(meaning(held)?.repeats, true) }
    }

    func testControlTakesTheNextLetter() {
        keyboard.holdsControl = true
        catcher.insertText("r")
        XCTAssertFalse(keyboard.holdsControl)
        keyboard.holdsControl = true
        // The same key on a Pinyin keyboard.
        catcher.setMarkedText("c", selectedRange: NSRange(location: 1, length: 0))
        keyboard.holdsControl = true
        catcher.insertText("中")
        XCTAssertEqual(log, ["<ctrl-r>", "<ctrl-c>", "中"])
        XCTAssertNil(catcher.markedTextRange)
    }
}

/// What 1.2 has left behind and what is still true.
final class CoreRulesTests: XCTestCase {
    func testIPv4AllowlistIsCanonicalAndExact() {
        for value in ["100.64.0.0", "100.123.45.6", "100.127.255.255"] { XCTAssertEqual(PrivateMac(value)?.address, value) }
        for value in ["100.63.255.255", "100.128.0.0", "100.999.1.1", "100.64.001.1", "100.64.1.", "127.0.0.1", "localhost", "::1", "192.168.0.12",
                      "100.64.1.1:80", "http://100.64.0.1", "100.64.0.1/", "100.64.0.1?x=1", "100.64.0.1@host", "１００.64.1.1", "100.64.0.1\n",
                      "100.64.0.1%00", "100..64.0.1", "100.64.0.-1", "0x64.64.1.1"] {
            XCTAssertNil(PrivateMac(value), value)
        }
    }

    func testMultilineAndControlPolicy() {
        XCTAssertNil(InputRule.issue("中文 👋🏼\nhello", submit: true))
        XCTAssertNotNil(InputRule.issue("a\nb", submit: false))
        for value in ["", "a\u{0}b", "\u{1b}[C", "a\rb", "\u{7f}", "\t", "\u{9b}"] { XCTAssertNotNil(InputRule.issue(value, submit: true)) }
        XCTAssertNil(InputRule.issue(String(repeating: "a", count: 16_384), submit: true))
        XCTAssertNotNil(InputRule.issue(String(repeating: "序", count: 5_462), submit: true))
        XCTAssertEqual(Viewport(cols: 0, rows: 401), Viewport(cols: 24, rows: 90))
    }

    @MainActor func testConnectionHasNoAmbientState() {
        let config = SecureChannel.configuration()
        XCTAssertNil(config.urlCache)
        XCTAssertNil(config.httpCookieStorage)
        XCTAssertNil(config.urlCredentialStorage)
        XCTAssertFalse(config.httpShouldSetCookies)
        XCTAssertEqual(config.connectionProxyDictionary?["HTTPEnable"] as? Int, 0)
    }
}

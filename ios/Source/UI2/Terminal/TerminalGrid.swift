import Foundation

/// One cell of the Mac's screen. Small and plain, because thousands of them are
/// compared for every frame.
struct TerminalCell: Equatable {
    /// 0 is the colour of the terminal, `paletteBit` one of 256, `exactBit` a colour itself.
    static let paletteBit: UInt32 = 0x0100_0000
    static let exactBit: UInt32 = 0x0200_0000

    struct Flags: OptionSet, Equatable {
        let rawValue: UInt16
        static let bold = Flags(rawValue: 1), dim = Flags(rawValue: 2), italic = Flags(rawValue: 4), underline = Flags(rawValue: 8)
        static let inverse = Flags(rawValue: 16), strike = Flags(rawValue: 32), hidden = Flags(rawValue: 64)
        /// Typed on the phone, not confirmed by the Mac yet.
        static let guess = Flags(rawValue: 128)
        /// Pinyin that is still being composed.
        static let marked = Flags(rawValue: 256)
    }

    /// A Unicode scalar or a number from `Graphemes`.
    var code: UInt32 = 32
    var ink: UInt32 = 0
    var back: UInt32 = 0
    var flags: Flags = []
    /// 2 for a wide character, 0 for its second half.
    var width: UInt8 = 1
    /// Number of the address behind this cell, 0 for none.
    var link: UInt16 = 0

    var isBlank: Bool { code == 32 || width == 0 }
    /// Hidden on purpose, by attribute or as ink on the same ink.
    var isConcealing: Bool { flags.contains(.hidden) || ink != 0 && ink == back }
    var isFrame: Bool { (0x2500...0x259F).contains(code) }
}

struct TerminalPoint: Equatable, Comparable, Hashable {
    var row: Int
    var col: Int
    static func < (a: Self, b: Self) -> Bool { a.row == b.row ? a.col < b.col : a.row < b.row }
}

typealias TerminalRow = [TerminalCell]

/// The Mac's screen as cells. Understands what Herdr sends (positions, colours,
/// text, addresses) and the usual rest. What it does not know it skips, so no
/// escape code ever becomes visible. Pure value, tested against Herdr itself.
struct TerminalGrid: Equatable {
    private(set) var cols: Int
    private(set) var rows: Int
    var lines: [TerminalRow]
    var cursor = TerminalPoint(row: 0, col: 0)
    private(set) var showsCursor = true

    private var pen = TerminalCell()
    /// The last column was written. The next character starts a new line.
    private var wraps = false
    private var region: ClosedRange<Int>
    private var saved = TerminalPoint(row: 0, col: 0)
    /// Beginning of a sequence that the last frame did not finish.
    private var rest: [UInt8] = []

    init(cols: Int, rows: Int) {
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        lines = Array(repeating: Array(repeating: TerminalCell(), count: max(1, cols)), count: max(1, rows))
        region = 0...(max(1, rows) - 1)
    }

    static func == (a: Self, b: Self) -> Bool {
        a.cols == b.cols && a.rows == b.rows && a.cursor == b.cursor && a.showsCursor == b.showsCursor && a.lines == b.lines
    }

    // MARK: Frames

    mutating func apply(_ bytes: Data, cols: Int, rows: Int, full: Bool) {
        if full { self = TerminalGrid(cols: cols, rows: rows) } else if cols != self.cols || rows != self.rows { resize(cols: cols, rows: rows) }
        let input = rest + bytes
        rest = []
        input.withUnsafeBufferPointer { read($0) }
    }

    private mutating func resize(cols: Int, rows: Int) {
        let width = max(1, cols), height = max(1, rows)
        lines = (0..<height).map { row in
            var line = lines.indices.contains(row) ? Array(lines[row].prefix(width)) : []
            line += Array(repeating: TerminalCell(), count: width - line.count)
            if line[width - 1].width == 2 { line[width - 1] = TerminalCell() }
            return line
        }
        self.cols = width
        self.rows = height
        region = 0...(height - 1)
        cursor = TerminalPoint(row: min(cursor.row, height - 1), col: min(cursor.col, width - 1))
        wraps = false
    }

    private mutating func read(_ input: UnsafeBufferPointer<UInt8>) {
        var index = 0
        while index < input.count {
            let byte = input[index]
            if byte == 0x1B {
                guard let next = escape(input, index) else {
                    // More than this is not a sequence but a broken stream.
                    if input.count - index < 8192 { rest = Array(input[index...]) }
                    return
                }
                index = next
            } else if byte < 0x20 || byte == 0x7F {
                control(byte)
                index += 1
            } else {
                var end = index
                var plain = true
                while end < input.count, input[end] >= 0x20, input[end] != 0x7F {
                    if input[end] >= 0x80 { plain = false }
                    end += 1
                }
                if plain {
                    for position in index..<end { put(UInt32(input[position]), width: 1) }
                } else {
                    if end == input.count {
                        let whole = Self.wholeCharacters(input, from: index)
                        rest = Array(input[whole..<end])
                        end = whole
                    }
                    if end > index { write(String(decoding: input[index..<end], as: UTF8.self)) }
                    if !rest.isEmpty { return }
                }
                index = end
            }
        }
    }

    /// Where a character begins that is cut off by the end of a frame.
    private static func wholeCharacters(_ input: UnsafeBufferPointer<UInt8>, from start: Int) -> Int {
        var lead = input.count - 1
        while lead > start, input[lead] & 0xC0 == 0x80, input.count - lead < 4 { lead -= 1 }
        let byte = input[lead]
        let need = byte >= 0xF0 ? 4 : byte >= 0xE0 ? 3 : byte >= 0xC0 ? 2 : 1
        return input.count - lead < need ? lead : input.count
    }

    private mutating func write(_ text: String) {
        for character in text {
            if let ascii = character.asciiValue { put(UInt32(ascii), width: 1); continue }
            let width = CellWidth.of(character)
            if width > 0 { put(Graphemes.code(character), width: width) } else { join(character) }
        }
    }

    /// An accent that arrives on its own belongs to the character before it.
    private mutating func join(_ mark: Character) {
        guard !pen.isConcealing, mark.unicodeScalars.contains(where: { $0.value >= 0xA0 }) else { return }
        var col = wraps ? cursor.col : cursor.col - 1
        if col > 0, lines[cursor.row][col].width == 0 { col -= 1 }
        guard col >= 0 else { return }
        let joined = Graphemes.text(lines[cursor.row][col].code) + String(mark)
        if joined.count == 1, let one = joined.first { lines[cursor.row][col].code = Graphemes.code(one) }
    }

    private mutating func put(_ code: UInt32, width: Int) {
        if wraps || cursor.col + width > cols {
            guard width <= cols else { return }
            cursor.col = 0
            lineFeed()
        }
        let row = cursor.row, col = cursor.col
        // The Mac names every cell that changes. When it writes onto the second
        // half of a wide character, that character only had one cell there.
        if col > 0, lines[row][col].width == 0 { lines[row][col - 1].width = 1 }
        let next = col + width
        if next < cols, lines[row][next].width == 0 { lines[row][next] = TerminalCell(back: lines[row][next].back) }
        var cell = pen
        // Text that the program hides is not kept. What is not here cannot be
        // drawn, copied, found, remembered or read aloud.
        if pen.isConcealing { cell.link = 0 } else { cell.code = code }
        cell.width = UInt8(width)
        lines[row][col] = cell
        if width == 2 {
            cell.code = 32
            cell.width = 0
            lines[row][col + 1] = cell
        }
        wraps = next >= cols
        cursor.col = min(cols - 1, next)
    }

    // MARK: Control characters and sequences

    private mutating func control(_ byte: UInt8) {
        switch byte {
        case 8: cursor.col = max(0, cursor.col - 1); wraps = false
        case 9: cursor.col = min(cols - 1, (cursor.col / 8 + 1) * 8)
        case 10, 11, 12: lineFeed()
        case 13: cursor.col = 0; wraps = false
        default: break
        }
    }

    private mutating func lineFeed() {
        wraps = false
        if cursor.row == region.upperBound { shift(region, by: 1) } else { cursor.row = min(rows - 1, cursor.row + 1) }
    }

    /// Moves lines up, or down for a negative count, and fills with empty ones.
    private mutating func shift(_ range: ClosedRange<Int>, by count: Int) {
        let empty = Array(repeating: TerminalCell(back: pen.back), count: cols)
        let step = max(-range.count, min(range.count, count))
        let kept = step >= 0 ? Array(lines[(range.lowerBound + step)..<(range.upperBound + 1)])
            : Array(lines[range.lowerBound..<(range.upperBound + 1 + step)])
        let gap = Array(repeating: empty, count: abs(step))
        lines.replaceSubrange(range, with: step >= 0 ? kept + gap : gap + kept)
    }

    /// Position after the sequence, or nil when it is not complete yet.
    private mutating func escape(_ input: UnsafeBufferPointer<UInt8>, _ start: Int) -> Int? {
        guard start + 1 < input.count else { return nil }
        switch input[start + 1] {
        case UInt8(ascii: "["):
            var end = start + 2
            while end < input.count, (0x20...0x3F).contains(input[end]) { end += 1 }
            guard end < input.count else { return nil }
            guard (0x40...0x7E).contains(input[end]) else { return end }
            sequence(input, (start + 2)..<end, input[end])
            return end + 1
        case UInt8(ascii: "]"), UInt8(ascii: "P"), UInt8(ascii: "_"), UInt8(ascii: "^"), UInt8(ascii: "X"):
            var end = start + 2
            while end < input.count {
                if input[end] == 7 || input[end] == 0x9C && input[start + 1] != UInt8(ascii: "]") { break }
                if input[end] == 0x1B {
                    guard end + 1 < input.count else { return nil }
                    break
                }
                end += 1
            }
            guard end < input.count else { return nil }
            if input[start + 1] == UInt8(ascii: "]") { system(input[(start + 2)..<end]) }
            return input[end] == 0x1B && input[end + 1] == UInt8(ascii: "\\") ? end + 2 : input[end] == 0x1B ? end : end + 1
        case 0x20...0x2F:
            var end = start + 2
            while end < input.count, (0x20...0x2F).contains(input[end]) { end += 1 }
            return end < input.count ? end + 1 : nil
        case UInt8(ascii: "7"): saved = cursor
        case UInt8(ascii: "8"): cursor = clamp(saved); wraps = false
        case UInt8(ascii: "D"): lineFeed()
        case UInt8(ascii: "E"): cursor.col = 0; lineFeed()
        case UInt8(ascii: "M"): if cursor.row == region.lowerBound { shift(region, by: -1) } else { cursor.row = max(0, cursor.row - 1) }
        case UInt8(ascii: "c"): self = TerminalGrid(cols: cols, rows: rows)
        default: break
        }
        return start + 2
    }

    /// Erasing and moving can cut a wide character in two. No half ever stays.
    private mutating func mend(_ row: Int) {
        for col in 0..<cols {
            let width = lines[row][col].width
            if width == 2, col + 1 == cols || lines[row][col + 1].width != 0 { lines[row][col] = TerminalCell(back: lines[row][col].back) }
            if width == 0, col == 0 || lines[row][col - 1].width != 2 { lines[row][col] = TerminalCell(back: lines[row][col].back) }
        }
    }

    private func clamp(_ point: TerminalPoint) -> TerminalPoint {
        TerminalPoint(row: min(rows - 1, max(0, point.row)), col: min(cols - 1, max(0, point.col)))
    }

    private mutating func sequence(_ input: UnsafeBufferPointer<UInt8>, _ range: Range<Int>, _ final: UInt8) {
        var body = input[range]
        let isPrivate = body.first.map { (0x3C...0x3F).contains($0) } ?? false
        if isPrivate {
            // Only the cursor matters here.
            if body.removeFirst() == UInt8(ascii: "?"), final == UInt8(ascii: "h") || final == UInt8(ascii: "l"),
               body.split(separator: UInt8(ascii: ";")).contains(where: { $0.elementsEqual("25".utf8) }) {
                showsCursor = final == UInt8(ascii: "h")
            }
            return
        }
        guard !body.contains(where: { (0x20...0x2F).contains($0) }) else { return }
        if final == UInt8(ascii: "m") { style(body); return }

        var numbers: [Int] = []
        var number: Int?
        for byte in body {
            if byte == UInt8(ascii: ";") { numbers.append(number ?? 0); number = nil }
            else if byte >= 0x30, byte <= 0x39 { number = min(99_999, (number ?? 0) * 10 + Int(byte - 0x30)) }
        }
        numbers.append(number ?? 0)
        let first = numbers[0], count = max(1, first)

        func erase(_ row: Int, _ cells: Range<Int>) {
            for col in cells { lines[row][col] = TerminalCell(back: pen.back) }
            mend(row)
        }

        switch final {
        case UInt8(ascii: "H"), UInt8(ascii: "f"):
            cursor = clamp(TerminalPoint(row: count - 1, col: max(1, numbers.count > 1 ? numbers[1] : 1) - 1))
        case UInt8(ascii: "A"), UInt8(ascii: "k"): cursor = clamp(TerminalPoint(row: cursor.row - count, col: cursor.col))
        case UInt8(ascii: "B"), UInt8(ascii: "e"): cursor = clamp(TerminalPoint(row: cursor.row + count, col: cursor.col))
        case UInt8(ascii: "C"), UInt8(ascii: "a"): cursor = clamp(TerminalPoint(row: cursor.row, col: cursor.col + count))
        case UInt8(ascii: "D"), UInt8(ascii: "j"): cursor = clamp(TerminalPoint(row: cursor.row, col: cursor.col - count))
        case UInt8(ascii: "E"): cursor = clamp(TerminalPoint(row: cursor.row + count, col: 0))
        case UInt8(ascii: "F"): cursor = clamp(TerminalPoint(row: cursor.row - count, col: 0))
        case UInt8(ascii: "G"), UInt8(ascii: "`"): cursor = clamp(TerminalPoint(row: cursor.row, col: count - 1))
        case UInt8(ascii: "d"): cursor = clamp(TerminalPoint(row: count - 1, col: cursor.col))
        case UInt8(ascii: "J"):
            if first == 0 { erase(cursor.row, cursor.col..<cols) }
            if first == 1 { erase(cursor.row, 0..<(cursor.col + 1)) }
            let hit = first == 0 ? (cursor.row + 1)..<rows : first == 1 ? 0..<cursor.row : 0..<rows
            for row in hit { erase(row, 0..<cols) }
        case UInt8(ascii: "K"):
            erase(cursor.row, first == 0 ? cursor.col..<cols : first == 1 ? 0..<(cursor.col + 1) : 0..<cols)
        case UInt8(ascii: "X"): erase(cursor.row, cursor.col..<min(cols, cursor.col + count))
        case UInt8(ascii: "P"), UInt8(ascii: "@"):
            let gap = Array(repeating: TerminalCell(back: pen.back), count: min(count, cols - cursor.col))
            var tail = Array(lines[cursor.row][cursor.col...])
            tail = final == UInt8(ascii: "P") ? Array(tail.dropFirst(gap.count)) + gap : Array((gap + tail).prefix(tail.count))
            lines[cursor.row].replaceSubrange(cursor.col..., with: tail)
            mend(cursor.row)
        case UInt8(ascii: "L"), UInt8(ascii: "M"):
            if region.contains(cursor.row) { shift(cursor.row...region.upperBound, by: final == UInt8(ascii: "M") ? count : -count) }
        case UInt8(ascii: "S"): shift(region, by: count)
        case UInt8(ascii: "T"): shift(region, by: -count)
        case UInt8(ascii: "r"):
            let low = count - 1, high = min(rows, numbers.count > 1 && numbers[1] > 0 ? numbers[1] : rows) - 1
            if low < high { region = low...high; cursor = TerminalPoint(row: 0, col: 0) }
        case UInt8(ascii: "s"): saved = cursor
        case UInt8(ascii: "u"): cursor = clamp(saved)
        default: return
        }
        wraps = false
    }

    private mutating func style(_ body: Slice<UnsafeBufferPointer<UInt8>>) {
        // Numbers after a colon refine the one before it, for example 4:3 or 38:2::r:g:b.
        var values: [(value: Int, refines: Bool)] = []
        var value = 0, refines = false
        for byte in body {
            if byte == UInt8(ascii: ";") || byte == UInt8(ascii: ":") {
                values.append((value, refines))
                value = 0
                refines = byte == UInt8(ascii: ":")
            } else if byte >= 0x30, byte <= 0x39 { value = min(99_999, value * 10 + Int(byte - 0x30)) }
        }
        values.append((value, refines))

        var index = 0
        func colour() -> UInt32? {
            var parts: [Int] = []
            if index + 1 < values.count, values[index + 1].refines {
                while index + 1 < values.count, values[index + 1].refines { index += 1; parts.append(values[index].value) }
                // A colour space may stand between the kind and the three values.
                if parts.first == 2, parts.count >= 5 { parts.remove(at: 1) }
            } else if index + 1 < values.count {
                let count = values[index + 1].value == 2 ? 4 : 2
                parts = values[(index + 1)..<min(values.count, index + 1 + count)].map(\.value)
                index = min(values.count - 1, index + count)
            }
            if parts.count >= 2, parts[0] == 5, parts[1] < 256 { return TerminalCell.paletteBit | UInt32(parts[1]) }
            guard parts.count >= 4, parts[0] == 2, parts[1...3].allSatisfy({ $0 < 256 }) else { return nil }
            return TerminalCell.exactBit | UInt32(parts[1]) << 16 | UInt32(parts[2]) << 8 | UInt32(parts[3])
        }

        while index < values.count {
            let code = values[index].value
            switch code {
            case 0: let link = pen.link; pen = TerminalCell(); pen.link = link
            case 1: pen.flags.insert(.bold)
            case 2: pen.flags.insert(.dim)
            case 3: pen.flags.insert(.italic)
            case 4:
                if index + 1 < values.count, values[index + 1].refines {
                    index += 1
                    if values[index].value == 0 { pen.flags.remove(.underline) } else { pen.flags.insert(.underline) }
                } else { pen.flags.insert(.underline) }
            case 21: pen.flags.insert(.underline)
            case 7: pen.flags.insert(.inverse)
            case 8: pen.flags.insert(.hidden)
            case 9: pen.flags.insert(.strike)
            case 22: pen.flags.subtract([.bold, .dim])
            case 23: pen.flags.remove(.italic)
            case 24: pen.flags.remove(.underline)
            case 27: pen.flags.remove(.inverse)
            case 28: pen.flags.remove(.hidden)
            case 29: pen.flags.remove(.strike)
            case 30...37: pen.ink = TerminalCell.paletteBit | UInt32(code - 30)
            case 40...47: pen.back = TerminalCell.paletteBit | UInt32(code - 40)
            case 90...97: pen.ink = TerminalCell.paletteBit | UInt32(code - 82)
            case 100...107: pen.back = TerminalCell.paletteBit | UInt32(code - 92)
            case 38: if let new = colour() { pen.ink = new }
            case 48: if let new = colour() { pen.back = new }
            case 58: _ = colour()
            case 39: pen.ink = 0
            case 49: pen.back = 0
            default: break
            }
            index += 1
            // A refinement of something unknown is unknown too.
            while index < values.count, values[index].refines { index += 1 }
        }
    }

    /// Only addresses. Titles, clipboard and notifications stay on the Mac.
    private mutating func system(_ body: Slice<UnsafeBufferPointer<UInt8>>) {
        guard body.starts(with: "8;".utf8) else { return }
        let rest = body.dropFirst(2)
        guard let cut = rest.firstIndex(of: UInt8(ascii: ";")) else { return }
        pen.link = TerminalLinks.number(String(decoding: rest[rest.index(after: cut)...], as: UTF8.self))
    }
}

// MARK: Text

extension Array where Element == TerminalCell {
    /// The text of a line without blanks at the end.
    var text: String { string(in: 0..<count, trimmed: true) }

    func string(in range: Range<Int>, trimmed: Bool) -> String {
        var end = Swift.min(count, range.upperBound)
        if trimmed { while end > range.lowerBound, self[end - 1].code == 32 && self[end - 1].width != 0 { end -= 1 } }
        var result = ""
        for index in range.lowerBound..<Swift.max(range.lowerBound, end) where self[index].width != 0 {
            let code = self[index].code
            if code < Graphemes.first, let scalar = Unicode.Scalar(code) { result.unicodeScalars.append(scalar) } else { result += Graphemes.text(code) }
        }
        return result
    }

    /// Cells up to the last one that shows something.
    var inked: Int {
        var end = count
        while end > 0, self[end - 1].isBlank, self[end - 1].back == 0, !self[end - 1].flags.contains(.inverse) { end -= 1 }
        return end
    }

    /// True when a long line runs on in the next row. Frames do not say so.
    func runsInto(_ next: TerminalRow, cols: Int? = nil) -> Bool {
        // Unlike live rows, history is not padded to the right edge.
        if let cols, count != cols { return false }
        guard let last = last, let first = next.first else { return false }
        return !last.isBlank && !last.isFrame && !first.isBlank && !first.isFrame || last.width == 0 && !first.isBlank && !first.isFrame
    }

    /// A line of older output. It arrives as text without colours.
    init(plain text: String) {
        self = []
        reserveCapacity(text.utf8.count)
        for character in text {
            if let ascii = character.asciiValue {
                if ascii == 9 { append(contentsOf: repeatElement(TerminalCell(), count: 8 - count % 8)) }
                else if ascii >= 32, ascii != 127 { append(TerminalCell(code: UInt32(ascii))) }
                continue
            }
            let width = CellWidth.of(character)
            guard width > 0 else { continue }
            append(TerminalCell(code: Graphemes.code(character), width: UInt8(width)))
            if width == 2 { append(TerminalCell(width: 0)) }
        }
    }
}

extension TerminalGrid {
    var text: [String] { lines.map(\.text) }

    /// Rows that belong to the same long line as this one.
    func paragraph(at row: Int) -> ClosedRange<Int> {
        var low = row, high = row
        while low > 0, lines[low - 1].runsInto(lines[low]) { low -= 1 }
        while high + 1 < rows, lines[high].runsInto(lines[high + 1]) { high += 1 }
        return low...high
    }

    /// A new page, not only some changed lines.
    func differs(from old: TerminalGrid) -> Bool {
        guard rows == old.rows, cols == old.cols else { return true }
        var changed = 0
        for row in 0..<rows where lines[row] != old.lines[row] && (lines[row].inked > 0 || old.lines[row].inked > 0) { changed += 1 }
        return changed > max(3, rows / 2)
    }

    /// By how many rows the picture has moved up since `old`. 0 when it was
    /// something else, for example a new page or one changed line.
    func risen(from old: TerminalGrid) -> Int {
        guard cols == old.cols, rows == old.rows, rows > 3 else { return 0 }
        func same(_ a: TerminalRow, _ b: TerminalRow) -> Bool { a.elementsEqual(b) { $0.code == $1.code } }
        guard let start = (0..<rows).first(where: { !same(lines[$0], old.lines[$0]) }) else { return 0 }
        for gap in stride(from: 1, to: rows - start - 2, by: 1) where same(old.lines[start + gap], lines[start]) {
            var common = 0, filled = 0
            while start + gap + common < rows, same(old.lines[start + gap + common], lines[start + common]) {
                if lines[start + common].inked > 1 { filled += 1 }
                common += 1
            }
            // A blinking prompt or a progress bar is not a movement.
            if common >= 3, filled >= 3, Double(common) >= min(7, Double(rows - start - gap) * 0.4) {
                // With a fixed headline above, nothing left the screen at the top.
                return (0..<start).allSatisfy { same(old.lines[$0 + gap], lines[$0]) } ? gap : 0
            }
        }
        return 0
    }
}

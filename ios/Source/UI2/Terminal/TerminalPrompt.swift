import Foundation

/// What can be said about the line at the cursor. In doubt it is said to be
/// unknown, and then nothing is guessed and nothing is confirmed. Pure, tested.
enum TerminalPrompt {
    /// Signs that stand for something else, also when they were typed themselves.
    static let masks: Set<UInt32> = Set("*•·●#".unicodeScalars.map(\.value))

    private static let secrets = try! NSRegularExpression(pattern: #"(?i)pass(?:word|phrase|code)|\bpin\b|token|secret|密码|口令|验证码|密钥"#)
    /// Prompts that are no part of any command.
    private static let clear: Set<UInt32> = Set("❯➜›»λ▶".unicodeScalars.map(\.value))
    /// The end of a prompt or a question, anywhere near the beginning of the row.
    private static let sign = try! NSRegularExpression(pattern: #"^.{0,60}?[❯➜›»λ▶$%#>:?\])](?:\s|$)"#)
    /// The shell waits for the rest of a command that began in a row above.
    private static let more = try! NSRegularExpression(pattern: #"^\s*(?:∙|·|\.{2,3}|[a-z ]*>)(?:\s|$)"#)

    private static func matches(_ pattern: NSRegularExpression, _ text: String) -> Bool {
        pattern.firstMatch(in: text, range: NSRange(location: 0, length: text.utf16.count)) != nil
    }

    /// A field that nobody should look into, by its own words or by what stands in it.
    static func isPrivate(_ grid: TerminalGrid) -> Bool {
        let row = grid.cursor.row
        if (max(0, row - 1)...row).contains(where: { matches(secrets, grid.lines[$0].text) }) { return true }
        // Behind the prompt there is nothing but stars or dots.
        let before = grid.lines[row][..<grid.cursor.col].map { $0.isBlank ? 32 : $0.code }
        let last = before.reversed().drop { $0 == 32 }.prefix { $0 != 32 }
        return !last.isEmpty && last.allSatisfy(masks.contains)
    }

    /// Nothing stands behind the cursor, so that text goes to the end of the line.
    static func isAtEnd(_ grid: TerminalGrid) -> Bool {
        let row = grid.cursor.row
        return grid.lines[row][grid.cursor.col...].allSatisfy { $0.isBlank && !$0.isConcealing } && grid.lines[(row + 1)...].allSatisfy { $0.inked == 0 }
    }

    /// As in TerminalEcho, the shell draws a suggestion in faint ink after the
    /// cursor. An ordinary character anywhere in the tail means a mid-line edit.
    private static func hasSuggestion(_ grid: TerminalGrid) -> Bool {
        var seen = false
        for index in grid.cursor.row..<grid.rows {
            let row = grid.lines[index], start = index == grid.cursor.row ? grid.cursor.col : 0
            for cell in row[start...] {
                if cell.isConcealing { return false }
                if cell.isBlank { continue }
                guard cell.ink == TerminalCell.paletteBit | 8 || cell.flags.contains(.dim) else { return false }
                seen = true
            }
            if row.inked < grid.cols - 1 { break }
        }
        return seen
    }

    /// The whole line that a Return would run. `isCertain` is false when a part of
    /// it may be missing: rows do not say whether a line only wrapped there.
    /// `above` is the row before the screen, nil when there is none.
    static func line(_ grid: TerminalGrid, above: TerminalRow?, knowsAbove: Bool) -> (text: String, isCertain: Bool) {
        var low = grid.cursor.row, high = low, isCertain = true
        func isFull(_ row: TerminalRow) -> Bool { row.inked >= grid.cols - 1 }

        while true {
            let row = grid.lines[low]
            if let first = row.first(where: { !$0.isBlank }), clear.contains(first.code) { break }
            guard let upper = low > 0 ? grid.lines[low - 1] : above else {
                if !knowsAbove { isCertain = false }
                break
            }
            guard isFull(upper) else {
                // Many blanks at the edge look like the end of a line.
                if upper.inked > 0, !matches(sign, row.text) { isCertain = false }
                break
            }
            guard low > 0 else { isCertain = false; break }
            guard upper.runsInto(row) || row.inked == 0 && upper.last?.isBlank == false else { isCertain = false; break }
            low -= 1
        }
        let end = hasSuggestion(grid) ? grid.cursor.col : grid.cols
        while end == grid.cols, high + 1 < grid.rows, isFull(grid.lines[high]), grid.lines[high + 1].inked > 0 {
            guard grid.lines[high].runsInto(grid.lines[high + 1]) else { isCertain = false; break }
            high += 1
        }
        if matches(more, grid.lines[low].text) { isCertain = false }
        let text = (low...high).map { grid.lines[$0].string(in: 0..<($0 == high ? end : grid.cols), trimmed: $0 == high) }.joined()
        return (text, isCertain)
    }
}

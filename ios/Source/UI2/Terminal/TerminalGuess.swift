import Foundation

/// Typed characters that the Mac has not shown yet, as they are drawn. Pure, tested.
struct TerminalGuess: Equatable {
    enum Step: Equatable { case text(String), erase }
    var steps: [Step] = []
    /// What stands at the cursor while Pinyin is composed.
    var marked = ""
    var isEmpty: Bool { steps.isEmpty && marked.isEmpty }

    /// The screen as it will be when everything has arrived. Ends where the
    /// screen ends, because nobody knows how the program will scroll.
    func applied(to grid: TerminalGrid) -> TerminalGrid {
        guard !isEmpty else { return grid }
        var next = grid
        for step in steps where !next.follow(step) { return next }
        if !marked.isEmpty { _ = next.lay(marked, .marked) }
        return next
    }
}

extension TerminalGrid {
    /// Does one step at the cursor. False when it no longer fits on the screen.
    mutating func follow(_ step: TerminalGuess.Step) -> Bool {
        switch step {
        case .text(let text): return lay(text, .guess)
        case .erase: erase(); return true
        }
    }

    /// Puts text at the cursor without going through the screen itself. A full
    /// line goes on in the next one, as in the shells.
    fileprivate mutating func lay(_ text: String, _ flag: TerminalCell.Flags) -> Bool {
        for cell in TerminalRow(plain: text) where cell.width > 0 {
            let width = Int(cell.width)
            if cursor.col + width > cols {
                guard cursor.row + 1 < rows else { return false }
                cursor = TerminalPoint(row: cursor.row + 1, col: 0)
            }
            if lines[cursor.row][cursor.col].width == 0, cursor.col > 0 { lines[cursor.row][cursor.col - 1] = TerminalCell() }
            var new = cell
            new.flags = flag
            lines[cursor.row][cursor.col] = new
            if width == 2 { new.code = 32; new.width = 0; lines[cursor.row][cursor.col + 1] = new }
            let next = cursor.col + width
            if next < cols {
                if lines[cursor.row][next].width == 0 { lines[cursor.row][next] = TerminalCell() }
                cursor.col = next
            } else {
                guard cursor.row + 1 < rows else { return false }
                cursor = TerminalPoint(row: cursor.row + 1, col: 0)
            }
        }
        return true
    }

    fileprivate mutating func erase() {
        guard cursor.col > 0 else { return }
        let width = lines[cursor.row][cursor.col - 1].width == 0 && cursor.col > 1 ? 2 : 1
        for col in (cursor.col - width)..<cursor.col { lines[cursor.row][col] = TerminalCell() }
        cursor.col -= width
    }
}

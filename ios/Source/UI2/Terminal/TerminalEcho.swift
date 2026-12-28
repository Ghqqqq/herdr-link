import Foundation

/// What was typed and is not on the screen yet. Pure, tested.
///
/// The first character of a line only counts as proof: when it really becomes
/// visible at the cursor, the program shows what is typed there, and the next
/// characters may be shown at once. The proof belongs to this place on this
/// line. Every picture that the typed characters do not explain ends it, and so
/// does every key that can lead to another field. A password never becomes
/// visible, so it is never shown.
struct TerminalEcho {
    /// More than this is not typing. It is shown when the Mac shows it.
    static let limit = 64

    private var entries: [TerminalGuess.Step] = []
    /// The last picture of the Mac that is understood. All entries come after it.
    private var screen: TerminalGrid?
    /// A newer picture that the typed characters do not explain. Shells draw a
    /// line in several steps, so the next one may be clear again.
    private var latest: TerminalGrid?
    private(set) var isProven = false
    /// Something was typed on this line that never became visible.
    private(set) var hasUnseen = false
    /// Too much is under way to be compared, until all of it has arrived.
    private(set) var isBlind = false
    /// Characters before the cursor that were typed here and can be deleted.
    private var typed = 0

    var steps: [TerminalGuess.Step] { entries }
    /// The character before the cursor was typed here.
    var canErase: Bool { typed > 0 }
    var isWaiting: Bool { !entries.isEmpty }

    /// Behind the cursor there is nothing but a faint suggestion of the shell.
    /// Inside of a line a guess would cover what stands there.
    var hasRoom: Bool {
        guard latest == nil, let screen else { return latest == nil }
        return screen.lines[screen.cursor.row][screen.cursor.col...].allSatisfy { $0.isBlank || $0.ink == TerminalCell.paletteBit | 8 || $0.flags.contains(.dim) }
    }

    mutating func type(_ text: String) {
        typed += text.count
        guard !isBlind, entries.count + text.count <= Self.limit else { isBlind = true; drop(); return }
        // One entry for each character, because they are confirmed one by one.
        entries += text.map { .text(String($0)) }
    }

    mutating func press(_ key: ControlKey) {
        switch key {
        case .backspace:
            guard typed > 0, !isBlind, entries.count < Self.limit else { drop(); return }
            typed -= 1
            entries.append(.erase)
        case .up, .down, .left, .right, .home, .end, .tab, .backtab, .delete, .pageup, .pagedown:
            // The same line perhaps, but perhaps the field for the password.
            drop()
            typed = 0
        default:
            // A new line has to prove itself again.
            entries = []
            if let latest { screen = latest }
            latest = nil
            isProven = false
            hasUnseen = false
            isBlind = false
            typed = 0
        }
    }

    /// The last picture stays, because the next one is compared with it.
    mutating func clear() {
        let kept = latest ?? screen
        self = TerminalEcho()
        screen = kept
    }

    /// The Mac has passed on every key and had time to draw. What is not visible
    /// by now is hidden on purpose.
    mutating func settle() {
        if isWaiting { drop() }
        isBlind = false
    }

    /// A key was not passed on. What was typed may not stand there.
    mutating func miss() { drop() }

    private mutating func drop() {
        if entries.contains(where: { $0 != .erase }) || isBlind { hasUnseen = true }
        entries = []
        isProven = false
        if let latest { screen = latest }
        latest = nil
    }

    /// Takes away what the new picture shows already: the longest beginning that
    /// explains where the cursor is and what stands before it. One pass.
    mutating func compare(with grid: TerminalGrid) {
        guard let screen, screen.cols == grid.cols, screen.rows == grid.rows else { drop(); screen = grid; return }
        guard !isBlind else { self.screen = grid; return }
        var expected = screen, explained = Self.agrees(expected, grid, from: screen.cursor) ? 0 : -1
        for (index, step) in entries.enumerated() {
            guard expected.follow(step) else { break }
            if expected.cursor == grid.cursor, Self.agrees(expected, grid, from: screen.cursor) { explained = index + 1 }
        }
        guard explained >= 0 else {
            isProven = false
            if entries.isEmpty { self.screen = grid; latest = nil } else { latest = grid }
            return
        }
        latest = nil
        self.screen = grid
        // Another question above the same place is another field.
        let isSamePlace = Self.rows(above: screen.cursor.row, screen) == Self.rows(above: screen.cursor.row, grid)
        if !isSamePlace { isProven = false }
        guard explained > 0 else { return }
        entries.removeFirst(explained)
        // Deleting what was just typed explains an unchanged picture as well.
        // Only a character that has really appeared proves anything.
        if isSamePlace, Self.shows(grid, from: screen.cursor) { isProven = true }
    }

    /// The same cursor, and the same text from the beginning of the line to it.
    private static func agrees(_ a: TerminalGrid, _ b: TerminalGrid, from start: TerminalPoint) -> Bool {
        guard a.cursor == b.cursor else { return false }
        for row in min(start.row, a.cursor.row)...a.cursor.row {
            let end = row == a.cursor.row ? a.cursor.col : a.cols
            guard a.lines[row][..<end].elementsEqual(b.lines[row][..<end], by: { $0.code == $1.code }) else { return false }
        }
        return true
    }

    /// The two rows above the place where typing began.
    private static func rows(above row: Int, _ grid: TerminalGrid) -> [[UInt32]] {
        (max(0, row - 2)..<row).map { grid.lines[$0].map(\.code) }
    }

    /// Something that can be seen stands between the old cursor and the new one,
    /// and it is not a star or a dot, which could stand for anything.
    private static func shows(_ grid: TerminalGrid, from start: TerminalPoint) -> Bool {
        guard grid.cursor > start else { return false }
        for row in start.row...grid.cursor.row {
            let low = row == start.row ? start.col : 0, high = row == grid.cursor.row ? grid.cursor.col : grid.cols
            if low < high, grid.lines[row][low..<high].contains(where: { !$0.isBlank && !$0.isConcealing && !TerminalPrompt.masks.contains($0.code) }) { return true }
        }
        return false
    }
}

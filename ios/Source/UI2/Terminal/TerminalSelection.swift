import UIKit

/// A piece of the screen, from one cell up to but not including another.
struct TerminalSelection: Equatable {
    var from: TerminalPoint
    var to: TerminalPoint

    /// Selected columns in one line.
    func columns(in row: Int, count: Int) -> Range<Int>? {
        guard row >= from.row, row <= to.row else { return nil }
        let low = row == from.row ? from.col : 0, high = row == to.row ? min(to.col, max(count, 1)) : max(count, 1)
        return low < high ? low..<high : nil
    }

    private static func kind(_ cell: TerminalCell) -> Int {
        if cell.isBlank && cell.width != 0 { return 0 }
        if cell.isFrame { return 1 }
        guard cell.code < Graphemes.first, let scalar = Unicode.Scalar(cell.code) else { return 2 }
        // Paths, addresses and options are one word.
        if scalar.properties.isAlphabetic || scalar.properties.numericType != nil || "_-./~:@%+#=&?$".unicodeScalars.contains(scalar) || cell.width == 0 { return 2 }
        return 3
    }

    /// The word below a finger.
    static func word(at point: TerminalPoint, in line: TerminalRow) -> TerminalSelection {
        guard !line.isEmpty else { return TerminalSelection(from: TerminalPoint(row: point.row, col: 0), to: TerminalPoint(row: point.row, col: 1)) }
        var col = min(point.col, line.count - 1)
        // Behind the end of a line the last word is meant.
        if line[col].isBlank, col >= line.inked, line.inked > 0 { col = line.inked - 1 }
        if line[col].width == 0, col > 0 { col -= 1 }
        let own = kind(line[col])
        var low = col, high = col + 1
        if own == 3 { return TerminalSelection(from: TerminalPoint(row: point.row, col: col), to: TerminalPoint(row: point.row, col: col + max(1, Int(line[col].width)))) }
        while low > 0, kind(line[low - 1]) == own || line[low - 1].width == 0 { low -= 1 }
        while high < line.count, kind(line[high]) == own || line[high].width == 0 { high += 1 }
        return TerminalSelection(from: TerminalPoint(row: point.row, col: low), to: TerminalPoint(row: point.row, col: high))
    }

    /// Lines that only wrapped at the edge become one line again.
    static func text(_ rows: [(Int, TerminalRow)], _ selection: TerminalSelection, cols: Int? = nil) -> String {
        var result = ""
        for (index, item) in rows.enumerated() {
            let (row, line) = item
            var low = row == selection.from.row ? min(line.count, selection.from.col) : 0
            if low > 0, low < line.count, line[low].width == 0 { low -= 1 }
            let high = row == selection.to.row ? min(line.count, selection.to.col) : line.count
            let wraps = index + 1 < rows.count && line.runsInto(rows[index + 1].1, cols: cols)
            result += line.string(in: low..<max(low, high), trimmed: !wraps && high == line.count)
            if index + 1 < rows.count, !wraps { result += "\n" }
        }
        return result
    }
}

/// One end of a selection, as the system draws it.
@MainActor final class TerminalHandle: UIView {
    let isStart: Bool
    var pan: UIPanGestureRecognizer?
    private let stem = UIView(), knob = UIView()

    init(isStart: Bool) {
        self.isStart = isStart
        super.init(frame: CGRect(x: 0, y: 0, width: 44, height: 60))
        for part in [stem, knob] {
            part.backgroundColor = Tone.Role.tint.uiColor
            part.isUserInteractionEnabled = false
            addSubview(part)
        }
        knob.layer.cornerRadius = 6
        accessibilityElementsHidden = true
    }
    required init?(coder: NSCoder) { fatalError("No storyboard") }

    /// The area for the finger reaches beyond the text, where the knob is.
    func place(at caret: CGRect, above: Bool) {
        let reach: CGFloat = 26
        frame = CGRect(x: caret.minX - 22, y: above ? caret.minY - reach : caret.minY + caret.height * 0.4, width: 44, height: caret.height * 0.6 + reach)
        let stemTop = caret.minY - frame.minY
        stem.frame = CGRect(x: 21, y: stemTop, width: 2, height: caret.height)
        knob.frame = CGRect(x: 16, y: above ? stemTop - 11 : stemTop + caret.height - 1, width: 12, height: 12)
    }
}

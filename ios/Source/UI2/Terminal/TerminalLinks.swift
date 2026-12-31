import Foundation

/// Addresses on the screen: written out in the text, or attached by the program.
enum TerminalLinks {
    /// One address and the cells it covers, row by row.
    struct Found: Equatable {
        var url: URL
        var spans: [(row: Int, cols: Range<Int>)]
        static func == (a: Self, b: Self) -> Bool {
            a.url == b.url && a.spans.elementsEqual(b.spans) { $0.row == $1.row && $0.cols == $1.cols }
        }
        func contains(_ point: TerminalPoint) -> Bool { spans.contains { $0.row == point.row && $0.cols.contains(point.col) } }
    }

    private static var addresses: [String] = { Purge.register("terminalLinks") { purge() }; return [] }()
    private static var numbers: [String: UInt16] = [:]
    /// Numbers given out before the last purge, never used again.
    private static var retired = 0

    /// Another Mac, or none. Nothing that was on the old one may stay.
    static func purge() {
        retired += addresses.count
        addresses = []
        numbers = [:]
    }

    private static func address(_ number: UInt16) -> String? {
        let index = Int(number) - 1 - retired
        return addresses.indices.contains(index) ? addresses[index] : nil
    }

    /// A number for the address of an OSC 8 sequence. Only pages count.
    static func number(_ address: String) -> UInt16 {
        guard !address.isEmpty else { return 0 }
        if let known = numbers[address] { return known }
        let next = retired + addresses.count + 1
        guard addresses.count < 4000, next < Int(UInt16.max), address.utf8.count <= 2048, web(address) != nil else { return 0 }
        addresses.append(address)
        numbers[address] = UInt16(next)
        return UInt16(next)
    }

    /// A web page, or a file on the Mac that is one.
    static func web(_ text: String) -> URL? {
        if ["/", "~", "f", "F"].contains(where: text.hasPrefix), let file = MacFile(link: text) { return file.url }
        let full = text.contains("://") ? text : "http://" + text
        guard let url = URL(string: full), ["http", "https"].contains(url.scheme?.lowercased()), url.host?.isEmpty == false, url.user == nil else { return nil }
        return url
    }

    // Allow for two cells per character. Stop at the end of a token, never at a valid prefix.
    static let searchCells = 2 * 2048
    private static let separators = #"\s<>"'`|│┃，。！？、；（）【】《》「」"#
    private static let pattern = try! NSRegularExpression(
        pattern: #"(?i)(?<![\w./@-])(?:https?://[^\#(separators)]{2,1500}(?![^\#(separators)])|(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):[0-9]{4,5}(?![\w@])(?:[/?#][^\#(separators)]{0,1500}(?![^\#(separators)]))?(?![/?#]))"#)

    /// Only paths from the top or from home. What a program prints as `a/b.html`
    /// can belong to any folder.
    private static let paths = try! NSRegularExpression(
        pattern: #"(?i)(?<![\w./~@:-])(?:file://)?(?:~?/)[^\s<>"'`|│┃:*?，。！？、；（）【】《》「」()\[\]{}]{1,1000}\.(?:html?|xhtml|svg|pdf|png|jpe?g|gif|webp|avif)(?![\w/-]|[.:]\w)"#)

    /// `rows` are the lines of one screen or a part of the older output.
    static func find(in rows: [TerminalRow], cols: Int? = nil, clipped: Bool = false) -> [Found] {
        var result: [Found] = []
        var start = 0
        while start < rows.count {
            var end = start
            while end + 1 < rows.count, rows[end].runsInto(rows[end + 1], cols: cols) { end += 1 }
            result += find(paragraph: start...end, rows, clipped: clipped && end == rows.count - 1)
            start = end + 1
        }
        return result
    }

    private static func find(paragraph range: ClosedRange<Int>, _ rows: [TerminalRow], clipped: Bool) -> [Found] {
        var result: [Found] = []
        for row in range {
            var col = 0
            while col < rows[row].count {
                let link = rows[row][col].link
                guard link > 0, let url = address(link).flatMap(web) else { col += 1; continue }
                let first = col
                while col < rows[row].count, rows[row][col].link == link { col += 1 }
                if let last = result.last, last.url == url, last.spans.last?.row == row - 1 { result[result.count - 1].spans.append((row, first..<col)) }
                else { result.append(Found(url: url, spans: [(row, first..<col)])) }
            }
        }
        let marks = range.contains { rows[$0].contains { $0.code == 58 || $0.code == 47 } }
        guard marks else { return result }

        var text = "", places: [TerminalPoint] = []
        for row in range {
            for (col, cell) in rows[row].enumerated() where cell.width != 0 {
                let piece = Graphemes.text(cell.code)
                text += piece
                places += Array(repeating: TerminalPoint(row: row, col: col), count: piece.utf16.count)
            }
        }
        let whole = NSRange(location: 0, length: text.utf16.count)
        for match in pattern.matches(in: text, range: whole) + (text.contains("/") ? paths.matches(in: text, range: whole) : []) {
            // A full last row can be only the beginning. An OSC 8 target above is explicit.
            if clipped, NSMaxRange(match.range) == whole.length { continue }
            guard let area = Range(match.range, in: text) else { continue }
            var address = String(text[area])
            while let last = address.last, ".,;:!?'*".contains(last) || last == "_" && !address.contains("?") || last == ")" && !address.contains("(") || last == "]" && !address.dropFirst(8).contains("[") || last == "}" {
                address.removeLast()
            }
            guard let url = web(address), !address.isEmpty else { continue }
            let first = match.range.location, last = first + address.utf16.count - 1
            guard !result.contains(where: { $0.contains(places[first]) }) else { continue }
            var spans: [(row: Int, cols: Range<Int>)] = []
            for row in places[first].row...places[last].row {
                let low = row == places[first].row ? places[first].col : 0
                let high = row == places[last].row ? places[last].col + 1 : rows[row].count
                spans.append((row, low..<high))
            }
            result.append(Found(url: url, spans: spans))
        }
        return result
    }
}

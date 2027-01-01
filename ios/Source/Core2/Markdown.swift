import Foundation

#if DEBUG
final class ThreadCounts: @unchecked Sendable {
    private let lock = NSLock()
    private var main = 0, background = 0
    var counts: (main: Int, background: Int) { lock.withLock { (main, background) } }
    func record() {
        lock.withLock { if Thread.isMainThread { main += 1 } else { background += 1 } }
    }
}
#endif

/// An append-only response keeps the same IDs even when its final block grows
/// or changes kind. IDs are byte offsets, never String.Index values.
enum Markdown {
    #if DEBUG
    static let parses = ThreadCounts()
    #endif
    struct Block: Identifiable, Equatable, Sendable {
        let id: Int
        let kind: Kind
    }

    enum Kind: Equatable, Sendable {
        case paragraph(AttributedString)
        case heading(level: Int, text: AttributedString)
        case list([ListItem])
        case quote(AttributedString)
        case code(language: String?, text: String)
        case table(header: [AttributedString], rows: [[AttributedString]])
        case draft(Draft)
        /// A formula on lines of its own.
        case formula(Formula)
        case rule
    }

    /// A text that is meant for somebody else. ChatGPT's desktop app has its assistants write
    /// `:::writing{variant="email" subject="…"}` above and `:::` below, and shows a card. A conversation
    /// that began there keeps the habit in Codex, which leaves both lines as they are.
    struct Draft: Equatable, Sendable {
        var variant: String?
        /// Of an email this is the subject.
        var title: String?
        var recipient: String?
        /// As it was written.
        var text: String
        /// The line below has come. Without it something may still be missing.
        var isComplete: Bool

        var name: String {
            if let title { return title }
            switch variant {
            case "email": return "邮件"
            case "chat_message": return "消息"
            case "social_post": return "帖子"
            case "document": return "文档"
            default: return "草稿"
            }
        }
    }

    struct ListItem: Identifiable, Equatable, Sendable {
        let id: Int
        let depth: Int
        let number: Int? // nil for bullets
        let checked: Bool? // nil for ordinary list items
        let text: AttributedString
    }

    /// `formulas`: false where every sign has to stay, see `PlanPage`.
    static func parse(_ source: String, limit: Int = .max, formulas: Bool = true) -> [Block] {
        func inline(_ bytes: Bytes) -> AttributedString { Self.inline(bytes, formulas: formulas) }
        #if DEBUG
        parses.record()
        #endif
        let bytes = Array(source.utf8)
        let lines = bytes.split(separator: 10, omittingEmptySubsequences: false).map(Line.init)
        var blocks: [Block] = []
        // One unit past the screen budget tells the reader that more follows.
        var left = limit
        var i = 0
        /// Signs that have no end in the rest of the text. Each is looked for once.
        var endless: Set<UInt8> = []
        while i < lines.count, left >= 0 {
            let line = lines[i]
            i += 1
            if line.content.isEmpty { continue }
            left -= 1
            let kind: Kind
            var prefix = line.prefix
            // Half of such a line is one only while it is the last, and still being written.
            if case .draft(_, isWhole: false) = prefix, i < lines.count { prefix = .plain }
            var formula: (formula: Formula, next: Int)?
            if case .formula(let mark) = prefix {
                prefix = .plain
                if formulas, !endless.contains(mark) {
                    formula = Self.formula(bytes, lines, at: i - 1, mark, &endless)
                    if formula != nil { prefix = .formula(mark) }
                }
            }
            switch prefix {
            case .formula:
                guard let formula else { continue }
                kind = .formula(formula.formula)
                i = formula.next
            case .draft(let info, _):
                let end = draftEnd(lines, from: i)
                var last = end
                // The line below may have come in part.
                if end == lines.count, last > i, lines[last - 1].closes(58, 1) { last -= 1 }
                kind = .draft(draft(info, text: last == i ? "" : string(bytes[lines[i].id..<lines[last - 1].raw.endIndex]), isComplete: end < lines.count))
                i = min(end + 1, lines.count)
            case let .fence(mark, width, language):
                let start = i
                while i < lines.count && !lines[i].closes(mark, width) { i += 1 }
                let text = start == i ? "" : string(bytes[lines[start].id..<lines[i - 1].raw.endIndex])
                if i < lines.count { i += 1 }
                kind = .code(language: language, text: text)
            case let .heading(level, text):
                kind = .heading(level: level, text: inline(text))
            case .rule:
                kind = .rule
            case .quote:
                var quoted: [UInt8] = []
                i -= 1
                while i < lines.count, case .quote = lines[i].prefix {
                    if lines[i].id != line.id { quoted.append(10) }
                    let body = lines[i].content.dropFirst()
                    quoted.append(contentsOf: body.first == 32 ? body.dropFirst() : body)
                    i += 1
                }
                kind = .quote(inline(quoted[...]))
            case .item:
                var items: [ListItem] = []
                var indents: [Int] = []
                i -= 1
                while i < lines.count, left >= 0, case let .item(number, checked, text) = lines[i].prefix {
                    left -= 1
                    let indent = lines[i].indent
                    while let last = indents.last, last > indent { indents.removeLast() }
                    if indents.last != indent { indents.append(indent) }
                    items.append(ListItem(id: lines[i].id, depth: indents.count - 1,
                                          number: number, checked: checked, text: inline(text)))
                    i += 1
                }
                kind = .list(items)
            case .plain:
                if i < lines.count, line.content.contains(124), lines[i].isDivider,
                   let header = cells(line.content), header.count == cells(lines[i].content)?.count {
                    i += 1
                    // Measure the rectangular grid the reader will lay out,
                    // including the header and the padding of ragged rows.
                    var columns = header.count
                    var rows: [[Bytes]] = []
                    var oversized = columns > 40
                    while i < lines.count, let row = cells(lines[i].content) {
                        columns = max(columns, row.count)
                        if columns > 40 || rows.count + 2 > 4_000 / columns { oversized = true }
                        if !oversized { rows.append(row) }
                        i += 1
                    }
                    if oversized {
                        kind = .code(language: nil, text: string(bytes[line.id..<lines[i - 1].raw.endIndex]))
                    } else {
                        kind = .table(header: header.map(inline), rows: rows.map { $0.map(inline) })
                    }
                } else if i < lines.count, let level = lines[i].underline {
                    kind = .heading(level: level, text: inline(line.content))
                    i += 1
                } else {
                    gathering: while i < lines.count, !lines[i].content.isEmpty {
                        switch lines[i].prefix {
                        case .plain: break
                        // One that has no end is only a sign.
                        case .formula(let mark) where !formulas || endless.contains(mark) || Self.formula(bytes, lines, at: i, mark, &endless) == nil: break
                        default: break gathering
                        }
                        if i + 1 < lines.count, lines[i].content.contains(124), lines[i + 1].isDivider { break }
                        i += 1
                    }
                    kind = .paragraph(inline(bytes[line.id..<lines[i - 1].raw.endIndex]))
                }
            }
            blocks.append(Block(id: line.id, kind: kind))
        }
        return blocks
    }

    /// The formula that begins with this line, and the line behind it. Something else on its last line makes
    /// it a part of a paragraph, which shows it as well. An empty line ends it, unless its signs stand alone.
    private static func formula(_ bytes: [UInt8], _ lines: [Line], at start: Int, _ mark: UInt8, _ endless: inout Set<UInt8>) -> (formula: Formula, next: Int)? {
        let first = lines[start].content
        let name = mark == 98 ? Formula.environment(first) : nil
        let open = mark == 98 ? 0 : 2
        let close = mark == 36 ? Array("$$".utf8) : mark == 91 ? Array(#"\]"#.utf8) : Array("\\end{\(name ?? "")}".utf8)
        let isAlone = mark != 98 && first.count == 2
        var i = start
        while i < lines.count, i - start <= 120 {
            let content = lines[i].content
            if content.isEmpty, !isAlone { return nil }
            let searched = i == start ? content.dropFirst(open) : content
            if let end = range(of: close, in: searched) {
                // A full stop or a comma behind it belongs to the sentence around it.
                let rest = Formula.trimmed(content[end.upperBound...])
                let stop = String(decoding: rest, as: UTF8.self)
                guard stop.isEmpty || stop.count == 1 && ".,;。，；".contains(stop) else { return nil }
                let last = mark == 98 ? end.upperBound : end.lowerBound
                guard last - first.startIndex <= Formula.longest + 400 else { return nil }
                return Formula.made(bytes[(first.startIndex + open)..<last], isDisplay: true, isSure: mark != 91 || isAlone, needsSign: mark == 91).map { ($0, i + 1) }
            }
            i += 1
        }
        if i == lines.count { endless.insert(mark) }
        return nil
    }

    private static func range(of mark: [UInt8], in bytes: Bytes) -> Range<Int>? {
        guard bytes.count >= mark.count else { return nil }
        var i = bytes.startIndex
        while i + mark.count <= bytes.endIndex {
            if bytes[i] == mark[0], bytes[i..<(i + mark.count)].elementsEqual(mark) { return i..<(i + mark.count) }
            // “\\]” is a new line and a bracket.
            i += bytes[i] == 92 ? 2 : 1
        }
        return nil
    }

    /// The line that ends a draft, or the number of lines. The same signs in code belong to the code.
    private static func draftEnd(_ lines: [Line], from start: Int) -> Int {
        var fence: (mark: UInt8, width: Int)?
        for i in start..<max(start, lines.count) {
            if let open = fence {
                if lines[i].closes(open.mark, open.width) { fence = nil }
            } else if lines[i].closes(58, 3) { return i }
            else if case let .fence(mark, width, _) = lines[i].prefix { fence = (mark, width) }
        }
        return lines.count
    }

    private static let attribute = #/([A-Za-z_][\w:-]*)\s*=\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|([^\s}",']+))/#

    private static func draft(_ info: Bytes, text: String, isComplete: Bool) -> Draft {
        var values: [String: String] = [:]
        if info.count <= 4_000 {
            for match in string(info).matches(of: attribute) {
                let value = (match.2 ?? match.3 ?? match.4 ?? "").replacing(#/\\(.)/#) { $0.1 }.trimmingCharacters(in: .whitespaces)
                if !value.isEmpty { values[String(match.1)] = value }
            }
        }
        return Draft(variant: values["variant"], title: values["title"] ?? values["subject"], recipient: values["recipient"],
                     text: text.trimmingCharacters(in: .newlines), isComplete: isComplete)
    }

    /// The words as they are seen: the name of a draft in place of the line above it, and no line below.
    static func unwrapped(_ source: String) -> String {
        guard source.contains(":::writing") else { return source }
        let lines = Array(source.utf8).split(separator: 10, omittingEmptySubsequences: false).map(Line.init)
        var result: [String] = [], i = 0
        while i < lines.count {
            let line = lines[i]
            i += 1
            switch line.prefix {
            case let .fence(mark, width, _):
                result.append(string(line.raw))
                while i < lines.count {
                    result.append(string(lines[i].raw))
                    i += 1
                    if lines[i - 1].closes(mark, width) { break }
                }
            case .draft(let info, isWhole: true):
                let end = draftEnd(lines, from: i)
                result.append(draft(info, text: "", isComplete: true).name)
                result += lines[i..<end].map { string($0.raw) }
                i = min(end + 1, lines.count)
            default: result.append(string(line.raw))
            }
        }
        return result.joined(separator: "\n")
    }

    /// The beginning of an answer with its formulas in letters, for lists and notices.
    static func spoken(_ source: String) -> String {
        guard source.contains("$") || source.contains("\\") else { return source }
        let bytes = Array(source.utf8.prefix(8_000))[...], ticks = backticks(bytes)
        var result: [UInt8] = [], i = bytes.startIndex
        while i < bytes.endIndex {
            if bytes[i] == 96, let end = ticks[i] { result += bytes[i..<end]; i = end; continue }
            if bytes[i] == 36 || bytes[i] == 92, let found = Formula.found(in: bytes, at: i) { result += Array(found.formula.words.utf8); i = found.end; continue }
            let next = bytes[i] == 92 ? min(i + 2, bytes.endIndex) : i + 1
            result += bytes[i..<next]
            i = next
        }
        return string(result[...])
    }

    /// What such a line stands for in a list, where only the first line of an answer is known. It may be cut.
    static func draftName(_ line: String) -> String? {
        guard line.contains(":::writing"), case .draft(let info, _) = Line(Array(line.utf8)[...]).prefix else { return nil }
        return draft(info, text: "", isComplete: false).name
    }

    fileprivate typealias Bytes = ArraySlice<UInt8>
    private static func string(_ bytes: Bytes) -> String { String(decoding: bytes, as: UTF8.self) }
    private static func space(_ b: UInt8) -> Bool { b == 32 || b == 9 || b == 10 || b == 13 }

    private static func trim(_ bytes: Bytes) -> Bytes {
        var value = bytes
        while let first = value.first, space(first) { value = value.dropFirst() }
        while let last = value.last, space(last) { value = value.dropLast() }
        return value
    }

    private enum Prefix {
        case plain, rule, quote
        case heading(Int, Bytes)
        case fence(UInt8, Int, String?)
        case item(Int?, Bool?, Bytes)
        case draft(Bytes, isWhole: Bool)
        /// The sign: “$$”, “\[”, or 98 for “\begin{…}”.
        case formula(UInt8)
    }

    private struct Line {
        let raw: Bytes
        let content: Bytes
        var id: Int { raw.startIndex }
        var indent: Int { content.startIndex - id }

        init(_ bytes: Bytes) {
            raw = bytes.last == 13 ? bytes.dropLast() : bytes
            content = trim(raw)
        }

        var prefix: Prefix {
            guard let first = content.first else { return .plain }
            var i = content.startIndex
            let end = content.endIndex
            switch first {
            case 62: return .quote
            case 58:
                guard content.starts(with: ":::writing".utf8) else { return .plain }
                let info = trim(content.dropFirst(10))
                if info.isEmpty { return .draft(info, isWhole: true) }
                guard info.first == 123 else { return .plain }
                if info.last == 125 { return .draft(info.dropFirst().dropLast(), isWhole: true) }
                return info.contains(125) ? .plain : .draft(info.dropFirst(), isWhole: false)
            case 36:
                return content.count > 1 && content[i + 1] == 36 ? .formula(36) : .plain
            case 92:
                guard content.count > 1 else { return .plain }
                return content[i + 1] == 91 ? .formula(91) : Formula.environment(content) != nil ? .formula(98) : .plain
            case 35:
                while i < end && content[i] == 35 { i += 1 }
                let level = i - content.startIndex
                guard level <= 6, i == end || space(content[i]) else { return .plain }
                var last = end
                while last > i && content[last - 1] == 35 { last -= 1 }
                if last > i && !space(content[last - 1]) { last = end }
                return .heading(level, trim(content[i..<last]))
            case 96, 126:
                while i < end && content[i] == first { i += 1 }
                let width = i - content.startIndex
                guard width >= 3 else { return .plain }
                let info = trim(content[i...])
                if first == 96 && info.contains(96) { return .plain }
                return .fence(first, width, info.isEmpty ? nil : string(info.prefix { !space($0) }))
            case 42, 45, 95:
                if content.count >= 3 && content.allSatisfy({ $0 == first || space($0) }),
                   content.lazy.filter({ $0 == first }).prefix(3).count == 3 { return .rule }
                guard first != 95 else { return .plain }
            case 43, 48...57: break
            default: return .plain
            }
            var number: Int?
            if (48...57).contains(first) {
                var value = 0
                while i < end, (48...57).contains(content[i]), i - content.startIndex < 9 {
                    value = value * 10 + Int(content[i] - 48)
                    i += 1
                }
                guard i < end, content[i] == 46 || content[i] == 41 else { return .plain }
                number = value
            }
            i += 1
            guard i < end, space(content[i]) else { return .plain }
            while i < end && space(content[i]) { i += 1 }
            var checked: Bool?
            if i + 3 <= end, content[i] == 91, content[i + 2] == 93,
               i + 3 == end || space(content[i + 3]),
               content[i + 1] == 32 || content[i + 1] == 120 || content[i + 1] == 88 {
                checked = content[i + 1] != 32
                i += 3
            }
            return .item(number, checked, trim(content[i...]))
        }

        func closes(_ mark: UInt8, _ width: Int) -> Bool {
            content.count >= width && content.allSatisfy { $0 == mark }
        }

        var underline: Int? {
            guard let mark = content.first, mark == 61 || mark == 45, closes(mark, 3) else { return nil }
            return mark == 61 ? 1 : 2
        }

        var isDivider: Bool {
            guard let parts = cells(content), !parts.isEmpty else { return false }
            return parts.allSatisfy { part in
                var rule = part
                if rule.first == 58 { rule = rule.dropFirst() }
                if rule.last == 58 { rule = rule.dropLast() }
                return !rule.isEmpty && rule.allSatisfy { $0 == 45 }
            }
        }
    }

    // Only unescaped pipes outside matching code spans separate cells.
    private static func cells(_ line: Bytes) -> [Bytes]? {
        guard line.contains(124) else { return nil }
        let ticks = backticks(line)
        var parts: [Bytes] = []
        var i = line.startIndex
        if line.first == 124 { i += 1 }
        var start = i
        while i < line.endIndex {
            // “P(A|B)” in a formula does not end the cell.
            if line[i] == 36 || line[i] == 92, let found = Formula.found(in: line, at: i), !found.formula.source.contains(" | ") { i = found.end; continue }
            if line[i] == 92 { i += 2; continue }
            if line[i] == 96, let end = ticks[i] { i = end; continue }
            if line[i] == 124 {
                parts.append(trim(line[start..<i]))
                start = i + 1
            }
            i += 1
        }
        if start < line.endIndex { parts.append(trim(line[start...])) }
        return parts.isEmpty ? nil : parts
    }

    // Index runs of identical width once. An unmatched opening run must not
    // search the rest of the response for a closing run on every visit.
    private static func backticks(_ bytes: Bytes) -> [Int: Int] {
        guard bytes.contains(96) else { return [:] }
        var ends: [Int: Int] = [:]
        var previous: [Int: Int] = [:]
        var i = bytes.startIndex
        while i < bytes.endIndex {
            if bytes[i] != 96 { i += 1; continue }
            let start = i
            repeat { i += 1 } while i < bytes.endIndex && bytes[i] == 96
            if let open = previous.updateValue(start, forKey: i - start) { ends[open] = i }
        }
        return ends
    }
}

private extension Markdown {
    // Keep unresolved delimiters in source order. Matching one activates the
    // two markers without changing the offsets of any intervening content.
    struct Marker {
        let range: Range<Int>
        var intent: InlinePresentationIntent = []
        var link: URL?
        var active = true
        /// Stands for all of the range.
        var formula: Formula?
    }

    static func inline(_ bytes: Bytes, formulas: Bool) -> AttributedString {
        let ticks = backticks(bytes)
        var marks: [Marker] = []
        var open: [Int: Int] = [:]
        var bracket: Int?
        var i = bytes.startIndex
        let end = bytes.endIndex
        while i < end {
            let start = i
            let byte = bytes[i]
            i += 1
            switch byte {
            case 36:
                if formulas, let found = Formula.found(in: bytes, at: start) {
                    marks.append(Marker(range: start..<found.end, formula: found.formula))
                    i = found.end
                }
            case 92: // escaped punctuation
                if formulas, i < end, bytes[i] == 40 || bytes[i] == 91, let found = Formula.found(in: bytes, at: start) {
                    marks.append(Marker(range: start..<found.end, formula: found.formula))
                    i = found.end
                } else if i < end, isPunctuation(bytes[i]) {
                    marks.append(Marker(range: start..<i))
                    i += 1
                }
            case 96:
                while i < end, bytes[i] == 96 { i += 1 }
                if let close = ticks[start] {
                    // Code that is one address or one page, and nothing else, can be opened.
                    let inside = i..<(close - (i - start)), url = code(bytes[inside])
                    marks.append(Marker(range: start..<i, intent: .code, link: url))
                    marks.append(Marker(range: inside.upperBound..<close, intent: .code, link: url))
                    i = close
                }
            case 42, 95, 126: // emphasis, strong, strike
                while i < end && bytes[i] == byte { i += 1 }
                let width = i - start
                if byte == 126 ? width != 2 : width > 3 { continue }
                let before = start == bytes.startIndex ? 32 : bytes[start - 1]
                let after = i == end ? 32 : bytes[i]
                if byte == 95 && isWord(before) && isWord(after) { continue }
                let key = Int(byte) * 4 + width
                let style: InlinePresentationIntent
                if byte == 126 { style = .strikethrough }
                else if width == 3 { style = [.emphasized, .stronglyEmphasized] }
                else { style = width == 1 ? .emphasized : .stronglyEmphasized }
                if !space(before), let index = open.removeValue(forKey: key) {
                    marks[index].active = true
                    marks.append(Marker(range: start..<i, intent: style))
                } else if !space(after) && open[key] == nil {
                    open[key] = marks.count
                    marks.append(Marker(range: start..<i, intent: style, active: false))
                }
            case 91:
                bracket = marks.count
                marks.append(Marker(range: start..<i, active: false))
            case 93:
                guard let index = bracket else { continue }
                bracket = nil
                guard i < end, bytes[i] == 40, let parsed = linkTarget(bytes, from: i + 1) else { continue }
                i = parsed.end + 1
                if let url = destination(parsed.destination) {
                    marks[index].active = true
                    marks[index].link = url
                    // A name in code inside of a link belongs to that link.
                    for inner in marks.indices[(index + 1)...] {
                        if marks[inner].link != nil && marks[inner].intent.isEmpty { marks[inner].active = false }
                        marks[inner].link = nil
                    }
                    marks.append(Marker(range: start..<i, link: url))
                } else {
                    // A refused destination never lets the label become a link of its own.
                    marks[index].active = true
                    for inner in marks.indices[(index + 1)...] where marks[inner].link != nil {
                        if marks[inner].intent.isEmpty { marks[inner].active = false }
                        marks[inner].link = nil
                    }
                    marks.append(Marker(range: start..<i))
                }
            case 60:
                // Keep HTML tags, headers and placeholders verbatim. Only real URI autolinks become links.
                var last = i
                while last < end, bytes[last] != 62, bytes[last] != 60, bytes[last] != 10 { last += 1 }
                if last < end, bytes[last] == 62 {
                    if let url = autolink(bytes[i..<last]) {
                        marks.append(Marker(range: start..<i, link: url))
                        marks.append(Marker(range: last..<(last + 1), link: url))
                    }
                    i = last + 1
                }
            case 104, 72, 109, 77, 108, 76, 102, 70:
                // Bare web and development links, including localhost:port and file://.
                guard bracket == nil, start == bytes.startIndex || space(bytes[start - 1]) ||
                        isPunctuation(bytes[start - 1]) || bytes[start - 1] >= 128 else { continue }
                guard hasLinkPrefix(bytes[start...]) else { continue }
                while i < end && !space(bytes[i]) && !isBoundary(bytes, at: i) { i += 1 }
                while i > start && ".,;:!?".utf8.contains(bytes[i - 1]) { i -= 1 }
                if let url = destination(bytes[start..<i]) {
                    marks.append(Marker(range: start..<start, link: url))
                    marks.append(Marker(range: i..<i, link: url))
                }
            default: break
            }
        }
        guard !marks.isEmpty else { return AttributedString(string(bytes)) }
        return render(bytes, marks)
    }

    static func isWord(_ b: UInt8) -> Bool {
        (65...90).contains(b) || (97...122).contains(b) || (48...57).contains(b)
    }

    static func isPunctuation(_ b: UInt8) -> Bool { b > 32 && b < 127 && !isWord(b) }

    static func hasLinkPrefix(_ bytes: Bytes) -> Bool {
        if bytes.starts(with: "http://".utf8) || bytes.starts(with: "https://".utf8) ||
            bytes.starts(with: "mailto:".utf8) || bytes.starts(with: "localhost:".utf8) ||
            bytes.starts(with: "file:///".utf8) { return true }
        guard bytes.prefix(10).contains(where: { (65...90).contains($0) }) else { return false }
        let prefix = string(bytes.prefix(10)).lowercased()
        return prefix.hasPrefix("http://") || prefix.hasPrefix("https://") ||
            prefix.hasPrefix("mailto:") || prefix.hasPrefix("localhost:") || prefix.hasPrefix("file:///")
    }

    static func isBoundary(_ bytes: Bytes, at i: Int) -> Bool {
        switch bytes[i] {
        case 34, 39, 40, 41, 42, 60, 62, 91, 93, 96, 124, 126: return true
        case 0xe2, 0xe3, 0xef:
            // End a bare link at closing punctuation, while retaining Chinese paths.
            return "，。！？、；：（）【】《》“”‘’".contains(string(bytes[i...].prefix(3)))
        default: return false
        }
    }

    /// Parse `(destination ["title"])` or `(<destination> 'title')` after `](`.
    static func linkTarget(_ bytes: Bytes, from start: Int) -> (destination: Bytes, end: Int)? {
        let end = bytes.endIndex
        var i = start
        while i < end, bytes[i] == 32 || bytes[i] == 9 { i += 1 }
        guard i < end else { return nil }
        let dest: Bytes
        if bytes[i] == 60 {
            i += 1
            let destStart = i
            while i < end, bytes[i] != 62, bytes[i] != 60, bytes[i] != 10 { i += 1 }
            guard i < end, bytes[i] == 62 else { return nil }
            dest = bytes[destStart..<i]
            i += 1
        } else {
            let destStart = i
            var depth = 1
            while i < end, !space(bytes[i]) {
                if bytes[i] == 40 { depth += 1 }
                else if bytes[i] == 41 {
                    depth -= 1
                    if depth == 0 { return (bytes[destStart..<i], i) }
                }
                i += 1
            }
            guard depth == 1 else { return nil }
            dest = bytes[destStart..<i]
        }
        let wsStart = i
        while i < end, bytes[i] == 32 || bytes[i] == 9 { i += 1 }
        if i < end, bytes[i] == 41 { return (dest, i) }
        guard i > wsStart, i < end else { return nil }
        let close: UInt8
        switch bytes[i] {
        case 34: close = 34
        case 39: close = 39
        case 40: close = 41
        default: return nil
        }
        i += 1
        while i < end, bytes[i] != close {
            if bytes[i] == 10 || (close == 41 && bytes[i] == 40) { return nil }
            if bytes[i] == 92, i + 1 < end, bytes[i + 1] != 10 { i += 2; continue }
            i += 1
        }
        guard i < end, bytes[i] == close else { return nil }
        i += 1
        while i < end, bytes[i] == 32 || bytes[i] == 9 { i += 1 }
        guard i < end, bytes[i] == 41 else { return nil }
        return (dest, i)
    }

    static func autolink(_ bytes: Bytes) -> URL? {
        guard !bytes.isEmpty, bytes.count <= 8192, !bytes.contains(92) else { return nil }
        let value = string(bytes)
        guard !value.contains(where: \.isWhitespace) else { return nil }
        let lower = value.lowercased()
        if lower.hasPrefix("file:///") || lower.hasPrefix("file://localhost/") {
            return MacFile(link: value)?.url
        }
        if let host = ["localhost", "127.0.0.1", "0.0.0.0", "[::1]"].first(where: {
            lower.hasPrefix($0) && value.dropFirst($0.count).first == ":"
        }) {
            let bare = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
            guard let url = URL(string: "http://" + value), url.user == nil,
                  url.host?.lowercased() == bare, url.port != nil else { return nil }
            return url
        }
        guard lower.hasPrefix("http://") || lower.hasPrefix("https://") || lower.hasPrefix("mailto:"),
              let url = URL(string: value), let scheme = url.scheme?.lowercased() else { return nil }
        switch scheme {
        case "http", "https": return url.host?.isEmpty == false ? url : nil
        case "mailto": return url.path.isEmpty ? nil : url
        default: return nil
        }
    }

    static func destination(_ bytes: Bytes) -> URL? {
        guard !bytes.isEmpty, bytes.count <= 8192, !bytes.contains(92) else { return nil }
        let value = string(bytes)
        if string(bytes.prefix(10)).lowercased() == "localhost:" {
            guard !value.contains(where: \.isWhitespace), let url = URL(string: "http://" + value),
                  url.user == nil, url.host?.lowercased() == "localhost", url.port != nil else { return nil }
            return url
        }
        let start = string(bytes.prefix(8)).lowercased(), isWeb = start.hasPrefix("http://") || start.hasPrefix("https://")
        if !isWeb, let file = MacFile(link: value) ?? URL(string: value).flatMap(MacFile.init(url:)) { return file.url }
        guard !value.contains(where: \.isWhitespace), let url = URL(string: value),
              let scheme = url.scheme?.lowercased() else { return nil }
        switch scheme {
        case "http", "https": return url.host?.isEmpty == false ? url : nil
        case "mailto": return url.path.isEmpty ? nil : url
        default: return nil
        }
    }

    static func code(_ bytes: Bytes) -> URL? {
        guard bytes.count > 4, bytes.count <= 2048, !bytes.contains(10) else { return nil }
        let value = string(trim(bytes))
        if let file = MacFile(code: value) { return file.url }
        guard !value.contains(where: { $0.isWhitespace || "<>{}*\"'`|$".contains($0) }) else { return nil }
        let start = value.prefix(12).lowercased()
        let isLocal = ["localhost", "127.0.0.1", "0.0.0.0", "[::1]"].contains { start.hasPrefix($0) && value.dropFirst($0.count).first == ":" }
        guard isLocal || start.hasPrefix("http://") || start.hasPrefix("https://"),
              let url = URL(string: isLocal ? "http://" + value : value), url.host?.isEmpty == false, !isLocal || url.port != nil else { return nil }
        return url
    }

    struct Span {
        let range: NSRange
        let intent: InlinePresentationIntent
        let link: URL?
    }

    // Build the characters once and apply only styled spans. All offsets into
    // the Foundation attributed string are UTF-16, including emoji and CJK.
    static func render(_ bytes: Bytes, _ marks: [Marker]) -> AttributedString {
        var plain = ""
        plain.reserveCapacity(bytes.count)
        var spans: [Span] = []
        var formulas: [(range: NSRange, formula: Formula)] = []
        var intent: InlinePresentationIntent = []
        var link: URL?
        var start = bytes.startIndex
        var length = 0
        for mark in marks where mark.active {
            if start < mark.range.lowerBound {
                let part = string(bytes[start..<mark.range.lowerBound])
                let size = part.utf16.count
                if !intent.isEmpty || link != nil {
                    spans.append(Span(range: NSRange(location: length, length: size), intent: intent, link: link))
                }
                plain += part
                length += size
            }
            start = mark.range.upperBound
            if let formula = mark.formula {
                let words = formula.words, size = words.utf16.count
                guard size > 0 else { continue }
                if !intent.isEmpty || link != nil { spans.append(Span(range: NSRange(location: length, length: size), intent: intent, link: link)) }
                formulas.append((NSRange(location: length, length: size), formula))
                plain += words
                length += size
                continue
            }
            intent.formSymmetricDifference(mark.intent)
            if let url = mark.link { link = link == nil ? url : nil }
        }
        plain += string(bytes[start...])
        if spans.isEmpty, formulas.isEmpty { return AttributedString(plain) }

        typealias FoundationKeys = AttributeScopes.FoundationAttributes
        let styleKey = NSAttributedString.Key(FoundationKeys.InlinePresentationIntentAttribute.name)
        let linkKey = NSAttributedString.Key(FoundationKeys.LinkAttribute.name)
        let text = NSMutableAttributedString(string: plain)
        for span in spans {
            if !span.intent.isEmpty { text.addAttribute(styleKey, value: span.intent.rawValue, range: span.range) }
            if let url = span.link { text.addAttribute(linkKey, value: url, range: span.range) }
        }
        var result = (try? AttributedString(text, including: \.foundation)) ?? AttributedString(plain)
        for (range, formula) in formulas { if let range = Range(range, in: result) { result[range][FormulaAttribute.self] = formula } }
        return result
    }

    // MARK: Text that is not Markdown

    static let plainAddress = try! NSRegularExpression(
        pattern: #"(?i)(?<![\w./@-])(?:https?://[^\s<>"'`|，。！？、；（）【】《》「」“”]{2,1500}|(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):[0-9]{4,5}(?![\w@])(?:[/?#][^\s<>"'`|，。！？、；（）【】《》「」“”]{0,1500})?)"#)
}

extension Markdown {
    /// Addresses in words that somebody typed. Everything else stays as it is.
    static func addresses(in text: String, limit: Int = 65_536) -> [(range: Range<String.Index>, url: URL)] {
        guard text.contains(":"), text.utf8.count <= limit else { return [] }
        return plainAddress.matches(in: text, range: NSRange(text.startIndex..., in: text)).prefix(200).compactMap { match in
            guard let range = Range(match.range, in: text) else { return nil }
            var end = range.upperBound
            while end > range.lowerBound {
                let last = text[text.index(before: end)], part = text[range.lowerBound..<end]
                guard ".,;:!?'*_".contains(last) || last == ")" && part.count(where: { $0 == ")" }) > part.count(where: { $0 == "(" }) || last == "]" && !part.dropFirst(8).contains("[") || last == "}" else { break }
                end = text.index(before: end)
            }
            let part = text[range.lowerBound..<end]
            guard let url = URL(string: part.contains("://") ? String(part) : "http://" + part), url.host?.isEmpty == false else { return nil }
            return (range.lowerBound..<end, url)
        }
    }
}

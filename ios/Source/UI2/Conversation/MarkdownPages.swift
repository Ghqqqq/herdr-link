import SwiftUI

/// Code as it stands in the feed: coloured, and not longer than one screen.
struct CodeText: Equatable, Sendable {
    /// More lines than this open in the reader, and so does the end of very
    /// long ones: a line is one picture, and memory for that has a limit.
    static let limit = 26, columns = 400

    var source: String
    var language: String?
    var text: AttributedString
    var lines: Int
    /// Lines that are not shown here.
    var hidden: Int
    /// Lines or the ends of lines are missing here.
    var isCut: Bool

    init(_ source: String, language: String?) {
        self.source = source
        self.language = language
        let all = source.split(separator: "\n", omittingEmptySubsequences: false)
        lines = all.count
        hidden = all.count > Self.limit + 4 ? all.count - Self.limit : 0
        let first = hidden > 0 ? all.prefix(Self.limit) : all[...]
        let isWide = first.contains { $0.utf8.count > Self.columns && $0.count > Self.columns }
        isCut = hidden > 0 || isWide
        let shown = isWide ? first.map { $0.count > Self.columns ? $0.prefix(Self.columns) + "…" : $0 }.joined(separator: "\n")
            : hidden > 0 ? first.joined(separator: "\n") : source
        // Tabs are eight columns wide in a text view. Two are enough on a phone.
        text = Syntax.text(shown.replacingOccurrences(of: "\t", with: "  "), language: language)
    }
}

/// A table as it stands in the feed. All of its cells are measured at once, so
/// only so many are shown. The reader uses the cells before paths were shortened.
struct TableText: Equatable, Sendable {
    static let preview = 8
    /// Larger ones are not a table for a phone. Core2 has the same limit.
    static let maximum = (columns: 40, cells: 4_000)

    var header: [AttributedString]
    var rows: [[AttributedString]]
    var original: [[AttributedString]]
    var full: Document
    var total: Int { original.count - 1 }
    var source: String? { rows.count < total ? full.text : nil }

    /// Files have no reader to open. Keep their former grid limit and never omit a cell.
    func gridRows(whole: Bool) -> [[AttributedString]]? {
        guard whole else { return rows }
        let width = header.count
        guard width > 0, total <= max(5, 240 / width) + 3, original.allSatisfy({ $0.count <= width }) else { return nil }
        return original.dropFirst().map { row in row + Array(repeating: AttributedString(), count: width - row.count) }
    }

    static func fits(columns: Int, rows: Int) -> Bool {
        columns > 0 && columns <= maximum.columns && rows < maximum.cells / columns
    }

    struct Document: Equatable, Sendable {
        private(set) var text = ""
        var links: [NSRange: URL] = [:]
        /// The same row begins at a different UTF-16 offset after wrapping.
        private(set) var starts: [Int] = []
        private var length = 0

        mutating func beginRow(wrapped: Bool) {
            if !starts.isEmpty { write(wrapped ? "\n\n" : "\n") }
            starts.append(length)
        }

        func row(at offset: Int) -> Int { starts.lastIndex { $0 <= offset } ?? 0 }

        var linked: NSMutableAttributedString {
            let result = NSMutableAttributedString(string: text)
            for (range, url) in links { result.addAttribute(.link, value: url, range: range) }
            return result
        }

        mutating func write(_ words: String) {
            text += words
            length += words.utf16.count
        }

        mutating func append(_ cell: AttributedString) {
            for (url, range) in cell.runs[\.link] {
                let label = String(cell[range].characters), start = length
                write(label)
                guard let url else { continue }
                let address: String
                if let file = MacFile(url: url) {
                    address = file.path + file.tail + (file.line.map { ":\($0)" } ?? "") + (file.column.map { ":\($0)" } ?? "")
                } else { address = url.absoluteString }
                if label != address { write(" (\(address))") }
                links[NSRange(location: start, length: length - start)] = url
            }
        }
    }

    /// Copying always takes the columns. When lines break, put the heading beside each value.
    static func document(_ lines: [[AttributedString]], wrapped: Bool = false) -> Document {
        var result = Document(), widths: [Double] = []
        let headers = lines.first?.map { String($0.characters) } ?? []
        if !wrapped {
            for line in lines { for (index, cell) in line.enumerated() {
                if index == widths.count { widths.append(0) }
                widths[index] = min(40, max(widths[index], OutputText.columns(String(cell.characters))))
            } }
        }
        for (row, line) in lines.enumerated() {
            result.beginRow(wrapped: wrapped)
            for (index, cell) in line.enumerated() {
                if wrapped, row > 0 {
                    if index > 0 { result.write("\n") }
                    // A long heading is written in full once, never multiplied by thousands of rows.
                    let name = index < headers.count ? headers[index] : ""
                    result.write((name.isEmpty || name.utf8.count > 100 ? "第 \(index + 1) 列" : name) + "：")
                }
                result.append(cell)
                if index < line.count - 1, !wrapped || row == 0 {
                    let pad = wrapped ? 0 : max(0, Int((widths[index] - OutputText.columns(String(cell.characters))).rounded(.up)))
                    result.write(String(repeating: " ", count: pad + 2))
                }
            }
        }
        return result
    }
}

/// Keeps what was made from text of the Mac until the Mac is forgotten. Asking
/// whether that has happened and storing are one step, and so is emptying: what
/// is late is refused, what was just in time is removed. Thread-safe.
final class PrivateCache<Value>: @unchecked Sendable {
    private final class Box { let value: Value; init(_ value: Value) { self.value = value } }
    private let cache = NSCache<NSString, Box>()
    private let lock = NSLock()

    init(_ name: String, limit: Int) {
        cache.countLimit = limit
        Purge.register(name) { [self] in lock.withLock { cache.removeAllObjects() } }
    }

    subscript(text: String) -> Value? { cache.object(forKey: text as NSString)?.value }

    /// `epoch`: `Purge.epoch` from the moment when the text was read, before
    /// anything was awaited. The number changes before the cache is emptied.
    func keep(_ value: Value, for text: String, since epoch: Int) {
        lock.withLock { if epoch == Purge.epoch { cache.setObject(Box(value), forKey: text as NSString) } }
    }
}

/// Parsed Markdown for the screen. Core2 parses, this adds what only the
/// interface knows, and keeps the result. Thread-safe.
enum MarkdownPages {
    struct Block: Identifiable, Equatable, Sendable {
        let id: Int
        let kind: Kind
    }

    enum Kind: Equatable, Sendable {
        case paragraph(AttributedString)
        case heading(level: Int, text: AttributedString)
        case list([Markdown.ListItem])
        case quote([Block])
        case code(CodeText)
        case table(TableText)
        case draft(Markdown.Draft, [Block])
        case formula(Formula)
        case rule
    }

    struct Page: Equatable, Sendable {
        var blocks: [Block]
        /// The message goes on. Say so, and offer all of it.
        var isCut: Bool
        /// It has a link to a page or a file on the Mac.
        var linksMac = false
        /// Pictures on the Mac that it names, each once.
        var pictures: [String] = []
        var pictureLabels: [String: String] = [:]
        /// Two of its lines are no words, see `Markdown.unwrapped`.
        var hasDrafts = false
    }

    /// More of them are links, as before.
    static let mostPictures = 6
    private static let pictureKinds: Set<String> = ["png", "jpg", "jpeg", "gif", "webp", "heic"]

    /// Paragraphs and list items of one message that are laid out. A message of
    /// 64 KB can be twenty thousand lines of one letter.
    static let most = 600

    private struct Budget {
        var left = MarkdownPages.most
        var isCut = false
        /// The drafts as they were written, where links were made plain for the screen.
        var drafts: [String] = []
        mutating func take(_ count: Int) -> Int {
            let given = min(left, count)
            left -= given
            if given < count { isCut = true }
            return given
        }
    }

    private static let cache = PrivateCache<Page>("markdown", limit: 600)

    static func blocks(_ text: String) -> [Block] { page(text).blocks }

    static func cached(_ text: String, exact: Bool = false) -> Page? {
        cache[exact ? "\u{0}" + text : text]
    }

    /// Overlapping windows and repeated answers share the same parse.
    private actor Reader {
        func read(_ text: String, since epoch: Int, exact: Bool) -> Page? {
            guard !Task.isCancelled, epoch == Purge.epoch else { return nil }
            if let hit = cached(text, exact: exact) { return hit }
            let page = page(text, since: epoch, exact: exact)
            if text.contains("$") || text.contains("\\") { draw(page.blocks, since: epoch) }
            return page
        }

        /// Formulas are drawn here as well, so that none of it is left for the moment when they are seen.
        private func draw(_ blocks: [Block], since epoch: Int) {
            for block in blocks {
                guard !Task.isCancelled else { return }
                switch block.kind {
                case .paragraph(let text): FormulaPicture.prepare(text, since: epoch)
                case .list(let items): items.forEach { FormulaPicture.prepare($0.text, since: epoch) }
                case .formula(let formula): _ = FormulaPicture.of(formula, size: FormulaPicture.lastSize, since: epoch)
                case .quote(let inside), .draft(_, let inside): draw(inside, since: epoch)
                case .heading, .table, .code, .rule: break
                }
            }
        }
    }
    private static let reader = Reader()

    static func prepared(_ text: String, since epoch: Int, exact: Bool = false) async -> Page? {
        let value = await reader.read(text, since: epoch, exact: exact)
        return !Task.isCancelled && epoch == Purge.epoch ? value : nil
    }

    /// `epoch`: `Purge.epoch` from the moment when the text was read.
    /// `exact`: no path is shortened and no link is touched, see `PlanPage`.
    static func page(_ text: String, since epoch: Int = Purge.epoch, exact: Bool = false) -> Page {
        let key = exact ? "\u{0}" + text : text
        if let hit = cache[key] { return hit }
        var budget = Budget()
        let shown = exact ? text : MarkdownSource.plainLinks(text), hasDrafts = text.contains(":::writing")
        if hasDrafts, shown != text {
            budget.drafts = Markdown.parse(text).compactMap { if case .draft(let draft) = $0.kind { draft.text } else { nil } }.reversed()
        }
        let blocks = parse(shown, depth: 0, &budget, exact)
        var page = Page(blocks: blocks, isCut: budget.isCut, linksMac: linksMac(blocks), hasDrafts: hasDrafts)
        if !exact { pictures(blocks, in: &page) }
        cache.keep(page, for: key, since: epoch)
        return page
    }

    private static func pictures(_ blocks: [Block], in page: inout Page) {
        func look(_ text: AttributedString) {
            for (link, range) in text.runs[\.link] {
                guard page.pictures.count < mostPictures, let link, case .file(let file)? = PageAddress(link),
                      pictureKinds.contains((file.name as NSString).pathExtension.lowercased()), !page.pictures.contains(file.path) else { continue }
                page.pictures.append(file.path)
                let label = String(text[range].characters)
                page.pictureLabels[file.path] = label.isEmpty || label.contains("\u{2060}") ? file.name : label
            }
        }
        for block in blocks {
            switch block.kind {
            case .paragraph(let text), .heading(_, let text): look(text)
            case .list(let items): items.forEach { look($0.text) }
            case .quote(let inside), .draft(_, let inside): pictures(inside, in: &page)
            case .table(let table): table.original.forEach { $0.forEach(look) }
            case .code, .formula, .rule: break
            }
        }
    }

    private static func linksMac(_ blocks: [Block]) -> Bool {
        func leads(_ text: AttributedString) -> Bool {
            text.runs.contains { run in
                switch run.link.flatMap({ PageAddress($0) }) {
                case .local?, .file?: return true
                case .web?, nil: return false
                }
            }
        }
        return blocks.contains { block in
            switch block.kind {
            case .paragraph(let text), .heading(_, let text): return leads(text)
            case .list(let items): return items.contains { leads($0.text) }
            case .quote(let inside), .draft(_, let inside): return linksMac(inside)
            case .table(let table): return table.original.contains { $0.contains(where: leads) }
            case .code, .formula, .rule: return false
            }
        }
    }

    /// For the tests of `Purge`.
    static func isKept(_ text: String) -> Bool { cache[text] != nil }

    private static func parse(_ text: String, depth: Int, _ budget: inout Budget, _ exact: Bool) -> [Block] {
        var result: [Block] = []
        for block in Markdown.parse(text, limit: budget.left, formulas: !exact) {
            guard budget.take(1) == 1 else { break }
            switch block.kind {
            case .quote(let words):
                // A quote can hold headings, lists and code of its own.
                let inside = depth < 3 ? MarkdownSource.quoted(text, at: block.id) : ""
                let blocks = inside.contains("\n") ? parse(inside, depth: depth + 1, &budget, exact)
                    : budget.take(1) == 1 ? [Block(id: 0, kind: .paragraph(dressed(words, exact: exact)))] : []
                result.append(Block(id: block.id, kind: .quote(blocks)))
            case .draft(var draft):
                let blocks = depth < 3 ? parse(draft.text, depth: depth + 1, &budget, exact) : []
                if depth == 0, let original = budget.drafts.popLast() { draft.text = original }
                result.append(Block(id: block.id, kind: .draft(draft, blocks)))
            case .list(let items):
                let count = budget.take(items.count)
                result.append(Block(id: block.id, kind: .list(items.prefix(count).map {
                    .init(id: $0.id, depth: $0.depth, number: $0.number, checked: $0.checked, text: dressed($0.text, exact: exact))
                })))
            default: result.append(dressed(block, exact))
            }
        }
        return result
    }

    /// Runs away from the main thread, so that scrolling never has to parse.
    /// Ends early when the task is cancelled or the Mac is forgotten. `epoch`
    /// comes from the caller, because this begins at some later moment.
    nonisolated static func prepare(_ texts: [String], since epoch: Int) async {
        for text in texts {
            guard !Task.isCancelled, epoch == Purge.epoch else { return }
            _ = await prepared(text, since: epoch)
        }
    }

    private static func table(_ header: [AttributedString], _ rows: [[AttributedString]], _ exact: Bool) -> Kind {
        let width = header.count
        // Counted before anything is filled up: a short row is not an error, but
        // fifteen thousand of them below four thousand columns are.
        let original = [header] + rows
        guard TableText.fits(columns: width, rows: rows.count) else { return .code(CodeText(TableText.document(original).text, language: nil)) }
        let count = TableText.preview
        let code = TextRole.code.font
        let shown = rows.prefix(count).map { row in (0..<width).map { $0 < row.count ? dressed(row[$0], code: code, exact: exact) : AttributedString() } }
        return .table(TableText(header: header.map { dressed($0, code: code, exact: exact) }, rows: shown,
                                original: original, full: TableText.document(original)))
    }

    private static func dressed(_ block: Markdown.Block, _ exact: Bool) -> Block {
        let kind: Kind
        switch block.kind {
        case .paragraph(let text): kind = .paragraph(dressed(text, exact: exact))
        case .heading(let level, let text): kind = .heading(level: level, text: dressed(text, exact: exact))
        case .quote(let text): kind = .paragraph(dressed(text, exact: exact)) // `parse` has these two
        case .list(let items): kind = .list(items)
        case .table(let header, let rows): kind = table(header, rows, exact)
        case .code(let language, let text): kind = .code(CodeText(text, language: language))
        case .draft(let draft): kind = .draft(draft, []) // `parse` has it as well
        case .formula(let formula): kind = .formula(formula)
        case .rule: kind = .rule
        }
        return Block(id: block.id, kind: kind)
    }

    /// Monospaced letters look larger, so code is one step smaller than its text.
    private static func dressed(_ source: AttributedString, code: Font = .callout.monospaced(), exact: Bool = false) -> AttributedString {
        var result = AttributedString()
        for run in source.runs {
            var part = AttributedString(source[run.range])
            if run.inlinePresentationIntent?.contains(.code) == true {
                let words = String(part.characters)
                if !exact, PathWords.isPath(words) {
                    // Copying takes the original, this is only what is read.
                    // A line may end in front of “…”, which the system would forbid.
                    let short = PathWords.short(words)
                    part.characters.replaceSubrange(part.startIndex..<part.endIndex, with: (short.hasPrefix("…") ? "\u{200B}" : "") + Words.command(short))
                }
                // Works on the page, on panels and on the warm card of a request.
                part.backgroundColor = Tone.ink.opacity(0.07)
                part.font = code
            } else if !exact, run[FormulaAttribute.self] == nil {
                let words = String(part.characters)
                var short = PathWords.home(words)
                if short.contains("<br") { for mark in ["<br>", "<br/>", "<br />"] { short = short.replacingOccurrences(of: mark, with: "\n") } }
                if short != words { part.characters.replaceSubrange(part.startIndex..<part.endIndex, with: short) }
            }
            if run.link != nil {
                part.underlineStyle = .single
                part.foregroundColor = Tone.tint
            }
            result.append(part)
        }
        return result
    }
}

/// Assistants write links to files on the Mac: `[Cache.swift](/Users/…/Cache.swift:42)`.
/// Keep the location on a file name. Only unsupported targets become plain names.
enum MarkdownSource {
    /// The lines of the quote that begins at a byte, without their marks.
    static func quoted(_ text: String, at offset: Int) -> String {
        let bytes = text.utf8
        guard offset < bytes.count else { return "" }
        var lines: [Substring] = []
        // Line by line, because a message can have thousands of quotes.
        var start = bytes.index(bytes.startIndex, offsetBy: offset)
        while start < bytes.endIndex {
            let end = bytes[start...].firstIndex(of: 10) ?? bytes.endIndex
            let body = text[start..<end].drop { $0 == " " || $0 == "\t" }
            guard body.first == ">" else { break }
            let rest = body.dropFirst()
            lines.append(rest.first == " " ? rest.dropFirst() : rest)
            start = end < bytes.endIndex ? bytes.index(after: end) : end
        }
        return lines.joined(separator: "\n")
    }

    static func plainLinks(_ text: String) -> String {
        guard text.contains("](") else { return text }
        var fence: Substring?
        var isChanged = false
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map { line -> String in
            let body = line.drop { $0 == " " }
            if let mark = ["```", "~~~"].first(where: body.hasPrefix) {
                if fence == nil { fence = Substring(mark) } else if fence == Substring(mark) { fence = nil }
                return String(line)
            }
            // Nobody writes such a line by hand, and every bracket looks for its end.
            guard fence == nil, line.utf8.count <= 4_000, line.contains("](") else { return String(line) }
            let new = replaced(line)
            if new != line { isChanged = true }
            return new
        }
        return isChanged ? lines.joined(separator: "\n") : text
    }

    private static func replaced(_ line: Substring) -> String {
        var result = ""
        var rest = line
        while let open = rest.firstIndex(where: { $0 == "[" || $0 == "`" }) {
            if rest[open] == "`" {
                // Code is never touched.
                let after = rest[open...].drop { $0 == "`" }
                let mark = rest[open..<after.startIndex]
                let end = after.range(of: mark)?.upperBound ?? after.startIndex
                result += rest[..<end]
                rest = rest[end...]
                continue
            }
            let inside = rest[rest.index(after: open)...]
            guard let close = inside.firstIndex(of: "]"), inside[close...].hasPrefix("]("),
                  let parsed = linkTarget(inside, from: inside.index(close, offsetBy: 2)) else {
                result += rest[..<inside.startIndex]
                rest = inside
                continue
            }
            let label = inside[..<close], target = parsed.target, end = parsed.end
            let isPicture = rest[..<open].last == "!"
            if let file = MacFile(link: String(target)), let page = file.url {
                // The phone can open these. Written so that nothing in the path gets in the way.
                var words = label.contains { !$0.isWhitespace } ? String(label) : file.name
                if let line = file.line, !words.contains(":"), !words.contains(" "), words.contains(".") || words.contains("/") {
                    let suffix = ":\(line)" + (file.column.map { ":\($0)" } ?? "")
                    if words.last == "`" { words.insert(contentsOf: suffix, at: words.index(before: words.endIndex)) }
                    else { words += suffix }
                }
                result += (isPicture ? rest[..<open].dropLast() : rest[..<open]) + "[\(words)](\(page.absoluteString.replacingOccurrences(of: "(", with: "%28").replacingOccurrences(of: ")", with: "%29")))"
            } else if target.hasPrefix("#"), !label.contains("`"), !label.contains(":"), !label.contains("<") {
                result += isPicture ? rest[..<open].dropLast() : rest[..<open]
                result += label
            } else if isPicture, !isBrowserLink(target) {
                // Leave refused targets in bracket form so Markdown keeps the label as text or code, never a link.
                result += rest[..<open].dropLast() + rest[open...end]
            } else {
                result += rest[...end]
            }
            rest = rest[inside.index(after: end)...]
        }
        return result + rest
    }

    /// Separate the destination from an optional Markdown link title before judging it.
    private static func linkTarget(_ inside: Substring, from start: Substring.Index) -> (target: Substring, end: Substring.Index)? {
        var i = start
        while i < inside.endIndex, inside[i] == " " || inside[i] == "\t" { i = inside.index(after: i) }
        guard i < inside.endIndex else { return nil }
        let dest: Substring
        if inside[i] == "<" {
            i = inside.index(after: i)
            let destStart = i
            while i < inside.endIndex, inside[i] != ">", inside[i] != "<", inside[i] != "\n" { i = inside.index(after: i) }
            guard i < inside.endIndex, inside[i] == ">" else { return nil }
            dest = inside[destStart..<i]
            i = inside.index(after: i)
        } else {
            let destStart = i
            var depth = 1
            while i < inside.endIndex, !inside[i].isWhitespace {
                if inside[i] == "(" { depth += 1 }
                else if inside[i] == ")" {
                    depth -= 1
                    if depth == 0 { return (inside[destStart..<i], i) }
                }
                i = inside.index(after: i)
            }
            guard depth == 1 else { return nil }
            dest = inside[destStart..<i]
        }
        let wsStart = i
        while i < inside.endIndex, inside[i] == " " || inside[i] == "\t" { i = inside.index(after: i) }
        if i < inside.endIndex, inside[i] == ")" { return (dest, i) }
        guard i > wsStart, i < inside.endIndex else { return nil }
        let close: Character
        switch inside[i] {
        case "\"": close = "\""
        case "'": close = "'"
        case "(": close = ")"
        default: return nil
        }
        i = inside.index(after: i)
        while i < inside.endIndex, inside[i] != close {
            if inside[i] == "\n" || (close == ")" && inside[i] == "(") { return nil }
            if inside[i] == "\\" {
                let next = inside.index(after: i)
                if next < inside.endIndex, inside[next] != "\n" { i = inside.index(after: next); continue }
            }
            i = inside.index(after: i)
        }
        guard i < inside.endIndex, inside[i] == close else { return nil }
        i = inside.index(after: i)
        while i < inside.endIndex, inside[i] == " " || inside[i] == "\t" { i = inside.index(after: i) }
        guard i < inside.endIndex, inside[i] == ")" else { return nil }
        return (dest, i)
    }

    private static func isBrowserLink(_ target: Substring) -> Bool {
        let lower = target.lowercased()
        return ["http://", "https://", "mailto:", "localhost:"].contains(where: lower.hasPrefix)
    }
}

import Foundation

/// Whether a plan may be decided on as it is laid out. The layout may leave out
/// the signs of Markdown and nothing else. When a single letter is missing, or
/// in doubt, the card shows the text as it was written. Pure, tested.
enum PlanPage {
    private static let verdicts = PrivateCache<(source: String, exact: Bool)>("plan-verdicts", limit: 32)

    static func cached(_ source: String) -> Bool? {
        guard let hit = verdicts[source], hit.source.utf8.elementsEqual(source.utf8) else { return nil }
        return hit.exact
    }

    static func isExact(_ source: String) -> Bool {
        let epoch = Purge.epoch
        if let hit = cached(source) { return hit }
        let page = MarkdownPages.page(source, since: epoch, exact: true)
        let exact = !page.isCut && lines(words(page.blocks)) == lines(bare(source))
        verdicts.keep((source, exact), for: source, since: epoch)
        return exact
    }

    /// Without blanks, but line by line: a break can end a command.
    private static func lines(_ text: String) -> [String] {
        text.split(whereSeparator: \.isNewline).map { line in String(String.UnicodeScalarView(line.unicodeScalars.filter { !$0.properties.isWhitespace })) }.filter { !$0.isEmpty }
    }

    /// Everything that a reader can see of these blocks.
    private static func words(_ blocks: [MarkdownPages.Block]) -> String {
        blocks.map { block in
            switch block.kind {
            case .paragraph(let text), .heading(_, let text): return String(text.characters)
            case .list(let items): return items.map { ($0.number.map(String.init) ?? "") + String($0.text.characters) }.joined(separator: "\n")
            case .quote(let inside): return words(inside)
            // The line above it is not shown as it is, so such a plan always stays as it was written.
            case .draft(let draft, let inside): return draft.name + "\n" + words(inside)
            case .code(let code): return code.source
            case .table(let table):
                return table.source ?? ([table.header] + table.rows).map { $0.map { String($0.characters) }.joined(separator: " ") }.joined(separator: "\n")
            case .formula(let formula): return formula.source // Not in these pages, every sign stays.
            case .rule: return ""
            }
        }.joined(separator: "\n")
    }

    private static let language = #/[A-Za-z0-9+#._-]{0,24}/#
    private static let listSign = #/(?:[-*+]|\d{1,9}[.)])\s+/#
    private static let quote = #/>(?: ?[^\s>].*)?/#
    private static let divider = #/\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*/#
    private static let rule = #/([-*_=])[ ]*(\1[ ]*){2,}/#
    private static let heading = #/\#{1,6}\s+/#
    private static let tailSign = #/\s+\#+$/#
    private static let itemSign = #/([-*+]|(\d{1,9})[.)])\s+(\[[ xX]\]\s+)?/#
    private static let bold = #/(^|[\s\p{Script=Han}：，。；、（(])\*\*([\p{L}\p{N}\x{E000}“「（(](?:[^*\/\\$=|;&<>"']*[^\s*\/\\$=|;&<>"'])?)\*\*(?=$|[\s\p{Script=Han}：，。；、）]|[):,.;!?！？](?:$|[\s\p{Script=Han}]))/#

    /// The source without the signs that were certainly meant as Markdown. It
    /// takes away too little rather than too much: what stays makes a difference.
    static func bare(_ source: String) -> String {
        let lines = source.replacingOccurrences(of: "\r\n", with: "\n").split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var result: [String] = []
        var fence: (mark: Character, width: Int)?
        var isTable = false
        /// Where the text of the open list items begins.
        var lists: [Int] = []
        for (index, line) in lines.enumerated() {
            let body = line.trimmingCharacters(in: .whitespaces)
            if let open = fence {
                if body.count >= open.width, body.allSatisfy({ $0 == open.mark }) { fence = nil } else { result.append(line) }
                continue
            }
            if let mark = body.first, mark == "`" || mark == "~" {
                let width = body.prefix { $0 == mark }.count, info = body.dropFirst(width).trimmingCharacters(in: .whitespaces)
                if width >= 3, mark == "~" || !info.contains("`") {
                    fence = (mark, width)
                    if info.wholeMatch(of: language) == nil { result.append(info) }
                    continue
                }
            }
            // Set in by four from where the text around it begins, or carrying on a
            // command: that can be code, so every sign counts.
            let indent = width(of: line)
            if !body.isEmpty { while let last = lists.last, indent < last { lists.removeLast() } }
            let isCode = indent >= (lists.last ?? 0) + 4 || index > 0 && lines[index - 1].hasSuffix("\\")
            if !isCode, let sign = body.prefixMatch(of: listSign) { lists.append(indent + sign.output.count) }
            // Only the simplest quotes. In others the signs belong to what is quoted.
            let isOdd = body.first == ">" && body.wholeMatch(of: quote) == nil
            if isCode || isOdd { result.append(body); continue }
            if isTable, !body.contains("|") { isTable = false }
            let isHeader = !isTable && body.contains("|") && index + 1 < lines.count && isDivider(lines[index + 1])
            if isTable && isDivider(body) { continue }
            if isHeader { isTable = true }
            if isTable { result.append(inline(body.replacingOccurrences(of: "|", with: " "))); continue }
            result.append(plain(body))
        }
        return result.joined(separator: "\n")
    }

    private static func width(of line: String) -> Int {
        line.prefix { $0 == " " || $0 == "\t" }.reduce(0) { $0 + ($1 == "\t" ? 4 - $0 % 4 : 1) }
    }

    private static func isDivider(_ line: String) -> Bool {
        line.contains("|") && line.contains("-") && line.wholeMatch(of: divider) != nil
    }

    private static func plain(_ line: String) -> String {
        var line = Substring(line)
        while line.first == ">" { line = line.dropFirst().drop { $0 == " " } }
        if line.wholeMatch(of: rule) != nil { return "" }
        if let head = line.prefixMatch(of: heading) {
            line = line[head.range.upperBound...]
            if let tail = line.firstMatch(of: tailSign) { line = line[..<tail.range.lowerBound] }
        } else if let item = line.prefixMatch(of: itemSign) {
            return (item.output.2.map { String(Int($0) ?? 0) } ?? "") + " " + inline(String(line[item.range.upperBound...]), isItem: true)
        }
        return inline(String(line))
    }

    /// Bold words and code. Signs inside of code stay. A single star is never
    /// taken for Markdown, because it can be a file pattern: “*.db*”.
    private static func inline(_ text: String, isItem: Bool = false) -> String {
        if !text.unicodeScalars.contains("`"), !text.unicodeScalars.contains("*"), !text.unicodeScalars.contains("\u{E000}") { return text }
        var result = "", codes: [String] = [], rest = Substring(text)
        while let open = rest.firstIndex(of: "`") {
            let after = rest[open...].drop { $0 == "`" }, mark = rest[open..<after.startIndex]
            guard let close = after.firstRange(of: mark), after[close.upperBound...].first != "`" else { break }
            result += rest[..<open] + "\u{E000}"
            codes.append(String(after[..<close.lowerBound]))
            rest = after[close.upperBound...]
        }
        // Words between words. A lone “**prod**” in a line can be a file pattern. A
        // phrase, a word with a colon and the beginning of a list item can not.
        let source = result + rest
        let plain = source.replacing(bold) { match in
            let words = match.output.2
            let isPhrase = isItem && match.range.lowerBound == source.startIndex || words.last == ":" || source[match.range.upperBound...].first == ":" || words.contains(where: \.isWhitespace) || words.contains { !$0.isASCII && $0.isLetter }
            return isPhrase ? "\(match.output.1)\(words)" : String(match.output.0)
        }
        var parts = plain.split(separator: "\u{E000}", omittingEmptySubsequences: false).map(String.init)[...]
        var whole = parts.popFirst() ?? ""
        for (code, part) in zip(codes, parts) { whole += code + part }
        return whole
    }
}

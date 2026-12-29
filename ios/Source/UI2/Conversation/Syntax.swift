import SwiftUI

/// Calm colouring for code: keywords are heavier, comments step back, strings
/// have the one accent. Everything else stays as it is. One pass over the
/// bytes, no regular expressions. Pure, tested, safe in a background task.
enum Syntax {
    enum Kind: Equatable, Sendable { case plain, keyword, string, comment, added, removed, mark }

    /// A piece of the source, as UTF-8 offsets. The spans cover everything once.
    struct Span: Equatable, Sendable {
        var kind: Kind
        var range: Range<Int>
    }

    static let limit = 60_000
    #if DEBUG
    static let copies = ThreadCounts()
    #endif

    private static func utf8(_ code: String) -> [UInt8] {
        #if DEBUG
        copies.record()
        #endif
        return Array(code.utf8)
    }

    static func spans(_ code: String, language: String?) -> [Span] {
        spans(code, language: language, bytes: utf8(code))
    }

    private static func spans(_ code: String, language: String?, bytes: [UInt8]) -> [Span] {
        let whole = bytes.isEmpty ? [] : [Span(kind: .plain, range: 0..<bytes.count)]
        guard bytes.count <= limit, let grammar = Grammar.named(language, code: code) else { return whole }
        if grammar.isDiff { return diff(bytes) }
        var scanner = Scanner(bytes: bytes, grammar: grammar)
        return scanner.run()
    }

    // MARK: Text for the screen

    static func text(_ code: String, language: String?) -> AttributedString {
        var result = AttributedString()
        let bytes = utf8(code)
        for span in spans(code, language: language, bytes: bytes) {
            var part = AttributedString(String(decoding: bytes[span.range], as: UTF8.self))
            switch span.kind {
            case .plain: break
            case .keyword: part.font = TextRole.code.font.weight(.semibold)
            case .string: part.foregroundColor = Tone.tint
            case .comment, .mark: part.foregroundColor = Tone.quiet
            case .added: part.foregroundColor = Tone.add
            case .removed: part.foregroundColor = Tone.bad
            }
            result.append(part)
        }
        return result
    }

    /// The same for a text view, which can select and scroll long code.
    static func rich(_ code: String, language: String?, font: UIFont, spacing: CGFloat) -> NSAttributedString {
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = spacing
        let base: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: Tone.Role.ink.uiColor, .paragraphStyle: paragraph]
        guard code.utf8.count <= limit else { return NSAttributedString(string: code, attributes: base) }
        let result = NSMutableAttributedString()
        let bytes = utf8(code)
        let heavy = UIFont.monospacedSystemFont(ofSize: font.pointSize, weight: .semibold)
        for span in spans(code, language: language, bytes: bytes) {
            var style = base
            switch span.kind {
            case .plain: break
            case .keyword: style[.font] = heavy
            case .string: style[.foregroundColor] = Tone.Role.tint.uiColor
            case .comment, .mark: style[.foregroundColor] = Tone.Role.quiet.uiColor
            case .added: style[.foregroundColor] = Tone.Role.add.uiColor
            case .removed: style[.foregroundColor] = Tone.Role.bad.uiColor
            }
            result.append(NSAttributedString(string: String(decoding: bytes[span.range], as: UTF8.self), attributes: style))
        }
        return result
    }

    private static func diff(_ bytes: [UInt8]) -> [Span] {
        var spans: [Span] = []
        var start = 0
        while start < bytes.count {
            var end = start
            while end < bytes.count, bytes[end] != 10 { end += 1 }
            end = min(bytes.count, end + 1)
            let line = bytes[start..<end]
            let kind: Kind
            if line.starts(with: "+++".utf8) || line.starts(with: "---".utf8) || line.starts(with: "@@".utf8) || line.starts(with: "diff ".utf8) { kind = .mark }
            else if line.first == 43 { kind = .added }
            else if line.first == 45 { kind = .removed }
            else { kind = .plain }
            if let last = spans.last, last.kind == kind { spans[spans.count - 1].range = last.range.lowerBound..<end }
            else { spans.append(Span(kind: kind, range: start..<end)) }
            start = end
        }
        return spans
    }
}

/// What a scanner has to know about one language.
private struct Grammar {
    var words: Set<String> = []
    var lineComments: [[UInt8]] = []
    var blockComment: (open: [UInt8], close: [UInt8])?
    /// Longest first. A text in one of these may run over several lines.
    var longQuotes: [[UInt8]] = []
    var quotes: Set<UInt8> = [34, 39]
    /// Rust: 'a is a lifetime, not the beginning of a text.
    var hasLifetimes = false
    /// The first word of a command counts as a keyword.
    var isShell = false
    var isDiff = false
    /// JSON and YAML: a text in front of a colon is a name, not a value.
    var hasKeys = false

    static func named(_ name: String?, code: String) -> Grammar? {
        switch name?.lowercased() {
        case "swift": return swift
        case "py", "python", "python3": return python
        case "js", "jsx", "javascript", "mjs", "cjs", "ts", "tsx", "typescript": return script
        case "go", "golang": return go
        case "rs", "rust": return rust
        case "sh", "bash", "zsh", "shell", "console", "shell-session", "fish": return shell
        case "json", "json5", "jsonc": return json
        case "yaml", "yml", "toml", "ini": return yaml
        case "diff", "patch": return Grammar(isDiff: true)
        case "c", "h", "cpp", "c++", "objc", "java", "kotlin", "kt", "cs", "csharp", "dart", "php", "scala": return cLike
        case "sql": return sql
        case nil, "", "text", "txt":
            // Only what cannot be mistaken for something else.
            return code.hasPrefix("--- ") && code.contains("\n+++ ") || code.hasPrefix("diff --git ") ? Grammar(isDiff: true) : nil
        default: return nil
        }
    }

    private static func words(_ list: String) -> Set<String> { Set(list.split(separator: " ").map(String.init)) }
    private static let slashes: [[UInt8]] = [Array("//".utf8)]
    private static let hash: [[UInt8]] = [Array("#".utf8)]
    private static let stars = (open: Array("/*".utf8), close: Array("*/".utf8))
    private static let triple: [[UInt8]] = [Array("\"\"\"".utf8), Array("'''".utf8)]

    static let swift = Grammar(words: words("actor any as associatedtype async await break case catch class continue default defer deinit do else enum extension fallthrough false fileprivate final for func get guard if import in indirect init inout internal is isolated lazy let mutating nil nonisolated open operator override private protocol public repeat rethrows return self Self set some static struct subscript super switch throw throws true try typealias unowned var weak where while"),
                               lineComments: slashes, blockComment: stars, longQuotes: [Array("\"\"\"".utf8)], quotes: [34])
    static let python = Grammar(words: words("and as assert async await break case class continue def del elif else except False finally for from global if import in is lambda match None nonlocal not or pass raise return self True try while with yield"),
                                lineComments: hash, longQuotes: triple)
    static let script = Grammar(words: words("abstract as async await break case catch class const continue debugger default delete do else enum export extends false finally for from function get if implements import in instanceof interface keyof let new null of private protected public readonly return satisfies set static super switch this throw true try type typeof undefined var void while with yield"),
                                lineComments: slashes, blockComment: stars, longQuotes: [[96]])
    static let go = Grammar(words: words("break case chan const continue default defer else fallthrough false for func go goto if import interface iota map nil package range return select struct switch true type var"),
                            lineComments: slashes, blockComment: stars, longQuotes: [[96]])
    static let rust = Grammar(words: words("as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use where while"),
                              lineComments: slashes, blockComment: stars, hasLifetimes: true)
    static let shell = Grammar(words: words("if then else elif fi for while until do done case esac in function select time export local readonly declare unset set source return exit"),
                               lineComments: hash, longQuotes: [[34], [39]], quotes: [], isShell: true)
    static let json = Grammar(words: words("true false null"), lineComments: slashes, blockComment: stars, quotes: [34], hasKeys: true)
    static let yaml = Grammar(words: words("true false null yes no on off"), lineComments: hash, hasKeys: true)
    static let cLike = Grammar(words: words("abstract auto bool boolean break case catch char class const constexpr continue data default delete do double else enum explicit extends extern false final finally float for fun function goto if implements import in inline instanceof int interface internal is let long namespace new null nullptr object operator override package private protected public return sealed short signed sizeof static struct super switch template this throw throws true try typedef typename union unsigned using val var virtual void volatile when while"),
                               lineComments: slashes, blockComment: stars)
    static let sql = Grammar(words: words("SELECT FROM WHERE AND OR NOT NULL IS IN LIKE JOIN LEFT RIGHT INNER OUTER ON GROUP ORDER BY HAVING LIMIT OFFSET INSERT INTO VALUES UPDATE SET DELETE CREATE TABLE INDEX DROP ALTER ADD AS DISTINCT UNION ALL CASE WHEN THEN ELSE END PRIMARY KEY UNIQUE DEFAULT DESC ASC EXISTS select from where and or not null is in like join left right inner outer on group order by having limit offset insert into values update set delete create table index drop alter add as distinct union all case when then else end primary key unique default desc asc exists"),
                             lineComments: [Array("--".utf8)], blockComment: stars)
}

private struct Scanner {
    let bytes: [UInt8]
    let grammar: Grammar
    var spans: [Syntax.Span] = []
    var i = 0
    /// Beginning of the plain text that is not in a span yet.
    var plain = 0
    /// Shell: the next word is a command.
    var expectsCommand = true

    init(bytes: [UInt8], grammar: Grammar) { self.bytes = bytes; self.grammar = grammar }

    mutating func run() -> [Syntax.Span] {
        while i < bytes.count {
            let byte = bytes[i]
            if isComment { finish(.comment, at: lineEnd(from: i)); continue }
            if let block = grammar.blockComment, matches(block.open, at: i) {
                finish(.comment, at: find(block.close, from: i + block.open.count) ?? bytes.count)
                continue
            }
            if let quote = grammar.longQuotes.first(where: { matches($0, at: i) }) {
                expectsCommand = false
                finish(.string, at: closing(quote, from: i + quote.count, stopsAtLine: false))
                continue
            }
            if grammar.quotes.contains(byte) {
                if grammar.hasLifetimes, byte == 39, !isCharacter { i += 1; continue }
                let end = closing([byte], from: i + 1, stopsAtLine: true)
                finish(grammar.hasKeys && isKey(end) ? .plain : .string, at: end)
                continue
            }
            if isWord(byte) { word(); continue }
            if grammar.isShell { command(byte) }
            i += 1
        }
        if plain < bytes.count { spans.append(.init(kind: .plain, range: plain..<bytes.count)) }
        return spans
    }

    // MARK: Pieces

    private mutating func finish(_ kind: Syntax.Kind, at end: Int) {
        defer { i = end }
        guard kind != .plain else { return }
        if plain < i { spans.append(.init(kind: .plain, range: plain..<i)) }
        spans.append(.init(kind: kind, range: i..<end))
        plain = end
    }

    private mutating func word() {
        var end = i
        while end < bytes.count, isWord(bytes[end]) || (grammar.isShell && (bytes[end] == 45 || bytes[end] == 46 || bytes[end] == 47)) { end += 1 }
        let text = String(decoding: bytes[i..<end], as: UTF8.self)
        let previous = i > 0 ? bytes[i - 1] : 32
        if grammar.isShell {
            // NAME=value before a command is not the command.
            let assigns = end < bytes.count && bytes[end] == 61
            let known = grammar.words.contains(text) && (expectsCommand || text == "in" || text == "do" || text == "then")
            let isCommand = expectsCommand && !assigns && previous != 36 && previous != 45
            finish(known || isCommand ? .keyword : .plain, at: end)
            if assigns { skipValue() }
            else if !["if", "then", "else", "elif", "do", "while", "until", "time", "sudo", "exec"].contains(text) { expectsCommand = false }
            else { expectsCommand = true }
            return
        }
        // “.default” and “$0.in” are names. So is “for:” as an argument label.
        let isName = previous == 46 || previous == 64 || previous == 36 || (grammar.hasKeys && isKey(end))
        finish(grammar.words.contains(text) && !isName ? .keyword : .plain, at: end)
    }

    private mutating func skipValue() {
        while i < bytes.count, bytes[i] != 32, bytes[i] != 10, bytes[i] != 34, bytes[i] != 39 { i += 1 }
    }

    private mutating func command(_ byte: UInt8) {
        switch byte {
        case 10, 59, 124, 38, 40, 96: expectsCommand = !(byte == 10 && i > 0 && bytes[i - 1] == 92)
        case 32, 9, 36, 41, 123, 33: break
        default: expectsCommand = false
        }
    }

    // MARK: Looking around

    private func isWord(_ b: UInt8) -> Bool { (97...122).contains(b) || (65...90).contains(b) || (48...57).contains(b) || b == 95 || b >= 128 }

    private var isComment: Bool {
        guard let mark = grammar.lineComments.first(where: { matches($0, at: i) }) else { return false }
        // “$#”, “a#b” and “http://” do not begin a comment.
        guard mark == [35] || grammar.hasKeys else { return i == 0 || bytes[i - 1] != 58 }
        return i == 0 || bytes[i - 1] == 32 || bytes[i - 1] == 10 || bytes[i - 1] == 9
    }

    private func matches(_ mark: [UInt8], at start: Int) -> Bool {
        guard start + mark.count <= bytes.count else { return false }
        for offset in mark.indices where bytes[start + offset] != mark[offset] { return false }
        return true
    }

    private func lineEnd(from start: Int) -> Int {
        var end = start
        while end < bytes.count, bytes[end] != 10 { end += 1 }
        return end
    }

    /// Index after `mark`.
    private func find(_ mark: [UInt8], from start: Int) -> Int? {
        var at = start
        while at < bytes.count {
            if matches(mark, at: at) { return at + mark.count }
            at += 1
        }
        return nil
    }

    private func closing(_ quote: [UInt8], from start: Int, stopsAtLine: Bool) -> Int {
        var at = start
        while at < bytes.count {
            if bytes[at] == 92, quote != [39] || !grammar.isShell { at += 2; continue }
            if stopsAtLine, bytes[at] == 10 { return at }
            if matches(quote, at: at) { return at + quote.count }
            at += 1
        }
        return bytes.count
    }

    /// 'x' or '\n' and not 'static.
    private var isCharacter: Bool {
        guard i + 2 < bytes.count else { return false }
        if bytes[i + 1] == 92 { return true }
        var end = i + 2
        while end < bytes.count, bytes[end] & 0xC0 == 0x80 { end += 1 }
        return end < bytes.count && bytes[end] == 39
    }

    private func isKey(_ end: Int) -> Bool {
        var at = end
        while at < bytes.count, bytes[at] == 32 { at += 1 }
        return at < bytes.count && bytes[at] == 58
    }
}

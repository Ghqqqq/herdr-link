import SwiftUI
import UIKit

/// Where in a message the words are that somebody looked for. A part of its letters says nothing
/// about its height, so each text that has them carries a mark, and the page goes to the first one.
enum FoundWords {
    /// `isBehind`: nobody sees them there. They are in the address of a link, or in what is left out here.
    struct Place: Equatable {
        /// In UTF-16. nil: at the end, where the way to all of it is.
        var letter: Int?
        var isBehind = false
    }

    /// The first of the words, in this text or in all of it.
    static func place(_ words: [String], in text: AttributedString, of all: String? = nil) -> Place? {
        let shown = String(text.characters)
        if let range = first(words, in: shown) { return Place(letter: range.location) }
        for run in text.runs {
            // “\theta” was looked for, and “θ” is what stands there.
            if let formula = run[FormulaAttribute.self], first(words, in: formula.source) != nil {
                return Place(letter: String(text.characters[..<run.range.lowerBound]).utf16.count, isBehind: true)
            }
            guard let link = run.link?.absoluteString, first(words, in: link.removingPercentEncoding ?? link) != nil else { continue }
            return Place(letter: String(text.characters[..<run.range.lowerBound]).utf16.count, isBehind: true)
        }
        return all.flatMap { first(words, in: $0) }.map { _ in Place(isBehind: true) }
    }

    static func first(_ words: [String], in text: String) -> NSRange? {
        words.compactMap { FindText.first($0, in: text[...]) }.min { $0.lowerBound < $1.lowerBound }.map { NSRange($0, in: text) }
    }

    /// All of a text, when the words are only in what the conversation leaves out of it.
    static func hidden(_ words: [String], in page: MarkdownPages.Page, of text: String) -> Reading? {
        var found: Reading?
        /// True: they can be seen.
        func look(_ blocks: [MarkdownPages.Block]) -> Bool {
            func has(_ text: AttributedString) -> Bool {
                first(words, in: String(text.characters)) != nil || text.runs.contains { $0[FormulaAttribute.self].map { first(words, in: $0.source) != nil } == true }
            }
            return blocks.contains { block in
                switch block.kind {
                case .paragraph(let text), .heading(_, let text): return has(text)
                case .list(let items): return items.contains { has($0.text) }
                case .quote(let blocks): return look(blocks)
                case .draft(let draft, let blocks): return has(AttributedString(draft.name)) || look(blocks)
                case .code(let code):
                    if has(code.text) { return true }
                    if found == nil, code.isCut, first(words, in: code.source) != nil { found = code.whole }
                case .table(let table):
                    if table.header.contains(where: has) || table.rows.contains(where: { $0.contains(where: has) }) { return true }
                    if found == nil, first(words, in: table.full.text) != nil { found = table.whole }
                case .formula(let formula): return has(formula.text)
                case .rule: break
                }
                return false
            }
        }
        guard !words.isEmpty, !look(page.blocks) else { return nil }
        if found == nil, page.isCut, first(words, in: text) != nil { found = Reading(title: "全文", kind: .words(page.hasDrafts ? Markdown.unwrapped(text) : text)) }
        found?.words = words
        return found
    }

    /// Where a letter stands in a text of this size. It is laid out once more for that. `breaks`: its lines end at the edge.
    @MainActor static func point(of letter: Int, in text: String, _ role: TextRole, size: CGSize, breaks: Bool) -> CGPoint {
        let style: UIFont.TextStyle = switch role.style {
        case .title3: .title3
        case .headline: .headline
        case .callout: .callout
        case .subheadline: .subheadline
        case .footnote: .footnote
        default: .body
        }
        let font = UIFont.preferredFont(forTextStyle: style), paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = UIFontMetrics(forTextStyle: style).scaledValue(for: role.leading)
        let storage = NSTextStorage(string: text, attributes: [.font: role == .code ? .monospacedSystemFont(ofSize: font.pointSize, weight: .regular) : font, .paragraphStyle: paragraph])
        let manager = NSLayoutManager(), container = NSTextContainer(size: CGSize(width: breaks ? size.width : 100_000, height: .greatestFiniteMagnitude))
        container.lineFragmentPadding = 0
        manager.addTextContainer(container)
        storage.addLayoutManager(manager)
        guard letter < storage.length else { return CGPoint(x: 0, y: size.height) }
        manager.ensureLayout(for: container)
        let place = manager.boundingRect(forGlyphRange: manager.glyphRange(forCharacterRange: NSRange(location: letter, length: 1), actualCharacterRange: nil), in: container)
        // Code and links inside of it are a little smaller, so what is measured need not be quite as high.
        return CGPoint(x: place.minX, y: place.minY * size.height / max(1, manager.usedRect(for: container).height))
    }
}

extension CodeText {
    var whole: Reading { Reading(title: "代码", kind: .code(source, language: language)) }
}

extension TableText {
    var whole: Reading { Reading(title: "表格", kind: .table(self)) }
}

private struct WordsMark: ViewModifier {
    let text: AttributedString
    let role: TextRole
    let breaks: Bool
    let all: String?
    @Environment(\.foundWords) private var words
    @Environment(\.feedKeeper) private var keeper

    func body(content: Content) -> some View {
        content.background(alignment: .topLeading) {
            if !words.isEmpty, let keeper, let place = FoundWords.place(words, in: text, of: all) {
                GeometryReader { proxy in
                    let point = place.letter.map { FoundWords.point(of: $0, in: String(text.characters), role, size: proxy.size, breaks: breaks) } ?? CGPoint(x: 0, y: proxy.size.height)
                    FeedProbe(keeper: keeper, isBehind: place.isBehind).frame(width: 1, height: 1).offset(x: point.x, y: point.y)
                }
                .accessibilityHidden(true)
            }
        }
    }
}

extension View {
    /// Marks the words in this text while the page goes to them. `all`: what of it is not shown here.
    func marksWords(_ text: AttributedString, _ role: TextRole, breaks: Bool = true, of all: String? = nil) -> some View {
        modifier(WordsMark(text: text, role: role, breaks: breaks, all: all))
    }
}

extension EnvironmentValues {
    /// What somebody has looked for. Only for the message that has it, and only for a moment.
    @Entry var foundWords: [String] = []
}

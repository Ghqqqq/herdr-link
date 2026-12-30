import SwiftUI
import UIKit

/// Something long that opens over the conversation: output, code, a diff, or the
/// words of a message for selecting.
struct Reading: Equatable {
    enum Kind: Equatable {
        case words(String)
        case output(String)
        case code(String, language: String?)
        case table(String)
        case diff(DiffRows)
        /// An output or diff that this panel fetches by itself, in pages when it is long.
        case pages(PagedText)

        /// Under which name the phone remembers whether lines break. nil: they always do.
        var name: String? {
            switch self {
            case .words: return nil
            case .output: return "output"
            case .code: return "code"
            case .table: return "table"
            case .diff: return "diff"
            case .pages(let text): return text.item.kind == .edit ? "diff" : "output"
            }
        }

        /// The way it was left the last time. At first only output breaks.
        var wraps: Bool {
            get { name.map { UserDefaults.standard.object(forKey: "readerWraps." + $0) as? Bool ?? ($0 == "output") } ?? true }
            nonmutating set { if let name { UserDefaults.standard.set(newValue, forKey: "readerWraps." + name) } }
        }
    }
    var title: String
    var kind: Kind
    /// The Mac sent only a part of it.
    var isPart = false
    /// Opens where the first of these words is, and marks it.
    var words: [String] = []
}

/// All of it, with room: selectable, sideways when a line is long, one tap to copy.
struct ReaderPanel: View {
    let reading: Reading
    let chat: Conversation
    /// Puts selected words into the composer.
    let quote: (String) -> Void
    @State private var wraps: Bool

    init(reading: Reading, chat: Conversation, quote: @escaping (String) -> Void) {
        self.reading = reading
        self.chat = chat
        self.quote = quote
        _wraps = State(initialValue: reading.kind.wraps)
    }

    var body: some View {
        if case .pages(let text) = reading.kind { PagesPanel(text: text, chat: chat, wraps: $wraps, quote: quote).onChange(of: wraps) { reading.kind.wraps = $1 } }
        else {
            VStack(alignment: .leading, spacing: 0) {
                ReaderBar(facts: facts, copy: source, wraps: reading.kind.name == nil ? nil : Binding { wraps } set: { wraps = $0; reading.kind.wraps = $0 })
                content.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    @ViewBuilder private var content: some View {
        switch reading.kind {
        case .words(let text): TextReader(source: text, style: .words, wraps: true, quote: quote, words: reading.words)
        case .output(let text): TextReader(source: text, style: .output, wraps: wraps, quote: quote)
        case .code(let text, let language): TextReader(source: text, style: .code(language), wraps: wraps, quote: quote, words: reading.words)
        case .table(let text): TextReader(source: text, style: .code(nil), wraps: wraps, quote: quote, words: reading.words)
        case .diff(let diff): DiffPage(diff: diff, wraps: wraps)
        case .pages: EmptyView()
        }
    }

    private var source: String {
        switch reading.kind {
        case .words(let text), .output(let text), .code(let text, _), .table(let text): return text
        case .diff(let diff): return diff.source
        case .pages: return ""
        }
    }

    private var facts: String {
        let part = reading.isPart ? "，太长，这里只有一部分" : ""
        switch reading.kind {
        case .words: return "长按选择，可以复制或引用"
        case .output(let text), .code(let text, _), .table(let text):
            return "\(text.utf8.reduce(1) { $0 + ($1 == 10 ? 1 : 0) }) 行" + part
        case .diff(let diff): return "新增 \(diff.added) 行，删除 \(diff.deleted) 行" + part
        case .pages: return ""
        }
    }
}

/// What this is, whether its lines break, and all of it to the clipboard.
struct ReaderBar<Extra: View>: View {
    let facts: String
    let copy: String
    var copyLabel = "全部复制"
    /// nil: the lines always break.
    let wraps: Binding<Bool>?
    @ViewBuilder var extra: Extra

    var body: some View {
        HStack(spacing: Space.s) {
            Text(facts).role(.note).foregroundStyle(Tone.dim).monospacedDigit().lines(2)
            Spacer(minLength: 0)
            extra
            if let wraps {
                Button { wraps.wrappedValue.toggle() } label: {
                    Text(wraps.wrappedValue ? "不换行" : "换行").role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch)
                }
                .buttonStyle(.fade).accessibilityIdentifier("readerWrap")
            }
            CopyKey(text: copy, label: copyLabel)
        }
        .padding(.trailing, -10)
    }
}

extension ReaderBar where Extra == EmptyView {
    init(facts: String, copy: String, wraps: Binding<Bool>?) { self.init(facts: facts, copy: copy, wraps: wraps) { EmptyView() } }
}

/// A text view, because only that can select words, and because it lays out a
/// quarter of a megabyte without a pause.
struct TextReader: UIViewRepresentable {
    enum Style: Equatable { case words, output, code(String?) }
    let source: String
    let style: Style
    let wraps: Bool
    let quote: (String) -> Void
    /// Opens with its last lines in sight.
    var showsEnd = false
    /// Opens where the first of these words is.
    var words: [String] = []
    @Environment(\.openURL) private var openURL

    /// Addresses in it open like those in the conversation, for example the one
    /// that a server prints when it starts.
    @MainActor final class Coordinator: NSObject, UITextViewDelegate {
        var open: OpenURLAction?
        func textView(_ view: UITextView, primaryActionFor item: UITextItem, defaultAction: UIAction) -> UIAction? {
            guard case .link(let url) = item.content, let open else { return defaultAction }
            return UIAction { _ in open(url) }
        }
        func textView(_ view: UITextView, menuConfigurationFor item: UITextItem, defaultMenu: UIMenu) -> UITextItem.MenuConfiguration? { nil }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    private static func linked(_ text: NSAttributedString) -> NSAttributedString {
        let found = Markdown.addresses(in: text.string, limit: 400_000)
        guard !found.isEmpty else { return text }
        let result = NSMutableAttributedString(attributedString: text)
        for (range, url) in found { result.addAttribute(.link, value: url, range: NSRange(range, in: text.string)) }
        return result
    }

    func makeUIView(context: Context) -> ReaderView {
        let view = ReaderView()
        view.text.quote = quote
        context.coordinator.open = openURL
        view.text.delegate = context.coordinator
        view.text.linkTextAttributes = [.foregroundColor: Tone.Role.tint.uiColor, .underlineStyle: NSUnderlineStyle.single.rawValue]
        let text = NSMutableAttributedString(attributedString: Self.linked(attributed))
        view.target = showsEnd ? NSRange(location: text.length, length: 0) : FoundWords.first(words, in: text.string)
        if let range = view.target, range.length > 0 { text.addAttribute(.backgroundColor, value: Tone.Role.ink.uiColor.withAlphaComponent(0.22), range: range) }
        view.text.attributedText = text
        if style != .words {
            let longest = source.split(separator: "\n").lazy.map { OutputText.columns($0) }.max() ?? 0
            view.widest = CGFloat(min(longest, Self.columns)) * ("0" as NSString).size(withAttributes: [.font: Self.mono(style)]).width + 12
        }
        view.wraps = wraps
        return view
    }

    func updateUIView(_ view: ReaderView, context: Context) {
        view.text.quote = quote
        context.coordinator.open = openURL
        if view.wraps != wraps { view.wraps = wraps; view.setNeedsLayout() }
    }

    /// Longer lines break here. One line is one picture, and forty of them are
    /// on the screen.
    private static let columns = 400.0

    private static func mono(_ style: Style) -> UIFont {
        UIFont.monospacedSystemFont(ofSize: UIFont.preferredFont(forTextStyle: .footnote).pointSize, weight: .regular)
    }

    private var attributed: NSAttributedString {
        switch style {
        case .words:
            let paragraph = NSMutableParagraphStyle()
            paragraph.lineSpacing = 5
            return NSAttributedString(string: source, attributes: [.font: UIFont.preferredFont(forTextStyle: .body),
                                                                   .foregroundColor: Tone.Role.ink.uiColor, .paragraphStyle: paragraph])
        case .output: return Syntax.rich(source, language: "plain", font: Self.mono(style), spacing: 3)
        case .code(let language): return Syntax.rich(source.replacingOccurrences(of: "\t", with: "    "), language: language, font: Self.mono(style), spacing: 4)
        }
    }

    final class ReaderView: UIScrollView {
        let text = QuotingTextView()
        var widest: CGFloat = 0
        var wraps = true
        /// What has to be in sight at first.
        var target: NSRange?

        init() {
            super.init(frame: .zero)
            showsHorizontalScrollIndicator = false
            isDirectionalLockEnabled = true
            alwaysBounceVertical = false
            text.isEditable = false
            text.backgroundColor = .clear
            text.tintColor = Tone.Role.tint.uiColor
            text.textContainerInset = UIEdgeInsets(top: 4, left: 0, bottom: 24, right: 0)
            text.textContainer.lineFragmentPadding = 0
            text.accessibilityIdentifier = "readerText"
            addSubview(text)
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func layoutSubviews() {
            super.layoutSubviews()
            let size = CGSize(width: wraps ? bounds.width : max(bounds.width, widest), height: bounds.height)
            if text.frame.size != size { text.frame = CGRect(origin: .zero, size: size) }
            if contentSize != size { contentSize = size }
            guard let range = target, size.width > 0, size.height > 0 else { return }
            target = nil
            text.layoutIfNeeded()
            guard range.length > 0 else { return text.scrollRangeToVisible(range) }
            // Its height is only a guess where nobody has been yet. Down to the words it has to be right.
            if let manager = text.textLayoutManager, let end = manager.location(manager.documentRange.location, offsetBy: range.upperBound),
               let before = NSTextRange(location: manager.documentRange.location, end: end) { manager.ensureLayout(for: before) }
            guard let start = text.position(from: text.beginningOfDocument, offset: range.location), let end = text.position(from: start, offset: range.length),
                  let words = text.textRange(from: start, to: end) else { return }
            // With some lines above it, and also when it is far to the right.
            let place = text.firstRect(for: words)
            guard !place.isNull, !place.isInfinite else { return }
            text.contentOffset.y = max(0, min(text.contentSize.height - text.bounds.height, place.minY - size.height * 0.3))
            contentOffset.x = place.maxX < bounds.width - 20 ? 0 : max(0, min(size.width - bounds.width, place.minX - bounds.width * 0.3))
        }
    }

    final class QuotingTextView: UITextView {
        var quote: ((String) -> Void)?

        override func editMenu(for textRange: UITextRange, suggestedActions: [UIMenuElement]) -> UIMenu? {
            guard let words = text(in: textRange), !words.isEmpty, let quote else { return super.editMenu(for: textRange, suggestedActions: suggestedActions) }
            return UIMenu(children: [UIAction(title: "引用") { _ in quote(words) }] + suggestedActions)
        }
    }
}

/// A long diff. Only the lines on the screen exist, and all of them move
/// sideways together, or break.
struct DiffPage: View {
    let diff: DiffRows
    let wraps: Bool
    @State private var width: CGFloat = 0
    @ScaledMetric(relativeTo: .footnote) private var column: CGFloat = 7.85

    var body: some View {
        let needed = wraps ? width : DiffLine.width(diff, column: column, least: width), gutter = DiffLine.gutter(diff, column: column)
        ScrollView([.horizontal, .vertical]) {
            LazyVStack(alignment: .leading, spacing: 0) {
                ForEach(wraps ? diff.pieces : diff.rows) { DiffLine(row: $0, wraps: wraps, gutter: gutter).equatable() }
            }
            .frame(width: needed, alignment: .leading)
            .padding(.bottom, Space.xxl)
        }
        .defaultScrollAnchor(.topLeading)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
        // A scroll view draws into the safe area, and there stands the clock of the Duo.
        .clipped()
        .padding(.horizontal, -Margin.text)
        .accessibilityIdentifier("diffPage")
    }
}

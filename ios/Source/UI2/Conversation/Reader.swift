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

        /// Under which name the phone remembers whether lines break. nil: they always do.
        var name: String? {
            switch self {
            case .words: return nil
            case .output: return "output"
            case .code: return "code"
            case .table: return "table"
            case .diff: return "diff"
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
}

/// All of it, with room: selectable, sideways when a line is long, one tap to copy.
struct ReaderPanel: View {
    let reading: Reading
    /// Puts selected words into the composer.
    let quote: (String) -> Void
    @State private var wraps: Bool

    init(reading: Reading, quote: @escaping (String) -> Void) {
        self.reading = reading
        self.quote = quote
        _wraps = State(initialValue: reading.kind.wraps)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: Space.s) {
                Text(facts).role(.note).foregroundStyle(Tone.dim).monospacedDigit().lines(2)
                Spacer(minLength: 0)
                if reading.kind.name != nil {
                    Button { wraps.toggle(); reading.kind.wraps = wraps } label: {
                        Text(wraps ? "不换行" : "换行").role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch)
                    }
                    .buttonStyle(.fade).accessibilityIdentifier("readerWrap")
                }
                CopyKey(text: source, label: "全部复制")
            }
            .padding(.trailing, -10)
            content.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder private var content: some View {
        switch reading.kind {
        case .words(let text): TextReader(source: text, style: .words, wraps: true, quote: quote)
        case .output(let text): TextReader(source: text, style: .output, wraps: wraps, quote: quote)
        case .code(let text, let language): TextReader(source: text, style: .code(language), wraps: wraps, quote: quote)
        case .table(let text): TextReader(source: text, style: .code(nil), wraps: wraps, quote: quote)
        case .diff(let diff): DiffPage(diff: diff, wraps: wraps)
        }
    }

    private var source: String {
        switch reading.kind {
        case .words(let text), .output(let text), .code(let text, _), .table(let text): return text
        case .diff(let diff): return diff.source
        }
    }

    private var facts: String {
        let part = reading.isPart ? "，太长，这里只有一部分" : ""
        switch reading.kind {
        case .words: return "长按选择，可以复制或引用"
        case .output(let text), .code(let text, _), .table(let text):
            return "\(text.utf8.reduce(1) { $0 + ($1 == 10 ? 1 : 0) }) 行" + part
        case .diff(let diff): return "新增 \(diff.added) 行，删除 \(diff.deleted) 行" + part
        }
    }
}

/// A text view, because only that can select words, and because it lays out a
/// quarter of a megabyte without a pause.
private struct TextReader: UIViewRepresentable {
    enum Style: Equatable { case words, output, code(String?) }
    let source: String
    let style: Style
    let wraps: Bool
    let quote: (String) -> Void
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
        view.text.attributedText = Self.linked(attributed)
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
private struct DiffPage: View {
    let diff: DiffRows
    let wraps: Bool
    @State private var width: CGFloat = 0
    @ScaledMetric(relativeTo: .footnote) private var column: CGFloat = 7.85

    var body: some View {
        let needed = wraps ? width : DiffLine.width(diff, column: column, least: width)
        ScrollView([.horizontal, .vertical]) {
            LazyVStack(alignment: .leading, spacing: 0) {
                ForEach(wraps ? diff.pieces : diff.rows) { DiffLine(row: $0, wraps: wraps).equatable() }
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

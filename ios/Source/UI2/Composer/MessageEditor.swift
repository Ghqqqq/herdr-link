import SwiftUI
import UIKit

/// Focus, selection and marked text belong to UIKit. One text view lives as
/// long as its screen, so a fold never interrupts Pinyin input.
@MainActor @Observable final class EditorFocus {
    @ObservationIgnored weak var editor: UITextView?
    fileprivate(set) var isActive = false
    /// Pinyin that is not chosen yet. Nothing may be sent then.
    fileprivate(set) var isMarked = false
    /// There is more text than the editor shows.
    fileprivate(set) var overflows = false
    /// The commands stand above it.
    var listsCommands = false
    /// It has the whole column.
    var isTall = false

    func dismiss() { editor?.resignFirstResponder() }

    /// Takes the letters of unfinished Pinyin as they are, before the app writes
    /// into the draft. The editor ignores the app while something is marked.
    func commit() {
        guard let editor, editor.markedTextRange != nil else { return }
        editor.unmarkText()
        editor.delegate?.textViewDidChange?(editor)
    }

    func focus() {
        guard let editor, editor.window != nil, !editor.isFirstResponder, editor.becomeFirstResponder() else { return }
        guard editor.markedTextRange == nil else { return }
        editor.selectedRange = NSRange(location: editor.textStorage.length, length: 0)
    }
}

/// The editor and the app can both change a draft. While Pinyin is open the
/// editor cannot take what the app wrote, so its next change is put into the
/// text of the app instead of replacing it. Nothing is lost either way. Pure, tested.
enum DraftJoin {
    /// `stored`: what the app has. `seen`: what the editor had when both were
    /// last the same. `now`: what the editor has.
    static func merge(stored: String, seen: String, now: String) -> String {
        if stored == seen || stored == now { return now }
        if now == seen { return stored }
        if seen.isEmpty { return stored.isEmpty ? now : stored + "\n" + now }
        // Returned text stands in front, quotes stand behind.
        if stored.hasSuffix(seen) { return stored.dropLast(seen.count) + now }
        if stored.hasPrefix(seen) { return now + stored.dropFirst(seen.count) }
        if let place = stored.range(of: "\n" + seen + "\n") { return stored.replacingCharacters(in: place, with: "\n" + now + "\n") }
        // The draft was sent in the meantime. Only the new letters stay.
        if now.hasPrefix(seen) { return stored + now.dropFirst(seen.count) }
        return stored.isEmpty ? now : stored + "\n" + now
    }
}

/// What may be pasted. The Mac takes no control characters, and a tab in copied
/// code is not a reason to refuse it. Pure, tested.
enum PastedText {
    static func clean(_ text: String) -> String {
        guard text.unicodeScalars.contains(where: { $0.properties.generalCategory == .control && $0 != "\n" || $0 == "\u{2028}" || $0 == "\u{2029}" }) else { return text }
        var result = String.UnicodeScalarView()
        let source = text.replacingOccurrences(of: "\r\n", with: "\n")
        for scalar in source.unicodeScalars {
            switch scalar {
            case "\r", "\u{2028}", "\u{2029}": result.append("\n")
            case "\t": result.append(contentsOf: "    ".unicodeScalars)
            case "\n": result.append(scalar)
            default: if scalar.properties.generalCategory != .control { result.append(scalar) }
            }
        }
        return String(result)
    }
}

extension EditorFocus {
    /// For a panel that is just being built: takes the focus as soon as the
    /// editor stands in its window, so the keyboard rises together with it.
    func focusWhenReady() {
        guard let editor else { return }
        if editor.window != nil { focus() } else { (editor as? MessageEditor.EditorView)?.arrived = { [weak self] in self?.focus() } }
    }
}

/// Text view that grows from one to `maxLines` lines and then scrolls.
struct MessageEditor: UIViewRepresentable {
    @Binding var text: String
    let focus: EditorFocus
    var placeholder: String
    var maxLines = 5
    var id = "draft"
    /// A fixed height, for a draft that has the whole column.
    var height: CGFloat?
    /// Return on a hardware keyboard. Shift and Return begins a new line.
    var onReturn: (() -> Void)?
    /// True while Pinyin is open. Text that comes back waits until it is false.
    var composing: ((Bool) -> Void)?
    /// Somebody pastes a picture. Nil: only words are taken.
    var onPicture: (() -> Void)?

    func makeCoordinator() -> Coordinator { Coordinator(text: $text, focus: focus) }

    func makeUIView(context: Context) -> EditorView {
        let view = EditorView()
        view.accessibilityIdentifier = id
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.textColor = Tone.Role.ink.uiColor
        view.tintColor = Tone.Role.tint.uiColor
        view.backgroundColor = .clear
        view.textContainerInset = UIEdgeInsets(top: 13, left: 0, bottom: 13, right: 0)
        view.textContainer.lineFragmentPadding = 0
        view.showsVerticalScrollIndicator = false
        // Commands and names must arrive exactly as they were typed.
        view.autocorrectionType = .no
        view.spellCheckingType = .no
        view.autocapitalizationType = .none
        view.smartQuotesType = .no
        view.smartDashesType = .no
        view.smartInsertDeleteType = .no
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.text = text
        context.coordinator.seen = text
        context.coordinator.composing = composing
        view.delegate = context.coordinator
        view.onReturn = onReturn
        view.onPicture = onPicture
        view.laidOut = { [weak focus] overflows in
            guard let focus, focus.overflows != overflows else { return }
            focus.overflows = overflows
        }
        focus.editor = view
        return view
    }

    func updateUIView(_ view: EditorView, context: Context) {
        context.coordinator.text = $text
        context.coordinator.composing = composing
        view.onReturn = onReturn
        view.onPicture = onPicture
        if view.placeholder.text != placeholder { view.placeholder.text = placeholder }
        view.accessibilityLabel = placeholder
        // Never touch text while Pinyin is being composed, and never write back
        // a value that is already there.
        if view.markedTextRange == nil {
            if view.text != text {
                view.text = text
                view.selectedRange = NSRange(location: view.textStorage.length, length: 0)
            }
            context.coordinator.seen = text
        }
        view.refreshPlaceholder()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView view: EditorView, context: Context) -> CGSize? {
        guard let width = proposal.width, width > 0, width.isFinite else { return nil }
        return CGSize(width: width, height: height ?? view.height(for: width, maxLines: maxLines))
    }

    static func dismantleUIView(_ view: EditorView, coordinator: Coordinator) {
        coordinator.finish(view)
        view.delegate = nil
        if coordinator.focus.editor === view { coordinator.focus.editor = nil }
    }

    final class EditorView: UITextView {
        let placeholder = UILabel()
        var onReturn: (() -> Void)?
        var onPicture: (() -> Void)?
        var laidOut: ((Bool) -> Void)?
        var arrived: (() -> Void)?

        private struct Measure: Equatable {
            let width: CGFloat, lines: Int, font: UIFont?, inset: UIEdgeInsets, padding: CGFloat
        }
        private var measured: (Measure, CGFloat)?

        @objc private func edited(_ note: Notification) { measured = nil }

        func height(for width: CGFloat, maxLines: Int) -> CGFloat {
            let key = Measure(width: width, lines: maxLines, font: font, inset: textContainerInset, padding: textContainer.lineFragmentPadding)
            if let measured, measured.0 == key { return measured.1 }
            let line = font?.lineHeight ?? 20, inset = textContainerInset.top + textContainerInset.bottom
            let limit = line * CGFloat(maxLines) + inset
            // A few hard breaks already fill the editor. No need to lay out the rest of a paste.
            let full = textStorage.length > 512 && textStorage.string.utf8.prefix(4096).lazy.filter { $0 == 10 }.prefix(maxLines).count == maxLines
            let wanted = full ? limit : sizeThatFits(CGSize(width: width, height: .greatestFiniteMagnitude)).height
            let height = min(max(wanted, line + inset), limit).rounded(.up)
            measured = (key, height)
            return height
        }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard window != nil, let arrived else { return }
            self.arrived = nil
            arrived()
        }

        init() {
            super.init(frame: .zero, textContainer: nil)
            // Includes programmatic edits, undo and changes to marked text.
            NotificationCenter.default.addObserver(self, selector: #selector(edited(_:)), name: NSTextStorage.didProcessEditingNotification, object: textStorage)
            placeholder.font = .preferredFont(forTextStyle: .body)
            placeholder.adjustsFontForContentSizeCategory = true
            placeholder.textColor = Tone.Role.hint.uiColor
            placeholder.isAccessibilityElement = false
            placeholder.isUserInteractionEnabled = false
            addSubview(placeholder)
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        func refreshPlaceholder() {
            let hidden = !(text ?? "").isEmpty || markedTextRange != nil
            if placeholder.isHidden != hidden { placeholder.isHidden = hidden }
        }

        override func layoutSubviews() {
            super.layoutSubviews()
            let height = placeholder.font.lineHeight
            placeholder.frame = CGRect(x: textContainerInset.left, y: textContainerInset.top, width: bounds.width, height: height)
            let overflows = contentSize.height > bounds.height + 2 && bounds.height > height * 3
            DispatchQueue.main.async { [weak self] in self?.laidOut?(overflows) }
        }

        // Only a hardware keyboard presses keys. The return key on the screen
        // goes another way and begins a new line.
        override func pressesBegan(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
            if let key = presses.first?.key, pressed(key.keyCode, key.modifierFlags) { return }
            super.pressesBegan(presses, with: event)
        }

        /// True when the key was used up.
        func pressed(_ code: UIKeyboardHIDUsage, _ flags: UIKeyModifierFlags) -> Bool {
            // While Pinyin is open, Return chooses its letters.
            guard let onReturn, markedTextRange == nil else { return false }
            switch code {
            case .keyboardReturnOrEnter, .keypadEnter:
                if flags.isDisjoint(with: [.shift, .alternate]) { onReturn() } else { insertText("\n") }
                return true
            case .keyboardEscape: return resignFirstResponder()
            default: return false
            }
        }

        // UIKit validates the menu as the keyboard opens. Only the paste itself may ask another device.
        override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
            if action == #selector(paste(_:)) { return isEditable }
            return super.canPerformAction(action, withSender: sender)
        }

        override func paste(_ sender: Any?) {
            if let onPicture, UIPasteboard.general.hasImages { return onPicture() }
            guard let text = UIPasteboard.general.string else { super.paste(sender); return }
            let clean = PastedText.clean(text)
            if clean == text { super.paste(sender) } else { insertText(clean) }
        }
    }

    @MainActor final class Coordinator: NSObject, UITextViewDelegate {
        var text: Binding<String>
        let focus: EditorFocus
        var composing: ((Bool) -> Void)?
        /// Text of the editor when it last agreed with the app.
        var seen = ""
        init(text: Binding<String>, focus: EditorFocus) { self.text = text; self.focus = focus }

        func textViewDidBeginEditing(_ view: UITextView) { focus.isActive = true }
        func textViewDidEndEditing(_ view: UITextView) {
            focus.isActive = false
            finish(view)
        }
        func textViewDidChange(_ view: UITextView) { follow(view) }
        func textViewDidChangeSelection(_ view: UITextView) { follow(view) }

        /// The words first, then the state. Text that waited for the end of
        /// Pinyin joins a draft that is complete.
        private func follow(_ view: UITextView) {
            sync(view)
            mark(view.markedTextRange != nil)
            (view as? EditorView)?.refreshPlaceholder()
        }

        private func sync(_ view: UITextView) {
            let now = view.text ?? ""
            guard now != seen else { return }
            let stored = text.wrappedValue, next = DraftJoin.merge(stored: stored, seen: seen, now: now)
            seen = now
            if next != stored { text.wrappedValue = next }
        }

        private func mark(_ isMarked: Bool) {
            guard isMarked != focus.isMarked else { return }
            focus.isMarked = isMarked
            composing?(isMarked)
        }

        func finish(_ view: UITextView) {
            sync(view)
            mark(false)
        }
    }
}

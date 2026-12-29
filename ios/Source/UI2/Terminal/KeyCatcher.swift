import SwiftUI
import UIKit

/// State of the keyboard that writes into the terminal.
@MainActor @Observable final class TerminalKeyboard {
    @ObservationIgnored weak var view: UIView?
    fileprivate(set) var isActive = false
    /// Ctrl was tapped and waits for a letter.
    var holdsControl = false

    func toggle() { isActive ? dismiss() : show() }
    func show() { view?.becomeFirstResponder() }
    func dismiss() { view?.resignFirstResponder() }
}

/// Invisible input at the cursor of the terminal. It keeps no text: characters
/// go out at once, however fast they come. Only Pinyin is held until it is
/// chosen, and is shown in the terminal meanwhile.
@MainActor final class CatcherView: UIView, UITextInput {
    weak var keyboard: TerminalKeyboard?
    var typed: ((String) -> Void)?
    var pressed: ((ControlKey) -> Void)?
    var pasted: ((String) -> Void)?
    /// Text that is still being composed.
    var composing: ((String) -> Void)?
    /// False while nothing can be written to the Mac. Then no letter is taken,
    /// not even one that is still becoming Chinese.
    var accepts: (() -> Bool)?
    var activeChanged: (() -> Void)?
    /// ⌘C belongs to a selection in the terminal, ⌘+ and ⌘- to its size.
    var copies: (() -> Bool)?
    var resizes: ((Int) -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear
        isAccessibilityElement = false
        accessibilityIdentifier = "terminalInput"
    }
    required init?(coder: NSCoder) { fatalError("No storyboard") }

    /// The actions hold the session, and the session holds this view.
    func close() {
        release()
        accepts = nil; typed = nil; pressed = nil; pasted = nil; composing = nil; activeChanged = nil; copies = nil; resizes = nil
    }

    // Touches belong to the terminal.
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? { nil }
    /// False while the terminal is not on the screen. Then nothing may type here.
    var isWelcome = false { didSet { if !isWelcome { release(); if isFirstResponder { _ = resignFirstResponder() } } } }
    override var canBecomeFirstResponder: Bool { isWelcome }

    override func becomeFirstResponder() -> Bool {
        let result = super.becomeFirstResponder()
        keyboard?.isActive = isFirstResponder
        activeChanged?()
        return result
    }

    override func resignFirstResponder() -> Bool {
        // Letters that were not turned into characters are lost, not sent.
        if !marked.isEmpty { inputDelegate?.textWillChange(self); mark(""); inputDelegate?.textDidChange(self) }
        release()
        let result = super.resignFirstResponder()
        keyboard?.isActive = isFirstResponder
        activeChanged?()
        return result
    }

    // MARK: Characters

    // The delete key must repeat although there is never any text.
    var hasText: Bool { true }

    func insertText(_ text: String) {
        mark("")
        if control(text) { return }
        switch text {
        // The last one is Enter on a number pad.
        case "\n", "\r", "\u{3}": pressed?(.enter)
        case "\t": pressed?(.tab)
        default:
            // Dictation may bring line breaks along.
            if text.contains("\n") { pasted?(text) } else if !text.isEmpty { typed?(text) }
        }
    }

    func deleteBackward() {
        if marked.isEmpty { pressed?(.backspace) } else { mark(String(marked.dropLast())) }
    }

    private func control(_ text: String) -> Bool {
        guard keyboard?.holdsControl == true else { return false }
        keyboard?.holdsControl = false
        guard let letter = text.first, text.count == 1, let key = ControlKey(control: letter) else { return false }
        pressed?(key)
        return true
    }

    // MARK: Composing

    private var marked = ""
    private var cursor = 0

    private func mark(_ text: String) {
        guard text != marked else { return }
        marked = text
        cursor = min(cursor, marked.utf16.count)
        composing?(marked)
    }

    func setMarkedText(_ markedText: String?, selectedRange: NSRange) {
        let text = markedText ?? ""
        // With a Pinyin keyboard the letter for Ctrl arrives as text to compose.
        if keyboard?.holdsControl == true, control(text) {
            inputDelegate?.textWillChange(self)
            mark("")
            inputDelegate?.textDidChange(self)
            return
        }
        guard text.isEmpty || accepts?() != false else {
            inputDelegate?.textWillChange(self)
            mark("")
            inputDelegate?.textDidChange(self)
            return
        }
        mark(text)
        cursor = min(text.utf16.count, max(0, selectedRange.location))
    }

    func unmarkText() {
        guard !marked.isEmpty else { return }
        let text = marked
        mark("")
        typed?(text)
    }

    // MARK: Space bar as a trackpad

    private var glide = CGPoint.zero

    func beginFloatingCursor(at point: CGPoint) { glide = point }
    func endFloatingCursor() {}
    func updateFloatingCursor(at point: CGPoint) {
        let step: CGFloat = 9
        while point.x - glide.x > step { glide.x += step; pressed?(.right) }
        while glide.x - point.x > step { glide.x -= step; pressed?(.left) }
    }

    // MARK: Hardware keyboard

    // Key commands do not arrive reliably at a view that is no text view, so the
    // presses themselves are read. They do not repeat on their own.
    private var held: (code: UIKeyboardHIDUsage, work: Task<Void, Never>)?

    override func pressesBegan(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        var others = Set<UIPress>()
        for press in presses {
            guard let key = press.key, let (meaning, action) = action(for: key) else { others.insert(press); continue }
            action()
            release()
            guard meaning.repeats else { continue }
            held = (key.keyCode, Task {
                try? await Task.sleep(for: .milliseconds(420))
                // The end of a press can get lost behind a menu or in another window.
                var left = 400
                while !Task.isCancelled, left > 0, self.isInFront {
                    left -= 1
                    action()
                    try? await Task.sleep(for: .milliseconds(45))
                }
            })
        }
        if !others.isEmpty { super.pressesBegan(others, with: event) }
    }

    /// Nothing lies over the terminal, neither a menu nor another app.
    private var isInFront: Bool {
        guard isFirstResponder, let window, window.isKeyWindow, UIApplication.shared.applicationState == .active else { return false }
        return window.rootViewController?.presentedViewController == nil
    }

    override func pressesEnded(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        if let held, presses.contains(where: { $0.key?.keyCode == held.code }) { release() }
        super.pressesEnded(presses, with: event)
    }

    override func pressesCancelled(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
        release()
        super.pressesCancelled(presses, with: event)
    }

    func release() { held?.work.cancel(); held = nil }

    /// Nil for keys that the system has to handle, for example letters that become Pinyin.
    private func action(for key: UIKey) -> (Meaning, () -> Void)? {
        guard marked.isEmpty else { return nil }
        let language = textInputMode?.primaryLanguage ?? ""
        return Self.meaning(code: key.keyCode, characters: key.characters, plain: key.charactersIgnoringModifiers, flags: key.modifierFlags,
                            composes: ["zh", "ja", "ko"].contains { language.hasPrefix($0) }).map { meaning in
            (meaning, { [weak self] in
                switch meaning {
                case .key(let key): self?.pressed?(key)
                case .text(let text): self?.insertText(text)
                case .size(let step): self?.resizes?(step)
                case .copy: _ = self?.copies?()
                }
            })
        }
    }

    enum Meaning: Equatable {
        case key(ControlKey), text(String), size(Int), copy

        /// Movement and deletion. A Return never repeats, whichever keys make it.
        var repeats: Bool {
            guard case .key(let key) = self else { return false }
            return [ControlKey.up, .down, .left, .right, .pageup, .pagedown, .backspace].contains(key)
        }
    }

    private static let named: [UIKeyboardHIDUsage: ControlKey] = [
        .keyboardUpArrow: .up, .keyboardDownArrow: .down, .keyboardLeftArrow: .left, .keyboardRightArrow: .right, .keyboardEscape: .esc,
        .keyboardReturnOrEnter: .enter, .keypadEnter: .enter, .keyboardDeleteOrBackspace: .backspace, .keyboardDeleteForward: .delete,
        .keyboardHome: .home, .keyboardEnd: .end, .keyboardPageUp: .pageup, .keyboardPageDown: .pagedown
    ]

    /// What a key of a hardware keyboard means in a terminal. Pure, tested.
    static func meaning(code: UIKeyboardHIDUsage, characters: String, plain: String, flags: UIKeyModifierFlags, composes: Bool) -> Meaning? {
        if flags.contains(.command) {
            switch plain {
            case "+", "=": return .size(1)
            case "-": return .size(-1)
            case "c": return .copy
            default: return nil
            }
        }
        if code == .keyboardTab { return .key(flags.contains(.shift) ? .backtab : .tab) }
        if let key = named[code] {
            if key == .enter, flags.contains(.shift) || flags.contains(.alternate) { return .key(.newline) }
            if [.up, .down, .left, .right].contains(key) {
                let modifiers = [(UIKeyModifierFlags.shift, "shift"), (.alternate, "alt"), (.control, "ctrl")]
                    .compactMap { flags.contains($0.0) ? $0.1 : nil }
                if !modifiers.isEmpty { return .key(ControlKey(rawValue: (modifiers + [key.rawValue]).joined(separator: "-"))) }
            }
            return .key(key)
        }
        if flags.contains(.control) { return plain.count == 1 ? plain.first.flatMap { ControlKey(control: $0) }.map { .key($0) } : nil }
        guard !composes, let first = characters.unicodeScalars.first, first.value >= 32, first.value != 127, !characters.hasPrefix("UIKeyInput") else { return nil }
        return .text(characters)
    }

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if action == #selector(paste(_:)) { return UIPasteboard.general.hasStrings }
        if action == #selector(copy(_:)) { return copies != nil }
        return super.canPerformAction(action, withSender: sender)
    }

    override func paste(_ sender: Any?) { if let text = UIPasteboard.general.string { pasted?(text) } }
    override func copy(_ sender: Any?) { _ = copies?() }

    // MARK: Traits

    var autocorrectionType: UITextAutocorrectionType = .no
    var spellCheckingType: UITextSpellCheckingType = .no
    var autocapitalizationType: UITextAutocapitalizationType = .none
    var smartQuotesType: UITextSmartQuotesType = .no
    var smartDashesType: UITextSmartDashesType = .no
    var smartInsertDeleteType: UITextSmartInsertDeleteType = .no
    var inlinePredictionType: UITextInlinePredictionType = .no
    var keyboardAppearance: UIKeyboardAppearance = .dark
    var keyboardType: UIKeyboardType = .default

    // MARK: What the system asks about the text, which is only the marked part

    private final class Position: UITextPosition {
        let offset: Int
        init(_ offset: Int) { self.offset = offset }
    }

    private final class Span: UITextRange {
        let from: Int, to: Int
        init(_ from: Int, _ to: Int) { self.from = min(from, to); self.to = max(from, to) }
        override var start: UITextPosition { Position(from) }
        override var end: UITextPosition { Position(to) }
        override var isEmpty: Bool { from == to }
    }

    weak var inputDelegate: UITextInputDelegate?
    lazy var tokenizer: UITextInputTokenizer = UITextInputStringTokenizer(textInput: self)
    var markedTextStyle: [NSAttributedString.Key: Any]?
    var markedTextRange: UITextRange? { marked.isEmpty ? nil : Span(0, marked.utf16.count) }
    var selectedTextRange: UITextRange? {
        get { Span(cursor, cursor) }
        set { if let span = newValue as? Span { cursor = min(marked.utf16.count, max(0, span.to)) } }
    }
    var beginningOfDocument: UITextPosition { Position(0) }
    var endOfDocument: UITextPosition { Position(marked.utf16.count) }

    private func offset(_ position: UITextPosition) -> Int { min(marked.utf16.count, max(0, (position as? Position)?.offset ?? 0)) }

    func text(in range: UITextRange) -> String? {
        let units = Array(marked.utf16)
        return String(decoding: units[offset(range.start)..<max(offset(range.start), offset(range.end))], as: UTF16.self)
    }

    func replace(_ range: UITextRange, withText text: String) { insertText(text) }
    func textRange(from start: UITextPosition, to end: UITextPosition) -> UITextRange? { Span(offset(start), offset(end)) }
    func position(from position: UITextPosition, offset step: Int) -> UITextPosition? {
        let next = offset(position) + step
        return (0...marked.utf16.count).contains(next) ? Position(next) : nil
    }
    func position(from position: UITextPosition, in direction: UITextLayoutDirection, offset step: Int) -> UITextPosition? {
        self.position(from: position, offset: direction == .left || direction == .up ? -step : step)
    }
    func compare(_ position: UITextPosition, to other: UITextPosition) -> ComparisonResult {
        let a = offset(position), b = offset(other)
        return a < b ? .orderedAscending : a > b ? .orderedDescending : .orderedSame
    }
    func offset(from start: UITextPosition, to end: UITextPosition) -> Int { offset(end) - offset(start) }
    func position(within range: UITextRange, farthestIn direction: UITextLayoutDirection) -> UITextPosition? { direction == .left || direction == .up ? range.start : range.end }
    func characterRange(byExtending position: UITextPosition, in direction: UITextLayoutDirection) -> UITextRange? { nil }
    func baseWritingDirection(for position: UITextPosition, in direction: UITextStorageDirection) -> NSWritingDirection { .leftToRight }
    func setBaseWritingDirection(_ direction: NSWritingDirection, for range: UITextRange) {}
    // The candidate window of a hardware keyboard stands at the cursor.
    func firstRect(for range: UITextRange) -> CGRect { bounds }
    func caretRect(for position: UITextPosition) -> CGRect { CGRect(x: 0, y: 0, width: 2, height: bounds.height) }
    func selectionRects(for range: UITextRange) -> [UITextSelectionRect] { [] }
    func closestPosition(to point: CGPoint) -> UITextPosition? { endOfDocument }
    func closestPosition(to point: CGPoint, within range: UITextRange) -> UITextPosition? { range.end }
    func characterRange(at point: CGPoint) -> UITextRange? { nil }
}

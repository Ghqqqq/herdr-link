import SwiftUI

/// Keys that a phone keyboard does not have. Six are always there. A tap on the
/// joystick or on Ctrl opens a second row above them.
struct KeyBar: View {
    enum Extra: Equatable { case arrows, control }

    let keyboard: TerminalKeyboard
    let agent: AgentKind
    let ready: Bool
    let canEdit: () -> Bool
    let press: (ControlKey) -> Void
    let type: (String) -> Void
    /// Capture the place of a paste before asking for its text.
    let beginPaste: () -> (String) -> Void
    let drawer: TerminalDrawer
    /// Nil: as it suits the place. Over a conversation most of it is lists.
    @State private var showsArrows: Bool?
    @ScaledMetric(relativeTo: .subheadline) private var large: CGFloat = 15
    @ScaledMetric(relativeTo: .caption2) private var small: CGFloat = 11
    @Environment(Pane.self) private var pane

    nonisolated static let key: CGFloat = 46
    nonisolated private static let gap: CGFloat = 6
    /// Height without the second row and without the keyboard.
    nonisolated static func rest(hasRail: Bool) -> CGFloat { Space.s + key + (hasRail ? 2 : Space.s) }
    nonisolated static func typing(extra: Bool) -> CGFloat { rest(hasRail: false) + (extra ? key + gap : 0) }

    private var extra: Extra? { keyboard.holdsControl ? .control : showsArrows ?? (pane.drawer > 0 && !keyboard.isActive) ? .arrows : nil }

    var body: some View {
        VStack(spacing: Self.gap) {
            if let extra {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 5) { if extra == .control { controls } else { arrows } }
                }
                .scrollClipDisabled()
                // More keys follow at the right.
                .mask { HStack(spacing: 0) { Rectangle(); LinearGradient(colors: [.black, .clear], startPoint: .leading, endPoint: .trailing).frame(width: 18) }.padding(.horizontal, -Space.s) }
                .disabled(!ready)
                .transition(.opacity)
            }
            KeyRow {
                TerminalKey(label: "Esc", id: "key-esc") { press(.esc) }
                TerminalKey(label: "Tab", id: "key-tab") { press(.tab) }
                TerminalKey(label: "Ctrl", id: "key-ctrl", lit: keyboard.holdsControl) { if canEdit() { Motion.strip.run { keyboard.holdsControl.toggle() } } }
                    .accessibilityHint("然后选一个字母")
                Joystick(expanded: extra == .arrows, step: { if ready { press(keyboard.holdsControl ? ControlKey(rawValue: "ctrl-\($0.rawValue)") : $0) } }) {
                    Motion.strip.run { showsArrows = extra != .arrows; keyboard.holdsControl = false }
                }
                TerminalKey(label: "回车", symbol: "return", id: "key-enter") { press(.enter) }
                TerminalKey(label: keyboard.isActive ? "收起键盘" : "键盘", symbol: keyboard.isActive ? "keyboard.chevron.compact.down" : "keyboard",
                            id: "terminalKeyboard", isLocal: true) { if canEdit() { keyboard.toggle() } }
            }
        }
        .environment(\.terminalReady, ready)
        // The automatic second row goes away as soon as a keyboard appears.
        .onChange(of: keyboard.holdsControl || showsArrows == true, initial: true) { _, extra in drawer.extra = extra }
        .padding(.horizontal, Space.s).padding(.top, Space.s)
        // On one line with the corner of the rail.
        .padding(.bottom, pane.rail == nil || pane.keyboard > 0 ? Space.s : 2)
    }

    @ViewBuilder private var arrows: some View {
        TerminalKey(label: "斜杠", text: "/", id: "key-slash") { type("/") }.frame(width: 54)
        ForEach([ControlKey.left, .up, .down, .right], id: \.self) { key in
            TerminalKey(label: key.label, symbol: "arrow.\(key.rawValue)", id: "key-\(key.rawValue)", repeats: true) { press(key) }.frame(width: 54)
        }
        TerminalKey(label: "Shift+Tab", text: "⇧Tab", id: "key-shift-tab") { press(.backtab) }.frame(width: 66)
        PasteKey(begin: { canEdit() ? beginPaste() : nil }).frame(width: 54, height: Self.key)
        if agent == .codex {
            TerminalKey(label: ControlKey.shiftLeft.label, text: "⇧←", id: "key-shift-left") { press(.shiftLeft) }.frame(width: 60)
            TerminalKey(label: ControlKey.shiftRight.label, text: "⇧→", id: "key-shift-right") { press(.shiftRight) }.frame(width: 60)
        }
        ForEach([(ControlKey.pageup, "上翻"), (.pagedown, "下翻"), (.home, "行首"), (.end, "行尾")], id: \.0) { key, text in
            TerminalKey(label: key.label, text: text, id: "key-\(key.rawValue)", repeats: key == .pageup || key == .pagedown) { press(key) }.frame(width: 60)
        }
    }

    @ViewBuilder private var controls: some View {
        ForEach(ControlHint.hints(for: agent), id: \.letter) { hint in
            Button {
                if let key = ControlKey(control: hint.letter) { press(key) }
                Motion.strip.run { keyboard.holdsControl = false }
            } label: {
                VStack(spacing: 0) {
                    Text("⌃" + hint.letter.uppercased()).font(.system(size: min(19, large), weight: .medium))
                    if let text = hint.text { Text(text).font(.system(size: min(15, small))).foregroundStyle(Tone.dim) }
                }
                .foregroundStyle(Tone.screenInk)
                .padding(.horizontal, 6).frame(minWidth: 54).frame(height: Self.key)
                .background(Tone.screenKey, in: RoundedRectangle.soft(12)).contentShape(Rectangle())
            }
            .buttonStyle(.fade)
            .accessibilityLabel("Ctrl+\(hint.letter.uppercased())" + (hint.text.map { "，\($0)" } ?? "")).accessibilityIdentifier("ctrl-\(hint.letter)")
        }
    }
}

/// The paste button of the system. With any other one iOS asks for permission every time.
private struct PasteKey: UIViewRepresentable {
    let begin: () -> ((String) -> Void)?

    final class Target: UIView {
        var begin: (() -> ((String) -> Void)?)?
        override func paste(itemProviders: [NSItemProvider]) {
            guard let provider = itemProviders.first(where: { $0.canLoadObject(ofClass: String.self) }), let paste = begin?() else { return }
            // Loading takes a moment. The terminal or its program may be another one by then.
            _ = provider.loadObject(ofClass: String.self) { text, _ in
                if let text { DispatchQueue.main.async { paste(text) } }
            }
        }
    }

    func makeUIView(context: Context) -> Target {
        let view = Target()
        view.pasteConfiguration = UIPasteConfiguration(forAccepting: String.self)
        let look = UIPasteControl.Configuration()
        look.displayMode = .iconOnly
        look.cornerStyle = .fixed
        look.cornerRadius = 12
        look.baseBackgroundColor = Tone.Role.screenKey.uiColor
        look.baseForegroundColor = Tone.Role.screenInk.uiColor
        let button = UIPasteControl(configuration: look)
        button.target = view
        button.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        button.accessibilityIdentifier = "key-paste"
        view.addSubview(button)
        return view
    }

    func updateUIView(_ view: Target, context: Context) { view.begin = begin }
}

/// What Ctrl with a letter does in the program of a session. Other letters come
/// from the keyboard.
struct ControlHint: Equatable {
    var letter: String
    var text: String?

    init(_ letter: String, _ text: String? = nil) { self.letter = letter; self.text = text }

    static func hints(for agent: AgentKind) -> [ControlHint] {
        switch agent {
        case .claude: return [.init("c", "中断"), .init("j", "换行"), .init("o", "详情"), .init("r", "搜历史"), .init("b", "放后台"), .init("t", "任务"), .init("u", "清除"), .init("d", "退出")]
        case .codex: return [.init("c", "中断"), .init("j", "换行"), .init("t", "全部记录"), .init("r"), .init("u", "清除"), .init("d", "退出")]
        case .shell: return [.init("c", "中断"), .init("d", "结束"), .init("z", "暂停"), .init("r", "搜历史"), .init("l", "清屏"), .init("u", "清除"), .init("w", "删一词"), .init("a", "行首"), .init("e", "行尾")]
        default: return [.init("c", "中断"), .init("j", "换行"), .init("o"), .init("r"), .init("u", "清除"), .init("d", "退出")]
        }
    }
}

private extension String {
    /// `ControlKey(control:)` takes one character.
    var only: Character? { count == 1 ? first : nil }
}

private extension ControlKey {
    init?(control letter: String) {
        guard let letter = letter.only else { return nil }
        self.init(control: letter)
    }
}

private struct ReadyKey: EnvironmentKey { static let defaultValue = true }
private extension EnvironmentValues {
    var terminalReady: Bool {
        get { self[ReadyKey.self] }
        set { self[ReadyKey.self] = newValue }
    }
}

/// Six keys, the joystick 1.7 times as wide as the others.
private struct KeyRow: Layout {
    private let weights: [CGFloat] = [1, 1, 1, 1.7, 1, 1]
    private let spacing: CGFloat = 5

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        CGSize(width: proposal.width ?? 340, height: KeyBar.key)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let unit = (bounds.width - spacing * CGFloat(weights.count - 1)) / weights.reduce(0, +)
        var x = bounds.minX
        for (view, weight) in zip(subviews, weights) {
            view.place(at: CGPoint(x: x, y: bounds.minY), proposal: .init(width: unit * weight, height: bounds.height))
            x += unit * weight + spacing
        }
    }
}

private struct TerminalKey: View {
    let label: String
    var text: String?
    var symbol: String?
    let id: String
    var lit = false
    /// Only movement repeats. A held Return must never confirm twice.
    var repeats = false
    /// Works without a connection.
    var isLocal = false
    let action: () -> Void
    @ScaledMetric(relativeTo: .subheadline) private var large: CGFloat = 15
    @Environment(\.terminalReady) private var ready
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        Button(action: action) {
            Group {
                // The keys keep their height, so the letters only grow as far as they fit.
                if let symbol { Image(systemName: symbol).font(.system(size: min(22, large + 2), weight: .medium)) }
                else { Text(text ?? label).font(.system(size: min(20, large), weight: .medium)).minimumScaleFactor(0.7).lineLimit(1) }
            }
            .foregroundStyle(lit ? Tone.screen : Tone.screenInk)
            .frame(maxWidth: .infinity).frame(height: KeyBar.key)
            .background(lit ? Tone.tint : Tone.screenKey, in: RoundedRectangle.soft(12))
            .overlay { if contrast == .increased { RoundedRectangle.soft(12).strokeBorder(Tone.screenInk.opacity(0.5)) } }
            .contentShape(Rectangle())
        }
        .buttonStyle(.fade).buttonRepeatBehavior(repeats ? .enabled : .disabled)
        .disabled(!ready && !isLocal).opacity(ready || isLocal ? 1 : 0.5)
        .accessibilityLabel(label).accessibilityIdentifier(id)
        .accessibilityAddTraits(lit ? .isSelected : [])
    }
}

/// Speed of the joystick by distance. Pure, tested.
enum JoystickRule {
    static let dead: CGFloat = 10

    static func direction(_ offset: CGSize) -> ControlKey? {
        guard hypot(offset.width, offset.height) > dead else { return nil }
        return abs(offset.width) > abs(offset.height) ? (offset.width > 0 ? .right : .left) : (offset.height > 0 ? .down : .up)
    }

    static func interval(_ offset: CGSize) -> Duration {
        switch hypot(offset.width, offset.height) {
        case ..<24: return .milliseconds(300)
        case ..<44: return .milliseconds(130)
        default: return .milliseconds(55)
        }
    }
}

/// Drag to move, further is faster. A tap shows four arrow keys instead.
private struct Joystick: View {
    let expanded: Bool
    let step: (ControlKey) -> Void
    let toggle: () -> Void
    @State private var offset = CGSize.zero
    @State private var moved = false
    @State private var run: Task<Void, Never>?
    @State private var direction: ControlKey?
    @GestureState private var isHeld = false

    var body: some View {
        let knob = min(1, 9 / max(1, hypot(offset.width, offset.height)))
        ZStack {
            // Lights up under the finger. What a tap opens takes a moment to grow.
            RoundedRectangle.soft(12).fill(Color(uiColor: UIColor(rgb: isHeld || expanded || direction != nil ? 0x5D6196 : 0x3E4166)))
                .transaction { $0.animation = nil }
            ForEach([ControlKey.left, .up, .down, .right], id: \.self) { key in
                Image(systemName: "arrowtriangle.\(key.rawValue).fill").font(.system(size: 6)).foregroundStyle(Tone.screenInk)
                    .opacity(direction == nil ? 0.5 : direction == key ? 1 : 0.2)
                    .offset(x: key == .left ? -26 : key == .right ? 26 : 0, y: key == .up ? -17 : key == .down ? 17 : 0)
            }
            Circle().fill(Tone.screenInk).frame(width: 20, height: 20).offset(x: offset.width * knob, y: offset.height * knob)
        }
        .frame(height: KeyBar.key)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 0).updating($isHeld) { _, held, _ in held = true }
            .onChanged { changed($0.translation) }.onEnded { _ in ended() })
        // A gesture that the system takes away never ends. The keys must stop anyway.
        .onChange(of: isHeld) { _, held in if !held, run != nil { cancelled() } }
        .accessibilityElement()
        .accessibilityLabel("方向键")
        .accessibilityHint(expanded ? "按住拖动，或轻点收起更多按键" : "按住拖动，或轻点展开更多按键")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { toggle() }
        .accessibilityIdentifier("joystick")
        .onDisappear { run?.cancel() }
    }

    private func changed(_ value: CGSize) {
        offset = value
        let next = JoystickRule.direction(value)
        guard next != direction else { return }
        direction = next
        run?.cancel()
        guard next != nil else { return }
        moved = true
        run = Task { @MainActor in
            var last = ContinuousClock.now - .seconds(1)
            while !Task.isCancelled, let key = direction {
                step(key)
                if last.duration(to: .now) > .milliseconds(80) { Haptic.tick.play(); last = .now }
                try? await Task.sleep(for: JoystickRule.interval(offset))
            }
        }
    }

    private func ended() {
        if !moved { toggle() }
        cancelled()
    }

    private func cancelled() {
        run?.cancel()
        run = nil
        moved = false
        direction = nil
        withAnimation(.easeOut(duration: 0.12)) { offset = .zero }
    }
}

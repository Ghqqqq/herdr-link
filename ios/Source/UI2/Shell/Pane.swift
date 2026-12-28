import SwiftUI

/// What a column knows about its place. Read it with `@Environment(Pane.self)`.
@MainActor @Observable final class Pane {
    let column: Column
    /// Status bar, home indicator, the Duo side strip and half of the hinge.
    /// Already applied to the content as safe area.
    var insets = EdgeInsets()
    /// Size of the column including the insets, without the keyboard.
    var size: CGSize = .zero
    var origin: CGFloat = 0
    /// Width of the whole window. The sky is painted once for all of it.
    var windowWidth: CGFloat = 0
    var mode: Arrangement.Mode = .single
    var isShown = false
    /// Height that the keyboard takes, 0 without it.
    var keyboard: CGFloat = 0
    /// Height of the terminal as a drawer: of this column, or of the one that
    /// covers its lower end. 0 without one.
    var drawer: CGFloat = 0
    /// The drawer is typed into. The editor of the conversation waits behind it.
    var isTypedOver = false
    /// A finger moves the drawer.
    var isPulled = false
    /// The keyboard writes into the conversation. A drawer lies below it.
    var isBelowKeyboard = false
    /// Set for a column with a side strip, see `Rail`.
    var rail: Rail?
    /// Centre line of all bottom bars, measured from the bottom.
    var barLine: CGFloat?
    /// True for the column that carries the connection strip.
    var leads = false

    init(_ column: Column) { self.column = column }

    var isSingle: Bool { mode == .single }
}

/// Root of each column: safe area, background, toasts. The keyboard is part of
/// the safe area below, so nothing else has to care about it.
struct ColumnRoot<Content: View>: View {
    let pane: Pane
    let app: AppModel
    @ViewBuilder var content: Content

    /// Bars stand a little lower than the safe area, or on the line of the rail,
    /// and 8 points above a keyboard or a drawer.
    static func lift(_ inset: CGFloat, _ keyboard: CGFloat, line: CGFloat? = nil, drawer: CGFloat = 0) -> CGFloat {
        let rest = line.map { $0 - Size.bar / 2 } ?? (inset - 12), cover = max(keyboard, drawer)
        return max(cover > 0 ? cover + 8 : 0, max(10, rest)) - max(0, keyboard)
    }

    private var isTerminal: Bool { pane.column == .terminal }

    var body: some View {
        GeometryReader { proxy in
            let keyboard = proxy.safeAreaInsets.bottom
            content
                .onChange(of: keyboard > 0 ? keyboard : 0, initial: true) { _, value in if pane.keyboard != value { pane.keyboard = value } }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .overlay(alignment: .top) { ToastView(toaster: app.toaster, column: pane.column) }
                // A drawer is laid out like the whole screen, only its top is lower.
                .safeAreaPadding(EdgeInsets(top: isTerminal && pane.drawer > 0 ? pane.size.height - pane.drawer : pane.insets.top, leading: pane.insets.leading,
                                            bottom: Self.lift(pane.insets.bottom, keyboard, line: pane.barLine, drawer: isTerminal ? 0 : pane.drawer), trailing: pane.insets.trailing))
        }
        .ignoresSafeArea(.keyboard, edges: pane.isBelowKeyboard && pane.drawer > 0 ? .bottom : [])
        .background { if isTerminal { Tone.screen.ignoresSafeArea() } else { PageGround().ignoresSafeArea() } }
        .tint(Tone.tint)
        .foregroundStyle(Tone.ink)
        .environment(app)
        .environment(pane)
    }
}

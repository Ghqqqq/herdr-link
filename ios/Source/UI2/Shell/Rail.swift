import SwiftUI

/// Where the system puts buttons beside the content: under the clock and in the
/// bottom corner. Only screens with a side strip of 60 points or more have it.
struct Rail: Equatable {
    static let width: CGFloat = 60
    static let circle: CGFloat = 48

    /// Centre of the circles, measured from the trailing edge.
    var trailing: CGFloat
    /// Centre of the upper circle, measured from the top.
    var top: CGFloat
    /// Centre of the lowest circle, measured from the bottom. Bottom bars of all
    /// columns stand on the same line.
    var first: CGFloat
    var second: CGFloat { first + 60 }
    var third: CGFloat { first + 120 }

    /// The circles must stand in the strip completely. A normal iPhone in
    /// landscape has 62 points at both sides, which is not enough.
    func fits(_ inset: CGFloat) -> Bool { inset >= Self.width && trailing + Self.circle / 2 <= inset }

    /// Measured on the outer screen, for systems that cannot be asked.
    static let measured = Rail(trailing: 49, top: 198, first: 49)

    /// From the bar regions that the system names, as insets of the window.
    init?(side: UIEdgeInsets, bottom: UIEdgeInsets, size: CGSize) {
        let x = side.right + (size.width - side.left - side.right) / 2
        let y = bottom.bottom + (size.height - bottom.top - bottom.bottom) / 2
        guard side.left > size.width / 2, bottom.top > size.height / 2, side.top > 0, x > 0, y > 0 else { return nil }
        self.init(trailing: x, top: side.top + Self.circle / 2, first: y)
    }

    init(trailing: CGFloat, top: CGFloat, first: CGFloat) {
        self.trailing = trailing
        self.top = top
        self.first = first
    }
}

/// One button of a screen. Declared once, drawn as a circle in the rail or as a
/// symbol in the capsule at the top.
struct BarItem {
    enum Kind { case button(() -> Void), menu(AnyView, [AnyHashable]) }

    let symbol: String
    let label: String
    let id: String
    /// A short warning that replaces the symbol, for example “12%”.
    var alarm: String?
    /// What happens when the finger stays on it.
    var hold: Hold?
    let kind: Kind

    init(_ symbol: String, _ label: String, id: String, alarm: String? = nil, hold: Hold? = nil, action: @escaping () -> Void) {
        self.hold = hold
        self.symbol = symbol
        self.label = label
        self.id = id
        self.alarm = alarm
        kind = .button(action)
    }

    /// `state`: see `StillMenu`.
    init<Content: View>(menu symbol: String, _ label: String, id: String, state: [AnyHashable], @ViewBuilder content: () -> Content) {
        self.symbol = symbol
        self.label = label
        self.id = id
        kind = .menu(AnyView(content()), state)
    }
}

/// The buttons of one screen by importance for the thumb. `first` is the corner.
struct BarSet {
    var top: BarItem?
    var second: BarItem?
    var first: BarItem?
    /// Above the second one, only in the rail.
    var third: BarItem?
}

extension View {
    /// Shows the set in the rail of this column, when it has one. Attach it to
    /// the outermost view of a screen, before `.panel`.
    /// `scheme`: for circles that stand on a colour of their own, as on a web page.
    func rail(_ set: BarSet, scheme: ColorScheme? = nil) -> some View { modifier(RailModifier(set: set, scheme: scheme)) }
}

private struct RailModifier: ViewModifier {
    let set: BarSet
    let scheme: ColorScheme?
    @Environment(Pane.self) private var pane
    @Environment(\.colorScheme) private var given

    func body(content: Content) -> some View {
        content.overlay(alignment: .topLeading) {
            if let rail = pane.rail {
                GeometryReader { proxy in
                    let x = proxy.size.width - rail.trailing
                    // The height without the keyboard, so nothing rides up with it.
                    let height = pane.size.height
                    let typing = pane.keyboard > 0 || pane.drawer > 0 && pane.column == .session
                    circle(set.top, x: x, y: rail.top, hidden: false)
                    circle(set.third, x: x, y: height - rail.third, hidden: typing)
                    circle(set.second, x: x, y: height - rail.second, hidden: typing)
                    circle(set.first, x: x, y: height - rail.first, hidden: typing)
                }
                .motion(.strip, value: pane.keyboard > 0 || pane.drawer > 0)
                .environment(\.colorScheme, scheme ?? given)
                .ignoresSafeArea()
            }
        }
    }

    // The sort priority belongs to each circle. On a group of them VoiceOver
    // would merge the frames.
    @ViewBuilder private func circle(_ item: BarItem?, x: CGFloat, y: CGFloat, hidden: Bool) -> some View {
        if let item, !hidden {
            BarItemView(item: item, size: Rail.circle).floating(in: Circle(), interactive: true)
                // Read right after the title.
                .accessibilitySortPriority(1)
                .position(x: x, y: y)
                .transition(.opacity)
        }
    }
}

/// The same items in one capsule, for columns without a rail.
struct BarCapsule: View {
    let items: [BarItem?]
    @Environment(Pane.self) private var pane
    var body: some View {
        let items = items.compactMap { $0 }
        if pane.rail == nil, !items.isEmpty {
            ToolCapsule { ForEach(items, id: \.id) { BarItemView(item: $0, size: Size.touch) } }
        }
    }
}

struct BarItemView: View {
    let item: BarItem
    let size: CGFloat

    var body: some View {
        Group {
            switch item.kind {
            case .button(let action): Button(action: action) { face }.buttonStyle(FadeStyle(touched: item.hold?.touched)).holds(item.hold)
            case .menu(let content, let state): StillMenu(state: state + [item.symbol, item.alarm, size]) { content } face: { face }.equatable()
            }
        }
        .accessibilityLabel(item.label)
        .accessibilityIdentifier(item.id)
        .modifier(LargeSymbol(symbol: item.symbol, label: item.label, isOn: item.hold == nil))
    }

    /// Holding shows either the large symbol or what it does.
    private struct LargeSymbol: ViewModifier {
        let symbol: String, label: String, isOn: Bool
        func body(content: Content) -> some View { if isOn { content.largeSymbol(symbol, label) } else { content } }
    }

    private var face: some View {
        Group {
            if let alarm = item.alarm {
                Text(alarm).font(.system(size: 14, weight: .semibold)).monospacedDigit().foregroundStyle(Tone.bad)
            } else {
                Image(systemName: item.symbol).font(.system(size: 19, weight: .medium)).foregroundStyle(Tone.ink)
            }
        }
        .frame(width: size, height: size)
        .contentShape(Rectangle())
    }
}

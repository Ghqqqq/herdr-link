import SwiftUI

/// Pill buttons on cards and panels, 44 points high.
struct PillStyle: ButtonStyle {
    enum Kind {
        /// The one solid coloured button: approve.
        case lamp
        /// Other answers on a warm card.
        case lit
        /// Neutral action on a panel.
        case raised
        /// The main action of a panel that is not an approval.
        case ink
        /// Ends something that cannot be brought back from here.
        case danger
    }

    var kind: Kind
    @Environment(\.isEnabled) private var enabled
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.colorSchemeContrast) private var contrast

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .role(.name)
            .multilineTextAlignment(.center)
            .foregroundStyle(foreground)
            .padding(.horizontal, Space.l)
            .padding(.vertical, Space.s)
            .frame(maxWidth: .infinity, minHeight: Size.button)
            .background(back, in: Capsule())
            .overlay { if contrast == .increased { Capsule().strokeBorder(foreground.opacity(0.6)) } }
            .contentShape(Capsule())
            .opacity(configuration.isPressed ? 0.7 : 1)
            .scaleEffect(configuration.isPressed && !reduced ? 0.985 : 1)
            .animation(Motion.press.animation(reduced: reduced), value: configuration.isPressed)
    }

    private var foreground: Color {
        guard enabled else { return Tone.dim }
        switch kind {
        case .lamp: return Tone.onLamp
        case .lit, .raised: return Tone.ink
        case .ink, .danger: return Tone.ground
        }
    }

    private var back: Color {
        guard enabled else { return kind == .lamp || kind == .lit ? Tone.litFill.opacity(0.6) : Tone.raised.opacity(0.6) }
        switch kind {
        case .lamp: return Tone.lamp
        case .lit: return Tone.litFill
        case .raised: return Tone.raised
        case .ink: return Tone.ink
        case .danger: return Tone.bad
        }
    }
}

/// Whole rows and icons: fades and gets a soft ground while pressed, nothing
/// moves. The ground is what the eye sees first, long before a panel arrives.
struct FadeStyle: ButtonStyle {
    var pressed: Double = 0.5
    /// Hears when a finger comes and when it leaves, also by sliding off.
    var touched: ((Bool) -> Void)?
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(Rectangle())
            .background(configuration.isPressed ? Tone.ink.opacity(0.07) : .clear, in: RoundedRectangle.soft(12))
            .opacity(configuration.isPressed ? pressed : 1)
            .animation(.easeOut(duration: 0.08), value: configuration.isPressed)
            .onChange(of: configuration.isPressed) { touched?($1) }
    }
}

/// Words that act: fade while pressed, and a line below them for people who
/// switched on “Button Shapes”.
struct LinkStyle: ButtonStyle {
    @Environment(\.accessibilityShowButtonShapes) private var shapes
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .underline(shapes)
            .contentShape(Rectangle())
            .opacity(configuration.isPressed ? 0.5 : 1)
            .animation(.easeOut(duration: 0.08), value: configuration.isPressed)
    }
}

/// A menu that is drawn anew only when `state` changes: everything that its entries and its face
/// depend on. The screens around it change with every step of a session, and an open menu that
/// gets its entries again in the moment of the tap does not take the finger. Entries and face
/// must not read the store themselves, or they follow it again.
struct StillMenu<Entries: View, Face: View>: View, Equatable {
    let state: [AnyHashable]
    @ViewBuilder let entries: () -> Entries
    @ViewBuilder let face: () -> Face

    nonisolated static func == (a: Self, b: Self) -> Bool { a.state == b.state }

    var body: some View { Menu(content: entries, label: face).menuStyle(.button).buttonStyle(.fade) }
}

/// The same for what stands under a long press, and for a view that carries such a menu.
struct Still<Content: View>: View, Equatable {
    let state: [AnyHashable]
    @ViewBuilder let content: () -> Content

    nonisolated static func == (a: Self, b: Self) -> Bool { a.state == b.state }

    var body: some View { content() }
}

/// Rows of the inbox: the background answers the finger, the text stays readable.
struct RowStyle: ButtonStyle {
    var selected = false
    var radius: CGFloat = 0
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(Rectangle())
            .background(configuration.isPressed ? Tone.surface : (selected ? Tone.raised : .clear), in: RoundedRectangle.soft(radius))
    }
}

extension ButtonStyle where Self == PillStyle {
    static func pill(_ kind: PillStyle.Kind) -> PillStyle { PillStyle(kind: kind) }
}

extension ButtonStyle where Self == FadeStyle {
    static var fade: FadeStyle { FadeStyle() }
}

extension ButtonStyle where Self == LinkStyle {
    static var link: LinkStyle { LinkStyle() }
}

extension View {
    /// Symbols keep their size. With very large text a long press shows them big,
    /// like in the bars of the system.
    func largeSymbol(_ symbol: String, _ label: String) -> some View {
        accessibilityShowsLargeContentViewer { Label(label, systemImage: symbol) }
    }
}

/// A 44 × 44 symbol. Put neighbours into one `ToolCapsule`.
struct IconButton: View {
    let symbol: String
    let label: String
    var id: String? = nil
    let action: () -> Void

    var body: some View {
        Button(action: action) { IconGlyph(symbol: symbol) }
            .buttonStyle(.fade)
            .accessibilityLabel(label)
            .accessibilityIdentifier(id ?? "")
            .largeSymbol(symbol, label)
    }
}

/// The picture inside an icon button, also for `Menu` labels.
struct IconGlyph: View {
    let symbol: String
    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: 19, weight: .medium))
            .foregroundStyle(Tone.ink)
            .frame(width: Size.touch, height: Size.touch)
            .contentShape(Rectangle())
    }
}

/// Neighbouring icon buttons share one floating capsule.
struct ToolCapsule<Content: View>: View {
    @ViewBuilder var content: Content
    var body: some View {
        HStack(spacing: 0) { content }.floating(in: Capsule(), interactive: true)
    }
}

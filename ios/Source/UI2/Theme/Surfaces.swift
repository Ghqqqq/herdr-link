import SwiftUI

#if DEBUG
/// `--material` shows what iOS 17 and 18 draw instead of glass.
enum FloatingStyle { nonisolated(unsafe) static var avoidsGlass = false }
#endif

private struct Floating<S: InsettableShape>: ViewModifier {
    let shape: S
    let interactive: Bool
    @Environment(\.accessibilityReduceTransparency) private var opaque

    private var usesGlass: Bool {
        #if DEBUG
        if FloatingStyle.avoidsGlass { return false }
        #endif
        return true
    }

    func body(content: Content) -> some View {
        if opaque {
            content.background(Tone.surface, in: shape)
                .overlay { shape.strokeBorder(Tone.edge, lineWidth: 0.5).allowsHitTesting(false) }
        } else if #available(iOS 26.0, *), usesGlass {
            content.glassEffect(interactive ? .regular.interactive() : .regular, in: shape)
        } else {
            content.background(.regularMaterial, in: shape)
                .overlay { shape.strokeBorder(Tone.edge, lineWidth: 0.5).allowsHitTesting(false) }
        }
    }
}

extension View {
    /// Material for things that float: top buttons, bottom bars, menus.
    /// Never use it for content.
    func floating<S: InsettableShape>(in shape: S, interactive: Bool = false) -> some View {
        modifier(Floating(shape: shape, interactive: interactive))
    }

    /// Page text: comfortable width, centred when there is more room.
    func readingWidth() -> some View {
        frame(maxWidth: Size.reading).frame(maxWidth: .infinity)
    }

    func hairline(_ edge: Alignment = .bottom, leading: CGFloat = 0) -> some View {
        overlay(alignment: edge) {
            Rectangle().fill(Tone.line).frame(height: 0.5).padding(.leading, leading).allowsHitTesting(false)
        }
    }
}

/// Covers content below a floating bar and lets it out softly at the free edge.
/// `edge` is where the bar sits.
struct EdgeFade: View {
    var edge: VerticalEdge
    var color: Color = Tone.ground
    var length: CGFloat = 30
    var body: some View {
        VStack(spacing: 0) {
            if edge == .top { color }
            LinearGradient(colors: [color, color.opacity(0)], startPoint: edge == .top ? .top : .bottom, endPoint: edge == .top ? .bottom : .top)
                .frame(height: length)
            if edge == .bottom { color }
        }
        .allowsHitTesting(false)
    }
}

/// A row of label and value, used in panels.
struct FactRow: View {
    let label: String
    let value: String
    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline) {
                Text(label).foregroundStyle(Tone.ink)
                Spacer(minLength: Space.l)
                Text(value).foregroundStyle(Tone.dim).monospacedDigit()
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(label).foregroundStyle(Tone.ink)
                Text(value).foregroundStyle(Tone.dim).monospacedDigit()
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
        .role(.nameRead)
        .padding(.vertical, Space.m)
        .hairline()
        .accessibilityElement(children: .combine)
    }
}

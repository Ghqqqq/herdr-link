import SwiftUI

/// A panel that rises inside the column that opened it. It never crosses the
/// hinge, and it keeps its content through a fold, which a system sheet does not.
/// Attach `.panel` to the outermost view of a screen.
private struct PanelHost<Panel: View>: ViewModifier {
    @Binding var isPresented: Bool
    let title: String
    let fills: Bool
    let asks: Bool
    let scrolls: Bool
    @ViewBuilder let panel: () -> Panel
    @State private var drag: CGFloat = 0
    /// The panel itself comes one picture after the dimming. A large one takes 200 ms to
    /// build, and the tap would have no answer for so long.
    @State private var isBuilt = false
    @Environment(\.dynamicTypeSize) private var type
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.isCovered) private var isCovered

    func body(content: Content) -> some View {
        content
            .environment(\.isCovered, isCovered || isPresented)
            .accessibilityHidden(isPresented)
            .overlay {
                ZStack(alignment: .bottom) {
                    if isPresented {
                        Color.black.opacity(0.42)
                            .ignoresSafeArea()
                            .contentShape(Rectangle())
                            .onTapGesture(perform: close)
                            .accessibilityHidden(true)
                            // Answers the tap before the panel itself comes into sight.
                            .transition(.answer)
                        if isBuilt { sheet.transition(reduced ? .opacity : .move(edge: .bottom)) }
                    }
                }
                .motion(.panel, value: isPresented)
                .motion(.panel, value: isBuilt)
            }
            .task(id: isPresented) {
                // A sleep ends in the next turn of the run loop, when the dimming is on its way.
                if isPresented { try? await Task.sleep(for: .milliseconds(1)) }
                isBuilt = isPresented
            }
    }

    private var sheet: some View {
        VStack(spacing: 0) {
            header
            if fills {
                panel().padding(.horizontal, Margin.text).padding(.bottom, Space.l)
            } else if !scrolls {
                panel()
            } else {
                // As high as its content, and it scrolls when that is too much:
                // large text above an open keyboard must not hide a button.
                FitHeight {
                    ScrollView { panel().padding(.horizontal, Margin.text).padding(.bottom, Space.l) }
                        .scrollBounceBehavior(.basedOnSize)
                }
            }
        }
        .overlayPreferenceValue(PanelLead.self, alignment: .topLeading) { $0 }
        .frame(maxWidth: Size.reading, maxHeight: fills ? .infinity : nil, alignment: .top)
        .background {
            UnevenRoundedRectangle(topLeadingRadius: Radius.panel, topTrailingRadius: Radius.panel, style: .continuous)
                .fill(Tone.surface)
                .ignoresSafeArea()
        }
        .padding(.top, Space.xxl)
        .offset(y: drag)
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isModal)
        // The order follows the position on the screen, and the last one lies in
        // front. A tall panel begins above the list that it covers.
        .accessibilitySortPriority(-10)
        .accessibilityAction(.escape, close)
    }

    private var header: some View {
        // Centred like everywhere in the system. Very large text needs the whole
        // width and starts at the left.
        ZStack(alignment: type.isAccessibilitySize ? .leading : .center) {
            Text(title).role(.name).foregroundStyle(Tone.ink).lineLimit(1).minimumScaleFactor(0.7)
                .padding(.leading, type.isAccessibilitySize ? Margin.text : 72).padding(.trailing, type.isAccessibilitySize ? 150 : 72)
                .accessibilityAddTraits(.isHeader)
            HStack {
                Spacer()
                if !asks {
                    Button("完成", action: close)
                        .role(.name).foregroundStyle(Tone.ink)
                        .frame(minWidth: 60, minHeight: Size.touch)
                        .buttonStyle(.link)
                        .accessibilityIdentifier("panelDone")
                }
            }.padding(.trailing, Space.m)
        }
        .frame(minHeight: 56)
        .frame(maxWidth: .infinity)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 6)
            .onChanged { drag = max(0, $0.translation.height) }
            .onEnded { value in
                if value.translation.height > 110 || value.predictedEndTranslation.height > 260 { close() }
                Motion.panel.run { drag = 0 }
            })
    }

    private func close() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
        isPresented = false
    }
}

/// What a panel puts beside its title. The place is free, so nothing below makes room for it.
private struct PanelLead: PreferenceKey {
    static var defaultValue: AnyView? { nil }
    static func reduce(value: inout AnyView?, nextValue: () -> AnyView?) { value = value ?? nextValue() }
}

extension View {
    func panelLead(_ view: (some View)?) -> some View { preference(key: PanelLead.self, value: view.map { AnyView($0.frame(minHeight: 56)) }) }
}

/// Gives a scroll view the height of its content, but never more than there is.
struct FitHeight: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let view = subviews.first else { return .zero }
        let ideal = view.sizeThatFits(ProposedViewSize(width: proposal.width, height: nil))
        return CGSize(width: proposal.width ?? ideal.width, height: min(ideal.height, proposal.height ?? .infinity))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(bounds.size))
    }
}

extension EnvironmentValues {
    /// Something lies above this screen. What it shows does not count as read.
    @Entry var isCovered = false
}

extension View {
    /// `fills` gives the panel all of the height, for lists and long text. `asks`:
    /// it is a question with its own two answers, and “完成” would look like a third.
    /// `scrolls`: false for one that keeps a part of itself in sight. It has its own
    /// margins then, and scrolls the rest in `FitHeight`.
    func panel<Panel: View>(_ title: String, isPresented: Binding<Bool>, fills: Bool = false, asks: Bool = false, scrolls: Bool = true,
                            @ViewBuilder content: @escaping () -> Panel) -> some View {
        modifier(PanelHost(isPresented: isPresented, title: title, fills: fills, asks: asks, scrolls: scrolls, panel: content))
    }
}

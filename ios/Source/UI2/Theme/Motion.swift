import SwiftUI

/// Named animations. Each has a calmer version for Reduce Motion, which is
/// chosen here so that no screen has to remember it.
enum Motion {
    /// A card becomes a row, a list changes order, a message arrives.
    case move
    /// Tools, diffs and the crew open in place.
    case expand
    /// The light of a card goes out or on again.
    case lamp
    /// Strips and toasts appear.
    case strip
    /// Panels rise from the bottom.
    case panel
    /// A button is pressed.
    case press

    func animation(reduced: Bool) -> Animation? {
        switch self {
        case .move: return reduced ? nil : .spring(response: 0.36, dampingFraction: 0.86)
        case .expand: return reduced ? nil : .spring(response: 0.34, dampingFraction: 1)
        case .lamp: return .easeOut(duration: reduced ? 0.2 : 0.32)
        case .strip: return reduced ? .easeOut(duration: 0.16) : .easeInOut(duration: 0.22)
        case .panel: return reduced ? .easeOut(duration: 0.2) : .spring(response: 0.42, dampingFraction: 1)
        case .press: return .easeOut(duration: 0.08)
        }
    }

    /// `Motion.expand.run { open.toggle() }` from an action.
    @discardableResult @MainActor func run<Value>(_ change: () -> Value) -> Value {
        withAnimation(animation(reduced: UIAccessibility.isReduceMotionEnabled), change)
    }
}

extension AnyTransition {
    /// Can be seen in its first picture, and only the rest is soft. A fade from nothing
    /// shows a tap no answer for the first 60 milliseconds.
    static var answer: AnyTransition {
        .asymmetric(insertion: .modifier(active: Sight(opacity: 0.45), identity: Sight(opacity: 1)), removal: .opacity).animation(.easeOut(duration: 0.12))
    }

    private struct Sight: ViewModifier {
        let opacity: Double
        func body(content: Content) -> some View { content.opacity(opacity) }
    }
}

private struct MotionModifier<Value: Equatable>: ViewModifier {
    let motion: Motion
    let value: Value
    @Environment(\.accessibilityReduceMotion) private var reduced
    func body(content: Content) -> some View {
        content.animation(motion.animation(reduced: reduced), value: value)
    }
}

extension View {
    func motion<Value: Equatable>(_ motion: Motion, value: Value) -> some View {
        modifier(MotionModifier(motion: motion, value: value))
    }
}

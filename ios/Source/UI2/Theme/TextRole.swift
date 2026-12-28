import SwiftUI

/// Text styles of the interface. Use `.role(.body)` instead of `.font(...)`, so
/// that size, weight and line height always change together.
enum TextRole: CaseIterable {
    /// The one sentence on top of the inbox. 34 / 41 bold.
    case hero
    /// Count next to a section title. 22 semibold.
    case count
    /// Section title. 20 / 25 semibold.
    case section
    /// Session name, button, navigation title. 17 / 22 semibold.
    case name
    /// The same line after it was read. 17 / 22 regular.
    case nameRead
    /// Text by the assistant. 17 / 27.
    case body
    /// Text by the user and in editors. 17 / 24.
    case said
    /// A message by the user in the feed. 16 / 22, quieter than the answer.
    case asked
    /// A command that waits for approval. 16 / 23 monospaced medium.
    case command
    /// Live activity, tools, descriptions. 15 / 20.
    case live
    /// The same with emphasis, for worker names and small buttons.
    case liveStrong
    /// File names in lists. 15 / 20 monospaced.
    case path
    /// Code block. 14 / 21 monospaced.
    case code
    /// Diff. 13 / 20 monospaced.
    case diff
    /// Project name, delivery state, time stamps. 13 / 18.
    case note

    var font: Font {
        switch self {
        case .hero: return .largeTitle.weight(.bold)
        case .count: return .title2.weight(.semibold)
        case .section: return .title3.weight(.semibold)
        case .name: return .headline
        case .nameRead: return .headline.weight(.regular)
        case .body, .said: return .body
        case .asked: return .callout
        case .command: return .callout.monospaced().weight(.medium)
        case .live: return .subheadline
        case .liveStrong: return .subheadline.weight(.semibold)
        case .path: return .subheadline.monospaced()
        case .code: return .footnote.monospaced()
        case .diff: return .footnote.monospaced()
        case .note: return .footnote
        }
    }

    /// Extra space between lines at the default size, scaled with Dynamic Type.
    var leading: CGFloat {
        switch self {
        case .body: return 6
        case .said: return 3
        case .asked: return 2.5
        case .command: return 3
        case .code: return 4
        case .diff: return 3
        case .live, .liveStrong, .path: return 1.5
        default: return 0
        }
    }

    var style: Font.TextStyle {
        switch self {
        case .hero: return .largeTitle
        case .count: return .title2
        case .section: return .title3
        case .name, .nameRead: return .headline
        case .body, .said: return .body
        case .asked, .command: return .callout
        case .live, .liveStrong, .path: return .subheadline
        case .code, .diff, .note: return .footnote
        }
    }
}

private struct RoleStyle: ViewModifier {
    let role: TextRole
    @ScaledMetric private var unit: CGFloat

    init(_ role: TextRole) {
        self.role = role
        _unit = ScaledMetric(wrappedValue: 1, relativeTo: role.style)
    }

    func body(content: Content) -> some View {
        content.font(role.font).lineSpacing(role.leading * unit)
    }
}

private struct LineStyle: ViewModifier {
    let count: Int
    @Environment(\.dynamicTypeSize) private var type
    func body(content: Content) -> some View { content.lineLimit(type.isAccessibilitySize ? count + 2 : count) }
}

extension View {
    /// Limits the lines of a row. Accessibility text sizes get two more.
    func lines(_ count: Int) -> some View { modifier(LineStyle(count: count)) }

    func role(_ role: TextRole) -> some View { modifier(RoleStyle(role)) }
}

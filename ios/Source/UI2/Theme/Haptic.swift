import UIKit

/// All touch feedback goes through here. It is fired from the action itself,
/// before anything is sent, and never from a view that appears.
/// Who may fire what is listed in docs/ui-map.md.
@MainActor enum Haptic {
    /// Approve, reject, choose an option.
    case decide
    /// Send a message or start a task.
    case send
    /// Stop a running turn.
    case stop
    /// The Mac confirmed an approval or a stop, a task finished, the link is back.
    case success
    /// The Mac refused an approval.
    case failure
    /// Joystick step, copy, quote.
    case tick

    /// The user can switch all of it off, see `PhoneSettings`.
    static let key = "touches"
    static var isOn = UserDefaults.standard.object(forKey: key) as? Bool ?? true

    private static let medium = UIImpactFeedbackGenerator(style: .medium)
    private static let light = UIImpactFeedbackGenerator(style: .light)
    private static let rigid = UIImpactFeedbackGenerator(style: .rigid)
    private static let note = UINotificationFeedbackGenerator()
    private static let selection = UISelectionFeedbackGenerator()

    func play() {
        guard Self.isOn else { return }
        switch self {
        case .decide: Self.medium.impactOccurred()
        case .send: Self.light.impactOccurred()
        case .stop: Self.rigid.impactOccurred()
        case .success: Self.note.notificationOccurred(.success)
        case .failure: Self.note.notificationOccurred(.error)
        case .tick: Self.selection.selectionChanged()
        }
    }
}

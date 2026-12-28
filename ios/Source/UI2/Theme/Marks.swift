import SwiftUI
import UIKit

/// The state sign that phone and Mac share. Shape carries the meaning; only
/// “等你确认” has a colour.
enum Mark: Equatable {
    case waiting, working, fresh, seen, idle, stopped, shell, failed

    init(_ card: SessionCard, unread: Bool) {
        switch card.state {
        case .needsYou: self = .waiting
        case .working: self = .working
        case .done: self = unread ? .fresh : .seen
        case .idle: self = unread ? .fresh : .idle
        case .stopped: self = .stopped
        case .shell: self = .shell
        }
    }

    var symbol: String {
        switch self {
        case .waiting: return "diamond.fill"
        case .working: return "circle.lefthalf.filled"
        case .fresh: return "checkmark.circle.fill"
        case .seen: return "checkmark"
        case .idle: return "circle"
        case .stopped: return "square.fill"
        case .shell: return "chevron.right"
        case .failed: return "exclamationmark.triangle"
        }
    }

    var color: Color {
        switch self {
        case .waiting: return Tone.lampInk
        case .fresh: return Tone.ink
        case .failed: return Tone.bad
        default: return Tone.dim
        }
    }
}

/// Hidden from VoiceOver, because the state is always written next to it.
struct MarkView: View {
    let mark: Mark
    /// True while the phone cannot know whether the work goes on.
    var frozen = false
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        Group {
            if mark == .working {
                TurningMark(turning: !frozen && !reduced)
            } else {
                Image(systemName: mark.symbol).font(.system(.footnote, weight: .semibold)).foregroundStyle(mark.color)
            }
        }
        .frame(minWidth: 18, minHeight: 18)
        .accessibilityHidden(true)
    }
}

/// Turns by a quarter every 0.4 seconds. The render server does the work, so no
/// row, no list and no screen is laid out again while it turns.
private struct TurningMark: UIViewRepresentable {
    let turning: Bool

    func makeUIView(context: Context) -> TurningView { TurningView() }
    func updateUIView(_ view: TurningView, context: Context) { view.turning = turning }
    func sizeThatFits(_ proposal: ProposedViewSize, uiView: TurningView, context: Context) -> CGSize? {
        uiView.intrinsicContentSize
    }

    final class TurningView: UIImageView {
        var turning = true { didSet { if turning != oldValue { restart() } } }

        init() {
            super.init(image: UIImage(systemName: "circle.lefthalf.filled",
                                      withConfiguration: UIImage.SymbolConfiguration(textStyle: .footnote).applying(UIImage.SymbolConfiguration(weight: .semibold))))
            adjustsImageSizeForAccessibilityContentSizeCategory = false
            tintColor = Tone.Role.dim.uiColor
            contentMode = .center
            isAccessibilityElement = false
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            restart()
        }

        private func restart() {
            layer.removeAnimation(forKey: "turn")
            guard turning, window != nil else { return }
            let turn = CAKeyframeAnimation(keyPath: "transform.rotation.z")
            turn.values = [0, Double.pi / 2, Double.pi, Double.pi * 1.5]
            turn.calculationMode = .discrete
            turn.duration = 1.6
            turn.repeatCount = .infinity
            turn.isRemovedOnCompletion = false
            layer.add(turn, forKey: "turn")
        }
    }
}

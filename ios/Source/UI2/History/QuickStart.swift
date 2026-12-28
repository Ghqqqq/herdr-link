import SwiftUI

/// Holding the key of a new task: the last assistant starts in the last folder,
/// without the panel. What would start stands on the screen until the finger is
/// lifted, and a finger that slides off calls it off.
@MainActor @Observable final class QuickStart {
    struct Plan: Equatable {
        var kind: AgentKind
        var folder: Launches.Folder
        var access: LaunchAccess
        /// Empty when nobody has chosen one.
        var engine = ""
        /// Only when there are several.
        var mac: String?
        /// The one that the words are about, see `AppStore.pairing`.
        var pairing: UUID?
        /// What `engine` says in words.
        var choice = EngineChoice()

        /// “Claude Code 在 lumen，Opus 5.6 · high，完全放行”
        var words: String { ["\(Words.agent(kind)) 在 \(mac.map { $0 + " 的 " } ?? "")\(folder.title)", engine, Launches.name(access)].filter { !$0.isEmpty }.joined(separator: "，") }
    }

    private(set) var plan: Plan?
    @ObservationIgnored private var timer: Task<Void, Never>?

    /// `plan`: asked when the finger has stayed long enough. Nil makes it a tap as ever.
    func touch(_ isDown: Bool, plan: @escaping () -> Plan?) {
        timer?.cancel()
        timer = Task {
            // The key acts in the same moment in which the finger leaves it.
            try? await Task.sleep(for: .milliseconds(isDown ? 350 : 60))
            guard !Task.isCancelled else { return }
            self.plan = isDown ? plan() : nil
            if self.plan != nil { Haptic.decide.play() }
        }
    }

    /// The finger was lifted on the key. Nil after a tap.
    func take() -> Plan? {
        defer { plan = nil }
        return plan
    }
}

/// The second meaning of a key, for the finger and for VoiceOver.
struct Hold {
    var label: String?
    var act: () -> Void
    var touched: (Bool) -> Void
}

extension View {
    func holds(_ hold: Hold?) -> some View {
        accessibilityActions { if let hold, let label = hold.label { Button(label, action: hold.act) } }
    }
}

/// What is about to start. Stands above the finger.
struct QuickNote: View {
    let quick: QuickStart
    @Environment(Pane.self) private var pane
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let shape = RoundedRectangle.soft(Radius.card)
        ZStack(alignment: .bottom) {
            if let plan = quick.plan {
                HStack(spacing: Space.m) {
                    if !type.isAccessibilitySize { AnimalView(kind: plan.kind, pose: .a) }
                    VStack(alignment: .leading, spacing: 2) {
                        Text("松手就开始，滑开取消").role(.name).foregroundStyle(Tone.ink)
                        Text(plan.words).role(.live).foregroundStyle(Tone.dim).lines(2)
                    }
                    Spacer(minLength: 0)
                }
                .padding(Space.l)
                // Nothing of the cards below may shine through these words.
                .background(Tone.surface.opacity(0.88), in: shape).floating(in: shape)
                .padding(.horizontal, Margin.bar)
                .padding(.bottom, pane.rail == nil ? Size.bar + Space.xl : Space.m)
                .transition(.opacity)
                .accessibilityElement(children: .combine).accessibilityIdentifier("quickNote")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
        .motion(.strip, value: quick.plan)
        .allowsHitTesting(false)
    }
}

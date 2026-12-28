import SwiftUI

/// When answered cards may leave their place. They leave together, and only
/// after the finger has been quiet: as long as another request stands below,
/// it must not slide under the finger that has just answered the first one.
@MainActor @Observable final class InboxCalm {
    /// The words “批准已送达” can be read.
    nonisolated static let least: TimeInterval = 1
    /// Without another request nothing dangerous can move in.
    nonisolated static let short: TimeInterval = 1.2
    nonisolated static let long: TimeInterval = 4

    /// Pure, tested. Seconds to wait from now on, 0 when the cards may leave.
    nonisolated static func wait(sinceDelivered: TimeInterval, sinceTouch: TimeInterval, others: Bool, shown: Bool = true, asksAgain: Bool = false) -> TimeInterval {
        // Nobody touches the list, or the next request of the same session takes the same place.
        if !shown || asksAgain { return max(0, least - sinceDelivered) }
        return max(0, least - sinceDelivered, (others ? long : short) - sinceTouch)
    }

    /// Sessions between their card and their row. The card fades first, then the
    /// list closes, then the row appears: no text ever runs through another.
    private(set) var fading: Set<SessionID> = []

    /// Whether unanswered requests are on the list.
    @ObservationIgnored var others: () -> Bool = { false }
    @ObservationIgnored var shown: () -> Bool = { true }
    @ObservationIgnored var asksAgain: (SessionID) -> Bool = { _ in false }
    @ObservationIgnored private var touched = Date.distantPast

    /// An answer, or a finger that scrolls.
    func touch() { touched = Date() }

    func rest(_ id: SessionID) async {
        let delivered = Date()
        while true {
            let now = Date()
            let left = Self.wait(sinceDelivered: now.timeIntervalSince(delivered), sinceTouch: now.timeIntervalSince(touched),
                                 others: others(), shown: shown(), asksAgain: asksAgain(id))
            if left <= 0 { break }
            // Short steps, because leaving the inbox ends the wait.
            try? await Task.sleep(for: .seconds(min(left, 0.25)))
        }
        guard shown(), !asksAgain(id) else { return }
        withAnimation(.easeOut(duration: 0.14)) { _ = fading.insert(id) }
        try? await Task.sleep(for: .milliseconds(130))
        Task {
            try? await Task.sleep(for: .milliseconds(210))
            withAnimation(.easeOut(duration: 0.2)) { _ = fading.remove(id) }
        }
    }
}

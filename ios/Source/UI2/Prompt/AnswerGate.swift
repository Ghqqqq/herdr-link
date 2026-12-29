import CoreGraphics
import Foundation

/// The one place that decides whether a tap may answer a request. Pure, tested.
///
/// An answer counts only for what really was in view: this request, complete, at
/// this place, for 0.35 seconds before the finger came down, and unchanged until
/// it went up. Each request is answered at most once.
struct AnswerGate {
    /// Seconds that a picture has to stand before it can be answered.
    #if DEBUG
    /// `-stand 4` gives a screen test the time to tap too early.
    static let stand: TimeInterval = max(0.35, UserDefaults.standard.double(forKey: "stand"))
    #else
    static let stand: TimeInterval = 0.35
    #endif
    /// Movement that nobody can feel, in points. Measured from where it first stood.
    static let drift: CGFloat = 1
    /// Less than two answers are apart. A finger that is on one of them now was never on another.
    static let glide: CGFloat = 7

    /// A card on the screen. The same request can stand in the inbox and in its session.
    struct Spot: Hashable {
        enum Place: Hashable { case inbox, session }
        var session: SessionID
        var place: Place
    }

    /// What one card showed in one picture.
    struct Picture: Equatable {
        /// All that the answer would be about, down to the option that is being confirmed.
        var prompt: Prompt
        var asking: Prompt.Option?
        /// The area of its buttons in the window.
        var place: CGRect
        /// See `SessionCard.takesEveryTick`.
        var takesEveryTick = false
        var takesTicksWithWords = false

        fileprivate func stands(with other: Self, within drift: CGFloat = AnswerGate.drift) -> Bool {
            prompt == other.prompt && asking == other.asking && isNear(other.place, drift)
        }

        fileprivate func isNear(_ other: CGRect, _ drift: CGFloat) -> Bool {
            abs(place.minX - other.minX) <= drift && abs(place.minY - other.minY) <= drift && abs(place.maxX - other.maxX) <= drift && abs(place.maxY - other.maxY) <= drift
        }
    }

    /// When and where the finger came down. VoiceOver and a keyboard have none.
    struct Touch: Equatable {
        var down: TimeInterval
        /// Left out for the send key, which does not stand on the card.
        var point: CGPoint?
    }

    /// Permission for one answer. Only the gate can make one, and what is sent is
    /// taken from here: the request that was in view, never one that came later.
    struct Pass: Equatable {
        let session: SessionID
        let prompt: Prompt
        let answer: Answer
        fileprivate init(session: SessionID, prompt: Prompt, answer: Answer) {
            self.session = session
            self.prompt = prompt
            self.answer = answer
        }
    }

    private struct Entry: Hashable {
        var session: SessionID
        var prompt: Prompt.ID
    }

    private var standing: [Spot: (picture: Picture, since: TimeInterval, start: CGRect)] = [:]
    private var answered: Set<Entry> = []

    /// A picture has reached the screen. `nil`: the request is not there, or not all of it was in view.
    mutating func painted(_ picture: Picture?, at spot: Spot, now: TimeInterval) {
        guard let picture else { standing[spot] = nil; return }
        if let old = standing[spot], old.picture.stands(with: picture) { return }
        standing[spot] = (picture, now, picture.place)
    }

    /// The page runs out after a push of the finger. Its last points take almost half a second in which
    /// the eye sees nothing move any more. They count as standing: the place goes along, but never
    /// further from where it began than `glide`.
    mutating func glided(_ picture: Picture, at spot: Spot, now: TimeInterval) {
        guard let old = standing[spot], old.picture.stands(with: picture, within: Self.glide), picture.isNear(old.start, Self.glide) else {
            standing[spot] = (picture, now, picture.place)
            return
        }
        standing[spot] = (picture, old.since, old.start)
    }

    /// Something moved or changed. Only the next picture opens the gate again.
    mutating func close(_ spot: Spot) { standing[spot] = nil }
    mutating func closeAll() { standing.removeAll() }

    func isOpen(_ spot: Spot, now: TimeInterval) -> Bool {
        standing[spot].map { now - $0.since >= Self.stand } ?? false
    }

    func wasAnswered(_ prompt: Prompt.ID, in session: SessionID) -> Bool {
        answered.contains(Entry(session: session, prompt: prompt))
    }

    /// The finger went up on a button that wants to give this answer. `picture` is
    /// what the card shows, measured now.
    mutating func pass(_ answer: Answer, _ picture: Picture?, at spot: Spot, touch: Touch?, now: TimeInterval) -> Pass? {
        guard let old = standing[spot], let picture, old.picture.stands(with: picture) else { standing[spot] = nil; return nil }
        // A change resets `since`, so a picture that was open when the finger
        // came down and is still the same has not changed in between.
        let start = min(touch?.down ?? now, now)
        let area = old.picture.place.insetBy(dx: -4, dy: -4)
        guard start - old.since >= Self.stand, touch?.point.map(area.contains) ?? true, Self.fits(answer, picture),
              answered.insert(Entry(session: spot.session, prompt: picture.prompt.id)).inserted else { return nil }
        return Pass(session: spot.session, prompt: picture.prompt, answer: answer)
    }

    /// Whether the picture really offered this answer. An option that asks again
    /// can only be given while exactly this option is asking.
    static func fits(_ answer: Answer, _ picture: Picture) -> Bool {
        let prompt = picture.prompt
        if Ask(prompt).isIncomplete {
            guard prompt.kind == .plan || prompt.kind == .approval,
                  case .option(let id) = answer, picture.asking == nil,
                  PromptChoices(prompt).reject?.id == id else { return false }
        }
        func ticks(_ ids: [String]) -> Bool {
            prompt.multi == true && picture.asking == nil && Set(ids).count == ids.count
                && ids.allSatisfy { id in prompt.options.contains { $0.id == id && $0.checked != nil } }
        }
        switch answer {
        case .text(let text): return prompt.freeText && picture.asking == nil && !text.isEmpty
        case .options(let ids): return ticks(ids) && (!ids.isEmpty || picture.takesEveryTick)
        case .both(let ids, let text): return ticks(ids) && (prompt.assurance == .bound || picture.takesEveryTick || picture.takesTicksWithWords) && prompt.freeText && !text.isEmpty
        case .option(let id):
            guard let option = prompt.options.first(where: { $0.id == id }) else { return false }
            let again = PromptChoices(prompt).wider.contains(option)
            return again ? picture.asking == option : picture.asking == nil
        }
    }

    /// The Mac said for certain that nothing was written. The request may be answered again,
    /// after it has stood on the screen again.
    mutating func returned(_ pass: Pass) {
        answered.remove(Entry(session: pass.session, prompt: pass.prompt.id))
        for place in [Spot.Place.inbox, .session] { standing[Spot(session: pass.session, place: place)] = nil }
    }
}

/// How far a request has been read. Text that is longer than the screen counts
/// from its first line on, as it passes. Lines that come up before those above
/// them do not count, so an end that flashes up first says nothing. Pure, tested.
struct Seen: Equatable {
    /// Seconds that a line has to stay in view. What only flashes by does not count.
    static let glance: TimeInterval = 0.1

    /// Everything above this was in view, measured from the top of the text.
    private(set) var reach: CGFloat = 0
    private(set) var size: CGSize = .zero
    private(set) var isComplete = false
    /// The page has moved slowly enough to be seen since then.
    private var since: TimeInterval?
    /// What was in view since then.
    private var passing: ClosedRange<CGFloat>?
    /// Where the page stood in the last moments, for its speed. A single picture says little.
    private var path: [Step] = []
    private struct Step: Equatable { var time: TimeInterval; var top: CGFloat }

    /// `view` is the visible part of the screen, measured from the top of a text of
    /// this size. `isAll`: nothing of the text is folded or still to be laid out.
    mutating func look(_ view: ClosedRange<CGFloat>, at size: CGSize, isAll: Bool = true, now: TimeInterval) {
        guard size.height > 0 else { return }
        if !isAll { isComplete = false }
        if abs(size.height - self.size.height) > 1 || abs(size.width - self.size.width) > 1 {
            let isTurned = abs(size.width - self.size.width) > 1
            // In another width the same lines only break elsewhere. In the same width
            // there is more to read than before, at the end: it was folded, or not
            // laid out completely yet. What stood above stays known.
            // Less than before means that a remark went away. All of it was seen.
            if !isTurned, size.height > self.size.height { isComplete = false }
            if isTurned || size.height < self.size.height { reach = 0; lookAway() }
            self.size = size
        }
        guard !isComplete else { return }
        let lower = max(0, view.lowerBound), upper = min(size.height, view.upperBound)
        guard upper > lower else { lookAway(); return }
        // All of it at once. The gate itself waits long enough then.
        if lower <= 2, upper >= size.height - 2, isAll { isComplete = true; return }

        if let first = path.lastIndex(where: { now - $0.time >= 0.05 }) { path.removeFirst(first) }
        let window = view.upperBound - view.lowerBound
        let isSlow = path.first.map { abs(view.lowerBound - $0.top) * Self.glance <= window * max(now - $0.time, 0.001) } ?? false
        path.append(Step(time: now, top: view.lowerBound))
        guard isSlow, let start = since, let before = passing else {
            since = now
            passing = lower...upper
            return
        }
        let all = min(before.lowerBound, lower)...max(before.upperBound, upper)
        passing = all
        guard now - start >= Self.glance else { return }
        passing = lower...upper
        if all.lowerBound <= reach + 1 { reach = max(reach, all.upperBound) }
        isComplete = isAll && reach >= size.height - 2
    }

    /// It went out of view.
    mutating func lookAway() { since = nil; path = []; passing = nil }

    /// Something is in view that has not been there for long enough yet.
    func isWaiting(_ now: TimeInterval) -> Bool { !isComplete && (since.map { now - $0 < Self.glance } ?? false) }
}

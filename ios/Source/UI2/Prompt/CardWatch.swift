import SwiftUI
import UIKit

/// Watches where one card really is on the screen and tells the gate. It looks
/// at every picture while something moves, and not at all while nothing does.
@MainActor @Observable final class CardWatch {
    /// What the buttons of a card would answer in one update of the view.
    struct Mark: Equatable {
        var prompt: Prompt
        /// The option that asks for a second confirmation.
        var asking: Prompt.Option?
        /// Some of the text is folded away, not laid out yet, or not known at all.
        var isCut: Bool
        var spot: AnswerGate.Spot
        /// The plan as it stands on the card. It can come from the conversation.
        var plan: String?
        /// Something lies above the card.
        var isCovered = false
        var takesEveryTick = false
    }

    /// The request of which every line has been in view.
    private var whole: Prompt?
    /// The request of which some lines are still to be read.
    private var partial: Prompt?
    /// A list keeps cells that it took away, and SwiftUI goes on filling them. So a
    /// card can exist twice. Only the one that can be seen counts.
    @ObservationIgnored private let texts = NSHashTable<UIView>.weakObjects()
    @ObservationIgnored private let buttons = NSHashTable<UIView>.weakObjects()
    @ObservationIgnored private weak var decisions: Decisions?
    @ObservationIgnored private var mark: Mark?
    @ObservationIgnored private var seen = Seen()
    @ObservationIgnored private var last: Look?
    @ObservationIgnored private var link: CADisplayLink?
    @ObservationIgnored private var scroll: (view: UIScrollView, watches: [NSKeyValueObservation])?
    @ObservationIgnored private var quiet = 0
    /// When another request took the place of the last one.
    @ObservationIgnored private var renewed: TimeInterval = -.infinity
    var isRenewed: Bool { CACurrentMediaTime() - renewed < 1 }
    /// A panel is on its way down until then.
    @ObservationIgnored private var coveredUntil: TimeInterval = 0
    static let uncovering: TimeInterval = 0.45

    #if DEBUG
    var saysMore: Bool { mark.map { hasMore($0.prompt) } ?? false }
    /// All of the text stands above the buttons and on the screen.
    var fits: Bool { look().map { $0.text.minY >= $0.sight.minY && $0.text.maxY <= min($0.buttons.minY, $0.sight.maxY) } ?? false }
    var report: String {
        "seen \(seen.isComplete) up to \(seen.reach) of \(seen.size), \(look().map { "text \($0.text) buttons \($0.buttons) sight \($0.sight)" } ?? "not to be seen"), cut \(mark?.isCut ?? true), looks \(link != nil)"
    }
    #endif

    /// First line of the text in the window.
    var top: CGFloat? { Self.visible(texts).map { Self.drawn($0, in: $0.window ?? UIWindow()).minY } }

    /// It looks at every picture at the moment.
    var isLooking: Bool { link != nil }

    func hasSeen(_ prompt: Prompt) -> Bool { whole == prompt }
    /// Unlike the opposite of `hasSeen` not true before the first look, so that
    /// nothing flickers on a card that has just come up.
    func hasMore(_ prompt: Prompt) -> Bool { partial == prompt }

    /// Positions in the window, as they are drawn at this moment.
    private struct Look: Equatable {
        var text: CGRect
        var buttons: CGRect
        /// The part of the window in which the card can be seen.
        var sight: CGRect
        var isMoving: Bool

        /// A slide ends with a long rest of movement that nobody can see.
        func isLike(_ other: Self) -> Bool { hasPlace(of: other) && Self.near(sight, other.sight) }
        /// Something else can grow or shrink around the card while it stands.
        func hasPlace(of other: Self) -> Bool { Self.near(text, other.text) && Self.near(buttons, other.buttons) }

        private static func near(_ a: CGRect, _ b: CGRect) -> Bool {
            abs(a.minX - b.minX) < 0.5 && abs(a.minY - b.minY) < 0.5 && abs(a.maxX - b.maxX) < 0.5 && abs(a.maxY - b.maxY) < 0.5
        }
    }

    /// Called whenever the card is updated, before the new picture is shown.
    fileprivate func show(_ mark: Mark, for decisions: Decisions) {
        self.decisions = decisions
        guard mark != self.mark else { return }
        if let old = self.mark { decisions.gate.close(old.spot) }
        if mark.prompt != self.mark?.prompt || mark.plan != self.mark?.plan { seen = Seen() }
        if let old = self.mark, old.prompt.id != mark.prompt.id { renewed = CACurrentMediaTime() }
        if self.mark?.isCovered == true, !mark.isCovered { coveredUntil = CACurrentMediaTime() + Self.uncovering }
        self.mark = mark
        decisions.register(self, at: mark.spot)
        wake()
    }

    /// The card is on the screen, for the first time or again.
    fileprivate func arrive(_ probe: UIView, _ part: CardProbe.Part) {
        (part == .text ? texts : buttons).add(probe)
        if let mark { decisions?.register(self, at: mark.spot) }
        wake()
    }

    /// The card left the screen.
    fileprivate func leave() {
        guard !(texts.allObjects + buttons.allObjects).contains(where: { $0.window != nil }) else { return }
        stop()
        seen.lookAway()
        scroll = nil
        last = nil
        if let mark { decisions?.unregister(self, at: mark.spot) }
    }

    /// Something may have moved. Looks again until everything stands still.
    func wake() {
        quiet = 0
        guard link == nil, buttons.allObjects.contains(where: { $0.window != nil }) else { return }
        let target = LinkTarget { [weak self] in self?.tick() }
        let link = CADisplayLink(target: target, selector: #selector(LinkTarget.fire))
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    private func tick() {
        guard let decisions, let mark, let look = look() else {
            // A row that fades in cannot be seen for a moment.
            last = nil
            seen.lookAway()
            quiet += 1
            if let mark { decisions?.gate.close(mark.spot) }
            if quiet > 60, CACurrentMediaTime() > coveredUntil + 0.1 { stop() }
            return
        }
        let now = CACurrentMediaTime()
        // The same twice: the picture with it has been handed over in between.
        let stands = !look.isMoving && (last.map(look.hasPlace) ?? false), rests = stands && (last.map(look.isLike) ?? false)
        last = look
        note(look, now)
        if stands, scroll?.view.isDecelerating == true, let picture = picture(look) { decisions.gate.glided(picture, at: mark.spot, now: now) }
        else { decisions.gate.painted(stands ? picture(look) : nil, at: mark.spot, now: now) }
        quiet = rests ? quiet + 1 : 0
        // Open, or nothing more to see until something moves again.
        if quiet > 3, decisions.gate.isOpen(mark.spot, now: now) || picture(look) == nil && !seen.isWaiting(now) {
            stop()
        }
    }

    private func stop() {
        link?.invalidate()
        link = nil
    }

    /// What a button would answer right now. Measured again at the moment of the tap.
    func now() -> AnswerGate.Picture? {
        guard let look = look(), !look.isMoving else { return nil }
        return picture(look)
    }

    private func picture(_ look: Look) -> AnswerGate.Picture? {
        guard let mark, !mark.isCut, seen.isComplete, look.sight.intersects(look.buttons) else { return nil }
        // What a wider permission means stands above its button, in the same area.
        if mark.asking != nil, !look.sight.insetBy(dx: -2, dy: -2).contains(look.buttons) { return nil }
        return AnswerGate.Picture(prompt: mark.prompt, asking: mark.asking, place: look.buttons, takesEveryTick: mark.takesEveryTick)
    }

    /// Notes which lines are in view. Buttons that float over the text cover it.
    private func note(_ look: Look, _ now: TimeInterval) {
        // A column that waits beside the screen shows nothing.
        guard let mark, look.sight.width > 1, look.sight.intersects(look.text) || look.sight.intersects(look.buttons) else { seen.lookAway(); return }
        // The options of a question are part of it.
        let isQuestion = mark.prompt.kind == .choice
        let area = isQuestion ? look.text.union(look.buttons) : look.text
        let floor = isQuestion || look.buttons.minY >= area.maxY ? look.sight.maxY : min(look.sight.maxY, look.buttons.minY)
        let top = look.sight.minY - area.minY
        seen.look(top...max(top, floor - area.minY), at: area.size, isAll: !mark.isCut, now: now)
        let known = seen.isComplete ? mark.prompt : nil
        if whole != known { whole = known }
        let open = known == nil && !mark.isCut && (area.height > look.sight.height || !seen.isWaiting(now) && quiet > 2) ? mark.prompt : nil
        if partial != open, open != nil || known != nil { partial = open }
    }

    private func look() -> Look? {
        guard mark?.isCovered != true, CACurrentMediaTime() >= coveredUntil else { return nil }
        guard let buttons = Self.visible(buttons), let window = buttons.window, let text = Self.visible(texts), text.window === window else { return nil }
        // A sheet or a question of the system.
        if let above = window.rootViewController?.presentedViewController, !above.isBeingDismissed, !buttons.isDescendant(of: above.view) { return nil }
        follow(buttons)
        var sight = window.bounds
        if let scroll = scroll?.view {
            sight = sight.intersection(scroll.convert(scroll.bounds.inset(by: scroll.adjustedContentInset), to: window))
        }
        let drawn = Self.drawn(buttons, in: window), aim = buttons.convert(buttons.bounds, to: window)
        return Look(text: Self.drawn(text, in: window), buttons: drawn, sight: sight,
                    isMoving: abs(drawn.minX - aim.minX) > 1 || abs(drawn.minY - aim.minY) > 1)
    }

    private static func visible(_ probes: NSHashTable<UIView>) -> UIView? {
        probes.allObjects.first { probe in
            guard probe.window != nil else { return false }
            var view: UIView? = probe
            while let current = view {
                if current.isHidden || current.alpha < 0.05 { return false }
                view = current.superview
            }
            return true
        }
    }

    /// Where the render server has it, also in the middle of an animation.
    private static func drawn(_ view: UIView, in window: UIWindow) -> CGRect {
        guard let layer = view.layer.presentation(), let root = window.layer.presentation() else { return view.convert(view.bounds, to: window) }
        return layer.convert(layer.bounds, to: root)
    }

    private func follow(_ view: UIView) {
        var parent = view.superview
        while let current = parent, !(current is UIScrollView) || (current as? UIScrollView)?.isScrollEnabled == false { parent = current.superview }
        guard let found = parent as? UIScrollView, scroll?.view !== found else { return }
        let look: @MainActor () -> Void = { [weak self] in self?.wake() }
        scroll = (found, [
            found.observe(\.contentOffset) { _, _ in MainActor.assumeIsolated { look() } },
            found.observe(\.contentSize) { _, _ in MainActor.assumeIsolated { look() } }
        ])
    }

    @MainActor private final class LinkTarget: NSObject {
        let action: () -> Void
        init(_ action: @escaping () -> Void) { self.action = action }
        @objc func fire() { action() }
    }
}

/// Lies behind the text or the buttons of a card and says where they are.
struct CardProbe: UIViewRepresentable {
    enum Part { case text, buttons }
    let watch: CardWatch
    let part: Part
    let mark: CardWatch.Mark
    let decisions: Decisions

    func makeUIView(context: Context) -> ProbeView { ProbeView(watch, part) }
    func updateUIView(_ view: ProbeView, context: Context) {
        watch.show(mark, for: decisions)
    }

    final class ProbeView: UIView {
        private let watch: CardWatch
        private let part: Part

        init(_ watch: CardWatch, _ part: Part) {
            self.watch = watch
            self.part = part
            super.init(frame: .zero)
            isUserInteractionEnabled = false
            isAccessibilityElement = false
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard let window else { watch.leave(); return }
            FingerWatch.install(in: window)
            watch.arrive(self, part)
        }

        override func layoutSubviews() {
            super.layoutSubviews()
            watch.wake()
        }
    }
}

/// Knows when and where the finger came down. Watches only, never takes a touch.
@MainActor final class FingerWatch: UIGestureRecognizer, UIGestureRecognizerDelegate {
    private static var touch: AnswerGate.Touch?
    private static var isDown = false
    private static var lifted: TimeInterval = -.infinity

    /// The touch that caused the action that is running now, if a finger did.
    static var current: AnswerGate.Touch? {
        isDown || CACurrentMediaTime() - lifted < 0.15 ? touch : nil
    }

    /// Seconds since a finger was on the screen.
    static var rest: TimeInterval { isDown ? 0 : CACurrentMediaTime() - lifted }

    static func install(in window: UIWindow) {
        guard !(window.gestureRecognizers ?? []).contains(where: { $0 is FingerWatch }) else { return }
        let watch = FingerWatch(target: nil, action: nil)
        watch.cancelsTouchesInView = false
        watch.delaysTouchesBegan = false
        watch.delaysTouchesEnded = false
        watch.delegate = watch
        window.addGestureRecognizer(watch)
    }

    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }
    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldReceive touch: UITouch) -> Bool { true }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        super.touchesBegan(touches, with: event)
        guard let first = touches.max(by: { $0.timestamp < $1.timestamp }) else { return }
        Self.touch = .init(down: first.timestamp, point: first.location(in: view))
        Self.isDown = true
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) { lift(event) }
    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent) { lift(event) }

    private func lift(_ event: UIEvent) {
        let down = (event.allTouches ?? []).contains { $0.phase != .ended && $0.phase != .cancelled }
        if !down {
            Self.isDown = false
            Self.lifted = CACurrentMediaTime()
            state = .failed
        }
    }

    override func reset() {
        super.reset()
        if Self.isDown { Self.isDown = false; Self.lifted = CACurrentMediaTime() }
    }
}

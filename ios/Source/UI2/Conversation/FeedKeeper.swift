import SwiftUI
import UIKit

/// Keeps the feed where the reader expects it. SwiftUI lays the rows out, this
/// class only decides about the offset, in the same layout pass, so nothing
/// jumps: at the newest message it follows the end, while reading it stands
/// still, and older messages are added above without moving the page.
@MainActor @Observable final class FeedKeeper {
    /// The reader is away from the newest message.
    private(set) var isReading = false
    /// Close to the first message that is laid out.
    private(set) var isNearTop = false
    /// Where a waiting request stands in the feed. When it is longer than the
    /// screen, the feed rests at its first line instead of its last one.
    @ObservationIgnored var request: CGRect? {
        didSet {
            guard request != oldValue else { return }
            if request == nil, oldValue != nil { sticks = true }
            follow()
        }
    }
    /// Upper edge of the feed, where the header ends. What somebody reads stays
    /// where it is when the header grows or shrinks.
    @ObservationIgnored var top: CGFloat? {
        didSet { if let top, let oldValue, top != oldValue, !sticks { scroll?.contentOffset.y += top - oldValue } }
    }
    @ObservationIgnored private weak var scroll: UIScrollView?
    @ObservationIgnored private var watches: [NSKeyValueObservation] = []
    @ObservationIgnored private var height: CGFloat = 0
    @ObservationIgnored private var sticks = true
    @ObservationIgnored private var growsAbove = false
    @ObservationIgnored private var isMoving = false
    @ObservationIgnored private var marks: [String: WeakView] = [:]
    #if DEBUG
    @ObservationIgnored private let meter = ScrollMeter()
    #endif

    private struct WeakView { weak var view: UIView? }

    fileprivate func attach(_ view: UIScrollView) {
        guard scroll !== view else { return }
        scroll = view
        height = view.contentSize.height
        watches = [
            view.observe(\.contentSize) { [weak self] _, _ in MainActor.assumeIsolated { self?.resized() } },
            view.observe(\.bounds) { [weak self] _, _ in MainActor.assumeIsolated { self?.moved() } }
        ]
        follow()
        #if DEBUG
        meter.watch(view)
        #endif
    }

    fileprivate func attach(_ view: UIView, as name: String) { marks[name] = WeakView(view: view) }

    /// The next growth comes from older messages.
    func willAddAbove() { growsAbove = true }

    /// A row opens under the finger. Its line stays, even at the end of the feed.
    func hold() { sticks = false }

    func toEnd(animated: Bool = true) {
        sticks = true
        guard let scroll else { return }
        guard animated, !UIAccessibility.isReduceMotionEnabled else { follow(); return }
        // From far away only the last part is travelled, so nothing races past.
        let far = scroll.bounds.height * 1.5
        if end(scroll) - scroll.contentOffset.y > far { scroll.contentOffset.y = end(scroll) - far }
        glide { self.end(scroll) } completion: { self.follow() }
    }

    /// Brings a marked row to the top of the page. False: it is not laid out.
    @discardableResult func show(_ name: String) -> Bool {
        guard let scroll, let view = marks[name]?.view, view.window != nil else { return false }
        let target = { [weak view] () -> CGFloat in
            guard let view else { return scroll.contentOffset.y }
            let y = view.convert(CGPoint.zero, to: scroll).y - scroll.adjustedContentInset.top - Space.s
            return min(max(-scroll.adjustedContentInset.top, y), self.end(scroll))
        }
        sticks = false
        guard !UIAccessibility.isReduceMotionEnabled else { scroll.contentOffset.y = target(); report(); return true }
        glide(target) { self.report() }
        return true
    }

    private func glide(_ target: @escaping () -> CGFloat, completion: @escaping () -> Void) {
        guard let scroll else { return }
        isMoving = true
        UIView.animate(withDuration: 0.4, delay: 0, usingSpringWithDamping: 0.95, initialSpringVelocity: 0, options: [.allowUserInteraction, .beginFromCurrentState]) {
            scroll.contentOffset.y = target()
        } completion: { _ in
            self.isMoving = false
            completion()
        }
    }

    private func end(_ scroll: UIScrollView) -> CGFloat {
        let top = -scroll.adjustedContentInset.top
        let end = max(top, scroll.contentSize.height + scroll.adjustedContentInset.bottom - scroll.bounds.height)
        guard let request, request.minY - 8 + top < end else { return end }
        return max(top, request.minY - 8 + top)
    }

    private func follow() {
        guard let scroll, sticks, !scroll.isTracking, !scroll.isDecelerating, !isMoving else { return }
        let target = end(scroll)
        if abs(scroll.contentOffset.y - target) > 0.5 { scroll.contentOffset.y = target }
    }

    private func resized() {
        guard let scroll else { return }
        let growth = scroll.contentSize.height - height
        height = scroll.contentSize.height
        if growsAbove, growth != 0 {
            growsAbove = false
            // Works under a finger and while the page still rolls.
            if !sticks || scroll.isTracking || scroll.isDecelerating { scroll.contentOffset.y += growth }
        }
        follow()
        report()
    }

    private func moved() {
        guard let scroll else { return }
        if scroll.isTracking || scroll.isDragging || scroll.isDecelerating {
            isMoving = false
            let rest = end(scroll) - scroll.contentOffset.y
            sticks = rest < 24 && (request == nil || rest > -24)
        } else { follow() }
        report()
    }

    private func report() {
        guard let scroll, scroll.bounds.height > 0 else { return }
        let away = !isMoving && end(scroll) - scroll.contentOffset.y > 90
        // Three screens ahead, so that older messages are there before the reader.
        let near = scroll.contentOffset.y + scroll.adjustedContentInset.top < max(1400, scroll.bounds.height * 2.5) && scroll.contentSize.height > 0
        guard away != isReading || near != isNearTop else { return }
        // Not during the layout pass that brought us here.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.isReading != away { self.isReading = away }
            if self.isNearTop != near { self.isNearTop = near }
        }
    }
}

/// Placed inside of a `ScrollView`, hands its UIKit view to the keeper.
struct FeedProbe: UIViewRepresentable {
    let keeper: FeedKeeper
    /// Marks a row that can be shown again. nil: the scroll view itself.
    var name: String?

    func makeUIView(context: Context) -> ProbeView { ProbeView(keeper) }
    func updateUIView(_ view: ProbeView, context: Context) {
        if let name { keeper.attach(view, as: name) }
    }

    final class ProbeView: UIView {
        private let keeper: FeedKeeper
        init(_ keeper: FeedKeeper) {
            self.keeper = keeper
            super.init(frame: .zero)
            isUserInteractionEnabled = false
            isAccessibilityElement = false
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            var view = superview
            while let current = view, !(current is UIScrollView) { view = current.superview }
            if let scroll = view as? UIScrollView { keeper.attach(scroll) }
        }
    }
}

#if DEBUG
/// `--meter`: logs how evenly pictures follow each other while the feed moves.
/// “SCROLL 212 frames, 1 late, worst 22 ms” after every movement.
@MainActor private final class ScrollMeter: NSObject {
    private weak var scroll: UIScrollView?
    private var link: CADisplayLink?
    private var last: CFTimeInterval = 0
    private var offset: CGFloat = 0
    private var frames = 0, late = 0, still = 0
    private var worst: Double = 0

    func watch(_ view: UIScrollView) {
        guard ProcessInfo.processInfo.arguments.contains("--meter") else { return }
        scroll = view
        link?.invalidate()
        let link = CADisplayLink(target: self, selector: #selector(tick))
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    @objc private func tick(_ link: CADisplayLink) {
        guard let scroll else { link.invalidate(); return }
        let gap = link.timestamp - last, step = link.duration
        last = link.timestamp
        let moves = scroll.isDragging || scroll.isDecelerating || abs(scroll.contentOffset.y - offset) > 0.5
        offset = scroll.contentOffset.y
        if moves {
            still = 0
            frames += 1
            if frames > 1 {
                worst = max(worst, gap)
                if gap > step * 1.5 { late += Int((gap / step).rounded()) - 1 }
            }
        } else if frames > 0 {
            still += 1
            guard still > 12 else { return }
            NSLog("SCROLL %d frames, %d late, worst %.0f ms", frames, late, worst * 1000)
            frames = 0; late = 0; worst = 0; still = 0
        }
    }
}
#endif

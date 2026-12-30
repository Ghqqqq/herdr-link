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
    private(set) var isNearBottom = false
    private(set) var returns = 0
    /// Where a waiting request stands in the feed. When it is longer than the
    /// screen, the feed rests at its first line instead of its last one.
    @ObservationIgnored var request: CGRect? {
        didSet {
            guard request != oldValue else { return }
            // Settled, also on the Mac. Whoever reads further up stays there.
            if request == nil, oldValue != nil, !isReading { sticks = true }
            follow()
        }
    }
    /// Upper edge of the feed, where the header ends. What somebody reads stays
    /// where it is when the header grows or shrinks.
    @ObservationIgnored var top: CGFloat? {
        didSet {
            guard let top, let oldValue, top != oldValue, wanted == nil else { return }
            if sticks {
                coming = scroll.map { ($0.bounds.height, top - oldValue) }
                follow()
                return DispatchQueue.main.async { [weak self] in self?.coming = nil; self?.follow() }
            }
            scroll?.contentOffset.y += top - oldValue
            shift = (top - oldValue, CACurrentMediaTime())
        }
    }
    /// The page gets its new height only after the header has moved, and tells nobody. The end has to be right in the same picture.
    @ObservationIgnored private var coming: (height: CGFloat, less: CGFloat)?
    /// Not everything down to the newest message is laid out yet, so the end is not the end.
    @ObservationIgnored var isPart = false {
        didSet { if oldValue != isPart { report() } }
    }
    @ObservationIgnored private weak var scroll: UIScrollView?
    @ObservationIgnored private var watches: [NSKeyValueObservation] = []
    @ObservationIgnored private var sticks = true
    @ObservationIgnored private var expandingAtEnd = false
    private static let readingDistance: CGFloat = 90
    @ObservationIgnored private var anchor: String?
    @ObservationIgnored private var isMoving = false
    /// The page follows its rows just now, and only some of them have said where they are.
    @ObservationIgnored private var isShifting = false
    @ObservationIgnored private var marks: [String: WeakView] = [:]
    /// The words that somebody looked for. One message can have them many times.
    @ObservationIgnored private let words = NSHashTable<FeedProbe.ProbeView>.weakObjects()
    /// Where the rows are in the feed, and where the upper edge of the page was last.
    @ObservationIgnored private var rows: [String: CGRect] = [:]
    @ObservationIgnored private var edge: CGFloat = 0
    @ObservationIgnored private var width: CGFloat = 0
    /// How far a header that has just grown has moved the page. A fold does both.
    @ObservationIgnored private var shift: (by: CGFloat, at: CFTimeInterval) = (0, 0)
    /// Kept in its place while everything is laid out again.
    @ObservationIgnored private var wanted: Spot?
    @ObservationIgnored private var wish = 0
    @ObservationIgnored private var asked: CFTimeInterval = 0
    #if DEBUG
    var measured: [String: CGRect] { rows }
    var viewport: UIScrollView? { scroll }
    @ObservationIgnored private let meter = ScrollMeter()
    #endif

    private struct WeakView { weak var view: UIView? }

    /// A place to read: a row, and how much of it has gone above the page.
    struct Spot: Equatable {
        var row: String
        var depth: CGFloat
        var height: CGFloat

        /// The same words in a row that is higher or lower now: another width, or no longer open.
        func depth(in now: CGFloat) -> CGFloat {
            guard height > 0, depth > 0 else { return depth }
            return depth < height ? depth * now / height : now + depth - height
        }
    }

    /// The row at the upper edge of the page. nil: at the newest message.
    var spot: Spot? { isReading ? atEdge : nil }

    private var atEdge: Spot? {
        if let wanted { return wanted }
        guard let row = rows.filter({ $0.value.minY <= edge }).max(by: { $0.value.minY < $1.value.minY }) ?? rows.min(by: { $0.value.minY < $1.value.minY }) else { return nil }
        return Spot(row: row.key, depth: edge - row.value.minY, height: row.value.height)
    }

    /// Goes there as soon as that row is laid out, before the first picture.
    func restore(_ spot: Spot) {
        expandingAtEnd = false
        sticks = false
        isReading = true
        want(spot)
    }

    /// Lines break elsewhere, after a fold: the same words stay at the top, not the same distance.
    /// Whatever hears of it first asks for this, while the rest is still as it was.
    private func keepWords() {
        guard !sticks else { return }
        let now = CACurrentMediaTime()
        if wanted == nil, now - shift.at < 0.5 { edge -= shift.by; shift.by = 0 }
        if wanted == nil || now - asked > 0.1, let spot { want(spot) }
    }

    /// The first layout after a fold is not always the last one. A finger ends it earlier.
    private func want(_ spot: Spot) {
        wanted = spot
        asked = CACurrentMediaTime()
        settle()
        wish += 1
        let mine = wish
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { [weak self] in
            guard let self, self.wish == mine else { return }
            self.wanted = nil
            self.report()
        }
    }

    func place(_ row: String, at frame: CGRect) {
        if let old = rows[row], abs(old.width - frame.width) > 1 { keepWords() }
        if anchor == row, let old = rows[row] {
            anchor = nil
            if wanted == nil, !sticks, abs(frame.minY - old.minY) > 0.5 {
                isShifting = true
                scroll?.contentOffset.y += frame.minY - old.minY
                isShifting = false
            }
        }
        rows[row] = frame
        if wanted?.row == row { settle() }
    }

    /// Rows have gone. The others move, and say again where they are.
    func forgetRows() { rows = [:]; anchor = nil }
    func forget(_ row: String) { rows[row] = nil }
    var hasRows: Bool { !rows.isEmpty }
    func height(of row: String) -> CGFloat { rows[row]?.height ?? 0 }
    var room: CGFloat? { scroll?.bounds.height }

    private func settle() {
        guard let wanted, let scroll, let row = rows[wanted.row] else { return }
        let y = row.minY + wanted.depth(in: row.height) - scroll.adjustedContentInset.top
        if abs(scroll.contentOffset.y - y) > 0.5 { scroll.contentOffset.y = y }
    }

    fileprivate func attach(_ view: UIScrollView) {
        guard scroll !== view else { return }
        scroll = view
        watches = [
            view.observe(\.contentSize) { [weak self] _, _ in MainActor.assumeIsolated { self?.resized() } },
            view.observe(\.bounds) { [weak self] _, _ in MainActor.assumeIsolated { self?.moved() } }
        ]
        follow()
        settle()
        #if DEBUG
        meter.watch(view)
        #endif
    }

    /// The one before can still be on its way out. So a mark that moves has the name of its row.
    fileprivate func attach(_ view: UIView, as name: String) {
        if marks[name] == nil { marks = marks.filter { $0.value.view != nil } }
        marks[name] = WeakView(view: view)
    }

    fileprivate func attachWords(_ view: FeedProbe.ProbeView) { words.add(view) }

    /// How far below the beginning of a marked row the words are that somebody looked for, the first ones that can be
    /// seen. A long line of code moves sideways to them. nil: no text of it has them.
    func depth(ofWordsIn name: String) -> CGFloat? {
        guard let scroll, let row = marks[name]?.view, row.window != nil else { return nil }
        let places = words.allObjects.filter { $0.isDescendant(of: scroll) }.map { (view: $0, y: $0.convert(CGPoint.zero, to: row).y) }
        guard let first = places.min(by: { ($0.view.isBehind == true ? 1 : 0, $0.y) < ($1.view.isBehind == true ? 1 : 0, $1.y) }) else { return nil }
        var view = first.view.superview
        while let current = view, current !== scroll {
            view = current.superview
            guard let side = current as? UIScrollView else { continue }
            let x = first.view.convert(CGPoint.zero, to: side).x
            // The key that copies the code lies over the end of the line.
            if x < side.bounds.minX || x > side.bounds.maxX - 80 { side.contentOffset.x = max(0, min(side.contentSize.width - side.bounds.width, x - side.bounds.width * 0.3)) }
        }
        return first.y
    }

    /// Both ends can change in one pass. Only the movement of the
    /// retained row, not the change of total height, belongs above the eye.
    func willMoveRows() { anchor = sticks ? nil : atEdge?.row }

    /// A large expansion stays under the finger. A small one keeps following the end.
    func hold(expanding: Bool = false) {
        expandingAtEnd = expanding && sticks && !isPart
        sticks = false
        wanted = nil
    }

    func toEnd(animated: Bool = true) {
        expandingAtEnd = false
        sticks = true
        wanted = nil
        anchor = nil
        if isPart { returns += 1 }
        guard let scroll else { return }
        guard animated, !UIAccessibility.isReduceMotionEnabled else { follow(); report(); return }
        // From far away only the last part is travelled, so nothing races past.
        let far = scroll.bounds.height * 1.5
        if end(scroll) - scroll.contentOffset.y > far { scroll.contentOffset.y = end(scroll) - far }
        glide { self.end(scroll) } completion: { self.follow() }
    }

    /// Brings a marked row to the top of the page, or a place `below` its beginning. False: it is not laid out.
    @discardableResult func show(_ name: String, below: CGFloat = 0, animated: Bool = true) -> Bool {
        guard let scroll, let view = marks[name]?.view, view.window != nil else { return false }
        let target = { [weak view] () -> CGFloat in
            guard let view else { return scroll.contentOffset.y }
            let y = view.convert(CGPoint.zero, to: scroll).y - scroll.adjustedContentInset.top - Space.s + below
            return min(max(-scroll.adjustedContentInset.top, y), self.end(scroll))
        }
        hold()
        guard animated, !UIAccessibility.isReduceMotionEnabled else {
            scroll.contentOffset.y = target()
            // Close to the end the page goes on following it.
            if !animated { sticks = end(scroll) - scroll.contentOffset.y < 24 }
            report()
            return true
        }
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
        let height = scroll.bounds.height - (coming?.height == scroll.bounds.height ? coming?.less ?? 0 : 0)
        let end = max(top, scroll.contentSize.height + scroll.adjustedContentInset.bottom - height)
        guard let request, request.minY - 8 + top < end else { return end }
        return max(top, request.minY - 8 + top)
    }

    private func follow() {
        guard let scroll, sticks, !scroll.isTracking, !scroll.isDecelerating, !isMoving else { return }
        let target = end(scroll)
        if abs(scroll.contentOffset.y - target) > 0.5 { scroll.contentOffset.y = target }
    }

    private func resized() {
        if expandingAtEnd, let scroll {
            expandingAtEnd = false
            sticks = end(scroll) - scroll.contentOffset.y <= Self.readingDistance
        }
        follow()
        settle()
        report()
    }

    private func moved() {
        guard let scroll, scroll.window != nil else { return }
        if scroll.isDragging { wanted = nil }
        if scroll.bounds.width != width {
            // Heard late, after a fold. The rows have said it themselves, or will do so.
            if width > 0, !isShifting { keepWords() }
            width = scroll.bounds.width
        }
        edge = scroll.contentOffset.y + scroll.adjustedContentInset.top
        if scroll.isTracking || scroll.isDragging || scroll.isDecelerating {
            expandingAtEnd = false
            isMoving = false
            let rest = end(scroll) - scroll.contentOffset.y
            sticks = !isPart && rest < 24 && (request == nil || rest > -24)
        } else { follow() }
        report()
    }

    private func report() {
        guard let scroll, scroll.bounds.height > 0 else { return }
        let away = wanted != nil || isPart && !sticks || !isMoving && end(scroll) - scroll.contentOffset.y > Self.readingDistance
        // Three screens ahead, so that older messages are there before the reader.
        // During a jump the offset already names the destination. Let the
        // spring get there before laying out more messages above it.
        let near = (!isMoving || sticks) && scroll.contentOffset.y + scroll.adjustedContentInset.top < max(1400, scroll.bounds.height * 2.5) && scroll.contentSize.height > 0
        let below = isPart && scroll.contentSize.height - scroll.bounds.maxY < max(1400, scroll.bounds.height * 2.5)
        guard away != isReading || near != isNearTop || below != isNearBottom else { return }
        // Not during the layout pass that brought us here.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.isReading != away { self.isReading = away }
            if self.isNearTop != near { self.isNearTop = near }
            if self.isNearBottom != below { self.isNearBottom = below }
        }
    }
}

/// Placed inside of a `ScrollView`, hands its UIKit view to the keeper.
struct FeedProbe: UIViewRepresentable {
    let keeper: FeedKeeper
    /// Marks a row that can be shown again. nil: the scroll view itself.
    var name: String?
    /// Marks words that somebody looked for, and whether they cannot be seen there.
    var isBehind: Bool?

    func makeUIView(context: Context) -> ProbeView { ProbeView(keeper, isBehind: isBehind) }
    func updateUIView(_ view: ProbeView, context: Context) {
        if let name { keeper.attach(view, as: name) }
        if isBehind != nil {
            view.isBehind = isBehind
            keeper.attachWords(view)
        }
    }

    final class ProbeView: UIView {
        private let keeper: FeedKeeper
        fileprivate(set) var isBehind: Bool?
        init(_ keeper: FeedKeeper, isBehind: Bool? = nil) {
            self.keeper = keeper
            self.isBehind = isBehind
            super.init(frame: .zero)
            isUserInteractionEnabled = false
            isAccessibilityElement = false
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func didMoveToWindow() {
            super.didMoveToWindow()
            // Words in code are inside of a second scroll view, and that is not the page.
            guard isBehind == nil else { return }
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

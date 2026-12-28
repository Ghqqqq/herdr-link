import UIKit

#if DEBUG
/// `--meter`: measures from the moment a finger leaves the glass to the first
/// visible change (0 when something changed while it was still down), and until
/// the action has been handed to the render server.
/// Watches only, never takes a touch. Compares small pictures of the window, so
/// it costs time itself: the true values are a little better.
@MainActor final class TapMeter: UIGestureRecognizer, UIGestureRecognizerDelegate {
    /// Square points that must look different. Less is an animal that walks or a
    /// sign that turns.
    static let threshold = 700.0

    static func install(in window: UIWindow) {
        guard window.gestureRecognizers?.contains(where: { $0 is TapMeter }) != true else { return }
        let meter = TapMeter(target: nil, action: nil)
        meter.cancelsTouchesInView = false
        meter.delaysTouchesEnded = false
        meter.delegate = meter
        window.addGestureRecognizer(meter)
        window.addSubview(meter.label)
    }

    /// Where a test reads the last result: “change commit”, in milliseconds.
    private let label: UILabel = {
        let label = UILabel(frame: CGRect(x: 0, y: 0, width: 2, height: 2))
        label.accessibilityIdentifier = "meter"
        label.accessibilityLabel = "-"
        label.isAccessibilityElement = true
        label.isUserInteractionEnabled = false
        return label
    }()
    private var began: TimeInterval = 0
    private var ended: TimeInterval?
    private var before: [UInt8] = []
    private var link: CADisplayLink?
    private var change: Double?
    private var commit: Double?
    /// What one picture takes. A full terminal is slow to copy, and that is no wait of the user.
    private var cost = 0.0

    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        super.touchesBegan(touches, with: event)
        guard link == nil else { return }
        began = touches.first?.timestamp ?? CACurrentMediaTime()
        before = picture()
        change = nil
        commit = nil
        cost = 0
        ended = nil
        label.accessibilityLabel = "-"
        let link = CADisplayLink(target: self, selector: #selector(look(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) {
        super.touchesEnded(touches, with: event)
        let ended = touches.first?.timestamp ?? CACurrentMediaTime()
        self.ended = ended
        // Core Animation hands the new layer tree over when the run loop is about
        // to sleep, at order 2000000. This runs right after it.
        let observer = CFRunLoopObserverCreateWithHandler(nil, CFRunLoopActivity.beforeWaiting.rawValue, false, 2_000_001) { [weak self] _, _ in
            MainActor.assumeIsolated { self?.commit = (CACurrentMediaTime() - ended) * 1000 }
        }
        CFRunLoopAddObserver(CFRunLoopGetMain(), observer, .commonModes)
        state = .failed
    }

    @objc private func look(_ link: CADisplayLink) {
        let age = CACurrentMediaTime() - began
        // Once the finger is up nothing can look different before the app has handed over
        // its work. A picture holds the app up for 25 ms, on an open Duo for 50, so none is
        // taken in this time: it would measure itself.
        if change == nil, ended == nil || commit != nil {
            let start = CACurrentMediaTime()
            if differs(picture()) { change = link.timestamp }
            cost = max(cost, (CACurrentMediaTime() - start) * 1000)
        }
        guard (change != nil && commit != nil) || age > 1.5 else { return }
        link.invalidate()
        self.link = nil
        let wait = change.map { max(0, $0 - (ended ?? $0)) * 1000 } ?? -1
        let text = String(format: "%.0f %.0f", wait, commit ?? -1)
        label.accessibilityLabel = text
        NSLog("METER change %@ ms, one picture %.0f ms", text, cost)
    }

    private func picture() -> [UInt8] {
        guard let window = view else { return [] }
        let width = 160, height = max(1, Int(160 * window.bounds.height / max(1, window.bounds.width)))
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        bytes.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                          space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return }
            UIGraphicsPushContext(context)
            context.translateBy(x: 0, y: CGFloat(height))
            context.scaleBy(x: CGFloat(width) / window.bounds.width, y: -CGFloat(height) / window.bounds.height)
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: false)
            UIGraphicsPopContext()
        }
        return bytes
    }

    private func differs(_ now: [UInt8]) -> Bool {
        guard now.count == before.count, !now.isEmpty else { return true }
        var changed = 0
        for index in stride(from: 0, to: now.count, by: 4)
        where abs(Int(now[index]) - Int(before[index])) + abs(Int(now[index + 1]) - Int(before[index + 1])) + abs(Int(now[index + 2]) - Int(before[index + 2])) > 12 {
            changed += 1
        }
        guard let size = view?.bounds.size else { return false }
        return Double(changed) * Double(size.width * size.height) / Double(now.count / 4) > Self.threshold
    }
}
#endif

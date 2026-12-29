import XCTest

/// XCTest can wait a whole second before its first look.
func eventually(_ seconds: TimeInterval, _ holds: () -> Bool) -> Bool {
    let end = ContinuousClock.now + .seconds(seconds)
    while !holds() {
        let left = ContinuousClock.now.duration(to: end) / .seconds(1)
        if left <= 0 { return false }
        // XCTest delivers app state changes on this run loop.
        RunLoop.current.run(until: Date(timeIntervalSinceNow: min(0.1, left)))
    }
    return true
}

/// Common steps for tests that walk through the whole app.
class WalkCase: XCTestCase {
    let app = XCUIApplication()

    enum Pose: String, CaseIterable { case outer, wide, tall }

    override func setUpWithError() throws {
        continueAfterFailure = false
        if hasHinge { pose(.outer) } else { XCUIDevice.shared.orientation = .portrait }
    }

    override func tearDownWithError() throws {
        app.terminate()
        if hasHinge { pose(.outer) } else { XCUIDevice.shared.orientation = .portrait }
    }

    var hasHinge: Bool {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { return XCUIDevice.shared.hinge != nil }
        #endif
        return false
    }

    func needsHinge() throws { if !hasHinge { throw XCTSkip("Needs the Duo simulator") } }

    func pose(_ pose: Pose) {
        #if targetEnvironment(simulator) && compiler(>=6.4)
        if #available(iOS 27.1, *) { XCUIDevice.shared.hinge?.angle = pose == .outer ? 0 : .pi }
        #endif
        XCUIDevice.shared.orientation = pose == .tall ? .landscapeRight : .portrait
        if app.state == .runningForeground { settle() }
    }

    /// Lets a fold or a slide finish.
    func settle(_ seconds: TimeInterval = 0.8) { Thread.sleep(forTimeInterval: seconds) }

    func launch(_ arguments: String..., latency: Int = 600) {
        app.launchArguments = ["--demo", "--latency", String(latency)] + arguments
        app.launch()
    }

    /// The home key on a Duo can leave the app in front.
    func backgroundApp(file: StaticString = #filePath, line: UInt = #line) {
        if hasHinge { XCUIApplication(bundleIdentifier: "com.apple.Preferences").activate() } else { XCUIDevice.shared.press(.home) }
        XCTAssertTrue(eventually(6) { [.runningBackground, .runningBackgroundSuspended].contains(app.state) },
                      "The app did not go into the background", file: file, line: line)
    }

    func item(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }

    func labelled(_ part: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", part)).firstMatch
    }

    @discardableResult
    func wait(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let element = item(id)
        XCTAssertTrue(element.appears(within: seconds), "\(id) is missing", file: file, line: line)
        return element
    }

    func tap(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        reachable(id, file: file, line: line)
        item(id).tapAtRest()
    }

    func reachable(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        let element = item(id)
        let hit = eventually(seconds) { element.exists && element.isHittable }
        if !hit { capture("unreachable-\(id)") }
        XCTAssertTrue(hit, "\(id) cannot be reached", file: file, line: line)
    }

    func gone(_ id: String, _ seconds: TimeInterval = 6, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(item(id).disappears(within: seconds), "\(id) is still there", file: file, line: line)
    }

    /// Scrolls the inbox until a row can be touched.
    func find(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        wait("inboxTitle", file: file, line: line)
        for _ in 0..<8 {
            if item(id).exists && item(id).isHittable { break }
            app.swipeUp()
        }
        reachable(id, file: file, line: line)
    }

    /// Drags the content of a panel up, slowly, until this can be touched above the keyboard.
    func reach(_ id: String, file: StaticString = #filePath, line: UInt = #line) {
        for _ in 0..<16 {
            if item(id).isHittable { break }
            let bar = item("panelDone").frame
            let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: app.frame.midX - 60, dy: bar.maxY + 50))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -60)), withVelocity: .slow, thenHoldForDuration: 0.2)
            settle(0.5)
        }
        XCTAssertTrue(item(id).isHittable, "\(id) cannot be reached", file: file, line: line)
    }

    func capture(_ name: String) {
        let picture = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: picture)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if let folder = ProcessInfo.processInfo.environment["HL_SHOTS"] {
            try? picture.pngRepresentation.write(to: URL(fileURLWithPath: folder).appending(path: name + ".png"))
        }
    }
}

extension XCUIElement {
    func appears(within seconds: TimeInterval) -> Bool { eventually(seconds) { exists } }
    func disappears(within seconds: TimeInterval) -> Bool { eventually(seconds) { !exists } }

    func matches(_ rule: NSPredicate, within seconds: TimeInterval) -> Bool {
        eventually(seconds) { exists && rule.evaluate(with: self) }
    }

    /// The answer gate measures from the last movement, before the finger goes down.
    func stands(within seconds: TimeInterval = 4, for calm: Duration = .milliseconds(400)) -> Bool {
        var place = CGRect.null, since = ContinuousClock.now
        return eventually(seconds) {
            let here = exists && isHittable ? frame : .null
            if here != place { place = here; since = .now }
            return !here.isEmpty && since.duration(to: .now) >= calm
        }
    }

    /// A panel or a menu on its way in lets a tap go by, and its keys already say
    /// where they will be. Nobody taps that early.
    func tapAtRest() {
        _ = stands(within: 3, for: .milliseconds(650))
        tap()
    }

    /// Types, and waits until the keyboard on the screen stands still. A simulator
    /// can take it away after typed text and bring it back a moment later, and a
    /// tap in between lands where the button was.
    func enter(_ text: String) {
        typeText(text)
        let keyboard = XCUIApplication().keyboards.firstMatch
        var last = CGRect.null, calm = 0
        Thread.sleep(forTimeInterval: 0.6)
        for _ in 0..<12 where calm < 2 {
            let frame = keyboard.exists ? keyboard.frame : .zero
            calm = frame == last ? calm + 1 : 0
            last = frame
            Thread.sleep(forTimeInterval: 0.25)
        }
    }
}

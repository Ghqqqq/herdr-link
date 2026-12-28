import XCTest

/// Drives the app from a script in HL_LOOK and saves pictures, for looking at
/// states that need touches. Steps are separated by “;”, for example
/// `open t_long; down 3; tap latest; shot end`. Skipped without a script.
final class TalkLook: XCTestCase {
    func testLook() throws {
        let values = ProcessInfo.processInfo.environment
        guard let script = values["HL_LOOK"] else { throw XCTSkip("Only with a script") }
        continueAfterFailure = true
        let app = XCUIApplication()
        let folder = URL(fileURLWithPath: values["HL_SHOTS"] ?? NSTemporaryDirectory())
        var look = "dark", extra: [String] = []
        func one(_ id: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: id).firstMatch }
        func named(_ text: String) -> XCUIElement {
            app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
        }
        for step in script.split(separator: ";").map({ $0.trimmingCharacters(in: .whitespaces) }) where !step.isEmpty {
            let parts = step.split(separator: " ", maxSplits: 1).map(String.init), rest = parts.count > 1 ? parts[1] : ""
            switch parts[0] {
            case "look": look = rest
            case "with": extra = rest.split(separator: " ").map(String.init)
            case "open":
                app.launchArguments = ["--fixture-port", values["HL_PORT"] ?? "19711", "--screen", "session", "--session", rest, "--appearance", look] + extra
                app.launch()
                _ = one("sessionTitle").waitForExistence(timeout: 8)
                Thread.sleep(forTimeInterval: 1.6)
            case "inbox":
                app.launchArguments = ["--fixture-port", values["HL_PORT"] ?? "19711", "--appearance", look] + extra
                app.launch()
                _ = one("inboxTitle").waitForExistence(timeout: 8)
                Thread.sleep(forTimeInterval: Double(rest) ?? 2.5)
            case "up", "down", "fastup", "fastdown", "left":
                for _ in 0..<(Int(rest) ?? 1) {
                    switch parts[0] {
                    case "up": app.swipeUp(velocity: .slow)
                    case "down": app.swipeDown(velocity: .slow)
                    case "fastup": app.swipeUp(velocity: .fast)
                    case "left": app.swipeLeft()
                    default: app.swipeDown(velocity: .fast)
                    }
                }
            case "tap": one(rest).tap()
            case "text": named(rest).tap()
            case "hold": named(rest).press(forDuration: 1.0)
            case "swipeon": named(rest).swipeLeft()
            case "type": one("draft").tap(); one("draft").typeText(rest.replacingOccurrences(of: "\\n", with: "\n"))
            case "key": app.typeKey(rest == "escape" ? .escape : .return, modifierFlags: rest == "shift" ? .shift : [])
            case "letter": app.typeKey(rest, modifierFlags: [])
            case "value": print("FRAME value", (one("draft").value as? String ?? "").debugDescription)
            case "wait": Thread.sleep(forTimeInterval: Double(rest) ?? 1)
            case "shot":
                Thread.sleep(forTimeInterval: 0.6)
                try XCUIScreen.main.screenshot().pngRepresentation.write(to: folder.appending(path: rest + ".png"))
            case "fold":
                #if targetEnvironment(simulator) && compiler(>=6.4)
                if #available(iOS 27.1, *) { XCUIDevice.shared.hinge?.angle = rest == "outer" ? 0 : .pi }
                #endif
                XCUIDevice.shared.orientation = rest == "tall" ? .landscapeRight : .portrait
                Thread.sleep(forTimeInterval: 1.2)
            case "dump": print(app.debugDescription)
            case "frame": print("FRAME", rest, one(rest).frame)
            default: XCTFail("Unknown step \(step)")
            }
        }
    }
}

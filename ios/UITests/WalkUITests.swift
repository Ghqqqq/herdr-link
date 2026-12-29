import XCTest

/// Walks through every screen in every pose at a round trip of 600 milliseconds
/// and measures how long a finger waits for the first change on the screen.
final class WalkUITests: WalkCase {
    private var results: [(pose: String, step: String, change: Int, commit: Int)] = []

    /// 100 is what a person still feels as immediate. The meter itself and a busy
    /// Mac cost some of it, so the test only fails beyond that.
    private let limit = 150
    /// The first keyboard and the first terminal are started by the system.
    private let slow: Set<String> = ["点输入框", "打开终端"]
    /// Known to be slower than the rest: a row of keys that grows, and the largest
    /// panel. Measured 150 to 220 in a Debug build. They must not get worse.
    private let known: Set<String> = ["方向键", "新任务"]

    private func measured(_ step: String, _ id: String, in pose: String, file: StaticString = #filePath, line: UInt = #line) {
        tap(id, file: file, line: line)
        read(step, in: pose)
    }

    private func read(_ step: String, in pose: String) {
        let meter = item("meter")
        _ = meter.matches(NSPredicate(format: "label != '-'"), within: 3)
        let parts = meter.label.split(separator: " ").compactMap { Int($0) }
        results.append((pose, step, parts.first ?? -1, parts.last ?? -1))
    }

    /// A new start forgets the orientation.
    private func start(_ pose: String, _ arguments: String...) {
        app.launchArguments = ["--demo", "--latency", "600", "--meter"] + arguments
        app.launch()
        if pose == "landscape" {
            XCUIDevice.shared.orientation = .portrait
            XCUIDevice.shared.orientation = .landscapeLeft
            settle()
        }
    }

    /// On a phone on its side a button can lie under the bar at the bottom. XCUITest
    /// finds a strip of it to tap, but nobody can see it, so the request is not answered.
    /// The same goes for a card that ends below the screen, which says so under its buttons.
    private func uncover(_ id: String) {
        func isCovered() -> Bool {
            let bar = item("newTask").frame, button = item(id).frame
            let hints = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH '看完才能'")).allElementsBoundByIndex
            if hints.contains(where: { $0.frame.minY >= button.minY && $0.frame.minY < button.maxY + 80 }) { return true }
            return !item(id).isHittable || button.maxX > bar.minX && button.minX < bar.maxX && button.maxY > bar.minY - 8
        }
        for _ in 0..<6 {
            if !isCovered() { break }
            let from = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.7))
            from.press(forDuration: 0.05, thenDragTo: from.withOffset(CGVector(dx: 0, dy: -90)), withVelocity: .slow, thenHoldForDuration: 0.2)
            settle()
        }
        XCTAssertFalse(isCovered(), "\(id) stays covered")
    }

    private func walk(_ pose: String) {
        start(pose)
        wait("inboxTitle")
        settle()
        let columns = item("newTask").isHittable && item("draft").exists && item("draft").isHittable

        uncover("approve-term_p1")
        measured("批准", "approve-term_p1", in: pose)
        uncover("option-term_p2-dark")
        measured("选一个回答", "option-term_p2-dark", in: pose)
        capture("walk-\(pose)-1-answered")
        // The list gets shorter when both have left, a few seconds after the last touch.
        gone("card-term_p1", 12)
        gone("card-term_p2", 12)
        find("session-term_done")
        measured("打开会话", "session-term_done", in: pose)
        measured("点输入框", "draft", in: pose)
        item("draft").enter("hello")
        measured("发送", "send", in: pose)
        capture("walk-\(pose)-2-sent")
        measured("收起键盘", "dismissKeyboard", in: pose)
        settle()
        measured("打开终端", "openTerminal", in: pose)
        wait("terminalReady", 12)
        measured("终端按键", "key-esc", in: pose)
        measured("方向键", "joystick", in: pose)
        capture("walk-\(pose)-3-terminal")
        measured("离开终端", "terminalBack", in: pose)
        if !columns { measured("返回收件箱", "back", in: pose) }
        settle()
        measured("新任务", "newTask", in: pose)
        settle(0.5)
        // Above the keyboard of a phone on its side there is only room for the text.
        reach("agent-codex")
        measured("选助手", item("agent-codex").isSelected ? "agent-claude" : "agent-codex", in: pose)
        capture("walk-\(pose)-4-newtask")
        measured("关闭面板", "panelDone", in: pose)
        settle()
        measured("额度", "usage", in: pose)
        tap("panelDone")
        settle()

        start(pose, "--screen", "session", "--session", "term_crew")
        measured("展开 worker", "crewBar", in: pose)
        measured("看一个 worker", "worker-index", in: pose)
        capture("walk-\(pose)-5-worker")
        tap("panelDone")
        app.terminate()
    }

    func testEveryScreenInEveryPose() {
        continueAfterFailure = true
        if hasHinge {
            for pose in Pose.allCases { self.pose(pose); walk(pose.rawValue) }
        } else {
            walk("portrait")
            walk("landscape")
        }
        let table = results.map { "WALK \($0.pose)\t\($0.step)\t\($0.change)\t\($0.commit)" }.joined(separator: "\n")
        print(table)
        let note = XCTAttachment(string: table)
        note.lifetime = .keepAlways
        add(note)
        for result in results {
            // A key of the terminal only lights up, which can be too short to be seen.
            if result.step == "终端按键" { continue }
            XCTAssertGreaterThanOrEqual(result.change, 0, "\(result.step) in \(result.pose) changed nothing")
            XCTAssertLessThanOrEqual(result.change, slow.contains(result.step) ? 700 : known.contains(result.step) ? 260 : limit, "\(result.step) in \(result.pose)")
        }
    }
}

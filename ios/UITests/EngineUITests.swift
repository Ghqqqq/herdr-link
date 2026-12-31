import XCTest

/// Model and effort at the editor of a session. The models are invented.
final class EngineUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }
    private let comet: TalkHost.Message = ["model": "comet", "label": "Comet 3", "effort": "high"]

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.add(a, title: "Atlas site", items: [TalkHost.item("x", "assistant", ["text": "Done with the site."])])
        host.models = ["claude": [["model": "comet", "label": "Comet 3", "note": "", "efforts": ["low", "medium", "high", "max"], "effort": "high"],
                                  ["model": "pebble", "label": "Pebble 1", "note": "", "efforts": ["low", "medium"], "effort": "medium"]]]
        host.commands = [["name": "/clear", "about": "Starts anew", "hint": ""]]
        host.change(a, ["engine": comet])
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ more: String...) {
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", a, "--appearance", look] + more
        app.launch()
        wait("draft", 10)
    }

    private func says(_ id: String, _ text: String, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (label CONTAINS %@ OR value CONTAINS %@)", id, text, text)).firstMatch
        XCTAssertTrue(match.appears(within: 6), "\(id) does not say “\(text)”, but “\(item(id).label) \(item(id).value ?? "")”", file: file, line: line)
    }

    func testAChoiceAtTheEditor() {
        start()
        says("sessionEngine", "Comet 3 · high")
        let bar = item("draft").frame
        XCTAssertLessThan(item("sessionEngine").frame.maxX, item("slash").frame.minX + 1)
        settle()
        capture("bar-\(look)")
        tap("sessionEngine")
        tap("model-pebble")
        says("sessionEngine", "Pebble 1 · medium")
        settle()
        capture("bar-panel-\(look)")
        XCTAssertEqual(host.engines[0]["agent"] as? String, "claude")
        XCTAssertEqual(host.engines[0]["key"] as? String, "k-" + a)
        tap("effort-low")
        says("sessionEngine", "Pebble 1 · low")
        XCTAssertNil(host.engines[1]["model"], "Only what is different")
        tap("panelDone")
        gone("model-comet")
        settle()
        XCTAssertEqual(item("draft").frame.height, bar.height, accuracy: 1)
        // It leaves the room to the text, and changes on the Mac come by themselves.
        item("draft").tap()
        item("draft").enter("a")
        XCTAssertFalse(item("sessionEngine").exists)
        app.typeText(XCUIKeyboardKey.delete.rawValue)
        host.change(a, ["engine": comet])
        says("sessionEngine", "Comet 3 · high")
    }

    func testItWaitsForTheTurn() {
        host.sharesEngine = true
        host.change(a, ["state": "working", "turn": "working"])
        start()
        tap("sessionEngine")
        tap("effort-max")
        // In the words of this Mac: Claude does not wait for the end of the turn.
        says("engineNote", "等 Mac 上空出来就立即生效，以后的新会话也会用它")
        says("sessionEngine", "Comet 3 · max，等 Mac 上空出来就立即生效")
        settle()
        capture("bar-waits-panel-\(look)")
        tap("panelDone")
        settle()
        capture("bar-waits-\(look)")
        // The present one takes it back.
        tap("sessionEngine")
        tap("effort-high")
        says("sessionEngine", "Comet 3 · high")
        XCTAssertFalse((item("sessionEngine").value as? String ?? "").contains("生效"))
        tap("effort-max")
        says("sessionEngine", "生效")
        host.change(a, ["state": "done", "turn": "idle", "engine": comet.merging(["effort": "max"]) { $1 }])
        says("sessionEngine", "Comet 3 · max")
        XCTAssertFalse((item("sessionEngine").value as? String ?? "").contains("生效"))
    }

    /// The key makes room for what is being written. The way to the models stays, and so does the text.
    func testTheModelCanBeChangedWhileWriting() {
        start()
        item("draft").tap()
        item("draft").enter("half a thought")
        XCTAssertFalse(item("sessionEngine").exists)
        // On the Duo the keys beside the text make room for the keyboard.
        if item("dismissKeyboard").exists { tap("dismissKeyboard") }
        tap("sessionMore")
        app.buttons["换模型"].firstMatch.tapAtRest()
        tap("model-pebble")
        settle()
        capture("engine-while-writing-\(look)")
        tap("panelDone")
        gone("model-comet")
        XCTAssertEqual(item("draft").value as? String, "half a thought")
        XCTAssertEqual(host.engines.count, 1)
        XCTAssertEqual(host.sent, [])
    }

    func testARefusalSaysWhyAndGoesOn() {
        start()
        host.refuse("rejected", "draft", "输入框里已有文字，请在终端中查看，未发送。")
        tap("sessionEngine")
        tap("effort-max")
        says("engineNote", "Mac 的输入框里有没发的文字，先处理它")
        settle()
        capture("bar-refused-\(look)")
        app.buttons["再试一次"].firstMatch.tapAtRest()
        says("sessionEngine", "Comet 3 · max")
        XCTAssertEqual(host.engines.count, 2)
        // Nobody knows: the assistant is asked, and it still uses the old one.
        host.refuse("unknown", "unavailable", "目前无法确认结果，请查看会话。")
        tap("effort-low")
        says("engineNote", "没有换成，这里是它现在用的")
        says("sessionEngine", "Comet 3 · max")
    }

    func testLongNamesAndLargestText() {
        host.change(a, ["engine": ["model": "comet", "label": "Comet 3 Extraordinarily Long", "effort": "persistent"], "state": "working", "turn": "working"])
        start("-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL")
        wait("sessionEngine")
        settle()
        capture("bar-large-\(look)")
        XCTAssertLessThan(item("sessionEngine").frame.maxX, item("slash").frame.minX + 1)
        XCTAssertLessThanOrEqual(item("sessionEngine").frame.height, 51)
        app.terminate()
        start()
        wait("sessionEngine")
        settle()
        capture("bar-long-\(look)")
        XCTAssertGreaterThan(item("sessionEngine").frame.minX, item("draft").frame.minX + 52, "The placeholder keeps its room")
    }

    func testSendStaysAtTheEdgeWhenTheTurnStarts() throws {
        let lab = try WebLab()
        defer { lab.stop() }
        host.lab = lab
        host.takesFiles = true
        for size in ["L", "AccessibilityXXXL"] {
            let previous = host.visits
            start("-UIPreferredContentSizeCategoryName", "UICTContentSizeCategory" + size, "--choose", "document")
            XCTAssertTrue(eventually(6) { self.host.startup.inbox > previous })
            wait("sessionEngine")
            item("draft").tap()
            wait("dismissKeyboard")
            for position in hasHinge ? Pose.allCases : [.outer] {
                pose(position)
                let name = "bar-turn-\(position)-\(size)"
                settle()
                item("draft").tap()
                wait("dismissKeyboard")
                settle()
                XCTAssertFalse(wait("send").isEnabled)
                XCTAssertFalse(item("stop").exists)
                let idle = item("send").frame
                item("draft").enter("a")
                let before = wait("send").frame
                XCTAssertEqual(before, idle, name)
                XCTAssertGreaterThanOrEqual(min(before.width, before.height), 43.5, name)
                let count = host.sends.count
                tap("send")
                XCTAssertTrue(eventually(6) { self.host.sends.count == count + 1 && !self.item("send").isEnabled })
                host.change(a, ["state": "working", "turn": "working"])
                host.push(a, [], turn: "working")
                XCTAssertTrue(wait("stop").stands())
                let stop = item("stop").frame
                XCTAssertEqual(stop.maxX, before.minX, accuracy: 0.5, name)
                XCTAssertFalse(stop.intersects(before), name)
                func check(_ enabled: Bool, line: UInt = #line) {
                    let send = wait("send")
                    XCTAssertEqual(send.isEnabled, enabled, name, line: line)
                    // A key of the hardware keyboard lets the simulator put the other one away, and the bar goes down with it.
                    let place = send.frame, beside = item("stop").frame
                    XCTAssertEqual(place.minX, before.minX, accuracy: 0.5, name, line: line)
                    XCTAssertEqual(place.size, before.size, name, line: line)
                    XCTAssertEqual(beside.minX, stop.minX, accuracy: 0.5, name, line: line)
                    XCTAssertEqual(beside.midY, place.midY, accuracy: 0.5, name, line: line)
                    XCTAssertTrue(item("stop").isHittable, name, line: line)
                }
                check(false)
                // A second tap at the first one's coordinates must not interrupt the new turn.
                app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: before.midX - app.frame.minX, dy: before.midY - app.frame.minY)).tap()
                // With the largest text the words need the place of the shortcuts, at least on the outer screen.
                let shortcuts = ["sessionEngine", "slash"].filter { size == "L" || item($0).exists }
                let ids = ["addFiles", "dismissKeyboard"] + shortcuts + ["stop", "send"]
                if size != "L", position == .outer { XCTAssertEqual(shortcuts, [], name) }
                let frames = ids.map { wait($0).frame }
                for frame in frames { XCTAssertGreaterThanOrEqual(min(frame.width, frame.height), 43.5, name) }
                for (left, right) in zip(frames, frames.dropFirst()) { XCTAssertLessThanOrEqual(left.maxX, right.minX + 0.5, name) }
                let draft = item("draft").frame
                XCTAssertGreaterThanOrEqual(item(shortcuts.first ?? "stop").frame.minX - draft.minX, size == "L" ? 68 : 3 * 53, name)
                if position == .outer { capture(name) }
                item("draft").enter(" ")
                check(false)
                item("draft").enter("a")
                check(true)
                app.typeText(XCUIKeyboardKey.delete.rawValue)
                check(false)
                app.typeText(XCUIKeyboardKey.delete.rawValue)
                check(false)
                if size == "L" {
                    // The bar goes down with the keyboard that the delete key has put away.
                    settle(1.5)
                    tap("addFiles")
                    app.buttons["文件"].firstMatch.tapAtRest()
                    wait("file-1")
                    settle()
                    check(true)
                    tap("removeFile-1")
                    check(false)
                }
                host.change(a, ["state": "done", "turn": "idle"])
                host.push(a, [], turn: "idle")
                gone("stop")
                XCTAssertEqual(item("send").frame.minX, before.minX, accuracy: 0.5, name)
                XCTAssertEqual(host.stops, 0)
                XCTAssertEqual(host.sends.count, count + 1)
            }
            app.terminate()
        }
    }

    /// Every key of the bar at once: 44 points each, none over another, in every pose.
    func testEverythingInTheBar() throws {
        let lab = try WebLab()
        defer { lab.stop() }
        host.lab = lab
        host.takesFiles = true
        for look in ["dark", "light"] {
            for size in ["L", "AccessibilityXXXL"] {
                for pose in hasHinge ? [Pose.outer, .wide] : [Pose.outer] {
                    if hasHinge { self.pose(pose) }
                    app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", a, "--choose", "picture,wide", "--appearance", look,
                                           "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategory" + size]
                    app.launch()
                    wait("draft", 10)
                    wait("sessionEngine")
                    let name = "bar-\(hasHinge ? "duo-\(pose)" : "phone")-\(look)-\(size)"
                    settle()
                    keysStandApart(["addFiles", "sessionEngine", "slash", "send"], name)
                    capture(name)
                    item("draft").tap()
                    wait("dismissKeyboard")
                    settle()
                    keysStandApart(["addFiles", "dismissKeyboard"] + (size == "L" ? ["sessionEngine"] : []) + ["slash", "send"], name + "-writing")
                    // Three letters of 53 points do not run into the next key.
                    if size != "L" { XCTAssertGreaterThanOrEqual(item("slash").frame.minX - item("draft").frame.minX, 3 * 50, name) }
                    capture(name + "-writing")
                    guard look == "dark" else { continue }
                    // Higher than one line, both still answer the finger.
                    for file in 1...2 where !item("file-\(file)").exists {
                        tap("addFiles")
                        let entry = app.buttons["照片"].firstMatch
                        XCTAssertTrue(entry.appears(within: 4), "The menu is dead in \(name)")
                        settle(0.6)
                        entry.tap()
                        wait("file-\(file)")
                    }
                    settle()
                    capture(name + "-files")
                    // Files go with a message, never with a command.
                    keysStandApart(["addFiles", "dismissKeyboard", "sessionEngine", "send"], name + "-files")
                    tap("sessionEngine")
                    wait("model-comet")
                    tap("panelDone")
                    gone("model-comet")
                    settle()
                    while item("removeFile-1").exists { tap("removeFile-1"); settle() }
                }
            }
        }
    }

    private func keysStandApart(_ ids: [String], _ name: String, file: StaticString = #filePath, line: UInt = #line) {
        let frames = ids.map { ($0, item($0).frame) }
        for (id, frame) in frames {
            XCTAssertGreaterThanOrEqual(min(frame.width, frame.height), 43.5, "\(id) in \(name)", file: file, line: line)
        }
        for (left, right) in zip(frames, frames.dropFirst()) {
            XCTAssertLessThanOrEqual(left.1.maxX, right.1.minX + 0.5, "\(left.0) and \(right.0) in \(name)", file: file, line: line)
        }
        // With the largest text the line above the keyboard belongs to the answer.
        if name.hasSuffix("XXXL-writing") || name.hasSuffix("XXXL-files") { return XCTAssertFalse(item("editPhrases").exists, name, file: file, line: line) }
        // The usual sentences stand above the bar, not on it.
        let above = item("editPhrases").frame
        XCTAssertGreaterThanOrEqual(min(above.width, above.height), 43.5, "editPhrases in \(name)", file: file, line: line)
        XCTAssertLessThanOrEqual(above.maxY, frames[0].1.minY + 0.5, "editPhrases and the bar in \(name)", file: file, line: line)
    }

    func testNotWithoutTheFeatureOrForAShell() {
        host.models = nil
        start()
        settle()
        XCTAssertFalse(item("sessionEngine").exists)
    }
}

import XCTest

/// Model and effort of a new session, and the page 设置. The models are invented.
final class SettingsUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var look: String { ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark" }

    private static func model(_ id: String, _ label: String, _ efforts: [String], _ effort: String) -> TalkHost.Message {
        ["model": id, "label": label, "note": "", "efforts": efforts, "effort": effort]
    }

    private static func item(_ key: String, _ label: String, _ value: String, _ choices: [(String, String)]) -> TalkHost.Message {
        ["key": key, "label": label, "value": value, "choices": choices.map { ["id": $0.0, "label": $0.1] }]
    }

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        host.add(a, title: "Atlas site", items: [TalkHost.item("x", "assistant", ["text": "Done with the site."])])
        host.past = []
        host.models = ["claude": [Self.model("comet", "Comet 3", ["low", "medium", "high", "xhigh", "max"], "high"), Self.model("pebble", "Pebble 1", ["low", "medium"], "medium")],
                       "codex": [Self.model("dust", "Dust 2", ["low", "high"], "low")], "agy": [Self.model("fog", "Fog", [], "")]]
        host.look = ["items": [Self.item("wallpaper", "壁纸", "dusk", [("night", "牧场 夜"), ("dusk", "牧场 黄昏"), ("dawn", "牧场 清晨")]),
                               Self.item("strength", "浓淡", "medium", [("light", "淡"), ("medium", "中"), ("strong", "浓")]),
                               Self.item("sky", "首页天空", "on", [("on", "显示"), ("off", "不显示")]),
                               Self.item("icon", "Ghostty 图标", "pasture", [("pasture", "牧场"), ("official", "官方")])],
                     "defaults": ["claude": ["model": "comet", "effort": "max", "access": "full"], "codex": [:], "agy": [:]]]
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start() {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look]
        app.launch()
        wait("session-\(a)")
    }

    private func says(_ id: String, _ text: String, file: StaticString = #filePath, line: UInt = #line) {
        let match = app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ AND (label CONTAINS %@ OR value CONTAINS %@)", id, text, text)).firstMatch
        XCTAssertTrue(match.appears(within: 5), "\(id) does not say “\(text)”, but “\(item(id).label) \(item(id).value ?? "")”", file: file, line: line)
    }

    private func settings() {
        tap("inboxMore")
        app.buttons["设置"].firstMatch.tapAtRest()
        wait("setting-look")
        settle()
    }

    private func pick(_ row: String, _ name: String) {
        reach(row)
        item(row).tap()
        let entry = app.buttons[name].firstMatch
        XCTAssertTrue(entry.appears(within: 4))
        settle(0.6)
        entry.tap()
        XCTAssertTrue(entry.disappears(within: 4), "The menu has not taken “\(name)”")
    }

    func testModelForANewSession() {
        // After the first launch two sessions say “atlas”. Holding the key needs a known folder.
        host.change(a, ["path": "~/work/atlas"])
        start()
        tap("newTask")
        tap("agent-claude")
        says("engine", "跟随 Mac")
        says("engine", "Comet 3 · max")
        settle()
        XCTAssertTrue(item("startTask").isHittable)
        if app.keyboards.firstMatch.exists { XCTAssertLessThanOrEqual(item("startTask").frame.maxY, app.keyboards.firstMatch.frame.minY + 1) }
        XCTAssertTrue(item("taskHistory").isHittable)
        capture("engine-task-\(look)")
        tap("engine")
        tap("model-comet")
        tap("effort-xhigh")
        settle()
        XCTAssertTrue(item("model-comet").isSelected)
        capture("engine-panel-\(look)")
        tap("engineBack")
        says("engine", "Comet 3 · xhigh")
        tap("agent-codex")
        says("engine", "跟随 Mac")
        tap("agent-claude")
        says("engine", "Comet 3 · xhigh")
        settle()
        tap("startTask")
        wait("draft", 8)
        XCTAssertEqual(host.launches.last?["model"] as? String, "comet")
        XCTAssertEqual(host.launches.last?["effort"] as? String, "xhigh")
        // Kept, and holding the key uses it as well.
        app.terminate()
        let before = host.visits
        start()
        XCTAssertTrue(eventually(6) { host.startup.inbox > before }, "No new inbox: \(host.startup)")
        reachable("newTask")
        item("newTask").press(forDuration: 1)
        wait("draft", 8)
        XCTAssertEqual(host.launches.count, 2)
        XCTAssertEqual(host.launches.last?["model"] as? String, "comet")
        XCTAssertEqual(host.launches.last?["path"] as? String, "~/work/atlas")
        // Back to what the Mac says.
        app.terminate()
        start()
        tap("newTask")
        tap("engine")
        tap("model-follow")
        tap("engineBack")
        says("engine", "跟随 Mac")
    }

    /// With the largest text the panel is much longer than what the keyboard leaves of it.
    private func scrollToEngine() {
        let from = item("agent-codex"), end = item("startTask")
        for _ in 0..<12 {
            if item("engine").isHittable && item("engine").frame.minY + 40 < end.frame.minY { break }
            let start = app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: from.frame.midX, dy: end.frame.minY - 30))
            start.press(forDuration: 0.05, thenDragTo: start.withOffset(CGVector(dx: 0, dy: -90)), withVelocity: .slow, thenHoldForDuration: 0.1)
            settle(0.3)
        }
    }

    func testModelLineWithLargestText() {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look, "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        app.launch()
        tap("newTask")
        wait("taskDraft")
        settle()
        // The app remembers the last one, also from the test before.
        tap("agent-claude")
        settle()
        let keys = app.keyboards.firstMatch.frame.minY
        XCTAssertLessThanOrEqual(item("startTask").frame.maxY, keys)
        scrollToEngine()
        capture("engine-large-scrolled-\(look)")
        XCTAssertLessThanOrEqual(item("startTask").frame.maxY, keys, "It stays where it is")
        tap("engine")
        tap("model-pebble")
        tap("engineBack")
        says("engine", "Pebble 1 · medium")
        scrollToEngine()
        tap("engine")
        tap("model-follow")
    }

    func testTheLookOfTheMac() {
        start()
        settings()
        capture("settings-\(look)")
        pick("setting-mac-strength", "浓")
        says("setting-mac-strength", "浓")
        XCTAssertFalse(item("note-Mac").exists)
        host.reload = true
        pick("setting-mac-icon", "官方")
        says("note-Mac", "按 ⌘⇧, 生效")
        host.reload = false
        host.refuse("rejected", "invalid", "这张图已经不在了。")
        pick("setting-mac-wallpaper", "牧场 清晨")
        says("note-Mac", "这张图已经不在了")
        says("setting-mac-wallpaper", "牧场 黄昏")
        reach("setting-mac-icon")
        capture("settings-refused-\(look)")
        XCTAssertEqual(host.changes, ["strength=strong", "icon=official", "wallpaper=dawn"])
    }

    func testWhatNewSessionsStartWith() {
        start()
        settings()
        says("start-claude", "Comet 3 · max，完全放行")
        says("start-codex", "跟随助手")
        reach("start-claude")
        tap("start-claude")
        tap("model-pebble")
        says("effort-medium", "思考深度 中")
        tap("access")
        settle()
        capture("settings-start-\(look)")
        tap("startBack")
        says("start-claude", "Pebble 1 · medium，每次询问")
        XCTAssertEqual(host.changes, ["claude.model=pebble", "claude.effort=medium", "claude.access=ask"])
        // The panel of a new task follows it.
        tap("panelDone")
        gone("setting-look")
        tap("newTask")
        tap("agent-claude")
        says("engine", "Pebble 1 · medium")
        says("access", "每次询问")
    }

    func testEveryWayIsStillThere() {
        // Both the departing panel and the arriving one have a Done key.
        func closePanel() {
            XCTAssertTrue(item("panelDone").stands())
            tap("panelDone")
            gone("panelDone")
        }
        host.look = nil
        start()
        settings()
        XCTAssertFalse(item("setting-mac-wallpaper").exists)
        XCTAssertFalse(item("start-claude").exists)
        tap("settingsLink")
        wait("forget")
        closePanel()
        settings()
        tap("settingsUsage")
        gone("setting-look")
        closePanel()
        settings()
        reach("settingsForget")
        tap("settingsForget")
        wait("forgetConfirm")
        XCTAssertTrue(item("forgetBack").stands())
        tap("forgetBack")
        wait("forget")
        closePanel()
        tap("inboxMore")
        app.buttons["连接"].firstMatch.tapAtRest()
        wait("forget")
    }

    /// Light of the whole screen, 0 to 1.
    private var brightness: Double {
        var pixel: [UInt8] = [0, 0, 0, 0]
        let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        context?.interpolationQuality = .medium
        if let image = XCUIScreen.main.screenshot().image.cgImage { context?.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1)) }
        return (Double(pixel[0]) + Double(pixel[1]) + Double(pixel[2])) / 765
    }

    /// A menu whose screen is drawn anew under the finger loses the tap. The heartbeat did that
    /// every ten seconds, and a session at work does it all the time.
    func testNewsTakesNoTapFromAMenu() {
        host.change(a, ["state": "working", "turn": "working"])
        start()
        func take(_ name: String, of menu: String) {
            let entry = app.buttons[name].firstMatch
            XCTAssertTrue(entry.appears(within: 4))
            settle(0.6)
            host.murmur(30)
            entry.tap()
            XCTAssertTrue(entry.disappears(within: 3), "“\(name)” of \(menu) has not taken the finger")
        }
        func choose(_ name: String, in menu: String) {
            tap(menu)
            take(name, of: menu)
        }
        for _ in 0..<2 {
            // A long press on a row opens one as well.
            item("session-\(a)").press(forDuration: 1)
            take("重命名", of: "the row")
            tap("panelDone")
            gone("renameField")
            settle()
            choose("设置", in: "inboxMore")
            wait("setting-look")
            settle()
            choose("夜", in: "setting-sky")
            choose("跟随会话", in: "setting-sky")
            tap("panelDone")
            gone("setting-look")
            settle()
        }
        tap("newTask")
        wait("taskDraft")
        // The key is called like the entry afterwards, so it is asked itself.
        tap("folder")
        let home = app.buttons["主目录"].firstMatch
        XCTAssertTrue(home.appears(within: 4))
        settle(0.6)
        host.murmur(30)
        home.tap()
        says("folder", "主目录")
        tap("panelDone")
        gone("taskDraft")
        settle()
        tap("session-\(a)")
        wait("draft")
        settle()
        choose("重命名", in: "sessionMore")
        wait("renameField")
    }

    func testAppearanceAndSkyAreKept() {
        app.launchArguments = ["--fixture-port", String(host.port)]
        app.launch()
        settings()
        pick("setting-look", "浅色")
        settle()
        XCTAssertGreaterThan(brightness, 0.6)
        pick("setting-look", "深色")
        settle()
        XCTAssertLessThan(brightness, 0.4)
        pick("setting-sky", "黄昏")
        tap("panelDone")
        settle(2)
        capture("settings-sky")
        app.terminate()
        app.launch()
        settings()
        XCTAssertLessThan(brightness, 0.4)
        says("setting-sky", "黄昏")
        pick("setting-sky", "跟随会话")
        pick("setting-look", "跟随系统")
        settle()
        says("setting-look", "跟随系统")
        let system = brightness
        tap("panelDone")
        app.terminate()
        app.launch()
        settings()
        XCTAssertEqual(brightness, system, accuracy: 0.1, "It went back at once, not only with the next start")
    }

    /// The page is long then, and the conversation beside it must not take the finger.
    func testLargestTextInTwoColumns() throws {
        try needsHinge()
        pose(.wide)
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look, "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        app.launch()
        settings()
        let list = item("setting-look").coordinate(withNormalizedOffset: CGVector(dx: 0.3, dy: 0.5)), last = item("setting-mac-icon")
        for _ in 0..<12 {
            if last.exists && last.isHittable && last.frame.maxY < app.frame.maxY { break }
            list.withOffset(CGVector(dx: 0, dy: app.frame.midY - item("setting-look").frame.midY)).press(forDuration: 0.05, thenDragTo: list.withOffset(CGVector(dx: 0, dy: -item("setting-look").frame.midY + 120)), withVelocity: .default, thenHoldForDuration: 0.1)
            settle(0.4)
        }
        capture("settings-wide-large-\(look)")
        XCTAssertTrue(last.isHittable)
    }

    func testPictures() throws {
        try XCTSkipIf(ProcessInfo.processInfo.environment["HL_SHOTS"] == nil, "Only for a look by eye")
        for look in ["dark", "light"] {
            for (size, type) in [("", nil), ("-large", "UICTContentSizeCategoryAccessibilityXXXL")] {
                for pose in hasHinge ? [Pose.outer, .wide] : [Pose.outer] {
                    if hasHinge { self.pose(pose) }
                    app.launchArguments = ["--demo", "--latency", "100", "--appearance", look] + (type.map { ["-UIPreferredContentSizeCategoryName", $0] } ?? [])
                    app.launch()
                    let name = "\(hasHinge ? "duo-\(pose)" : "phone")-\(look)\(size)"
                    reachable("newTask")
                    settings()
                    capture("set-\(name)")
                    reach("start-claude")
                    capture("set2-\(name)")
                    tap("start-claude")
                    settle()
                    capture("start-\(name)")
                    tap("panelDone")
                    tap("newTask")
                    wait("engine")
                    settle()
                    capture("etask-\(name)")
                    if type != nil { scrollToEngine() }
                    tap("engine")
                    settle(1)
                    capture("engine-\(name)")
                    app.terminate()
                }
            }
        }
    }

    /// 额度 of both services, how old it is, and the key that reads it anew.
    func testTheUsageCanBeReadAnew() {
        for (size, name) in [("L", "usual"), ("AccessibilityXXXL", "largest")] {
            app.launchArguments = ["--demo", "--screen", "usage", "--appearance", look, "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategory\(size)"]
            app.launch()
            let key = wait("usageRefresh")
            XCTAssertTrue(app.staticTexts["刚刚更新"].waitForExistence(timeout: 5), "Whoever opens it gets the newest")
            XCTAssertTrue(app.staticTexts["Antigravity · Gemini"].exists)
            capture("usage-\(name)")
            for _ in 0..<12 where !key.isHittable { app.swipeUp() }
            capture("usage-\(name)-end")
            key.tap()
            XCTAssertTrue(app.staticTexts["刚刚更新"].waitForExistence(timeout: 5))
            app.terminate()
        }
    }
}

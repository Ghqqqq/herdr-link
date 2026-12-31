import XCTest

/// Screenshots and pasted pictures stand in the conversation, and open over the whole screen.
final class PictureUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func start(_ items: [TalkHost.Message], _ more: String...) {
        host.add(a, title: "Atlas site", items: items)
        app.launchArguments = ["--fixture-port", String(host.port)] + (more.isEmpty ? ["--appearance", "light"] : more)
        app.launch()
        wait("session-\(a)", 12)
        item("session-\(a)").tap()
        wait("draft", 8)
    }

    private func pictures(_ count: Int, _ w: Int = 1280, _ h: Int = 800) -> [[String: Int]] { Array(repeating: ["w": w, "h": h], count: count) }

    private func tool(_ id: String, _ label: String, _ pictures: [[String: Int]]) -> TalkHost.Message {
        TalkHost.item(id, "tool", ["label": label, "tool": "other", "state": "ok", "pictures": pictures])
    }

    private func isShown(_ id: String, _ seconds: TimeInterval = 6) -> Bool {
        item(id).matches(NSPredicate(format: "value == ''"), within: seconds)
    }

    func testOnePictureAndTheLargeOne() {
        start([TalkHost.item("u", "user", ["text": "[Image #1] What is wrong here?", "pictures": pictures(1, 590, 1180)]),
               tool("t", "Take a screenshot", pictures(1)), TalkHost.item("x", "assistant", ["text": "The header is too wide."])])
        XCTAssertTrue(isShown("picture-t/0"))
        XCTAssertTrue(isShown("picture-u/0"))
        XCTAssertFalse(labelled("图片").exists && item("askFold").exists)
        let small = item("picture-t/0").frame, mine = item("picture-u/0").frame
        XCTAssertEqual(small.width / small.height, 1.6, accuracy: 0.05)
        XCTAssertGreaterThan(mine.minX, small.minX, "What the user has shown stands at the right")
        capture("picture-one")
        item("picture-t/0").tap()
        wait("closePicture", 4)
        wait("sharePicture")
        settle()
        capture("picture-large")
        XCTAssertTrue(host.pictureAsks.contains { $0["size"] as? String == "full" && $0["item"] as? String == "t" && $0["n"] as? Int == 0 })
        XCTAssertFalse(host.pictureAsks.contains { $0["size"] as? String == "full" && $0["item"] as? String == "u" }, "Only the one that is looked at")
        item("closePicture").tap()
        gone("closePicture")
    }

    /// Several steps with pictures are one row. It begins at the newest.
    func testManyInARow() {
        start([tool("t1", "Open the page", pictures(3)), tool("t2", "Scroll", pictures(4, 590, 1180)), tool("t3", "Click", pictures(2)),
               TalkHost.item("x", "assistant", ["text": "Done."])])
        XCTAssertTrue(isShown("picture-t3/1"))
        XCTAssertTrue(item("picture-t3/1").isHittable)
        XCTAssertEqual(item("picture-t3/1").label, "第 9 张图片，共 9 张，第 3 步")
        capture("picture-row")
        for _ in 0..<6 {
            if item("picture-t1/0").exists && item("picture-t1/0").isHittable { break }
            item("pictureStrip").swipeRight()
        }
        XCTAssertTrue(isShown("picture-t1/0"))
        XCTAssertEqual(item("picture-t1/0").label, "第 1 张图片，共 9 张，第 1 步")
        item("picture-t1/1").tap()
        wait("closePicture", 4)
        XCTAssertTrue(app.staticTexts["2 / 9"].appears(within: 3) || labelled("第 2 张，共 9 张").exists)
        capture("picture-paged")
    }

    /// The Mac cannot give one. The next try is a tap away, and the text does not move.
    func testOneThatDoesNotCome() {
        host.brokenPictures = 1
        start([tool("t", "Take a screenshot", pictures(1)), TalkHost.item("x", "assistant", ["text": "Look."])])
        XCTAssertTrue(item("picture-t/0").matches(NSPredicate(format: "value BEGINSWITH '没有取到'"), within: 6))
        let before = labelled("Look.").frame
        capture("picture-broken")
        item("picture-t/0").tap()
        XCTAssertTrue(isShown("picture-t/0"))
        XCTAssertEqual(labelled("Look.").frame.minY, before.minY, accuracy: 0.5)
    }

    /// It comes while somebody reads, and the room for it was there before.
    func testItComesLater() {
        host.pictureTime = 1.5
        start([TalkHost.item("x", "assistant", ["text": "One moment."])])
        host.push(a, [tool("t", "Take a screenshot", pictures(1)), TalkHost.item("y", "assistant", ["text": "There it is."])], turn: "idle")
        XCTAssertTrue(labelled("There it is.").appears(within: 4))
        settle()
        let before = labelled("There it is.").frame
        XCTAssertFalse(isShown("picture-t/0", 0.1))
        XCTAssertTrue(isShown("picture-t/0"))
        XCTAssertEqual(labelled("There it is.").frame.minY, before.minY, accuracy: 0.5)
    }

    /// Pictures on the Mac that the reply names stand right below its words.
    func testNamedInAReply() {
        start([TalkHost.item("x", "assistant", ["text": "The chart is ready: `~/Desktop/report/fig1.png`\n\nThe app uses `logo-missing.png` for that."]),
               TalkHost.item("y", "assistant", ["text": "Compare [before](/a/before.png) and [after](/a/after.png)."])])
        XCTAssertTrue(isShown("picture-x/~/Desktop/report/fig1.png"))
        XCTAssertTrue(isShown("picture-y//a/after.png"))
        for (index, label) in ["before", "after"].enumerated() {
            let tile = item("picture-y//a/\(label).png")
            XCTAssertEqual(tile.label, "第 \(index + 1) 张图片，共 2 张，\(label)")
            XCTAssertLessThanOrEqual(tile.frame.maxX, app.frame.maxX)
        }
        XCTAssertFalse(item("picture-x/logo-missing.png").exists && item("picture-x/logo-missing.png").isHittable, "A word is no picture")
        capture("picture-named")
        item("picture-y//a/before.png").tap()
        wait("closePicture", 4)
        wait("sharePicture")
        XCTAssertEqual(host.pictureAsks.filter { $0["size"] as? String == "full" && $0["path"] as? String == "/a/before.png" }.count, 1)
        XCTAssertTrue(app.staticTexts["1 / 2"].appears(within: 3) || labelled("第 1 张，共 2 张").exists)
        item("closePicture").tap()
        gone("closePicture")
        item("picture-y//a/before.png").tap()
        wait("sharePicture")
        XCTAssertEqual(host.pictureAsks.filter { $0["size"] as? String == "full" && $0["path"] as? String == "/a/before.png" }.count, 2)
    }

    /// macOS has not been asked yet, or somebody has said no. The way out is said, and nothing moves.
    func testAFolderThatIsNotAllowed() {
        start([TalkHost.item("x", "assistant", ["text": "Here: `~/Desktop/access/fig1.png`"]), TalkHost.item("y", "assistant", ["text": "Below."])])
        XCTAssertTrue(item("picture-x/~/Desktop/access/fig1.png").matches(NSPredicate(format: "value CONTAINS '还没允许'"), within: 6))
        let before = labelled("Below.").frame
        capture("picture-locked")
        host.isAllowed = true
        item("picture-x/~/Desktop/access/fig1.png").tap()
        XCTAssertTrue(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS '隐私与安全性'")).firstMatch.appears(within: 3))
        capture("picture-allow")
        XCTAssertTrue(isShown("picture-x/~/Desktop/access/fig1.png"))
        XCTAssertEqual(labelled("Below.").frame.minY, before.minY, accuracy: 0.5)
    }

    func testDarkAndLargeText() {
        start([tool("t1", "调用工具", pictures(2)), tool("t2", "调用工具", pictures(1, 590, 1180)), TalkHost.item("x", "assistant", ["text": "Done."])],
              "--appearance", "dark", "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityL")
        XCTAssertTrue(isShown("picture-t2/0"))
        XCTAssertTrue(labelled("看了 3 张图").exists)
        capture("picture-dark")
    }
}

import UIKit
import XCTest

/// Photos and files at the editor, against `TalkHost` and the tunnel of `WebLab`. All pictures are drawn.
final class FileUITests: WalkCase {
    private var host: TalkHost!
    private var lab: WebLab!
    private let session = "term_f" + UUID().uuidString.prefix(8)

    override func setUpWithError() throws {
        try super.setUpWithError()
        host = try TalkHost()
        lab = try WebLab()
        host.lab = lab
        host.takesFiles = true
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
        lab.stop()
    }

    private func open(_ choose: String? = "picture", _ more: String...) {
        host.add(session, title: "Search page", items: [
            TalkHost.item("u1", "user", ["text": "The list jumps when the keyboard opens."]),
            TalkHost.item("a1", "assistant", ["text": "It is measured before the keyboard has arrived. A picture of the screen would help me to find the place."])
        ])
        launch(choose, more)
    }

    private func launch(_ choose: String? = "picture", _ more: [String] = []) {
        app.launchArguments = ["--fixture-port", String(host.port), "--screen", "session", "--session", session] + (choose.map { ["--choose", $0] } ?? [])
            + (more.contains("--appearance") ? [] : ["--appearance", "dark"]) + more
        app.launch()
        wait("draft", 10)
    }

    private func until(_ what: String, _ seconds: TimeInterval = 8, file: StaticString = #filePath, line: UInt = #line, _ holds: () -> Bool) {
        let end = Date().addingTimeInterval(seconds)
        while !holds(), Date() < end { Thread.sleep(forTimeInterval: 0.05) }
        if !holds() { capture("wrong-" + name.filter(\.isLetter)) }
        XCTAssertTrue(holds(), what, file: file, line: line)
    }

    private func choose(_ entry: String = "照片") {
        tap("addFiles")
        let button = app.buttons[entry]
        XCTAssertTrue(button.appears(within: 4))
        button.tap()
    }

    private func state(_ number: Int) -> String { item("file-\(number)").exists ? item("file-\(number)").value as? String ?? "" : "" }

    func testChooseAndSendWithText() {
        open("picture,wide,document")
        item("draft").tap()
        let hasKeys = app.keyboards.firstMatch.appears(within: 3)
        choose()
        wait("file-3")
        until("All of them get there while nothing is sent") { (1...3).allSatisfy { self.state($0) == "已就绪" } }
        XCTAssertEqual(app.keyboards.firstMatch.exists, hasKeys, "The keyboard stays")
        XCTAssertEqual(host.files.map(\.name).sorted(), ["atlas-notes.pdf", "map.png", "screen.png"])
        XCTAssertEqual(host.sends.count, 0)
        item("draft").enter("What is wrong here?")
        capture("files-chosen")
        tap("send")
        until("Sent with its files") { (self.host.sends.last?["files"] as? [String])?.count == 3 }
        XCTAssertEqual(host.sent, ["What is wrong here?"])
        gone("file-1")
        wait("sentPicture-2")
        settle()
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == 'What is wrong here?'")).count, 1, "Its line in the record is the same message")
        capture("files-sent")
        tap("sentPicture-1")
        reachable("closePicture")
        settle()
        capture("files-large")
        app.swipeLeft()
        XCTAssertTrue(app.images["第 2 张，共 2 张"].appears(within: 3))
        tap("closePicture")
        gone("closePicture")
        // The second one begins with itself.
        tap("sentPicture-2")
        reachable("closePicture")
        settle()
        XCTAssertTrue(app.images["第 2 张，共 2 张"].isHittable)
        capture("files-second")
        tap("closePicture")
        gone("closePicture")
        reachable("addFiles")
    }

    func testPDFOpensInDraftAfterEchoAndAfterRestart() {
        func preview(_ id: String, line: UInt = #line) {
            tap(id, line: line)
            let close = app.buttons.matching(NSPredicate(format: "label IN {'完成', 'Done', '关闭', 'Close'}")).firstMatch
            XCTAssertTrue(close.appears(within: 5), "Quick Look did not open", line: line)
            XCTAssertTrue(labelled("atlas-notes").exists, line: line)
            close.tapAtRest()
            reachable(id, line: line)
        }
        open("document")
        choose("文件")
        until("Ready") { self.state(1) == "已就绪" }
        preview("file-1")
        tap("send")
        until("Delivered") { self.host.sends.count == 1 && self.labelled("已送达").exists }
        preview("sentFile")
        app.terminate()
        launch()
        preview("sentFile")
        XCTAssertEqual(host.sends.count, 1)
    }

    func testAPictureAloneWaitsForItsUpload() {
        lab.putPace = 0.25
        open("wide,heavy,picture")
        choose()
        wait("file-3")
        tap("send")
        capture("files-waiting")
        XCTAssertTrue(labelled("正在上传").appears(within: 3))
        XCTAssertEqual(host.sends.count, 0)
        until("It goes by itself", 20) { self.host.sends.count == 1 }
        XCTAssertEqual(host.sent, [""])
        XCTAssertEqual((host.sends[0]["files"] as? [String])?.count, 3)
        wait("sentPicture-3")
    }

    /// Glass that moves with the finger kept every tap away from the menu.
    func testTheMenuAboveSeveralLines() {
        open("wide")
        item("draft").tap()
        item("draft").enter("one\ntwo\nthree\nfour")
        for number in 1...2 {
            choose()
            until("Number \(number) is there") { self.state(number) == "已就绪" }
        }
    }

    func testTooLargeIsSaidAtOnce() {
        open("large")
        choose("文件")
        XCTAssertTrue(wait("fileNote").label.contains("atlas-recording.mov 有 31 MB"))
        XCTAssertFalse(item("file-1").exists)
        XCTAssertFalse(item("send").isEnabled)
        capture("files-too-large")
        tap("fileNoteClose")
        gone("fileNote")
        XCTAssertEqual(host.files.count, 0)
    }

    func testABreakDuringTheUpload() {
        lab.putPace = 0.25
        open("heavy")
        choose()
        until("It is on its way") { self.state(1).hasPrefix("已上传") }
        host.drop()
        lab.cut()
        lab.putPace = 0
        until("A new upload, without a word", 12) { self.state(1) == "已就绪" }
        XCTAssertEqual(host.files.count, 1)
        XCTAssertFalse(labelled("没有传上去").exists)
        // The Mac has no room. That is worth a word.
        host.putRefusal = "full"
        choose()
        until("It says why") { self.state(2).contains("放不下") }
        capture("files-failed")
        tap("file-2")
        until("Once more") { self.state(2) == "已就绪" }
        tap("send")
        until("Both of them") { (self.host.sends.last?["files"] as? [String])?.count == 2 }
    }

    func testChosenFilesSurviveANewStart() {
        host.takesFiles = true
        open("picture,wide")
        choose()
        until("Both are there") { self.state(2) == "已就绪" }
        app.terminate()
        launch()
        wait("file-2")
        tap("removeFile-1")
        until("One is left") { !self.item("file-2").exists && self.item("file-1").exists }
        tap("removeFile-1")
        gone("file-1")
        XCTAssertFalse(item("send").isEnabled)
        app.terminate()
        launch()
        reachable("addFiles")
        XCTAssertFalse(item("file-1").exists)
        XCTAssertEqual(host.sends.count, 0)
    }

    func testNoKeyForAShell() {
        open()
        reachable("addFiles")
        // The assistant has ended, and only the terminal is left.
        host.change(session, ["agent": "shell", "state": "shell"])
        gone("addFiles")
    }

    func testNoKeyForAnOlderMac() {
        host.takesFiles = false
        open()
        settle()
        XCTAssertFalse(item("addFiles").exists)
        XCTAssertTrue(item("send").exists)
    }

    func testPasteAPictureIntoTheEditor() {
        let size = CGSize(width: 500, height: 400)
        UIPasteboard.general.image = UIGraphicsImageRenderer(size: size).image { context in
            UIColor.systemGreen.setFill(); context.fill(CGRect(origin: .zero, size: size))
        }
        open(nil)
        item("draft").tap()
        settle()
        item("draft").press(forDuration: 1.1)
        let paste = app.descendants(matching: .any).matching(NSPredicate(format: "label IN {'粘贴', 'Paste'}")).firstMatch
        XCTAssertTrue(paste.appears(within: 4))
        paste.tap()
        until("It stands on the shelf") { self.state(1) == "已就绪" }
        XCTAssertEqual(host.files.count, 1)
        XCTAssertTrue(["image/png", "image/jpeg"].contains(host.files[0].kind))
    }

    /// The real picker of the system, with the pictures that every simulator has.
    func testTheLibraryOfTheSystem() throws {
        open(nil)
        item("draft").tap()
        choose()
        let picture = app.images.matching(NSPredicate(format: "label CONTAINS '照片' OR label CONTAINS 'Photo'")).firstMatch
        guard picture.appears(within: 15) else { capture("files-library"); throw XCTSkip("The library of this simulator is empty") }
        picture.tap()
        let add = app.buttons.matching(NSPredicate(format: "label IN {'添加', 'Add', '完成', 'Done'}")).firstMatch
        XCTAssertTrue(add.appears(within: 5))
        add.tap()
        until("It is made ready and brought", 20) { self.state(1) == "已就绪" }
        XCTAssertEqual(host.files.first?.kind, "image/jpeg")
        XCTAssertTrue(host.files.first?.name.hasSuffix(".jpg") == true)
    }

    /// A real assistant on the real host, see `realfiles.zsh`.
    func testARealAssistant() throws {
        let given = ProcessInfo.processInfo.environment
        guard let port = given["HL_PORT"], let id = given["HL_SESSION"], let agent = given["HL_AGENT"] else { throw XCTSkip("Only with the real host") }
        app.launchArguments = ["--fixture-port", port, "--screen", "session", "--session", id, "--appearance", "dark", "--choose", given["HL_CHOOSE"] ?? "picture"]
        app.launch()
        wait("draft", 20)
        reachable("addFiles", 20)
        choose()
        until("It is on the Mac", 20) { self.state(1) == "已就绪" }
        item("draft").tap()
        // With a document: how its path comes back in the record.
        let isPaper = given["HL_CHOOSE"] == "document"
        item("draft").enter(isPaper ? "Do not open the file. One word: which fruit gave its name to a colour" : "Which colour is the round shape? Answer with one word")
        capture("real-\(agent)-1-chosen")
        tap("send")
        let answer = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH[c] 'Orange'")).firstMatch.appears(within: 90)
        settle(1.5)
        capture("real-\(agent)-2-answer")
        XCTAssertTrue(answer, "No answer")
        XCTAssertTrue(item(isPaper ? "sentFile" : "sentPicture-1").exists)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", isPaper ? "Do not open" : "Which colour")).count, 1)
        XCTAssertFalse(labelled("link-files").exists)
    }

    /// Pictures for the eye. `TEST_RUNNER_HL_LOOK=light|large`
    func testLook() throws {
        guard let look = ProcessInfo.processInfo.environment["HL_LOOK"] else { throw XCTSkip("Only for a look") }
        open("picture,wide,document", "--appearance", look == "light" ? "light" : "dark", "-UIPreferredContentSizeCategoryName",
             look == "large" ? "UICTContentSizeCategoryAccessibilityXXXL" : "UICTContentSizeCategoryL")
        tap("addFiles")
        settle()
        capture("look-\(look)-menu")
        app.buttons["照片"].tap()
        until("Ready") { self.state(3) == "已就绪" }
        item("draft").tap()
        item("draft").enter("Look at the upper edge")
        capture("look-\(look)-shelf")
        if hasHinge { pose(.wide); capture("look-\(look)-wide"); pose(.outer) }
        tap("send")
        wait("sentPicture-2")
        settle(1.2)
        capture("look-\(look)-sent")
    }
}

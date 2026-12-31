import ImageIO
import QuickLook
import SwiftUI
import UniformTypeIdentifiers
import XCTest
@testable import HerdrLink

/// Photos and files at the editor. All pictures are drawn here.
final class FileTests: XCTestCase {
    // MARK: Pictures

    private func drawn(_ width: Int, _ height: Int, _ type: UTType, _ facts: [CFString: Any] = [:]) throws -> Data {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(size: CGSize(width: width, height: height), format: format).image { context in
            UIColor.systemTeal.setFill(); context.fill(CGRect(x: 0, y: 0, width: width, height: height))
            UIColor.white.setFill(); context.fill(CGRect(x: width / 4, y: height / 4, width: width / 2, height: height / 2))
        }
        let result = NSMutableData()
        let target = try XCTUnwrap(CGImageDestinationCreateWithData(result, type.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(target, try XCTUnwrap(image.cgImage), facts as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(target))
        return result as Data
    }

    private func facts(_ data: Data) throws -> [CFString: Any] {
        let source = try XCTUnwrap(CGImageSourceCreateWithData(data as CFData, nil))
        return try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
    }

    private let place: [CFString: Any] = [kCGImagePropertyGPSDictionary: [kCGImagePropertyGPSLatitude: 12.5, kCGImagePropertyGPSLatitudeRef: "N", kCGImagePropertyGPSLongitude: 7.5, kCGImagePropertyGPSLongitudeRef: "E"]]

    func testAPhotoBecomesASmallJPEGWithoutItsPlace() throws {
        for type in [UTType.heic, .jpeg] {
            let photo = try drawn(3000, 2000, type, place)
            XCTAssertNotNil(try facts(photo)[kCGImagePropertyGPSDictionary])
            let ready = try XCTUnwrap(PictureRules.ready(photo)), after = try facts(ready.data)
            XCTAssertEqual(ready.type, .jpeg)
            XCTAssertEqual(after[kCGImagePropertyPixelWidth] as? Int, 2048)
            XCTAssertEqual(ready.shape, 1.5, accuracy: 0.01)
            XCTAssertNil(after[kCGImagePropertyGPSDictionary])
        }
        // A small one keeps its size, but not its place.
        let small = try XCTUnwrap(PictureRules.ready(drawn(600, 400, .jpeg, place)))
        XCTAssertEqual(try facts(small.data)[kCGImagePropertyPixelWidth] as? Int, 600)
        XCTAssertNil(try facts(small.data)[kCGImagePropertyGPSDictionary])
    }

    func testAPhotoStandsUpright() throws {
        let ready = try XCTUnwrap(PictureRules.ready(drawn(3000, 2000, .jpeg, [kCGImagePropertyOrientation: 6])))
        XCTAssertEqual(try facts(ready.data)[kCGImagePropertyPixelHeight] as? Int, 2048)
        XCTAssertEqual(ready.shape, 2 / 3, accuracy: 0.01)
    }

    func testAScreenshotStaysAsItIs() throws {
        let screen = try drawn(1206, 2622, .png)
        let ready = try XCTUnwrap(PictureRules.ready(screen))
        XCTAssertEqual(ready.data, screen)
        XCTAssertEqual(ready.type, .png)
        // The newer kind of iOS. No assistant reads it, so it changes its form and not its size.
        let other = try XCTUnwrap(PictureRules.ready(drawn(1206, 2622, .heic, [kCGImagePropertyExifDictionary: [kCGImagePropertyExifUserComment: "Screenshot"]])))
        XCTAssertEqual(other.type, .jpeg)
        XCTAssertEqual(try facts(other.data)[kCGImagePropertyPixelHeight] as? Int, 2622)
        XCTAssertNil(PictureRules.ready(Data("no picture".utf8)))
    }

    // MARK: Limits and names

    private func file(_ id: String, _ size: Int = 1000, _ kind: String = "image/jpeg", at: Int64 = 1_790_000_000_000) -> Attachment {
        Attachment(id: id, name: kind == "image/jpeg" ? id + ".jpg" : id + ".pdf", kind: kind, size: size, at: at)
    }

    func testLimits() {
        XCTAssertNil(FileRules.refusal("a.pdf", 25 << 20, beside: []))
        XCTAssertEqual(FileRules.refusal("a.pdf", (25 << 20) + 1, beside: []), "a.pdf 有 26 MB，一个文件最多 25 MB")
        XCTAssertEqual(FileRules.refusal("a.pdf", 1, beside: (0..<10).map { file("\($0)") }), "一条消息最多带 10 个文件")
        XCTAssertEqual(FileRules.refusal("a.pdf", 20 << 20, beside: (0..<9).map { file("\($0)", 21 << 20) }), "加上 a.pdf 就超过 200 MB 了，请分两次发")
        XCTAssertEqual(FileRules.issue((0..<12).map { file("\($0)") }), "一条消息最多带 10 个文件，请先去掉 2 个")
        XCTAssertNil(FileRules.issue((0..<10).map { file("\($0)") }))
        XCTAssertEqual([1, 834_211, 2_200_000, 12 << 20].map(FileRules.words), ["1 KB", "815 KB", "2.1 MB", "12 MB"])
        XCTAssertEqual(FileRules.name("a/b:\"c\".HEIC", ext: "jpg"), "a_b__c_.jpg")
        XCTAssertEqual(FileRules.name("../.."), "_")
        XCTAssertEqual(FileRules.name("说明"), "说明")
    }

    func testWhatTheRecordMakesOfFiles() {
        let path = "\"/Users/anna/.config/herdr/link-files/2026-12-27/atlas-notes-0123456789ab.pdf\""
        let found = FileMarks.split("[Image #1] \(path) 看看这两个")
        XCTAssertEqual(found.names, ["atlas-notes.pdf"])
        XCTAssertEqual(found.text, "[Image #1] 看看这两个")
        XCTAssertEqual(FileMarks.words("[Image #1] [Image #2] \(path) 看看"), "看看")
        XCTAssertEqual(FileMarks.words("[Image #1]"), "")
        for text in ["\"/tmp/a.pdf\" x", "see /link-files/ there", "x"] { XCTAssertEqual(FileMarks.split(text).text, text) }
    }

    func testRulesOfTheBar() {
        func rules(_ draft: String, _ files: Int, _ state: SessionCard.State = .idle, target: DraftTarget = .same) -> ComposerRules {
            let card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready)
            return ComposerRules(card: card, turn: .idle, draft: draft, online: true, marked: false, target: target, files: (0..<files).map { file("\($0)") })
        }
        XCTAssertNil(rules("", 0).send)
        XCTAssertEqual(rules("", 1).send, .message)
        XCTAssertEqual(rules("  ", 1).send, .message)
        XCTAssertFalse(rules("/", 1).takesCommands)
        XCTAssertTrue(rules("/", 0).takesCommands)
        XCTAssertNil(rules("x", 11).send)
        XCTAssertNil(rules("", 1, .needsYou).send)
        XCTAssertNil(rules("", 1, target: .newConversation).send)
        let card = SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: .idle, stateAt: 0, feed: .ready)
        let pending = ComposerRules(card: card, turn: .working, draft: "", online: true, marked: false, reading: true)
        XCTAssertTrue(pending.showsStop)
        XCTAssertEqual(pending.send, .message)
        XCTAssertFalse(pending.takesCommands)
        XCTAssertEqual(DraftOwner(.newConversation, card: card, leftBy: nil, draft: "", files: 1)?.sentence, "这些文件是在上一个对话里选的。Claude Code 已经开始新的对话。")
        XCTAssertNil(DraftOwner(.newConversation, card: card, leftBy: nil, draft: ""))
        XCTAssertEqual(DraftOwner(.shell, card: card, leftBy: .codex, draft: "", files: 1)?.way, .drop)
    }

    // MARK: The store

    private var kept: [AppStore] = []

    @MainActor private func online(_ rig: Rig, _ disk: CoreDisk? = nil) throws -> (AppStore, Conversation) {
        let store = rig.make(disk: disk)
        kept.append(store)
        try store.pair(rig.address)
        greet(rig)
        let chat = store.conversation(rig.id)
        chat.open()
        return (store, chat)
    }

    @MainActor private func greet(_ rig: Rig, key: String? = nil) {
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "files"]))
        var card = rig.card()
        card.key = key
        rig.current.inbox([card])
    }

    @MainActor private func put(_ store: AppStore, _ file: Attachment, in id: SessionID) throws {
        let copy = try FileDesk.draft(file.name)
        try Data(count: file.size).write(to: copy)
        XCTAssertTrue(store.attach(file, from: copy, to: id))
    }

    private func isThere(_ store: AppStore, _ file: Attachment) async -> Bool { await FileManager.default.fileExists(atPath: store.place(of: file).path) }

    private let token = "f_" + String(repeating: "a", count: 32)

    @MainActor func testEmptyFileIsRefusedBeforeUploadOrStop() async throws {
        let rig = Rig(), (store, chat) = try online(rig), mac = rig.current
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        var card = rig.card()
        card.agent = .agy
        card.inlineLimit = 64 << 20
        card.state = .working
        card.turn = .working
        mac.inbox([card])
        chat.draft = "caption"
        store.desk.take([FileChoice(isPicture: false) {
            let copy = try FileDesk.draft("empty.log")
            try Data().write(to: copy)
            return copy
        }], for: rig.id)
        try await finishReading(store, rig.id)
        XCTAssertEqual(store.desk.notes[rig.id], "空文件发不了")
        XCTAssertTrue(store.files(in: rig.id).isEmpty)
        XCTAssertTrue(mac.sent("file.put").isEmpty)

        // A file saved by an earlier phone can already be in the draft.
        let empty = file(UUID().uuidString, 0, "application/pdf")
        try put(store, empty, in: rig.id)
        XCTAssertEqual(FileRules.issue([empty]), "空文件发不了")
        XCTAssertTrue(mac.sent("file.put").isEmpty)
        let actions = Actions(store: store, toaster: Toaster())
        XCTAssertFalse(actions.interrupt(card, with: chat))
        XCTAssertFalse(chat.send(.submit))
        XCTAssertTrue(mac.sent("stop").isEmpty)
        XCTAssertTrue(mac.sent("send").isEmpty)
        XCTAssertEqual(chat.draft, "caption")
    }

    @MainActor func testOnlySendingRenewsAnExpiredDraftUpload() throws {
        let rig = Rig(), (store, chat) = try online(rig), mac = rig.current
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        var document = file(UUID().uuidString, 4096, "application/pdf")
        document.token = token
        document.tokenAt = rig.clock.now.linkMilliseconds - 86_400_000
        try put(store, document, in: rig.id)
        store.desk.advance()
        XCTAssertTrue(store.filesToBring.isEmpty)
        XCTAssertEqual(mac.sent("file.put").compactMap(\.file?.size), [])
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(mac.sent("file.put").compactMap(\.file?.size), [document.size])
        XCTAssertTrue(mac.sent("send").isEmpty)
        store.brought(document.id, as: "f_new")
        XCTAssertEqual(mac.sent("send").first?.files, ["f_new"])
    }

    @MainActor func testSendingKeepsTheUploadThatBeganInTheDraft() throws {
        let rig = Rig(), (store, chat) = try online(rig), picture = file(UUID().uuidString)
        let mac = rig.current
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        try put(store, picture, in: rig.id)
        let first = try XCTUnwrap(mac.sent("file.put").first)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(mac.sent("file.put"), [first])
        mac.emit(HostMessage(type: "file.error", nonce: first.nonce, code: "full"))
        XCTAssertEqual(chat.items.first?.delivery, .failed(FileDesk.Problem.full.words))
    }

    @MainActor func testAnUnsupportedUploadReleasesTheFollowingMessage() throws {
        for features in [[], ["files"], ["web"]] {
            let rig = Rig(), (store, chat) = try online(rig)
            try put(store, file(UUID().uuidString), in: rig.id)
            XCTAssertTrue(chat.send(.submit))
            chat.draft = "还有"
            XCTAssertTrue(chat.send(.submit))
            rig.current.closed?(nil)
            rig.current.emit(HostMessage(type: "welcome", features: features))
            rig.current.inbox([rig.card()])
            guard case .failed = chat.items.first?.delivery else { XCTFail("Still waiting for an unavailable upload"); continue }
            XCTAssertTrue(rig.current.sent("file.put").isEmpty)
            XCTAssertEqual(rig.current.sent("send").map(\.text), ["还有"])
        }
    }

    @MainActor func testDraftUploadFullBeforeSendDoesNotBlockFollowingText() throws {
        for (code, problem) in [("full", FileDesk.Problem.full), ("too_large", .large)] {
            let rig = Rig(), (store, chat) = try online(rig), picture = file(UUID().uuidString)
            let mac = rig.current
            mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
            try put(store, picture, in: rig.id)
            let put = try XCTUnwrap(mac.sent("file.put").first)
            mac.emit(HostMessage(type: "file.error", nonce: put.nonce, code: code))
            XCTAssertEqual(store.desk.problems[picture.id], problem)
            XCTAssertTrue(chat.send(.submit))
            chat.draft = "还有"
            XCTAssertTrue(chat.send(.submit))
            XCTAssertEqual(chat.items.compactMap(\.delivery), [.failed(problem.words), .sending])
            XCTAssertEqual(mac.sent("send").map(\.text), ["还有"])
            XCTAssertEqual(rig.disk.record?.outbox.first?.delivery, .failed(problem.words))
            mac.result(try XCTUnwrap(mac.sent("send").first))
            XCTAssertTrue(chat.retry(try XCTUnwrap(chat.items.first?.nonce)))
            XCTAssertEqual(mac.sent("file.put").count, 2)
        }
    }

    @MainActor func testMissingWebLeaseEventuallyReleasesUploadQueue() throws {
        let rig = Rig(), (store, chat) = try online(rig), picture = file(UUID().uuidString)
        let mac = rig.current
        mac.onWrite = { [weak mac] in if $0.type == "ping" { mac?.emit(HostMessage(type: "pong", t: $0.t)) } }
        try put(store, picture, in: rig.id)
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "还有"
        XCTAssertTrue(chat.send(.submit))
        for count in 1...3 {
            rig.clock.advance(11_999)
            XCTAssertTrue(mac.sent("send").isEmpty)
            XCTAssertEqual(mac.sent("web.open").count, count)
            rig.clock.advance(1)
        }
        XCTAssertEqual(mac.sent("web.open").count, 3)
        XCTAssertEqual(Set(mac.sent("web.open").compactMap(\.nonce)).count, 3)
        XCTAssertEqual(chat.items.compactMap(\.delivery), [.failed(FileDesk.Problem.line.words), .sending])
        XCTAssertEqual(mac.sent("send").map(\.text), ["还有"])
        mac.result(try XCTUnwrap(mac.sent("send").first))
        rig.clock.advance(60_000)
        XCTAssertEqual(mac.sent("web.open").count, 3)
        XCTAssertTrue(chat.retry(try XCTUnwrap(chat.items.first?.nonce)))
        XCTAssertEqual(mac.sent("web.open").count, 4)
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").first?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        XCTAssertNil(store.webLease)
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        XCTAssertEqual(mac.sent("file.put").count, 1)
    }

    @MainActor func testWebLeaseErrorsBackOffAndRecoverForAllFiles() throws {
        let rig = Rig(), (store, chat) = try online(rig), mac = rig.current
        for _ in 0..<2 { try put(store, file(UUID().uuidString), in: rig.id) }
        XCTAssertTrue(chat.send(.submit))
        mac.emit(HostMessage(type: "web.error", nonce: mac.sent("web.open").last?.nonce))
        rig.clock.advance(1499)
        XCTAssertEqual(mac.sent("web.open").count, 1)
        rig.clock.advance(1)
        XCTAssertEqual(mac.sent("web.open").count, 2)
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 80, ticket: "bad"))
        rig.clock.advance(2999)
        XCTAssertEqual(mac.sent("web.open").count, 2)
        rig.clock.advance(1)
        XCTAssertEqual(mac.sent("web.open").count, 3)
        mac.emit(HostMessage(type: "web.ready", nonce: mac.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        XCTAssertEqual(mac.sent("file.put").count, 2)
        XCTAssertTrue(store.desk.problems.isEmpty)
        XCTAssertEqual(chat.items.first?.delivery, .queued)
    }

    private func picture() throws -> FileChoice {
        let bytes = try drawn(10, 10, .png)
        return FileChoice {
            let copy = try FileDesk.draft("one.png")
            try bytes.write(to: copy)
            return copy
        }
    }

    @MainActor private func finishReading(_ store: AppStore, _ id: SessionID) async throws {
        for _ in 0..<100 where store.desk.reading[id]?.isEmpty == false { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(store.desk.reading[id]?.isEmpty != false)
    }

    @MainActor func testPastedPictureReservesItsRecipientBeforeLoading() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        greet(rig, key: "before")
        let image = NSItemProvider(), bytes = try drawn(32, 32, .png)
        image.registerDataRepresentation(forTypeIdentifier: UTType.png.identifier, visibility: .all) { done in
            done(bytes, nil)
            return nil
        }
        let choices = Clipboard.pictures(from: [NSItemProvider(object: "skip" as NSString), image])
        XCTAssertEqual(choices.count, 1)
        store.desk.take(choices, for: rig.id)
        XCTAssertEqual(store.desk.reading[rig.id]?.first?.recipient.key, "before")
        greet(rig, key: "after")
        try await finishReading(store, rig.id)
        XCTAssertEqual(store.files(in: rig.id).count, 1)
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.submit))
    }

    @MainActor func testSlowPictureKeepsOriginalRecipient() async throws {
        for follows in [false, true] {
            let rig = Rig(), (store, chat) = try online(rig)
            greet(rig, key: "before")
            store.desk.take([try picture()], for: rig.id)
            var next = rig.card()
            next.key = "after"
            next.was = follows ? "before" : nil
            rig.current.inbox([next])
            next.was = nil
            rig.current.inbox([next])
            chat.draft = "now"
            try await finishReading(store, rig.id)
            XCTAssertEqual(store.files(in: rig.id).count, 1)
            XCTAssertEqual(chat.draftTarget, follows ? .same : .newConversation)
            XCTAssertEqual(chat.send(.submit), follows)
            if !follows {
                XCTAssertTrue(chat.adoptDraft())
                XCTAssertTrue(chat.send(.submit))
            }
        }
    }

    @MainActor func testWithdrawPictureIntoReplacementDraftRequiresAdoption() throws {
        for changed in [true, false] {
            let rig = Rig(), (store, chat) = try online(rig)
            greet(rig, key: "before")
            let one = file(UUID().uuidString), two = file(UUID().uuidString)
            try put(store, one, in: rig.id)
            XCTAssertTrue(chat.send(.submit))
            let nonce = try XCTUnwrap(chat.items.last?.nonce)
            if changed { greet(rig, key: "after") }
            try put(store, two, in: rig.id)
            XCTAssertTrue(chat.withdraw(nonce, toDraft: true))
            XCTAssertEqual(store.files(in: rig.id).map(\.id), [two.id, one.id])
            chat.draft = "both"
            XCTAssertEqual(chat.draftTarget, changed ? .newConversation : .same)
            XCTAssertEqual(chat.send(.submit), !changed)
            if changed { XCTAssertTrue(chat.adoptDraft()); XCTAssertTrue(chat.send(.submit)) }
        }
    }

    @MainActor func testCaptionWaitsForSelectedPictureRead() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        chat.draft = "caption"
        store.desk.take([try picture(), try picture()], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertFalse(chat.send(.submit))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        try await finishReading(store, rig.id)
        let files = try XCTUnwrap(rig.disk.record?.outbox.first?.files)
        XCTAssertEqual(files.count, 2)
        XCTAssertEqual(chat.draft, "")
        XCTAssertTrue(store.files(in: rig.id).isEmpty)
        for (index, file) in files.enumerated() { store.brought(file.id, as: "f_\(index)") }
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["caption"])
        XCTAssertEqual(rig.current.sent("send").first?.files, ["f_0", "f_1"])
    }

    @MainActor func testUnreadableSelectionLeavesCaptionAndReleasesSend() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        chat.draft = "keep"
        store.desk.take([FileChoice { throw LinkIssue.unavailable }, try picture()], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        try await finishReading(store, rig.id)
        XCTAssertNotNil(store.desk.notes[rig.id])
        XCTAssertEqual(chat.draft, "keep")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.disk.record?.outbox.first?.files?.count, 1)
    }

    @MainActor func testOnlyPictureCanBeSentWhileItIsReadAndCancelled() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        store.desk.take([try picture()], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        store.desk.remove(try XCTUnwrap(store.desk.reading[rig.id]?.first?.id), from: rig.id)
        XCTAssertTrue(chat.items.isEmpty)
        store.desk.take([try picture()], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        try await finishReading(store, rig.id)
        store.brought(try XCTUnwrap(rig.disk.record?.outbox.first?.files?.first?.id), as: token)
        XCTAssertEqual(rig.current.sent("send").map(\.text), [""])
        XCTAssertEqual(rig.current.sent("send").first?.files, [token])
    }

    @MainActor func testStopAndFillWaitForTheSameSelection() async throws {
        for stop in [true, false] {
            let rig = Rig(), (store, chat) = try online(rig)
            store.desk.take([try picture()], for: rig.id)
            chat.draft = "caption"
            if stop {
                let nonce = try XCTUnwrap(chat.sendAfterStop())
                store.stopped(nonce, in: rig.id, problem: nil)
            } else { XCTAssertTrue(chat.send(.fill)) }
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            try await finishReading(store, rig.id)
            store.brought(try XCTUnwrap(rig.disk.record?.outbox.first?.files?.first?.id), as: token)
            XCTAssertEqual(rig.current.sent("send").map(\.text), ["caption"])
            XCTAssertEqual(rig.current.sent("send").first?.mode, stop ? .submit : .fill)
            XCTAssertEqual(rig.current.sent("send").first?.files, [token])
        }
    }

    @MainActor func testReplacementWhileReadingDoesNotInheritTheTap() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        greet(rig, key: "old")
        store.desk.take([try picture()], for: rig.id)
        chat.draft = "caption"
        XCTAssertTrue(chat.send(.submit))
        greet(rig, key: "new")
        try await finishReading(store, rig.id)
        XCTAssertEqual(chat.draft, "caption")
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertFalse(chat.send(.submit))
        XCTAssertTrue(chat.adoptDraft())
        XCTAssertTrue(chat.send(.submit))
    }

    @MainActor func testReusedRowIDDoesNotBringAlongThePreviousPicture() throws {
        let rig = Rig(), (store, chat) = try online(rig)
        greet(rig, key: "old")
        let picture = file(UUID().uuidString)
        try put(store, picture, in: rig.id)
        store.brought(picture.id, as: token)
        XCTAssertTrue(chat.send(.submit))
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        rig.current.result(sent)
        let row = FeedItem(id: "same", kind: .user, at: rig.clock.now.linkMilliseconds, text: "[Image #1]")
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(chat.items.first?.nonce, sent.nonce)
        greet(rig, key: "new")
        rig.current.snapshot(rig.id, items: [row], gen: "g2")
        XCTAssertNil(chat.items.first?.nonce)
        greet(rig, key: "old")
        rig.current.snapshot(rig.id, items: [row], gen: "g3")
        XCTAssertEqual(chat.items.first?.nonce, sent.nonce)
    }

    @MainActor func testInterruptSendsPreparedPictureWithItsCaption() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        var card = rig.card()
        card.state = .working
        card.turn = .working
        rig.current.inbox([card])
        let one = file(UUID().uuidString)
        try put(store, one, in: rig.id)
        store.brought(one.id, as: token)
        chat.draft = "caption"
        let actions = Actions(store: store, toaster: Toaster())
        XCTAssertTrue(actions.interrupt(card, with: chat))
        XCTAssertEqual(rig.disk.record?.outbox.first?.afterStop, true)
        XCTAssertEqual(rig.disk.record?.outbox.first?.files?.map(\.id), [one.id])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.result(try XCTUnwrap(rig.current.sent("stop").first))
        for _ in 0..<50 where rig.current.sent("send").isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["caption"])
        XCTAssertEqual(rig.current.sent("send").first?.files, [token])
        XCTAssertTrue(store.files(in: rig.id).isEmpty)
        XCTAssertTrue(chat.draft.isEmpty)
    }

    @MainActor func testAMessageWaitsForItsFiles() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        let picture = file(UUID().uuidString), (paper, copy) = try makePDF(rig)
        try put(store, picture, in: rig.id)
        XCTAssertTrue(store.attach(paper, from: copy, to: rig.id))
        chat.draft = "看看"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "还有"
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(store.files(in: rig.id), [])
        XCTAssertEqual(rig.current.sent("send").count, 0, "The second one does not overtake it")
        store.brought(picture.id, as: token)
        XCTAssertEqual(rig.current.sent("send").count, 0)
        store.brought(paper.id, as: "f_2")
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(sent.files, [token, "f_2"])
        XCTAssertEqual(sent.text, "看看")
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: sent.nonce, status: "delivered"))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["看看", "还有"])
        let (small, large) = (await isThere(store, picture), await isThere(store, paper))
        XCTAssertTrue(small, "The conversation shows it")
        XCTAssertTrue(large, "The assistant may still have it in its queue")
        // The Mac does not say whose message it is.
        let row = FeedItem(id: "u9", kind: .user, at: rig.clock.now.linkMilliseconds, text: "[Image #1] \"/x/link-files/2026-12-27/b-0123456789ab.pdf\" 看看")
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g", cursor: "1", items: [row], hasMore: false, turn: .idle))
        XCTAssertEqual(chat.items.filter { $0.id == "u9" }.map(\.nonce), [sent.nonce])
        XCTAssertEqual(chat.items.filter { $0.text?.contains("看看") == true }.count, 1)
        let recorded = await isThere(store, paper)
        XCTAssertTrue(recorded, "The conversation can still open the PDF")
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g", cursor: "1", items: [row], hasMore: false, turn: .idle))
        XCTAssertEqual(chat.items.first?.nonce, sent.nonce, "Also when it comes again")
    }

    /// The app can be closed while a file is still on its way. What was sent is not a draft again then.
    @MainActor func testAWaitingMessageIsOnTheDisk() throws {
        let rig = Rig(), (store, chat) = try online(rig), picture = file(UUID().uuidString)
        try put(store, picture, in: rig.id)
        XCTAssertFalse(store.isBusy)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.disk.record?.outbox.map { $0.files?.map(\.id) }, [[picture.id]])
        XCTAssertNil(rig.disk.record?.attached?[rig.id]?.first)
        XCTAssertTrue(store.isBusy, "There is something to wait for")
    }

    /// Behind other apps: what has begun may end, nothing new begins.
    @MainActor func testUploadsBehindOtherApps() throws {
        let rig = Rig(), (store, _) = try online(rig), files = (0..<4).map { _ in file(UUID().uuidString) }
        store.lingers = { nil }
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        for one in files { try put(store, one, in: rig.id) }
        XCTAssertEqual(rig.current.sent("file.put").count, 3)
        store.scene(.background)
        rig.clock.advance(4_000)
        XCTAssertEqual(rig.current.sent("feed.close").map(\.id), [rig.id])
        let first = try XCTUnwrap(rig.current.sent("file.put").first?.file?.nonce)
        rig.current.emit(HostMessage(type: "file.ready", nonce: first, token: token))
        rig.current.emit(HostMessage(type: "file.done", token: token))
        XCTAssertEqual(store.desk.progress.count, 2, "The other two go on")
        XCTAssertEqual(rig.current.sent("file.put").count, 3)
        store.scene(.active)
        rig.current.emit(HostMessage(type: "pong", t: rig.current.sent("ping").last?.t))
        XCTAssertEqual(rig.current.sent("file.put").count, 4)
    }

    @MainActor func testAPictureAloneAndTheWayBack() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        let picture = file(UUID().uuidString)
        try put(store, picture, in: rig.id)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertFalse(chat.send(.submit))
        let nonce = try XCTUnwrap(chat.items.last?.nonce)
        XCTAssertEqual(store.sentFiles[nonce]?.files.map(\.id), [picture.id])
        XCTAssertTrue(chat.withdraw(nonce, toDraft: true))
        XCTAssertEqual(store.files(in: rig.id).map(\.id), [picture.id])
        XCTAssertNil(store.sentFiles[nonce])
        // For whom it was chosen counts as with words.
        greet(rig, key: "another")
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.submit))
        XCTAssertTrue(chat.adoptDraft())
        XCTAssertTrue(chat.send(.submit))
        store.brought(picture.id, as: token)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(sent.text, "")
        // Refused before anything was written: the same word again. Unknown: a new one.
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: sent.nonce, status: "rejected", code: "draft"))
        XCTAssertTrue(chat.retry(try XCTUnwrap(sent.nonce)))
        XCTAssertEqual(rig.current.sent("send").last?.files, [token])
        let second = try XCTUnwrap(rig.current.sent("send").last?.nonce)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: second, status: "unknown"))
        XCTAssertTrue(chat.retry(second))
        XCTAssertEqual(rig.current.sent("send").count, 2, "It waits for a new upload")
        XCTAssertNil(store.filesToBring.first?.token)
        let last = try XCTUnwrap(chat.items.last?.nonce)
        store.stopWaiting(for: picture.id, because: "x")
        XCTAssertEqual(chat.items.last?.delivery, .failed("x"))
        XCTAssertTrue(chat.discard(last))
        let there = await isThere(store, picture)
        XCTAssertFalse(there)
    }

    @MainActor func testAStalledSweepLeavesTheStoreAndANewAttachmentAlone() async throws {
        let folder = URL.temporaryDirectory.appending(path: UUID().uuidString), rig = Rig()
        let orphan = folder.appending(path: "files/old")
        try FileManager.default.createDirectory(at: orphan, withIntermediateDirectories: true)
        try JSONEncoder().encode(PhoneRecord(address: rig.address)).write(to: folder.appending(path: "phone"))
        let listing = expectation(description: "Looking for old files")
        let resume = DispatchSemaphore(value: 0)
        let disk = ProtectedDisk(directory: folder, listingFiles: { url in
            XCTAssertFalse(Thread.isMainThread)
            listing.fulfill()
            XCTAssertEqual(resume.wait(timeout: .now() + 3), .success, "Cleanup held up the main actor")
            return (try? FileManager.default.contentsOfDirectory(atPath: url.path)) ?? []
        })
        let store = rig.make(disk: disk)
        let new = file(UUID().uuidString, at: rig.clock.now.linkMilliseconds)
        XCTAssertFalse(store.attach(new, from: folder.appending(path: "phone"), to: rig.id))
        await fulfillment(of: [listing], timeout: 2)
        XCTAssertFalse(store.isRestoring)
        XCTAssertEqual(rig.sockets.count, 1)
        try put(store, new, in: rig.id)
        resume.signal()
        disk.flush()
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: disk.files.path), [new.id])
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: new).path))
        store.forget()
    }

    @MainActor func testFilesSurviveANewStartForFourteenDays() async throws {
        let folder = URL.temporaryDirectory.appending(path: "file-tests-" + UUID().uuidString), rig = Rig()
        let now = rig.clock.now.linkMilliseconds
        let new = file(UUID().uuidString, at: now), old = file(UUID().uuidString, at: now - FileRules.days - 1), gone = file(UUID().uuidString)
        do {
            let disk = ProtectedDisk(directory: folder), store = rig.make(disk: disk)
            kept.append(store)
            for _ in 0..<50 where store.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
            try store.pair(rig.address)
            greet(rig)
            for file in [new, old, gone] { try put(store, file, in: rig.id) }
            store.detach(gone.id, from: rig.id)
            let lost = disk.files.appending(path: "lost")
            try FileManager.default.createDirectory(at: lost, withIntermediateDirectories: true)
            store.scene(.background)
            disk.flush()
        }
        let disk = ProtectedDisk(directory: folder), store = rig.make(disk: disk)
        kept.append(store)
        for _ in 0..<50 where store.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(store.files(in: rig.id).map(\.id), [new.id])
        disk.flush()
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: disk.files.path), [new.id])
        store.forget()
        XCTAssertFalse(FileManager.default.fileExists(atPath: folder.path))
    }

    // MARK: To the Mac

    func testMessagesOfTheProtocol() throws {
        let put = try XCTUnwrap(PhoneMessage(type: "file.put", file: FilePut(nonce: "n1234567", name: "图.jpg", size: 9, kind: "image/jpeg")).encoded())
        let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(put.utf8)) as? [String: Any])
        XCTAssertEqual(fields as NSDictionary, ["type": "file.put", "nonce": "n1234567", "name": "图.jpg", "size": 9, "kind": "image/jpeg"])
        let send = try XCTUnwrap(PhoneMessage(type: "send", text: "", files: ["f_1"]).encoded())
        XCTAssertTrue(send.contains(#""files":["f_1"]"#) && send.contains(#""text":"""#))
        XCTAssertFalse(try XCTUnwrap(PhoneMessage(type: "send", text: "x").encoded()).contains("files"))
    }

    @MainActor func testTheBytesArrive() async throws {
        let lab = try WebLab(), lease = LocalTunnel.Lease(host: "127.0.0.1", port: lab.tunnelPort, ticket: lab.ticket)
        defer { lab.stop() }
        for size in [0, 5, 64 * 1024, 700_001] {
            let bytes = Data((0..<size).map { UInt8(truncatingIfNeeded: $0 &* 31) }), place = try FileDesk.draft("bytes")
            try bytes.write(to: place)
            let came = expectation(description: "\(size)")
            lab.put = { token, data in XCTAssertEqual(token, "f_x"); XCTAssertEqual(data, bytes); came.fulfill() }
            var parts: [Double] = []
            let pipe = FilePipe(place, size: size, token: "f_x", over: lease, moved: { parts.append($0) }, failed: { XCTFail("It broke off") })
            await fulfillment(of: [came], timeout: 5)
            if size > 0 { XCTAssertEqual(parts.last, 1) }
            pipe?.cancel()
        }
        lab.putBreaks = 1
        lab.put = { _, _ in }
        let broken = expectation(description: "It says so"), place = try FileDesk.draft("bytes")
        try Data(count: 5_000_000).write(to: place)
        let pipe = FilePipe(place, size: 5_000_000, token: "f_x", over: lease, moved: { _ in }, failed: { broken.fulfill() })
        await fulfillment(of: [broken], timeout: 5)
        pipe?.cancel()
    }
}

extension FileTests {
    /// Antigravity numbers its messages, so another conversation can bring back an old label.
    @MainActor func testSentPicturesStayWithTheirConversation() throws {
        let rig = Rig(), (store, chat) = try online(rig), picture = file(UUID().uuidString)
        try put(store, picture, in: rig.id)
        store.brought(picture.id, as: token)
        chat.draft = "caption"
        XCTAssertTrue(chat.send(.submit))
        let waiting = try XCTUnwrap(chat.items.last)
        XCTAssertEqual(store.files(of: waiting, in: rig.id)?.files.map(\.id), [picture.id])
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        rig.current.result(sent)
        let row = FeedItem(id: "7:user", kind: .user, at: rig.clock.now.linkMilliseconds, text: "caption", nonce: sent.nonce)
        rig.current.snapshot(rig.id, items: [row])
        XCTAssertEqual(store.files(of: row, in: rig.id)?.files.map(\.id), [picture.id])
        greet(rig, key: "another")
        XCTAssertNil(store.files(of: row, in: rig.id))
    }

    @MainActor func testAnExactNonceMovesThePictureBeforeEitherRowIsMatched() throws {
        for variant in 0..<3 {
            let rig = Rig(), (store, chat) = try online(rig)
            let picture = file(UUID().uuidString)
            try put(store, picture, in: rig.id)
            store.brought(picture.id, as: token)
            chat.draft = "caption"
            XCTAssertTrue(chat.send(.submit))
            let sent = try XCTUnwrap(rig.current.sent("send").first), nonce = try XCTUnwrap(sent.nonce)
            rig.current.result(sent)
            let first = FeedItem(id: "first", kind: .user, at: rig.clock.now.linkMilliseconds, text: "caption")
            let exact = FeedItem(id: "second", kind: .user, at: rig.clock.now.linkMilliseconds + 1, text: "caption", nonce: nonce)
            rig.current.snapshot(rig.id, items: [first])
            XCTAssertEqual(chat.items.first?.nonce, nonce)
            XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
            // A guess made only on the phone needs no withdrawal from the Mac.
            let changed = [[first, exact], [exact, first], [exact]][variant]
            rig.current.emit(.init(type: "feed.delta", id: rig.id, gen: "g1", cursor: "c2", items: changed, turn: .idle))
            XCTAssertEqual(chat.items, [first, exact])
            XCTAssertEqual(Set(FeedRow.build(chat.items).map(\.id)).count, 2)
            XCTAssertEqual(rig.disk.record?.sent?[nonce]?.row, exact.id)
            var later = exact
            later.nonce = nil
            rig.current.snapshot(rig.id, items: [first, later])
            XCTAssertEqual(chat.items, [first, exact])
            XCTAssertEqual(rig.current.sent("send").count, 1)
        }
    }
}

extension FileTests {
    @MainActor private func makePDF(_ rig: Rig, _ title: String = "Paper") throws -> (Attachment, URL) {
        let url = try FileDesk.draft("report.pdf")
        let pdf = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 300, height: 400))
        try pdf.writePDF(to: url) { page in
            page.beginPage()
            (title as NSString).draw(at: CGPoint(x: 20, y: 20), withAttributes: nil)
        }
        let file = Attachment(id: UUID().uuidString, name: url.lastPathComponent, kind: "application/pdf",
                              size: try Data(contentsOf: url).count, at: rig.clock.now.linkMilliseconds)
        return (file, url)
    }

    @MainActor private func echo(_ file: Attachment, from url: URL, on store: AppStore, _ rig: Rig, beforeResult: Bool = false) async throws -> FeedItem {
        let chat = store.conversation(rig.id)
        XCTAssertTrue(store.attach(file, from: url, to: rig.id))
        store.brought(file.id, as: token)
        chat.draft = file.id
        XCTAssertTrue(chat.send(.submit))
        for _ in 0..<100 where rig.current.sent("send").last?.text != file.id { try await Task.sleep(for: .milliseconds(20)) }
        let sent = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(sent.text, file.id)
        if !beforeResult { rig.current.result(sent) }
        let row = FeedItem(id: file.id, kind: .user, at: rig.clock.now.linkMilliseconds,
                           text: "\"/x/link-files/2026-12-27/\(file.name)\" \(file.id)")
        rig.current.snapshot(rig.id, items: [row])
        if beforeResult { rig.current.result(sent) }
        let shown = try XCTUnwrap(chat.items.first { $0.id == row.id })
        XCTAssertEqual(shown.nonce, sent.nonce)
        return shown
    }

    @MainActor func testSameNamedPDFsOpenFromTheirOwnMessagesAfterRestartAndForget() async throws {
        let rig = Rig(), folder = URL.temporaryDirectory.appending(path: UUID().uuidString)
        let disk = ProtectedDisk(directory: folder), store = rig.make(disk: disk)
        kept.append(store)
        try store.pair(rig.address)
        for _ in 0..<100 where store.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertFalse(store.isRestoring)
        greet(rig)
        store.conversation(rig.id).open()
        var rows = [FeedItem](), originals = [Data]()
        for title in ["First", "Second"] {
            let (file, url) = try makePDF(rig, title)
            originals.append(try Data(contentsOf: url))
            rows.append(try await echo(file, from: url, on: store, rig, beforeResult: !rows.isEmpty))
        }
        XCTAssertNotEqual(originals[0], originals[1])
        rig.current.snapshot(rig.id, items: rows)
        store.scene(.background)
        disk.flush()
        let next = rig.make(disk: ProtectedDisk(directory: folder))
        kept.append(next)
        for _ in 0..<100 where next.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertFalse(next.isRestoring)
        let restored = next.conversation(rig.id).items
        XCTAssertEqual(restored.map(\.id), rows.map(\.id))
        for (index, row) in restored.enumerated() {
            let file = try XCTUnwrap(next.files(of: row, in: rig.id)?.files.first)
            XCTAssertEqual(file.name, "report.pdf")
            XCTAssertEqual(try Data(contentsOf: next.place(of: file)), originals[index])
        }
        next.forget()
        XCTAssertTrue(next.sentFiles.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: folder.path))
    }

    @MainActor func testSentPDFExpiresAtFourteenDaysEvenWithoutRestart() async throws {
        let rig = Rig(), (store, _) = try online(rig), (pdf, url) = try makePDF(rig)
        let row = try await echo(pdf, from: url, on: store, rig)
        store.scene(.background)
        rig.clock.advance(Int(FileRules.days) - 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: pdf).path))
        XCTAssertEqual(store.files(of: row, in: rig.id)?.files.first?.id, pdf.id)
        rig.clock.advance(1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: store.place(of: pdf).path))
        XCTAssertNil(store.files(of: row, in: rig.id))
        XCTAssertNil(rig.make().files(of: row, in: rig.id))
    }

    @MainActor func testRestartExpiresEachCopyButLeavesTheOutboxAlone() async throws {
        let rig = Rig(), disk = ProtectedDisk(directory: URL.temporaryDirectory.appending(path: UUID().uuidString))
        let now = rig.clock.now.linkMilliseconds, cutoff = now - FileRules.days
        let old = file("old", 10, "application/pdf", at: cutoff), new = file("new", 10, "application/pdf", at: now)
        let waiting = file("waiting", 10, "application/pdf", at: cutoff)
        let pending = OutgoingItem(id: rig.id, text: "", mode: .submit, madeAt: now, delivery: .failed("failed"), files: [waiting])
        var record = PhoneRecord(address: rig.address, outbox: [pending])
        record.sent = ["done": SentFiles(id: rig.id, files: [old, new], row: "one"), pending.nonce: SentFiles(id: rig.id, files: [waiting])]
        for file in [old, new, waiting] {
            let folder = disk.files.appending(path: file.id)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data(count: file.size).write(to: folder.appending(path: file.name))
        }
        XCTAssertTrue(disk.withdraw(record))
        let store = rig.make(disk: disk)
        defer { store.forget() }
        for _ in 0..<100 where store.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertFalse(store.isRestoring)
        disk.flush()
        XCTAssertEqual(store.sentFiles["done"]?.files, [new])
        XCTAssertEqual(FileMarks.names([old.name, new.name], beside: [new]), [new.name, old.name])
        XCTAssertEqual(FileMarks.names([new.name, new.name], beside: [new]), [new.name, new.name])
        XCTAssertEqual(store.sentFiles[pending.nonce]?.files, [waiting])
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: disk.files.path).sorted(), [new.id, waiting.id])
    }

    @MainActor func testSentPDFAndPicturesShareTwoHundredMiB() async throws {
        let rig = Rig(), (store, _) = try online(rig), (pdf, url) = try makePDF(rig)
        let row = try await echo(pdf, from: url, on: store, rig)
        for index in 0..<8 {
            rig.clock.advance(1)
            let photo = file(UUID().uuidString, FileRules.each, at: rig.clock.now.linkMilliseconds)
            let source = try FileDesk.draft(photo.name)
            try Data().write(to: source)
            let handle = try FileHandle(forWritingTo: source)
            try handle.truncate(atOffset: UInt64(photo.size))
            try handle.close()
            XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: pdf).path), "Before picture \(index + 1)")
            _ = try await echo(photo, from: source, on: store, rig)
        }
        XCTAssertNil(store.files(of: row, in: rig.id))
        XCTAssertFalse(FileManager.default.fileExists(atPath: store.place(of: pdf).path))
        XCTAssertEqual(store.sentFiles.values.flatMap(\.files).reduce(0) { $0 + $1.size }, FileRules.together)
        rig.clock.advance(1)
        let (new, copy) = try makePDF(rig)
        let latest = try await echo(new, from: copy, on: store, rig)
        XCTAssertNotNil(store.files(of: latest, in: rig.id))
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: new).path))
        XCTAssertEqual(store.sentFiles.values.flatMap(\.files).count, 8)
    }

    @MainActor func testDiscardedPDFDoesNotRemoveAnotherMessageWithTheSameName() async throws {
        let rig = Rig(), (store, chat) = try online(rig), (one, first) = try makePDF(rig)
        let row = try await echo(one, from: first, on: store, rig)
        let (two, second) = try makePDF(rig)
        XCTAssertTrue(store.attach(two, from: second, to: rig.id))
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(chat.items.last?.nonce)
        store.stopWaiting(for: two.id, because: "failed")
        XCTAssertTrue(chat.discard(nonce))
        XCTAssertNil(store.sentFiles[nonce])
        XCTAssertFalse(FileManager.default.fileExists(atPath: store.place(of: two).path))
        XCTAssertEqual(store.files(of: row, in: rig.id)?.files.first?.id, one.id)
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: one).path))
    }

    @MainActor func testDraftAndSentDocumentsUseQuickLookAndSayWhenMissing() async throws {
        let rig = Rig(), (store, _) = try online(rig)
        for ext in ["txt", "csv", "docx", "xlsx", "pptx"] {
            let source = try FileDesk.draft("report." + ext)
            try Data("a,b\n1,2".utf8).write(to: source)
            let file = Attachment(id: UUID().uuidString, name: source.lastPathComponent, kind: "application/octet-stream", size: 7, at: rig.clock.now.linkMilliseconds)
            let supported = QLPreviewController.canPreview(source as NSURL)
            if ["txt", "csv"].contains(ext) { XCTAssertTrue(supported) }
            XCTAssertEqual(file.preview(at: source), supported ? .open(source) : .unsupported)
            let row = try await echo(file, from: source, on: store, rig)
            let place = store.place(of: file)
            if supported {
                XCTAssertEqual(file.preview(at: place), .open(place))
                try FileManager.default.removeItem(at: place)
                XCTAssertEqual(file.preview(at: place), .missing)
            } else { XCTAssertFalse(FileManager.default.fileExists(atPath: place.path)) }
            XCTAssertEqual(store.files(of: row, in: rig.id)?.files.first?.name, file.name)
        }
    }

    @MainActor func testDocumentLeavesWithTheUnrecordedDelivery() throws {
        let rig = Rig(), (store, chat) = try online(rig)
        let paper = file(UUID().uuidString, 500, "application/pdf")
        try put(store, paper, in: rig.id)
        XCTAssertTrue(chat.send(.submit))
        store.brought(paper.id, as: token)
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        rig.current.result(sent)
        store.scene(.background)
        rig.clock.advance(86_399_999)
        XCTAssertTrue(FileManager.default.fileExists(atPath: store.place(of: paper).path))
        rig.clock.advance(1)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertFalse(FileManager.default.fileExists(atPath: store.place(of: paper).path))
    }

    @MainActor func testDroppedFilesSurviveDeliveryAndRestartForAnotherUpload() throws {
        for retry in [false, true] {
            let rig = Rig(), (store, chat) = try online(rig)
            let files = [file(UUID().uuidString), file(UUID().uuidString, 500, "application/pdf")]
            for file in files { try put(store, file, in: rig.id) }
            chat.draft = "看看"
            XCTAssertTrue(chat.send(.submit))
            store.brought(files[0].id, as: token)
            store.brought(files[1].id, as: "f_2")
            let sent = try XCTUnwrap(rig.current.sent("send").first)
            let nonce = try XCTUnwrap(sent.nonce)
            rig.current.result(sent)
            let next = rig.make(), open = next.conversation(rig.id)
            greet(rig)
            let late = try XCTUnwrap(HostMessage.decode(#"{"type":"result","id":"term_a","nonce":"\#(nonce)","status":"rejected","code":"dropped","late":true}"#))
            rig.current.emit(late)
            XCTAssertEqual(open.items.first?.delivery, .failed("打断时它还在排队，没有被读到"))
            for file in files { XCTAssertEqual(try Data(contentsOf: next.place(of: file)), Data(count: file.size)) }
            if retry {
                XCTAssertTrue(open.retry(nonce))
            } else {
                XCTAssertTrue(open.putBack(nonce))
                XCTAssertEqual(next.files(in: rig.id), files)
                XCTAssertTrue(open.send(.submit))
            }
            rig.current.emit(late)
            XCTAssertEqual(next.filesToBring, files)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            next.brought(files[0].id, as: "f_3")
            next.brought(files[1].id, as: "f_4")
            let again = try XCTUnwrap(rig.current.sent("send").first)
            XCTAssertEqual(again.files, ["f_3", "f_4"])
            XCTAssertNotEqual(again.nonce, nonce)
        }
    }
}

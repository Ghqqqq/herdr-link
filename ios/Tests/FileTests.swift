import ImageIO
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

    @MainActor func testAMessageWaitsForItsFiles() async throws {
        let rig = Rig(), (store, chat) = try online(rig)
        let picture = file(UUID().uuidString), paper = file(UUID().uuidString, 500, "application/pdf")
        try put(store, picture, in: rig.id)
        try put(store, paper, in: rig.id)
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
        XCTAssertFalse(large)
        // The Mac does not say whose message it is.
        let row = FeedItem(id: "u9", kind: .user, at: rig.clock.now.linkMilliseconds, text: "[Image #1] \"/x/link-files/2026-12-27/b-0123456789ab.pdf\" 看看")
        rig.current.emit(HostMessage(type: "feed.snapshot", id: rig.id, gen: "g", cursor: "1", items: [row], hasMore: false, turn: .idle))
        XCTAssertEqual(chat.items.filter { $0.id == "u9" }.map(\.nonce), [sent.nonce])
        XCTAssertEqual(chat.items.filter { $0.text?.contains("看看") == true }.count, 1)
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
        }
        let disk = ProtectedDisk(directory: folder), store = rig.make(disk: disk)
        kept.append(store)
        for _ in 0..<50 where store.isRestoring { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(store.files(in: rig.id).map(\.id), [new.id])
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

import UIKit
import XCTest
@testable import HerdrLink

@MainActor final class PreparingFilesTests: XCTestCase {
    private func open(_ rig: Rig) throws -> (AppStore, Conversation) {
        let store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "files", "feed.picture"]))
        let chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(rig.id)
        return (store, chat)
    }

    private func choice(_ name: String) -> FileChoice {
        FileChoice {
            let url = try FileDesk.draft(name)
            try Data("test".utf8).write(to: url)
            return url
        }
    }

    private func wait(_ ready: () -> Bool) async throws {
        for _ in 0..<200 where !ready() { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertTrue(ready())
    }

    func testPendingMessageCanBeTakenBackBeforeTheRead() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        chat.draft = "caption"
        store.desk.take([choice("one.jpg")], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        let row = try XCTUnwrap(chat.items.last)
        XCTAssertEqual(row.text, chat.draft)
        XCTAssertEqual(row.delivery, .queued)
        XCTAssertEqual(row.deliveryMessage, "正在读取照片…")
        rig.current.snapshot(rig.id)
        XCTAssertEqual(chat.items.last, row)
        XCTAssertTrue(chat.withdraw(try XCTUnwrap(row.nonce), toDraft: true))
        try await wait { store.desk.reading[rig.id] == nil }
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draft, "caption")
        XCTAssertEqual(store.files(in: rig.id).count, 1)
        XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testAnEditEvenWhenUndoneCancelsTheTap() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        store.desk.take([choice("one.jpg")], for: rig.id)
        chat.draft = "first"
        XCTAssertTrue(chat.send(.submit))
        chat.draft = "second"
        XCTAssertTrue(store.desk.notes[rig.id]?.contains("取消") == true)
        XCTAssertTrue(chat.items.isEmpty)
        chat.draft = "first"
        try await wait { store.desk.reading[rig.id] == nil }
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draft, "first")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testOneBlockedReadDoesNotHoldTheOthers() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        let (stream, gate) = AsyncStream<Void>.makeStream()
        defer { gate.finish() }
        let first = choice("first.jpg")
        let slow = FileChoice {
            for await _ in stream {}
            return try await first.load()
        }
        store.desk.take([slow, choice("other.jpg")], for: rig.id)
        let id = try XCTUnwrap(store.desk.reading[rig.id]?.first?.id)
        XCTAssertTrue(chat.send(.submit))
        try await wait { store.files(in: rig.id).first?.name == "other.jpg" }
        store.desk.remove(id, from: rig.id)
        XCTAssertTrue(store.desk.notes[rig.id]?.contains("取消") == true)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.disk.record?.outbox.first?.files?.map(\.name), ["other.jpg"])
        gate.finish()
        try await wait { store.desk.reading[rig.id] == nil }
        XCTAssertTrue(store.files(in: rig.id).isEmpty)
    }

    func testPreparedMessageKeepsItsPlaceAndSelectionOrder() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        let (stream, gate) = AsyncStream<Void>.makeStream()
        defer { gate.finish() }
        let first = choice("one.jpg")
        let slow = FileChoice {
            for await _ in stream {}
            return try await first.load()
        }
        store.desk.take([slow, choice("two.jpg")], for: rig.id)
        XCTAssertTrue(chat.send(.submit))
        let nonce = try XCTUnwrap(chat.items.last?.nonce)
        try await wait { store.files(in: rig.id).count == 1 }
        gate.finish()
        try await wait { store.desk.reading[rig.id] == nil }
        XCTAssertEqual(chat.items.map(\.nonce), [nonce])
        XCTAssertNil(chat.items.last?.deliveryMessage)
        XCTAssertEqual(rig.disk.record?.outbox.first?.files?.map(\.name), ["one.jpg", "two.jpg"])
        XCTAssertTrue(store.files(in: rig.id).isEmpty)
    }

    func testSentAndNamedPDFs() throws {
        let paper = Attachment(id: "paper", name: "report.PDF", kind: "application/octet-stream", size: 10, at: 0)
        XCTAssertTrue(paper.isPDF)
        XCTAssertTrue(MarkdownPages.page("报告 `docs/report.pdf`").linksMac)
        XCTAssertTrue(MarkdownPages.page("[报告](docs/report.pdf)").linksMac)
    }

    func testReopeningANamedPictureFetchesBothSizesAgain() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        defer { withExtendedLifetime(store) {} }
        let shot = Shot(item: UUID().uuidString, path: "./figure.png")
        var bytes = Data()
        rig.current.onWrite = { [weak rig] request in
            guard request.type == "feed.picture", let rig else { return }
            let reply = HostMessage(type: "feed.picture", id: rig.id, nonce: request.nonce, jpeg: bytes.base64EncodedString())
            Task { @MainActor in rig.current.emit(reply) }
        }
        for width in [8, 16] {
            let size = CGSize(width: width, height: 4)
            bytes = try XCTUnwrap(UIGraphicsImageRenderer(size: size).image { $0.fill(CGRect(origin: .zero, size: size)) }.jpegData(compressionQuality: 0.8))
            let small = try await ShotLine.picture(shot, in: chat, side: 100)
            XCTAssertEqual(small.width, small.height * width / 4)
            let full = try await ShotLine.bytes(shot, in: chat)
            XCTAssertEqual(full, bytes)
            ShotLine.release(ShotLine.key(shot, chat))
        }
        XCTAssertEqual(rig.current.sent("feed.picture").map { $0.size?.rawValue }, ["small", "full", "small", "full"])
    }

    func testNamedPhotosAndExplicitTextPaths() throws {
        XCTAssertEqual(MarkdownPages.page("图 `out/photo.HEIC`").pictures, ["out/photo.HEIC"])
        for path in ["/tmp/note.txt", "./build.log", "~/project/App.swift", "./src/app.js"] {
            let file = try XCTUnwrap(MacFile(code: path))
            XCTAssertEqual(PageAddress.typed(path), .file(file))
            XCTAssertTrue(MarkdownPages.page("[文件](\(path))").linksMac)
        }
    }
}

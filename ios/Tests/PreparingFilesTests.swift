import UIKit
import UniformTypeIdentifiers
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

    func testShareUsesOnlyTheDisplayedPicture() async throws {
        let bytes = try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 4, height: 5)).image { $0.fill(CGRect(x: 0, y: 0, width: 4, height: 5)) }.jpegData(compressionQuality: 0.8))
        var source: Data? = bytes
        var asks = 0
        let page = PictureViewer.Page(id: "chart", first: { nil }, data: {
            asks += 1
            return try XCTUnwrap(source)
        })
        let shown = try await page.load()
        source = nil
        XCTAssertEqual(shown.export.data, bytes)
        XCTAssertEqual(try shown.export.jpegBytes(), bytes)
        if #available(iOS 18.2, *) {
            let exported = try await shown.export.exported(as: .jpeg)
            XCTAssertEqual(exported, bytes)
        }
        let decodedOffline = try await shown.export.decode()
        XCTAssertEqual(decodedOffline.width, shown.image.width)
        XCTAssertEqual(asks, 1)
        let png = try XCTUnwrap(UIImage(cgImage: shown.image).pngData())
        source = png
        let reopened = try await page.load()
        XCTAssertEqual(reopened.export.data, png)
        if #available(iOS 18.2, *) {
            let exportedPNG = try await reopened.export.exported(as: .png)
            XCTAssertEqual(exportedPNG, png)
        }
        XCTAssertNotEqual(reopened.export.data, shown.export.data)
        XCTAssertEqual(asks, 2)
        // Non-standard image types still export cleanly as JPEG instead of failing Transferable.
        let fallback = PictureExport(data: png, type: .tiff)
        let converted = try fallback.jpegBytes()
        XCTAssertTrue(converted.starts(with: [0xFF, 0xD8]))
        if #available(iOS 18.2, *) {
            let exportedFallback = try await fallback.exported(as: .jpeg)
            XCTAssertTrue(exportedFallback.starts(with: [0xFF, 0xD8]))
        }
    }

    func testNamedChartSharesDisplayedBytesOfflineAndRefetchesOnReopen() async throws {
        let rig = Rig(), (store, chat) = try open(rig)
        defer { withExtendedLifetime(store) {} }
        let shot = Shot(item: UUID().uuidString, path: "./chart.png")
        let firstBytes = try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 8, height: 4)).image {
            UIColor.red.setFill(); $0.fill(CGRect(x: 0, y: 0, width: 8, height: 4))
        }.jpegData(compressionQuality: 0.8))
        let secondBytes = try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 12, height: 6)).image {
            UIColor.blue.setFill(); $0.fill(CGRect(x: 0, y: 0, width: 12, height: 6))
        }.jpegData(compressionQuality: 0.8))
        var current = firstBytes
        let attach: (TestChannel) -> Void = { [weak rig] socket in
            socket.onWrite = { request in
                guard request.type == "feed.picture", let rig else { return }
                let reply = HostMessage(type: "feed.picture", id: rig.id, nonce: request.nonce, jpeg: current.base64EncodedString())
                Task { @MainActor in socket.emit(reply) }
            }
        }
        attach(rig.current)
        let page = PictureViewer.Page(id: shot.id, first: { nil }, data: { try await ShotLine.bytes(shot, in: chat) })
        let shown = try await page.load()
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("feed.picture") }.count, 1)
        // Chart changes on the Mac and the phone goes offline: sharing keeps the displayed bytes.
        current = secondBytes
        rig.current.closed?(nil)
        XCTAssertEqual(shown.export.data, firstBytes)
        if #available(iOS 18.2, *) {
            let exported = try await shown.export.exported(as: .jpeg)
            XCTAssertEqual(exported, firstBytes)
        }
        _ = try await shown.export.decode()
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("feed.picture") }.count, 1)
        // Reopening once back online fetches the new chart fresh.
        attach(rig.current)
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "files", "feed.picture"]))
        rig.current.inbox([rig.card()])
        rig.current.snapshot(rig.id)
        let reopened = try await page.load()
        XCTAssertEqual(reopened.export.data, secondBytes)
        XCTAssertEqual(rig.sockets.flatMap { $0.sent("feed.picture") }.count, 2)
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

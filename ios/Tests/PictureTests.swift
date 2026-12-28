import XCTest
@testable import HerdrLink

@MainActor final class PictureTests: XCTestCase {
    private var kept: [Any] = []

    private func item(_ json: String) throws -> FeedItem { try JSONDecoder().decode(FeedItem.self, from: Data(json.utf8)) }

    func testTheirSizesComeWithTheItem() throws {
        XCTAssertEqual(try item(#"{"id":"t","kind":"tool","pictures":[{"w":1280,"h":800},{"w":590,"h":1180}]}"#).pictures, [.init(w: 1280, h: 800), .init(w: 590, h: 1180)])
        XCTAssertNil(try item(#"{"id":"t","kind":"tool"}"#).pictures)
        // They are asked for by their number. One that means nothing would shift the others.
        for bad in [#"[]"#, #"[{"w":0,"h":8}]"#, #"[{"w":8}]"#, #"[{"w":8,"h":8},{"w":-1,"h":8}]"#, #""x""#] {
            XCTAssertNil(try item(#"{"id":"t","kind":"tool","pictures":\#(bad)}"#).pictures, bad)
        }
        let shots = Shot.all([try item(#"{"id":"a","kind":"tool","pictures":[{"w":4,"h":2}]}"#), try item(#"{"id":"b","kind":"tool"}"#),
                              try item(#"{"id":"c","kind":"tool","pictures":[{"w":1,"h":1},{"w":2,"h":2}]}"#)])
        XCTAssertEqual(shots.map(\.id), ["a/0", "c/0", "c/1"])
    }

    func testTheWordsOfAStepWithoutAName() throws {
        func step(_ label: String, _ count: Int) -> FeedItem {
            FeedItem(id: label + "\(count)", kind: .tool, state: .ok, label: label, tool: .other, pictures: count == 0 ? nil : Array(repeating: .init(w: 4, h: 4), count: count))
        }
        XCTAssertEqual(FeedWords.summary([step("调用工具", 1)]), "看了一张图")
        XCTAssertEqual(FeedWords.summary([step("调用工具", 1), step("", 2)]), "看了 3 张图")
        XCTAssertEqual(FeedWords.summary([step("调用工具", 0)]), "用了工具")
        XCTAssertEqual(FeedWords.summary([step("打开首页", 1)]), "打开首页")
        XCTAssertNil(FeedWords.onlyPictures([step("调用工具", 1), step("调用工具", 0)]))
    }

    /// Pictures on the Mac that a reply names, however it writes them.
    func testPicturesThatAReplyNames() {
        func found(_ text: String) -> [String] { MarkdownPages.page(text).pictures }
        XCTAssertEqual(found("Saved as `/Users/anna/out/fig 1.png` and ![Chart](~/Desktop/chart.jpg)."), ["/Users/anna/out/fig 1.png", "~/Desktop/chart.jpg"])
        XCTAssertEqual(found("- [one](/a/one.webp)\n- `plots/two.png`\n\n> [three](/a/three.gif)\n\n| a |\n|---|\n| `/a/four.jpeg` |"),
                       ["/a/one.webp", "plots/two.png", "/a/three.gif", "/a/four.jpeg"])
        XCTAssertEqual(found("`/a/x.png` again `/a/x.png`"), ["/a/x.png"], "Each once")
        XCTAssertEqual(found("[page](/a/index.html), [paper](/a/b.pdf), `rm /a/x.png`, https://example.com/a.png, a.png"), [])
        XCTAssertEqual(found("```\n/a/x.png\n```"), [], "Not in a block of code")
        XCTAssertEqual(found((0..<9).map { "`/a/\($0).png`" }.joined(separator: " ")).count, MarkdownPages.mostPictures)
        XCTAssertTrue(Shot(item: "a", path: "/a/x.png").isCertain)
        XCTAssertTrue(Shot(item: "a", path: "~/x.png").isCertain)
        XCTAssertFalse(Shot(item: "a", path: "logo.png").isCertain, "It may only be a word")
        XCTAssertNotEqual(Shot(item: "a", path: "/a/x.png").id, Shot(item: "b", path: "/a/x.png").id, "The file may be another one by then")
    }

    func testTheMacSaysWhyNot() async throws {
        let (rig, _, chat) = try open()
        for (reason, problem) in [("access", WebFileProblem.access), ("missing", .missing), ("new reason", .failed)] {
            let before = rig.current.sent("feed.picture").count, task = Task { try await chat.picture(at: "~/Desktop/a.png", .small) }
            await wait { rig.current.sent("feed.picture").count > before }
            let ask = try XCTUnwrap(rig.current.sent("feed.picture").last)
            XCTAssertEqual(ask.path, "~/Desktop/a.png")
            XCTAssertNil(ask.gen)
            XCTAssertNil(ask.n)
            let answer = try XCTUnwrap(HostMessage.decode(#"{"type":"feed.picture","id":"\#(rig.id)","nonce":"\#(ask.nonce!)","reason":"\#(reason)"}"#))
            rig.current.emit(answer)
            do { _ = try await task.value; XCTFail(reason) } catch { XCTAssertEqual(error as? WebFileProblem, problem) }
        }
    }

    /// Whatever its shape, a picture fits beside the text and is large enough for a finger.
    func testThePlaceOfAPicture() {
        for (w, h) in [(1280, 800), (590, 1180), (8000, 100), (100, 9000), (16, 16), (100_000, 1)] {
            let shot = Shot(item: "a", number: 0, w: w, h: h)
            for size in [shot.alone, shot.among] {
                XCTAssertGreaterThanOrEqual(size.width, 60, "\(w) \(h)")
                XCTAssertLessThanOrEqual(size.width, 300)
                XCTAssertGreaterThanOrEqual(size.height, 60)
                XCTAssertLessThanOrEqual(size.height, 240)
            }
        }
        XCTAssertEqual(Shot(item: "a", number: 0, w: 1280, h: 800).alone, CGSize(width: 300, height: 188))
    }

    private func open(_ count: Int = 5) throws -> (Rig, AppStore, Conversation) {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        kept += [rig, store]
        chat.open()
        rig.current.snapshot(rig.id, items: (0..<count).map { FeedItem(id: "t\($0)", kind: .tool, pictures: [.init(w: 4, h: 4), .init(w: 8, h: 4)]) })
        return (rig, store, chat)
    }

    private static let jpeg = UIGraphicsImageRenderer(size: CGSize(width: 8, height: 4)).image { UIColor.red.setFill(); $0.fill(CGRect(x: 0, y: 0, width: 8, height: 4)) }.jpegData(compressionQuality: 0.8)!

    private func wait(_ isTrue: () -> Bool) async { for _ in 0..<400 where !isTrue() { try? await Task.sleep(for: .milliseconds(5)) } }

    func testOneIsAskedForAndComes() async throws {
        let (rig, _, chat) = try open()
        let task = Task { try await chat.picture("t1", 1, .full) }
        await wait { !rig.current.sent("feed.picture").isEmpty }
        let ask = try XCTUnwrap(rig.current.sent("feed.picture").first)
        XCTAssertEqual([ask.id, ask.gen, ask.item, ask.size?.rawValue], [rig.id, "g1", "t1", "full"])
        XCTAssertEqual(ask.n, 1)
        rig.current.emit(HostMessage(type: "feed.picture", id: rig.id, nonce: ask.nonce, jpeg: Self.jpeg.base64EncodedString()))
        let data = try await task.value
        XCTAssertEqual(data, Self.jpeg)
        // Nothing that is not there is asked for.
        for (item, number) in [("t1", 2), ("x", 0), ("t1", -1)] {
            do { _ = try await chat.picture(item, number, .small); XCTFail(item) } catch { XCTAssertEqual(error as? LinkIssue, .unavailable) }
        }
        XCTAssertEqual(rig.current.sent("feed.picture").count, 1)
    }

    func testWhatEndsIt() async throws {
        let (rig, store, chat) = try open()
        func ask(_ end: (PhoneMessage) -> Void) async -> Error? {
            let before = rig.current.sent("feed.picture").count, task = Task { try await chat.picture("t0", 0, .small) }
            await wait { rig.current.sent("feed.picture").count > before }
            end(rig.current.sent("feed.picture").last!)
            do { _ = try await task.value; return nil } catch { return error }
        }
        let refused = await ask { rig.current.emit(HostMessage(type: "error", nonce: $0.nonce, code: "gone")) }
        XCTAssertEqual(refused as? LinkIssue, .unavailable)
        let broken = await ask { rig.current.emit(HostMessage(type: "feed.picture", id: rig.id, nonce: $0.nonce, jpeg: "???")) }
        XCTAssertEqual(broken as? LinkIssue, .unavailable)
        let late = await ask { _ in rig.clock.advance(26_000) }
        XCTAssertNotNil(late)
        let (rig2, _, chat2) = try open()
        let task = Task { try await chat2.picture("t0", 0, .small) }
        await wait { !rig2.current.sent("feed.picture").isEmpty }
        rig2.current.snapshot(rig2.id, items: [], gen: "g2")
        do { _ = try await task.value; XCTFail("Another generation") } catch { XCTAssertEqual(error as? LinkIssue, .outdated) }
        _ = store
    }

    /// Three at a time, the last wish first, and what has left the screen is not asked for.
    func testTheLine() async throws {
        let (rig, _, chat) = try open(6)
        func shot(_ n: Int) -> Shot { Shot(item: "t\(n)", number: 0, w: 4, h: 4) }
        var tasks: [Task<CGImage, Error>] = []
        for n in 0..<6 {
            tasks.append(Task { try await ShotLine.picture(shot(n), in: chat, side: 40) })
            for _ in 0..<5 { await Task.yield() }
        }
        await wait { rig.current.sent("feed.picture").count == 3 }
        XCTAssertEqual(rig.current.sent("feed.picture").map(\.item), ["t0", "t1", "t2"])
        tasks[5].cancel()
        func give(_ index: Int) { rig.current.emit(HostMessage(type: "feed.picture", id: rig.id, nonce: rig.current.sent("feed.picture")[index].nonce, jpeg: Self.jpeg.base64EncodedString())) }
        give(0)
        await wait { rig.current.sent("feed.picture").count == 4 }
        XCTAssertEqual(rig.current.sent("feed.picture").last?.item, "t4", "The last one is gone, so the one before it")
        give(1); give(2); give(3)
        await wait { rig.current.sent("feed.picture").count == 5 }
        give(4)
        for n in 0..<5 { _ = try await tasks[n].value }
        do { _ = try await tasks[5].value; XCTFail("It was given up") } catch { XCTAssertTrue(error is CancellationError) }
        // Once more: from memory, without the Mac.
        _ = try await ShotLine.picture(shot(3), in: chat, side: 40)
        XCTAssertEqual(rig.current.sent("feed.picture").count, 5)
        Purge.run()
        XCTAssertNil(ShotLine.known(shot(3), in: chat), "It leaves with its Mac")
    }
}

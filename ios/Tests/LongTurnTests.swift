import SwiftUI
import XCTest
@testable import HerdrLink

final class LongTurnTests: XCTestCase {
    private static func tools(_ page: Int, count: Int = 60) -> [FeedItem] {
        (0..<count).map { FeedItem(id: "t\(page)-\($0)", kind: .tool, sub: "date", tool: .run) }
    }

    @MainActor private func jump(pages: Int) async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        let reply = FeedItem(id: "reply", kind: .assistant, text: "好了")
        rig.current.snapshot(chat.id, items: Self.tools(1, count: 59) + [reply], more: true)
        XCTAssertFalse(chat.hasUser)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        var number = 1
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.before" else { return }
            XCTAssertEqual(request.before, "t\(number)-0")
            XCTAssertEqual(request.limit, 60)
            number += 1
            // All of its steps, or it is a few lines high and there is nothing to jump over.
            if pages == 2, number == 2 {
                memory.toggle("group-t1-0")
                memory.showEarlier("group-t1-0", steps: Self.tools(1, count: 59))
            }
            let found = number == pages
            let items = found ? [FeedItem(id: "ask", kind: .user, text: "花开了吗？")] + Self.tools(number, count: 1) : Self.tools(number)
            socket?.emit(.init(type: "feed.page", id: request.id, gen: request.gen, items: items, hasMore: !found, nonce: request.nonce))
        }
        try await Task.sleep(for: .milliseconds(100))
        memory.jump += 1
        for _ in 0..<100 where keeper.measured["ask"] == nil { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(number, pages)
        let scroll = try XCTUnwrap(keeper.viewport)
        try await Task.sleep(for: .milliseconds(450))
        let frame = try XCTUnwrap(keeper.measured["ask"])
        let y = frame.minY - scroll.contentOffset.y - scroll.adjustedContentInset.top
        XCTAssertGreaterThanOrEqual(y, -1)
        XCTAssertLessThan(y, scroll.bounds.height - frame.height)
        if pages == 2 {
            XCTAssertGreaterThan(keeper.height(of: "group-t2-0"), scroll.bounds.height)
            XCTAssertEqual(y, Space.s, accuracy: Space.xs + 1, "At the top, the row has some room of its own")
        }
    }

    @MainActor func testQuestionOnPageTwo() async throws { try await jump(pages: 2) }
    @MainActor func testQuestionOnPageFour() async throws { try await jump(pages: 4) }

    @MainActor func testFivePagesThenContinue() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        XCTAssertFalse(chat.canJumpToQuestion)
        rig.current.snapshot(chat.id, items: Self.tools(1), more: true)
        XCTAssertTrue(chat.canJumpToQuestion)
        var number = 1
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.before" else { return }
            XCTAssertEqual(request.before, "t\(number)-0")
            number += 1
            let items = number == 7 ? [FeedItem(id: "ask", kind: .user)] : Self.tools(number)
            socket?.emit(.init(type: "feed.page", id: request.id, gen: request.gen, items: items,
                               hasMore: number < 7, nonce: request.nonce))
        }
        let first = await chat.findQuestion()
        XCTAssertEqual(first, .limit)
        XCTAssertEqual(number, 6)
        XCTAssertTrue(chat.canJumpToQuestion)
        let next = await chat.findQuestion()
        XCTAssertEqual(next, .found)
        XCTAssertEqual(number, 7)
        XCTAssertTrue(chat.hasUser)
        let again = await chat.findQuestion()
        XCTAssertEqual(again, .found)
        XCTAssertEqual(number, 7)
    }

    @MainActor func testEndOfHistoryAndPageWithoutProgress() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(chat.id, items: Self.tools(1), more: true)
        var more = true
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.before" else { return }
            socket?.emit(.init(type: "feed.page", id: request.id, gen: request.gen, items: [],
                               hasMore: more, nonce: request.nonce))
        }
        let stalled = await chat.findQuestion()
        XCTAssertEqual(stalled, .failed)
        XCTAssertEqual(rig.current.sent("feed.before").count, 1)
        more = false
        let exhausted = await chat.findQuestion()
        XCTAssertEqual(exhausted, .missing)
        XCTAssertFalse(chat.canJumpToQuestion)
        XCTAssertEqual(rig.current.sent("feed.before").count, 2)
    }

    @MainActor func testCancelledJumpDoesNotMoveAReaderOrStopSharedPaging() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        rig.current.snapshot(chat.id, items: Self.tools(1), more: true)
        let scroll = Task { await chat.loadOlder() }
        for _ in 0..<50 where rig.current.sent("feed.before").isEmpty { await Task.yield() }
        let request = try XCTUnwrap(rig.current.sent("feed.before").first)
        let jump = Task { await chat.findQuestion() }
        await Task.yield()
        jump.cancel()
        rig.current.emit(.init(type: "feed.page", id: chat.id, gen: request.gen, items: Self.tools(2),
                               hasMore: true, nonce: request.nonce))
        let loaded = await scroll.value, cancelled = await jump.value
        XCTAssertTrue(loaded)
        XCTAssertEqual(cancelled, .cancelled)
        XCTAssertEqual(rig.current.sent("feed.before").count, 1)
        XCTAssertEqual(chat.items.count, 120)
    }

    @MainActor func testOpenGroupSurvivesPrependsAndCanCloseAgain() throws {
        let memory = FeedMemory()
        let steps = Self.tools(1, count: 59)
        let key = memory.activityKey(steps)
        memory.toggle(key)
        let joined = Self.tools(3) + Self.tools(2) + steps
        XCTAssertEqual(memory.activityKey(joined), key)
        XCTAssertTrue(memory.isOpen(memory.activityKey(joined)))
        memory.toggle(memory.activityKey(joined))
        XCTAssertFalse(memory.isOpen(memory.activityKey(joined)))
        XCTAssertFalse(memory.isOpen(key))
    }

    @MainActor func testCommandCopyOnlyFetchesAnAlteredPreview() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        let row = try JSONDecoder().decode(FeedItem.self, from: Data(#"{"id":"run","kind":"tool","tool":"run","sub":"date date","command":""}"#.utf8))
        let local = FeedItem(id: "plain", kind: .tool, sub: "date", tool: .run)
        let full = FeedItem(id: "full", kind: .tool, sub: String(repeating: "花", count: 200),
                            command: String(repeating: "花", count: 200), tool: .run)
        rig.current.snapshot(chat.id, items: [row, local, full])
        for item in [local, full] {
            let copy = try await chat.command(item)
            XCTAssertEqual(copy, item.sub)
            XCTAssertNil(FeedWords.commandNote(item, copy: copy))
        }
        XCTAssertTrue(rig.current.sent("feed.detail").isEmpty)
        XCTAssertNil(row.more)
        var cut = false, body = "date\ndate"
        rig.current.onWrite = { [weak socket = rig.current] request in
            guard request.type == "feed.detail" else { return }
            XCTAssertEqual(request.item, "@command/run")
            socket?.emit(.init(type: "feed.detail", id: request.id, gen: request.gen, nonce: request.nonce,
                               item: request.item, body: body, diff: false, truncated: cut))
        }
        let copy = try await chat.command(row)
        XCTAssertEqual(copy, "date\ndate")
        cut = true
        do { _ = try await chat.command(row); XCTFail("Copied a partial script") } catch {}
        cut = false
        body = ""
        do { _ = try await chat.command(row); XCTFail("Copied a missing script") } catch {}
        XCTAssertEqual(rig.current.sent("feed.detail").count, 3)
    }

    @MainActor func testOlderBridgeAndRedactionWarnings() async throws {
        let rig = Rig(), store = try rig.online(), chat = store.conversation(rig.id)
        chat.open()
        var old = FeedItem(id: "old", kind: .tool, sub: String(repeating: "e\u{301}", count: 100), tool: .run)
        let copy = try await chat.command(old)
        XCTAssertEqual(copy, old.sub)
        XCTAssertTrue(FeedWords.commandNote(old, copy: copy)?.contains("截短") == true)
        old.label = "命令内容过长，已截短"
        old.sub = "echo [已隐藏]"
        let text = try await chat.command(old)
        let note = try XCTUnwrap(FeedWords.commandNote(old, copy: text))
        XCTAssertTrue(note.contains("截短") && note.contains("隐藏"))
        old.label = nil
        XCTAssertTrue(FeedWords.commandNote(old, copy: text)?.contains("隐藏") == true)
        XCTAssertTrue(rig.current.sent("feed.detail").isEmpty)
    }

    @MainActor func testTapAgainOrLeaveWhilePaging() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory()
        rig.current.snapshot(chat.id, items: Self.tools(1, count: 59) + [.init(id: "reply", kind: .assistant, text: "好了")], more: true)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        try await Task.sleep(for: .milliseconds(100))
        for n in 1...2 {
            memory.jump += 1
            for _ in 0..<50 where rig.current.sent("feed.before").count < n { try await Task.sleep(for: .milliseconds(10)) }
            let request = try XCTUnwrap(rig.current.sent("feed.before").last)
            XCTAssertEqual(rig.current.sent("feed.before").count, n)
            if n == 1 { memory.jump += 1 } else { pane.isShown = false }
            for _ in 0..<50 where chat.loading { try await Task.sleep(for: .milliseconds(10)) }
            XCTAssertFalse(chat.loading)
            rig.current.emit(.init(type: "feed.page", id: chat.id, gen: request.gen,
                                   items: [.init(id: "late", kind: .user, text: "晚了")], hasMore: false, nonce: request.nonce))
            try await Task.sleep(for: .milliseconds(50))
            XCTAssertFalse(chat.hasUser)
            XCTAssertFalse(memory.keeper.isReading)
            XCTAssertNil(memory.keeper.measured["late"])
        }
    }

    @MainActor func testLatePageLeavesAnotherReadingPlaceAlone() async throws {
        let rig = Rig(), app = AppModel(store: try rig.online()), pane = app.pane(.session)
        pane.isShown = true
        app.router.open(rig.id)
        let chat = app.store.conversation(rig.id), memory = FeedMemory(), keeper = memory.keeper
        let items = (0..<8).map { FeedItem(id: "part\($0)", kind: .assistant,
                                          text: String(repeating: "一段很长的回复。", count: 80)) }
        rig.current.snapshot(chat.id, items: items, more: true)
        let window = try feedWindow(FeedView(chat: chat, card: rig.card(), memory: memory).environment(app).environment(pane))
        defer { window.isHidden = true }
        for _ in 0..<100 where keeper.height(of: "part6") == 0 { try await Task.sleep(for: .milliseconds(10)) }
        let scroll = try XCTUnwrap(keeper.viewport)
        keeper.restore(.init(row: "part6", depth: 12, height: keeper.height(of: "part6")))
        let here = scroll.contentOffset.y
        XCTAssertGreaterThan(here, 1500)
        memory.jump += 1
        for _ in 0..<50 where rig.current.sent("feed.before").isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        let request = try XCTUnwrap(rig.current.sent("feed.before").first)
        memory.jump += 1
        for _ in 0..<50 where chat.loading { try await Task.sleep(for: .milliseconds(10)) }
        rig.current.emit(.init(type: "feed.page", id: chat.id, gen: request.gen,
                               items: [.init(id: "late", kind: .user, text: "晚了")], hasMore: false, nonce: request.nonce))
        try await Task.sleep(for: .milliseconds(100))
        XCTAssertEqual(keeper.spot?.row, "part6")
        XCTAssertEqual(scroll.contentOffset.y, here, accuracy: 1)
    }
}

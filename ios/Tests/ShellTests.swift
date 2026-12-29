import SwiftUI
import XCTest
@testable import HerdrLink

final class ShellTests: XCTestCase {
    func testReturnPointIsForgottenAfterAWhile() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        func point(_ hours: Double, session: String? = "a") -> ReturnPoint {
            ReturnPoint(session: session, terminal: true, at: now.addingTimeInterval(-hours * 3600))
        }
        XCTAssertTrue(point(0).isFresh(now))
        XCTAssertTrue(point(3.9).isFresh(now))
        XCTAssertFalse(point(4.1).isFresh(now))
        XCTAssertFalse(point(9).isFresh(now), "In the morning the inbox comes first")
        XCTAssertFalse(point(1, session: nil).isFresh(now))
        XCTAssertFalse(point(-2).isFresh(now), "The clock was changed")
    }

    func testReturnPointSurvivesTheDisk() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "ShellTests"))
        defaults.removePersistentDomain(forName: "ShellTests")
        XCTAssertNil(ReturnPoint.load(defaults))
        let point = ReturnPoint(session: "a", terminal: true, at: Date(timeIntervalSince1970: 5))
        point.save(defaults)
        XCTAssertEqual(ReturnPoint.load(defaults), point)
        ReturnPoint.clear(defaults)
        XCTAssertNil(ReturnPoint.load(defaults))
    }

    @MainActor private func demo() async throws -> AppModel {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "30"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertFalse(app.store.sessions.isEmpty)
        return app
    }

    @MainActor func testASessionThatOpenedByItselfIsNotRead() async throws {
        let app = try await demo()
        app.router.adapt(to: .pair)
        let id = try XCTUnwrap(app.router.route.session)
        XCTAssertTrue(app.router.isAutomatic)
        // Something new arrives in it.
        app.store.conversation("term_work").draft = "go on"
        XCTAssertNil(app.router.returnPoint.session)
        app.router.markVisible()
        XCTAssertNil(app.store.focus)
        app.router.engage()
        XCTAssertFalse(app.router.isAutomatic)
        XCTAssertEqual(app.store.focus, id)
        XCTAssertEqual(app.router.returnPoint.session, id)
    }

    @MainActor func testUnreadStaysUntilTheUserTouchesIt() async throws {
        let app = try await demo()
        // A message makes the newest item of this session change.
        let chat = app.store.conversation("term_done")
        app.store.markRead("term_done")
        chat.draft = "hello"
        chat.send(.submit)
        for _ in 0..<100 where !app.store.isUnread("term_done") { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(app.store.isUnread("term_done"))
        app.router.markVisible()
        XCTAssertTrue(app.store.isUnread("term_done"), "It is not on the screen")
        app.router.open("term_done")
        for _ in 0..<100 where chat.isStale { try await Task.sleep(for: .milliseconds(20)) }
        app.router.markVisible()
        XCTAssertFalse(app.store.isUnread("term_done"))
    }

    // MARK: UX01

    /// Scrolled back or below a page: whoever goes away then has not seen the result.
    @MainActor func testAResultIsReadOnlyWhenItsEndWasInSight() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        app.router.open(rig.id)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i1", kind: .assistant)])
        app.router.shows(end: false, of: rig.id)
        var news = rig.card()
        news.state = .done
        news.lastItem = "i2"
        rig.current.inbox([news])
        app.router.markVisible()
        XCTAssertTrue(store.isUnread(rig.id))
        app.router.back()
        XCTAssertTrue(store.isUnread(rig.id))
        app.router.open(rig.id)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i1", kind: .assistant), FeedItem(id: "i2", kind: .assistant)])
        app.router.markVisible()
        XCTAssertTrue(store.isUnread(rig.id), "It is as far up as it was left")
        app.router.shows(end: true, of: rig.id)
        XCTAssertFalse(store.isUnread(rig.id))
    }

    /// What the phone has kept can be older than the list. Nobody has read what is not there.
    @MainActor func testAResultThatHasNotComeIsNotRead() throws {
        let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
        var news = rig.card()
        news.state = .done
        news.lastItem = "i2"
        rig.current.inbox([news])
        app.router.open(rig.id)
        XCTAssertTrue(store.isUnread(rig.id))
        app.router.back()
        XCTAssertTrue(store.isUnread(rig.id))
        app.router.open(rig.id)
        rig.current.snapshot(rig.id, items: [FeedItem(id: "i2", kind: .assistant)])
        app.router.shows(end: true, of: rig.id)
        XCTAssertFalse(store.isUnread(rig.id))
        // On a live line it follows, without a flash of “新结果” beside the open conversation.
        news.lastItem = "i3"
        rig.current.inbox([news])
        app.router.markVisible()
        XCTAssertFalse(store.isUnread(rig.id))
    }

    @MainActor func testAPlaceToReadIsForItsRecordOnly() throws {
        func place(_ change: (Rig, AppModel) -> Void) throws -> ReadingPlace? {
            let rig = Rig(), store = try rig.online(), app = AppModel(store: store)
            rig.current.inbox([rig.card(), rig.card("term_b")])
            app.router.open(rig.id)
            rig.current.snapshot(rig.id, items: (1...9).map { FeedItem(id: "i\($0)", kind: .assistant) })
            let place = ReadingPlace(gen: store.conversation(rig.id).request.gen, item: "i3", spot: .init(row: "i3", depth: 12, height: 80), mark: "i9")
            app.router.open("term_b")
            app.router.keep(place, of: rig.id)
            change(rig, app)
            app.router.open(rig.id)
            return app.router.places[rig.id]
        }
        XCTAssertEqual(try place { _, _ in }?.item, "i3")
        XCTAssertNil(try place { rig, app in app.store.conversation(rig.id).receive(HostMessage(type: "feed.snapshot", id: rig.id, gen: "another", cursor: "1", items: [FeedItem(id: "i3", kind: .assistant)], hasMore: false, turn: .idle)) })
        XCTAssertNil(try place { rig, app in
            var asks = rig.card()
            asks.state = .needsYou
            app.router.follow([asks])
        }, "A request comes first, also when it was answered in the list")
        XCTAssertNil(try place { rig, app in app.router.shows(end: true, of: rig.id) }, "Somebody went to the newest message")
    }

    func testTheSameWordsInAHigherRow() {
        let spot = FeedKeeper.Spot(row: "a", depth: 100, height: 200)
        XCTAssertEqual(spot.depth(in: 200), 100)
        XCTAssertEqual(spot.depth(in: 400), 200, "Narrower, so the words are further down")
        XCTAssertEqual(FeedKeeper.Spot(row: "a", depth: 208, height: 200).depth(in: 50), 58, "In the space below the row")
        XCTAssertEqual(FeedKeeper.Spot(row: "a", depth: -30, height: 200).depth(in: 50), -30, "Above the first row")
    }

    @MainActor func testRestoreOpensTheSessionAndTheTerminal() async throws {
        let app = try await demo()
        app.store.focus = "term_done"
        app.router.restore(ReturnPoint(session: "term_done", terminal: true, at: Date()))
        XCTAssertEqual(app.router.route.stack, [.inbox, .session, .terminal])
        app.router.reset()
        app.store.focus = "term_done"
        app.router.restore(ReturnPoint(session: "term_done", terminal: false, at: Date(timeIntervalSinceNow: -6 * 3600)))
        XCTAssertNil(app.router.route.session)
        XCTAssertNil(app.store.focus)
    }

    @MainActor func testNoticeWaitsBeforeItAppears() async throws {
        let watch = LinkWatch()
        let wait = Task { await watch.follow(.updating) }
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertNil(watch.notice)
        await wait.value
        XCTAssertEqual(watch.notice, .updating)
        await watch.follow(nil)
        XCTAssertNil(watch.notice)
        await watch.follow(.reconnecting("x"))
        XCTAssertEqual(watch.notice, .reconnecting("x"))
    }

    // MARK: Purge

    @MainActor func testPurgeEmptiesWhatIsRegisteredAndEndsWorkInTheBackground() async {
        final class Shelf: @unchecked Sendable { var text: String? = "private" }
        let first = Shelf(), second = Shelf()
        Purge.register("test-a") { first.text = nil }
        // The same name again takes the place of the first.
        Purge.register("test-a") { second.text = nil }
        let epoch = Purge.epoch
        Purge.run()
        XCTAssertEqual(first.text, "private")
        XCTAssertNil(second.text)
        XCTAssertNotEqual(epoch, Purge.epoch, "A parse that began before must not store its result")
        await withTaskGroup(of: Void.self) { group in
            for n in 0..<40 { group.addTask { Purge.register("test-\(n)") {}; _ = Purge.epoch } }
        }
        Purge.run()
    }

    @MainActor func testForgettingAndTheDemoPurge() async throws {
        let app = try await demo()
        var count = 0
        Purge.register("test-count") { count += 1 }
        app.router.open("term_done")
        app.endDemo()
        XCTAssertEqual(count, 1)
        XCTAssertNil(app.router.route.session)
        app.startDemo(latency: 30)
        XCTAssertEqual(count, 2)
        app.forget()
        XCTAssertEqual(count, 3)
    }
}

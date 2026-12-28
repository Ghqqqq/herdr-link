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
        XCTAssertFalse(app.store.isUnread("term_done"))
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

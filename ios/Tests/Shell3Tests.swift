import SwiftUI
import XCTest
@testable import HerdrLink

/// The sequences of the independent review, points 8, 20, 21, 23 and 24.
final class Shell3Tests: XCTestCase {
    @MainActor private func model(_ rig: Rig, _ cards: [SessionCard]) throws -> AppModel {
        let store = rig.make()
        try store.pair(rig.address)
        rig.current.welcome()
        rig.current.inbox(cards)
        addTeardownBlock { ReturnPoint.clear() }
        return AppModel(store: store, options: LaunchOptions([]))
    }

    @MainActor private func shell(_ rig: Rig) -> SessionCard {
        var card = rig.card()
        card.agent = .shell
        card.state = .shell
        card.feed = .none
        return card
    }

    // MARK: 8

    @MainActor func testAnAgentThatStartsInTheOpenShellTakesTheTerminalAway() throws {
        let rig = Rig()
        let app = try model(rig, [shell(rig)])
        app.router.open(rig.id)
        XCTAssertTrue(app.router.route.showsTerminal)
        let link = app.store.terminal(rig.id)
        link.open(cols: 80, rows: 30)
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: link.view))
        XCTAssertTrue(link.ready)
        // An agent starts in the same pane. Its row in the inbox is tapped.
        rig.current.inbox([rig.card()])
        XCTAssertTrue(app.router.route.showsTerminal, "Nobody has left it yet")
        app.router.open(rig.id)
        XCTAssertEqual(app.router.route.stack, [.inbox, .session])
        XCTAssertEqual(rig.current.sent("term.close").count, 1)
        // Neither a late callback nor a new connection reaches the terminal.
        XCTAssertFalse(link.text("rm"))
        app.store.refresh()
        rig.current.welcome()
        rig.current.inbox([rig.card()])
        XCTAssertTrue(rig.current.sent("term.open").isEmpty)
        XCTAssertTrue(rig.current.sent("term.text").isEmpty)
    }

    @MainActor func testEveryWayOutOfTheTerminalClosesIt() throws {
        let ways: [(String, (AppModel, Rig) -> Void)] = [
            ("back", { app, _ in app.router.back() }),
            ("its own row", { app, rig in app.router.open(rig.id) }),
            ("another row", { app, _ in app.router.open("term_b") }),
            ("a page", { app, _ in app.router.openPage(URL(string: "http://localhost:5173")!, from: "term_a", over: .session) }),
            ("gone", { app, rig in let old = app.store.sessions; rig.current.inbox([rig.card("term_b")]); _ = app.router.leaveIfGone(since: old) }),
        ]
        for (name, leave) in ways {
            let rig = Rig()
            let app = try model(rig, [rig.card(), rig.card("term_b")])
            app.router.open(rig.id, terminal: true)
            app.store.terminal(rig.id).open(cols: 80, rows: 30)
            XCTAssertEqual(rig.current.sent("term.open").count, 1, name)
            leave(app, rig)
            XCTAssertFalse(app.router.route.showsTerminal, name)
            XCTAssertEqual(rig.current.sent("term.close").count, 1, name)
        }
    }

    @MainActor func testAShellThatTakesThePlaceOfAnAgentClosesTheConversation() throws {
        let rig = Rig()
        let app = try model(rig, [rig.card()])
        app.router.open(rig.id)
        XCTAssertEqual(rig.current.sent("feed.open").count, 1)
        rig.current.inbox([shell(rig)])
        app.router.open(rig.id)
        XCTAssertTrue(app.router.route.showsTerminal)
        XCTAssertEqual(rig.current.sent("feed.close").count, 1)
        XCTAssertEqual(app.store.focus, rig.id)
        // Opening what is open already closes nothing.
        app.store.terminal(rig.id).open(cols: 80, rows: 30)
        app.router.open(rig.id)
        XCTAssertTrue(rig.current.sent("term.close").isEmpty)
    }

    // MARK: 20

    @MainActor func testOnlyAnotherMacPurges() throws {
        let rig = Rig()
        let app = try model(rig, [rig.card()])
        app.router.open(rig.id)
        var count = 0
        Purge.register("test-pairing") { count += 1 }
        try app.store.pair(rig.address)
        app.pairingChanged()
        XCTAssertEqual(count, 0)
        XCTAssertEqual(app.router.route.session, rig.id, "Trying again after a refusal keeps the place")
        try app.store.pair("100.95.2.4")
        app.pairingChanged()
        app.pairingChanged()
        XCTAssertEqual(count, 1)
        XCTAssertNil(app.router.route.session)
        app.forget()
        app.pairingChanged()
        XCTAssertEqual(count, 2)
    }

    /// The end of a pairing settles what is on its way. That is no news for the next one.
    @MainActor func testNothingUnfinishedSpeaksInTheNextPairing() async throws {
        let rig = Rig()
        var running = rig.card()
        running.state = .working
        running.turn = .working
        let app = try model(rig, [running])
        app.actions.stop(running, from: .session)
        app.actions.rename(rig.id, to: "Private", from: .inbox)
        app.toaster.show("Private", in: .inbox)
        XCTAssertEqual(app.actions.stopping, [rig.id])
        app.forget()
        try app.store.pair("100.95.2.4")
        app.pairingChanged()
        for _ in 0..<20 { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertNil(app.toaster.toast)
        XCTAssertTrue(app.actions.stopping.isEmpty)
        XCTAssertTrue(app.actions.names.isEmpty)
    }

    // MARK: 21

    @MainActor func testReturningToATerminalReadsOnlyItsVisibleEnd() throws {
        let rig = Rig(), app = try model(rig, [rig.card()])
        defer { app.terminals.forget(); app.router.pages.forget() }
        app.router.open(rig.id, terminal: true)
        app.pane(.terminal).isShown = true
        let terminal = app.terminals.session(rig.id), canvas = terminal.canvas
        canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
        canvas.layoutIfNeeded()
        terminal.open()
        let view = terminal.link.view
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: view))
        rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: 48, rows: 30, full: true, bytes: Data("answer".utf8), view: view))
        func returnWithResult(_ n: Int, unread: Bool) {
            app.sceneChanged(.background, now: rig.clock.now)
            XCTAssertTrue(canvas.isSuspended)
            var card = rig.card()
            card.lastItem = "i\(n)"
            card.state = .done
            rig.current.inbox([card])
            XCTAssertTrue(app.store.isUnread(rig.id))
            app.sceneChanged(.inactive, now: rig.clock.now)
            rig.current.emit(HostMessage(type: "pong", t: rig.current.sent("ping").last?.t))
            app.sceneChanged(.active, now: rig.clock.now)
            XCTAssertFalse(canvas.isSuspended)
            XCTAssertEqual(app.store.isUnread(rig.id), unread)
        }
        canvas.showHistory((0..<80).map(String.init), hasMore: false, limit: 384)
        canvas.page(older: true)
        XCTAssertTrue(terminal.isReading)
        returnWithResult(2, unread: true)
        app.router.markVisible()
        XCTAssertTrue(app.store.isUnread(rig.id))
        app.router.read(rig.id)
        XCTAssertFalse(app.store.isUnread(rig.id))
        canvas.toEnd(animated: false)
        canvas.choose(.init(from: .init(row: 0, col: 0), to: .init(row: 0, col: 6)))
        returnWithResult(3, unread: true)
        canvas.clearSelection()
        app.pane(.terminal).isShown = false
        returnWithResult(4, unread: true)
        app.pane(.terminal).isShown = true
        returnWithResult(5, unread: false)
    }

    @MainActor func testAWarmReturnAfterFourHoursOpensTheInbox() throws {
        for hours in [0.1, 3.9, 4.1, 9] {
            let rig = Rig()
            let app = try model(rig, [rig.card()])
            app.router.open(rig.id, terminal: true)
            let terminal = app.terminals.session(rig.id)
            defer { app.terminals.forget() }
            terminal.canvas.frame = CGRect(x: 0, y: 0, width: 366, height: 500)
            terminal.canvas.layoutIfNeeded()
            terminal.open()
            let left = rig.clock.now
            app.sceneChanged(.inactive, now: left)
            app.sceneChanged(.background, now: left)
            rig.clock.advance(Int(hours * 3_600_000))
            let sockets = rig.sockets.count
            app.sceneChanged(.inactive, now: rig.clock.now)
            app.sceneChanged(.active, now: rig.clock.now)
            XCTAssertEqual(rig.sockets.count, sockets + 1)
            rig.current.welcome()
            var card = rig.card()
            card.lastItem = "i2"
            rig.current.inbox([card])
            app.router.markVisible()
            XCTAssertTrue(app.store.isUnread(rig.id), "A connection alone has shown nothing")
            if let view = rig.current.sent("term.open").first?.view {
                app.pane(.terminal).isShown = true
                rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: view))
                rig.current.emit(HostMessage(type: "term.frame", id: rig.id, cols: 48, rows: 30, full: true, bytes: Data("answer".utf8), view: view))
            }
            app.router.markVisible()
            let stays = hours < 4
            XCTAssertEqual(app.router.route.stack, stays ? [.inbox, .session, .terminal] : [.inbox], "\(hours) h")
            XCTAssertEqual(rig.current.sent("term.open").count, stays ? 1 : 0, "\(hours) h")
            XCTAssertEqual(app.store.isUnread(rig.id), !stays, "\(hours) h: nobody has seen it")
            XCTAssertEqual(app.store.focus, stays ? rig.id : nil, "\(hours) h")
        }
    }

    @MainActor func testAShortBreakKeepsASessionThatOpenedByItself() async throws {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "10"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        app.pane(.inbox).mode = .pair
        app.router.adapt(to: .pair)
        let id = try XCTUnwrap(app.router.route.session)
        let now = Date()
        app.sceneChanged(.background, now: now)
        app.sceneChanged(.active, now: now.addingTimeInterval(60))
        XCTAssertEqual(app.router.route.session, id)
        XCTAssertTrue(app.router.isAutomatic)
        // After the night two columns are not half empty, but nothing was chosen.
        app.router.engage()
        app.sceneChanged(.background, now: now)
        app.sceneChanged(.active, now: now.addingTimeInterval(9 * 3600))
        XCTAssertNotNil(app.router.route.session)
        XCTAssertTrue(app.router.isAutomatic)
        XCTAssertNil(app.store.focus)
    }

    // MARK: 23

    @MainActor private func scene() throws -> UIWindowScene {
        try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
    }

    @MainActor private func editor(in view: UIView) -> UITextView? {
        if let view = view as? UITextView { return view }
        return view.subviews.lazy.compactMap { self.editor(in: $0) }.first
    }

    @MainActor func testTheKeyboardBelongsToTheColumnsThatAreShown() async throws {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "10"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        let window = UIWindow(windowScene: try scene())
        let controller = ShellController(app: app)
        window.rootViewController = controller
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        let wide = Screenful(size: CGSize(width: 960, height: 700)), narrow = Screenful(size: CGSize(width: 440, height: 700))
        func show(_ screen: Screenful) { controller.apply(screen: screen, route: app.router.route, animated: false) }

        // Unfolded, the conversation at the left and its terminal at the right.
        app.router.open("term_done", terminal: true)
        // On the whole screen. Above a drawer the editor stays in sight, and in use.
        app.router.pull(to: 1)
        show(wide)
        var found: UITextView?
        for _ in 0..<100 where found == nil { try await Task.sleep(for: .milliseconds(20)); found = editor(in: controller.view) }
        let editor = try XCTUnwrap(found)
        XCTAssertTrue(editor.becomeFirstResponder())
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(editor.isFirstResponder, "Its column is shown")
        // The fold leaves only the terminal.
        show(narrow)
        XCTAssertFalse(editor.isFirstResponder, "Letters would go to an editor that nobody sees")

        // An editor that asks later, when its column has left already.
        app.router.back()
        show(narrow)
        app.router.wantsKeyboard = "term_done"
        try await Task.sleep(for: .milliseconds(60))
        app.router.openTerminal()
        show(narrow)
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertNil(app.router.wantsKeyboard, "The composer has asked")
        XCTAssertFalse(editor.isFirstResponder)

        // A column that stays keeps the keyboard while the other one goes.
        app.router.back()
        show(wide)
        XCTAssertTrue(editor.becomeFirstResponder())
        show(narrow)
        try await Task.sleep(for: .milliseconds(50))
        XCTAssertTrue(editor.isFirstResponder)
        app.router.back()
    }

    /// It must not depend on SwiftUI, which can miss a change that is made while it draws.
    @MainActor func testTheShellFollowsTheRouterByItself() async throws {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "40"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        let controller = ShellController(app: app)
        controller.apply(screen: Screenful(size: CGSize(width: 402, height: 874)), route: Route(), animated: false)
        app.router.open("term_done", terminal: true)
        try await Task.sleep(for: .milliseconds(60))
        XCTAssertTrue(app.pane(.session).isShown)
        XCTAssertEqual(app.pane(.session).drawer, 437)
        // SwiftUI can still hold the route from before, and hands it over again with every update.
        ShellHost(app: app, screen: Screenful(size: CGSize(width: 402, height: 874)), route: Route(), scheme: nil).update(controller)
        XCTAssertTrue(app.pane(.session).isShown, "An old route closes nothing")
        XCTAssertEqual(app.pane(.session).drawer, 437)
        app.router.back(whole: true)
        try await Task.sleep(for: .milliseconds(60))
        XCTAssertTrue(app.pane(.inbox).isShown)
        XCTAssertFalse(app.pane(.session).isShown)
    }

    // MARK: 24

    @MainActor func testTheCoverLiesAboveAlertsAndShareSheets() async throws {
        let scene = try scene()
        let window = UIWindow(windowScene: scene)
        let root = UIViewController()
        window.rootViewController = root
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        let cover = PrivacyCover()
        cover.watch()
        let sheets = [UIAlertController(title: "Private", message: "Text", preferredStyle: .alert),
                      UIActivityViewController(activityItems: ["Private"], applicationActivities: nil)]
        for sheet in sheets {
            sheet.popoverPresentationController?.sourceView = root.view
            root.present(sheet, animated: false)
            try await Task.sleep(for: .milliseconds(300))
            cover.show()
            let top = try XCTUnwrap(cover.windows.first)
            XCTAssertFalse(top.isHidden)
            XCTAssertEqual(top.frame.size, scene.screen.bounds.size)
            // The highest level is taken by a window of the system too. The last to appear is in front.
            for other in scene.windows where other !== top { XCTAssertGreaterThanOrEqual(top.windowLevel.rawValue, other.windowLevel.rawValue) }
            XCTAssertTrue(scene.windows.last === top, "\(scene.windows.map { (type(of: $0), $0.windowLevel.rawValue) })")
            XCTAssertTrue(window.isKeyWindow, "The keyboard stays where it was")
            cover.hide()
            XCTAssertTrue(top.isHidden)
            root.dismiss(animated: false)
            try await Task.sleep(for: .milliseconds(100))
        }
        XCTAssertEqual(cover.windows.count, 1)
    }

    @MainActor func testTheCoverFollowsTheSystemWithoutDelay() {
        let cover = PrivacyCover()
        cover.watch()
        let center = NotificationCenter.default
        defer { center.post(name: UIApplication.didBecomeActiveNotification, object: UIApplication.shared) }
        center.post(name: UIApplication.willResignActiveNotification, object: UIApplication.shared)
        XCTAssertEqual(cover.windows.first?.isHidden, false, "Before the notification returns")
        center.post(name: UIApplication.didBecomeActiveNotification, object: UIApplication.shared)
        XCTAssertEqual(cover.windows.first?.isHidden, true)
        center.post(name: UIApplication.didEnterBackgroundNotification, object: UIApplication.shared)
        XCTAssertEqual(cover.windows.first?.isHidden, false)
        center.post(name: UIApplication.willEnterForegroundNotification, object: UIApplication.shared)
        XCTAssertEqual(cover.windows.first?.isHidden, true)
    }
}

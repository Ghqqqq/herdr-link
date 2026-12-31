import SwiftUI
import XCTest
@testable import HerdrLink

/// Actual keys of the terminal, with the Mac of the tests.
@MainActor final class TerminalInputTests: XCTestCase {
    private var rig: Rig!
    private var app: AppModel!
    private var session: TerminalSession!
    private var window: UIWindow!

    override func setUp() async throws {
        rig = Rig()
        let store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["term.program"]))
        rig.current.inbox([SessionCard(id: rig.id, agent: .shell, title: "终端", folder: "Atlas", state: .idle, stateAt: 1, feed: .ready, key: "k1")])
        app = AppModel(store: store)
        app.router.open(rig.id)
        let pane = app.pane(.terminal)
        pane.size = CGSize(width: 402, height: 874)
        pane.drawer = 430
        pane.isShown = true
        session = app.terminals.session(rig.id)
        window = UIWindow(windowScene: try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first))
        window.rootViewController = UIHostingController(rootView: TerminalScreen(id: rig.id).environment(app).environment(pane))
        window.isHidden = false
        window.layoutIfNeeded()
        for _ in 0..<50 where !session.link.attached { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertTrue(session.link.attached)
        rig.current.emit(HostMessage(type: "term.ready", id: rig.id, view: session.link.view))
        try frame("$ ")
        try await Task.sleep(for: .milliseconds(80))
        XCTAssertTrue(session.isLive)
        XCTAssertNotNil(session.canvas.catcher.pressed)
    }

    override func tearDown() async throws {
        window.isHidden = true
        window.rootViewController = nil
        app.terminals.forget()
    }

    private func frame(_ text: String, program: String? = nil, full: Bool = true) throws {
        let bytes = Data(text.utf8).base64EncodedString()
        let field = program.map { ",\"program\":\"\($0)\"" } ?? ""
        let raw = #"{"type":"term.frame","view":\#(session.link.view),"id":"\#(rig.id)","cols":44,"rows":28,"full":\#(full),"bytes":"\#(bytes)"\#(field)}"#
        rig.current.emit(try XCTUnwrap(HostMessage.decode(raw)))
    }

    func testPagerReturnIsGuardedAndGrantsNoShellTrust() throws {
        try frame("short row\r\n/pattern", program: "pager1")
        XCTAssertFalse(session.commandLine.isCertain)
        session.canvas.catcher.pressed?(.enter)
        XCTAssertFalse(session.followsLine)
        let sent = try XCTUnwrap(rig.current.sent("term.key").last)
        XCTAssertEqual(sent.key, "enter")
        XCTAssertEqual(sent.program, "pager1")
        rig.current.emit(HostMessage(type: "term.echo", id: rig.id, n: sent.n, echo: false, view: session.link.view))
        XCTAssertFalse(session.isTrusted)
        try frame("$ echo")
        session.canvas.catcher.pressed?(.enter)
        XCTAssertTrue(session.followsLine)
        XCTAssertEqual(rig.current.sent("term.key").count, 1)
    }

    func testRefusedPagerKeyIsNeverRetriedIntoTheShell() throws {
        try frame("short row\r\n/pattern", program: "pager1")
        session.canvas.catcher.pressed?(.enter)
        rig.current.emit(HostMessage(type: "term.echo", id: rig.id, n: 1, echo: false, view: session.link.view, dropped: true))
        session.canvas.catcher.pressed?(.enter)
        XCTAssertEqual(rig.current.sent("term.key").compactMap(\.program), ["pager1"])
        XCTAssertEqual(rig.current.sent("term.key").count, 1)
        XCTAssertTrue(session.followsLine)
    }

    func testPagerCanBeIdentifiedAfterTheFirstFrame() throws {
        try frame("row\r\n/pattern", program: "pager1", full: false)
        session.canvas.catcher.pressed?(.enter)
        XCTAssertEqual(rig.current.sent("term.key").compactMap(\.program), ["pager1"])
    }

    func testPasswordAndOldBridgeStillReviewReturn() throws {
        try frame("Password: ", program: "pager1")
        session.canvas.catcher.pressed?(.enter)
        XCTAssertTrue(session.followsLine)
        session.canvas.catcher.pressed?(.left)
        rig.current.emit(HostMessage(type: "welcome", features: []))
        try frame("short row\r\n/pattern", program: "pager1")
        session.canvas.catcher.pressed?(.enter)
        XCTAssertTrue(session.followsLine)
        XCTAssertEqual(rig.current.sent("term.key").compactMap(\.key), ["left"])
    }

    func testPasteOvertakenByAKeyIsHeldForReview() async throws {
        func button(_ view: UIView) -> UIPasteControl? {
            if let control = view as? UIPasteControl { return control }
            return view.subviews.lazy.compactMap(button).first
        }
        let target = try XCTUnwrap(button(window)?.target as? UIView)
        target.paste(itemProviders: [NSItemProvider(object: "earlier" as NSString)])
        session.canvas.catcher.insertText("x")
        try await Task.sleep(for: .milliseconds(250))
        XCTAssertEqual(rig.current.sent("term.text").compactMap(\.text), ["x"])
        XCTAssertTrue(rig.current.sent("term.key").isEmpty)
    }

    func testEdgeGestureLeavesPinyinAlone() throws {
        let controller = ShellController(app: app)
        controller.apply(screen: Screenful(size: CGSize(width: 402, height: 874)), route: app.router.route, animated: false)
        let edge = UIScreenEdgePanGestureRecognizer()
        edge.edges = .left
        XCTAssertTrue(controller.gestureRecognizerShouldBegin(edge))
        let catcher = session.canvas.catcher
        catcher.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0))
        XCTAssertTrue(session.isComposing)
        XCTAssertFalse(controller.gestureRecognizerShouldBegin(edge))
        XCTAssertNotNil(catcher.markedTextRange)
        catcher.insertText("你")
        XCTAssertTrue(controller.gestureRecognizerShouldBegin(edge))
    }
}

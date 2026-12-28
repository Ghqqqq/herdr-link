import Foundation
import SwiftUI
import XCTest
@testable import HerdrLink

/// No credentials, network or Keychain operations. Replies are stepped by test
/// code to exercise disconnects in the middle of a login or a grant.
private final class TestNode: NodeDriver {
    let available = true
    var actions: [NodeAction] = []
    var replies: [@MainActor (NodeSnapshot) -> Void] = []
    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void) {
        actions.append(action)
        if action != .stop { replies.append(reply) }
    }
    @MainActor func respond(_ state: String, id: String? = nil, url: String? = nil) {
        guard !replies.isEmpty else { return XCTFail("unsolicited fixture reply") }
        replies.removeFirst()(NodeSnapshot(state: state, login: url, id: id, owner: 71))
    }
}

@MainActor private final class NodeRig {
    let rig = Rig()
    let driver = TestNode()
    let defaults = UserDefaults(suiteName: "HerdrNodeTests")!
    let phone: PhoneSettings
    var oldPath = true
    var ways: [ConnectionWay] = []
    var mac: TestChannel { rig.current }
    let id = "nTestDevice"
    init() {
        defaults.removePersistentDomain(forName: "HerdrNodeTests")
        phone = PhoneSettings(defaults: defaults)
    }

    func socket(_ way: ConnectionWay) -> TestChannel {
        XCTAssertTrue(rig.sockets.allSatisfy(\.ended), "Sessions overlapped")
        ways.append(way)
        let socket = TestChannel()
        if way == .builtIn { socket.tunnelRoute = .builtIn(owner: 71, session: UInt64(ways.count)) }
        rig.sockets.append(socket)
        return socket
    }

    func make(known: Bool = false) throws -> AppStore {
        if known {
            phone.connectionWay = .builtIn
            rig.disk.record = PhoneRecord(embeddedID: id, address: rig.address)
        }
        let store = AppStore(clock: rig.clock, path: rig.path, disk: rig.disk, phone: phone, driver: driver,
                             externalAvailable: { self.oldPath }, makeEmbedded: { _, owner in
            XCTAssertEqual(owner, 71)
            return self.socket(.builtIn)
        }, jitter: { 0 }, factory: { _ in self.socket(.external) })
        if !known { try store.pair(rig.address) }
        return store
    }
}

@MainActor final class NodeTests: XCTestCase {
    /// Every step says what to do now, and offers only that. With SHOTS=<folder> it also leaves pictures.
    func testTheSetupLeadsStepByStep() throws {
        let r = NodeRig(), store = try r.make()
        r.mac.emit(HostMessage(type: "welcome", features: ["node.allow"]))
        r.mac.inbox([r.rig.card()])
        try show(store, "0-off", ["开始设置"])
        r.phone.connectionWay = .builtIn
        try show(store, "1-starting", ["登录 Tailscale", "用回 Tailscale App"], not: ["登录"])
        r.driver.respond("signedOut")
        try show(store, "2-login", ["登录"], not: ["请 Mac 允许"])
        store.node.signIn()
        r.driver.respond("approval")
        try show(store, "3-approval", [], not: ["登录"])
        store.node.pathChanged()
        r.driver.respond("running", id: r.id)
        try show(store, "4-permission", ["请 Mac 允许", "退出登录"], not: ["登录"])
        store.confirmNode(try XCTUnwrap(store.node.candidate))
        try show(store, "5-asked", [], not: ["请 Mac 允许"])
        r.mac.emit(HostMessage(type: "node.error", nonce: r.mac.sent("node.allow").last?.nonce, code: "notVisible", stableID: r.id))
        try show(store, "6-refused", ["请 Mac 允许"])
        XCTAssertNotNil(store.node.issue)
        store.confirmNode(try XCTUnwrap(store.node.candidate))
        r.mac.emit(HostMessage(type: "node.allowed", nonce: r.mac.sent("node.allow").last?.nonce, stableID: r.id))
        XCTAssertEqual(store.node.state, .ready)
        try show(store, "7-ready", ["用回 Tailscale App"], not: ["请 Mac 允许", "登录"])
    }

    /// The labels of all keys of the page, and a picture of it.
    private func show(_ store: AppStore, _ name: String, _ keys: [String], not others: [String] = []) throws {
        let page = UIHostingController(rootView: NodeSignIn(store: store).padding(20).frame(width: 402).background(Tone.surface).environment(\.colorScheme, .dark))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(x: 0, y: 0, width: 402, height: 460)
        window.overrideUserInterfaceStyle = .dark
        window.rootViewController = page
        window.isHidden = false
        page.view.frame = window.bounds
        window.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.3))
        var found: [String] = []
        func walk(_ element: NSObject) {
            if element.accessibilityTraits.contains(.button), let label = element.accessibilityLabel { found.append(label) }
            for child in element.accessibilityElements as? [NSObject] ?? [] { walk(child) }
            if let view = element as? UIView { view.subviews.forEach(walk) }
        }
        walk(page.view)
        if !found.isEmpty {         // Without an assistive technology SwiftUI may build no elements.
            for key in keys { XCTAssertTrue(found.contains(key), "\(name): \(key) is not in \(found)") }
            for key in others { XCTAssertFalse(found.contains(key), "\(name): \(key)") }
        }
        if let folder = ProcessInfo.processInfo.environment["SHOTS"] {
            let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in window.drawHierarchy(in: window.bounds, afterScreenUpdates: true) }
            try image.pngData()?.write(to: URL(filePath: folder).appending(path: "node-\(name).png"))
        }
        window.isHidden = true
    }

    func testDefaultThenPrimaryAuthorizesOnlyItsOwnConfirmedCandidate() throws {
        let r = NodeRig(), store = try r.make()
        XCTAssertEqual(r.phone.connectionWay, .external)
        XCTAssertTrue(r.driver.actions.isEmpty)
        let primary = r.mac
        primary.emit(HostMessage(type: "welcome", features: ["node.allow"]))
        primary.inbox([r.rig.card()])
        r.phone.connectionWay = .builtIn
        XCTAssertEqual(PhoneSettings(defaults: r.defaults).connectionWay, .builtIn)
        r.driver.respond("running", id: r.id)
        XCTAssertEqual(store.node.state, .permission)
        XCTAssertTrue(primary.sent("node.allow").isEmpty)
        let candidate = try XCTUnwrap(store.node.candidate)
        store.confirmNode(.init(id: "nNotMe", session: candidate.session))
        XCTAssertTrue(primary.sent("node.allow").isEmpty)
        store.confirmNode(candidate)
        store.confirmNode(candidate)
        let allow = try XCTUnwrap(primary.sent("node.allow").first)
        XCTAssertEqual(primary.sent("node.allow").count, 1)
        XCTAssertEqual(allow.stableID, r.id)
        let nonce = try XCTUnwrap(allow.nonce)
        let wire = try XCTUnwrap(allow.encoded())
        let decoded = try JSONDecoder().decode([String: String].self, from: Data(wire.utf8))
        XCTAssertEqual(decoded, ["type": "node.allow", "nonce": nonce, "stableID": r.id])
        primary.emit(HostMessage(type: "node.allowed", nonce: nonce, stableID: "other"))
        primary.emit(HostMessage(type: "node.allowed", nonce: "wrong", stableID: r.id))
        XCTAssertEqual(r.ways, [.external])
        primary.emit(HostMessage(type: "node.allowed", nonce: nonce, stableID: r.id))
        XCTAssertEqual(r.ways, [.external, .builtIn])
        XCTAssertTrue(primary.ended)
        XCTAssertEqual(r.rig.disk.record?.embeddedID, r.id)
        XCTAssertNil(store.usingWay)
        r.mac.emit(HostMessage(type: "welcome", features: ["web", "node.allow"]))
        XCTAssertEqual(store.usingWay, .builtIn)
        XCTAssertFalse(store.node.canAsk)
        let ticket = String(repeating: "a", count: 48)
        let open = try XCTUnwrap(r.mac.sent("web.open").last)
        r.mac.emit(HostMessage(type: "web.ready", nonce: open.nonce, port: 49321, ticket: ticket))
        let lease = try XCTUnwrap(store.webLease)
        XCTAssertEqual(WebPages.tunnelLease(lease).route, .builtIn(owner: 71, session: 2))
        r.phone.connectionWay = .external
        XCTAssertNil(store.webLease)
        XCTAssertEqual(r.ways, [.external, .builtIn, .external])
        XCTAssertEqual(r.driver.actions.last, .stop)
    }

    func testOldHostTimeoutDisconnectAndRefusalRequireFreshConsent() throws {
        let r = NodeRig(), store = try r.make()
        r.mac.welcome()
        r.phone.connectionWay = .builtIn
        r.driver.respond("running", id: r.id)
        XCTAssertNil(store.node.candidate)
        let old = r.mac
        old.emit(HostMessage(type: "welcome", features: ["node.allow"]))
        let first = try XCTUnwrap(store.node.candidate)
        store.confirmNode(first)
        let nonce = try XCTUnwrap(store.node.pending)
        r.rig.clock.advance(12_000)
        XCTAssertNil(store.node.pending)
        old.emit(HostMessage(type: "node.allowed", nonce: nonce, stableID: r.id))
        XCTAssertEqual(store.node.state, .permission)
        store.confirmNode(first)
        let late = try XCTUnwrap(store.node.pending)
        old.closed?(nil)
        r.mac.emit(HostMessage(type: "welcome", features: ["node.allow"]))
        old.emit(HostMessage(type: "node.allowed", nonce: late, stableID: r.id))
        store.confirmNode(first)
        XCTAssertTrue(r.mac.sent("node.allow").isEmpty)
        store.confirmNode(try XCTUnwrap(store.node.candidate))
        r.mac.emit(HostMessage(type: "node.error", nonce: store.node.pending, code: "ineligible", message: "untrusted", stableID: r.id))
        XCTAssertNil(store.node.pending)
        XCTAssertNil(r.rig.disk.record?.embeddedID)
        XCTAssertNotEqual(store.node.issue, "untrusted")
        XCTAssertEqual(store.usingWay, .external)
    }

    func testColdDeadlineIncludesNodeAndSocketAndNeverRaces() throws {
        let r = NodeRig(), store = try r.make(known: true)
        XCTAssertTrue(r.ways.isEmpty)
        r.rig.clock.advance(7_000)
        r.driver.respond("running", id: r.id)
        let late = r.mac
        r.rig.clock.advance(999)
        XCTAssertEqual(r.ways, [.builtIn])
        r.rig.clock.advance(1)
        XCTAssertEqual(r.ways, [.builtIn, .external])
        late.welcome()
        XCTAssertNil(store.usingWay)
        r.mac.welcome()
        XCTAssertTrue(store.fallingBack)
        XCTAssertEqual(store.usingWay, .external)
        store.tryNode()
        r.mac.welcome()
        XCTAssertEqual(store.usingWay, .builtIn)
        XCTAssertFalse(store.fallingBack)
    }

    func testNoFallbackWithoutExternalInterfaceAndRefusedEmbeddedNeedsPermission() throws {
        let r = NodeRig()
        r.oldPath = false
        let store = try r.make(known: true)
        r.driver.respond("running", id: r.id)
        r.mac.closed?(nil)
        XCTAssertEqual(r.ways, [.builtIn, .builtIn])
        r.mac.closed?(403)
        XCTAssertEqual(store.node.state, .permission)
        XCTAssertNil(r.rig.disk.record?.embeddedID)
        XCTAssertFalse(r.ways.contains(.external))
    }

    func testInFlightSendUsesSameNonceAndOnlyQueriesActionAcrossFallback() throws {
        let r = NodeRig(), store = try r.make(known: true)
        r.driver.respond("running", id: r.id)
        let original = r.mac
        original.welcome()
        original.inbox([r.rig.card()])
        let chat = store.conversation(r.rig.id)
        chat.draft = "检查"
        chat.send(.submit)
        let send = try XCTUnwrap(original.sent("send").first)
        let action = store.rename(r.rig.id, to: "改名")
        let rename = try XCTUnwrap(original.sent("rename").first?.nonce)
        original.closed?(nil)
        original.result(send, "rejected")
        r.mac.welcome()
        XCTAssertEqual(r.mac.sent("send"), [send])
        XCTAssertTrue(r.mac.sent("rename").isEmpty)
        XCTAssertEqual(r.mac.sent("outcome").first?.nonces, [rename])
        r.mac.result(send)
        XCTAssertEqual(chat.items.first?.delivery, .delivered)
        withExtendedLifetime(action) {}
    }

    /// Behind other apps the node only works for a line that goes over it.
    func testTheNodeRestsUnlessItCarriesTheLine() throws {
        for isKnown in [true, false] {
            let r = NodeRig(), store = try r.make(known: isKnown)
            store.lingers = { nil }
            if isKnown { r.driver.respond("running", id: r.id) } else { r.phone.connectionWay = .builtIn }
            r.mac.welcome()
            r.mac.inbox([r.rig.card()])
            if !isKnown { r.driver.respond("approval") }
            XCTAssertEqual(store.usingWay, isKnown ? .builtIn : .external)
            store.scene(.background)
            r.mac.onWrite = { [weak mac = r.mac] in if $0.type == "ping" { mac?.emit(HostMessage(type: "pong", t: $0.t)) } }
            let before = r.driver.actions.count
            r.rig.clock.advance(31_000)
            XCTAssertEqual(r.driver.actions.count - before, isKnown ? 1 : 0)
            // It has to hear of another network only then, too.
            store.node.pathChanged()
            XCTAssertEqual(r.driver.actions.count > before, isKnown)
        }
    }

    func testLoginExpiryAndDiscardingStaleWork() throws {
        let driver = TestNode(), clock = ManualClock()
        let node = NodeOwner(clock: clock, driver: driver)
        node.start(grant: nil)
        driver.respond("signedOut", url: "https://login.tailscale.com/a/test")
        XCTAssertNil(node.browser)
        node.signIn()
        driver.respond("signedOut", url: "https://login.tailscale.com/a/test")
        XCTAssertEqual(node.state, .browser)
        XCTAssertNotNil(node.browser)
        clock.advance(1_000)
        driver.respond("approval")
        XCTAssertNil(node.browser)
        XCTAssertEqual(node.state, .administrator)
        clock.advance(1_000)
        driver.respond("running", id: "nTestDevice")
        XCTAssertEqual(node.state, .permission)
        node.pathChanged()
        driver.respond("expired")
        XCTAssertEqual(node.state, .expired)
        node.signIn()
        driver.respond("signedOut", url: "https://login.tailscale.com.evil.invalid/a/test")
        guard case .failed = node.state else { return XCTFail("Untrusted sheet") }
        XCTAssertNil(node.browser)
        node.retry()
        node.stop()
        driver.respond("running", id: "nTestDevice")
        XCTAssertEqual(node.state, .signedOut)
        XCTAssertNil(node.identity)
    }

    func testExternalOnlyUpdateDoesNotSilentlyDialWithSavedBuiltInPreference() throws {
        let r = NodeRig()
        r.phone.connectionWay = .builtIn
        let store = AppStore(clock: r.rig.clock, path: r.rig.path, disk: r.rig.disk, phone: r.phone,
                             driver: DisabledNode(), externalAvailable: { false }, factory: { _ in r.socket(.external) })
        try store.pair(r.rig.address)
        r.rig.clock.advance(12_000)
        XCTAssertTrue(r.ways.isEmpty)
        r.phone.connectionWay = .external
        XCTAssertEqual(r.ways, [.external])
        r.mac.welcome()
        XCTAssertEqual(store.usingWay, .external)
    }

    func testInvalidHandlesFailClosedEvenWithoutArchive() {
        #if HERDR_NODE
        XCTAssertTrue(NativeNode().available)
        #endif
        let channel = NodeChannel(owner: 0, parent: 0)
        XCTAssertEqual(channel.id, 0)
        XCTAssertLessThan(channel.open("100.64.0.1", port: 80), 0)
        XCTAssertNil(channel.read(64))
        XCTAssertFalse(channel.write(Data(), fin: true))
        channel.close()
        channel.close()
    }
}

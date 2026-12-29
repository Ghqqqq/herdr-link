import XCTest
@testable import HerdrLink

private final class SteppedNode: NodeDriver {
    var available = true
    var actions: [NodeAction] = []
    var replies: [(NodeAction, @MainActor (NodeSnapshot) -> Void)] = []
    var stopped: (() -> Void)?

    func request(_ action: NodeAction, reply: @escaping @MainActor (NodeSnapshot) -> Void) {
        actions.append(action)
        replies.append((action, reply))
        if action == .stop { stopped?() }
    }

    @MainActor func respond(_ action: NodeAction, _ state: String = "running", owner: UInt64? = 71,
                            id: String = "phone", at index: Int = 0) {
        guard replies.indices.contains(index) else { return XCTFail("No pending request") }
        let (actual, reply) = replies.remove(at: index)
        XCTAssertEqual(actual, action)
        reply(NodeSnapshot(state: state, id: state == "running" ? id : nil, owner: owner))
    }
}

@MainActor final class NodeHubTests: XCTestCase {
    func testEachReplyGoesToItsCallerInOrder() {
        let driver = SteppedNode(), hub = NodeHub(driver)
        let a = hub.seat(), b = hub.seat()
        XCTAssertTrue(a.available)
        driver.available = false
        XCTAssertFalse(b.available)
        driver.available = true
        var answers: [String] = []
        a.request(.start) { answers.append("A " + $0.state) }
        b.request(.start) { answers.append("B " + $0.state) }
        a.request(.login) { answers.append("A " + $0.state) }
        b.request(.status) { answers.append("B " + $0.state) }
        a.request(.path) { answers.append("A " + $0.state) }
        XCTAssertEqual(driver.actions, [.start])
        driver.respond(.start, "starting")
        driver.respond(.start, "signedOut")
        driver.respond(.login, "approval")
        driver.respond(.status)
        driver.respond(.path, "expired")
        XCTAssertEqual(answers, ["A starting", "B signedOut", "A approval", "B running", "A expired"])
        a.request(.stop) { _ in }
        a.request(.stop) { _ in }
        b.request(.stop) { _ in }
        XCTAssertEqual(driver.actions, [.start, .start, .login, .status, .path, .stop])
    }

    func testStoppingOneOwnerLeavesTheOtherReady() {
        let driver = SteppedNode(), hub = NodeHub(driver), clock = ManualClock()
        let a = NodeOwner(clock: clock, driver: hub.seat())
        let b = NodeOwner(clock: clock, driver: hub.seat())
        a.start(grant: "phone")
        b.start(grant: nil)
        driver.respond(.start)
        driver.respond(.start)
        XCTAssertEqual(a.state, .ready)
        XCTAssertEqual(b.state, .permission)
        b.accept("phone")
        a.stop()
        XCTAssertNil(a.owner)
        XCTAssertTrue(b.usable)
        clock.advance(30_000)
        XCTAssertEqual(driver.actions, [.start, .start, .status])
        driver.respond(.status)
        XCTAssertEqual(b.state, .ready)
        XCTAssertEqual(b.owner, 71)
        b.stop()
        XCTAssertEqual(driver.actions.last, .stop)
    }

    func testOnlyExplicitSignOutAfterSleepReopensForLogout() {
        let driver = SteppedNode(), hub = NodeHub(driver), clock = ManualClock()
        let node = NodeOwner(clock: clock, driver: hub.seat())
        node.start(grant: "phone")
        driver.respond(.start)
        node.idle(true)
        clock.advance(60_000)
        XCTAssertEqual(driver.actions, [.start, .stop])
        driver.respond(.stop, "signedOut", owner: nil)
        XCTAssertEqual(node.state, .ready)
        node.stop(signOut: true)
        driver.respond(.start, owner: 82)
        XCTAssertEqual(driver.actions, [.start, .stop, .start, .signOut])
        driver.respond(.signOut, "signedOut", owner: nil)
        XCTAssertNil(node.identity)
    }

    func testSignOutBlocksPollsAndStartsUntilLogin() {
        let driver = SteppedNode(), hub = NodeHub(driver), clock = ManualClock()
        let a = NodeOwner(clock: clock, driver: hub.seat())
        let b = NodeOwner(clock: clock, driver: hub.seat())
        a.start(grant: "phone")
        b.start(grant: "phone")
        driver.respond(.start)
        driver.respond(.start)
        a.stop(signOut: true)
        driver.respond(.signOut, "signedOut")
        XCTAssertNil(a.owner)
        clock.advance(30_000)
        XCTAssertEqual(a.state, .signedOut)
        XCTAssertEqual(b.state, .signedOut)
        XCTAssertNil(b.owner)
        XCTAssertNil(b.identity)
        b.pathChanged()
        b.retry()
        clock.advance(60_000)
        XCTAssertEqual(driver.actions, [.start, .start, .signOut])
        a.signIn()
        driver.respond(.login, "signedOut", owner: 91)
        clock.advance(1_000)
        driver.respond(.status, owner: 91, id: "new")
        b.foreground(true)
        driver.respond(.start, owner: 91, id: "new")
        XCTAssertEqual(a.state, .permission)
        XCTAssertEqual(b.state, .permission)
        XCTAssertEqual(b.owner, 91)
        XCTAssertEqual(b.identity, "new")
    }

    func testSignOutRetiresPendingAndQueuedWork() {
        let driver = SteppedNode(), hub = NodeHub(driver)
        let a = hub.seat(), b = hub.seat(), c = hub.seat()
        var answers: [String] = []
        a.request(.start) { answers.append($0.state) }
        b.request(.login) { answers.append($0.state) }
        c.request(.signOut) { answers.append($0.state) }
        XCTAssertEqual(answers, ["signedOut", "signedOut"])
        XCTAssertEqual(driver.actions, [.start, .signOut])
        driver.respond(.signOut, "localOnly", owner: nil, at: 1)
        driver.respond(.start)
        a.request(.path) { answers.append($0.state) }
        b.request(.login) { answers.append($0.state) }
        driver.respond(.login, "locked", owner: nil)
        a.request(.status) { answers.append($0.state) }
        XCTAssertEqual(answers, ["signedOut", "signedOut", "localOnly", "signedOut", "locked", "signedOut"])
        XCTAssertEqual(driver.actions, [.start, .signOut, .login])
        b.request(.login) { XCTAssertEqual($0.owner, 98) }
        driver.respond(.login, owner: 98)
        a.request(.status) { XCTAssertEqual($0.owner, 98) }
        driver.respond(.status, owner: 98)
    }

    func testFailedLoginReleasesNativeOwnerWithoutReopeningOnPoll() {
        let driver = SteppedNode(), hub = NodeHub(driver)
        let a = hub.seat(), b = hub.seat()
        a.request(.signOut) { _ in }
        driver.respond(.signOut, "signedOut", owner: nil)
        a.request(.login) { XCTAssertEqual($0.state, "failed") }
        driver.respond(.login, "failed", owner: nil)
        a.request(.stop) { _ in }
        b.request(.status) { XCTAssertEqual($0.state, "signedOut") }
        driver.respond(.stop, "signedOut", owner: nil)
        b.request(.start) { XCTAssertNil($0.owner) }
        XCTAssertEqual(driver.actions, [.signOut, .login, .stop])
    }

    func testBothSeatsResumeAfterFailedPollWithoutChangingPath() {
        let driver = SteppedNode(), hub = NodeHub(driver), clock = ManualClock()
        let a = NodeOwner(clock: clock, driver: hub.seat())
        let b = NodeOwner(clock: clock, driver: hub.seat())
        a.start(grant: "phone")
        b.start(grant: "phone")
        driver.respond(.start)
        driver.respond(.start)
        clock.advance(30_000)
        driver.respond(.status, "failed", owner: nil)
        driver.respond(.start, owner: 82)
        XCTAssertFalse(a.usable)
        XCTAssertTrue(b.usable)
        clock.advance(1500)
        driver.respond(.start, owner: 82)
        XCTAssertTrue(a.usable)
        XCTAssertEqual(a.owner, 82)
        clock.advance(28_500)
        driver.respond(.status, "failed", owner: nil)
        clock.advance(1500)
        driver.respond(.start, owner: 93)
        driver.respond(.start, owner: 93)
        XCTAssertTrue(a.usable && b.usable)
        XCTAssertEqual(a.owner, 93)
        XCTAssertEqual(b.owner, 93)
    }

    func testQueuedPollAndPathRecoverAfterAnotherOwnerFails() {
        let driver = SteppedNode(), hub = NodeHub(driver)
        let clock = ManualClock()
        let a = NodeOwner(clock: ManualClock(), driver: hub.seat())
        let b = NodeOwner(clock: clock, driver: hub.seat())
        a.start(grant: "phone")
        b.start(grant: "phone")
        driver.respond(.start)
        driver.respond(.start)
        a.pathChanged()
        clock.advance(30_000)
        driver.respond(.path, "failed", owner: nil)
        guard case .failed = a.state else { return XCTFail("Expected failure") }
        XCTAssertNil(a.owner)
        driver.respond(.start, owner: 82)
        XCTAssertTrue(b.usable)
        XCTAssertEqual(b.owner, 82)
        a.retry()
        driver.respond(.start, owner: 82)
        XCTAssertTrue(a.usable)
        b.pathChanged()
        driver.respond(.path, "failed", owner: nil)
        a.pathChanged()
        driver.respond(.start, owner: 93)
        XCTAssertTrue(a.usable)
        XCTAssertEqual(a.owner, 93)
    }

    func testStopStartDoesNotWaitForOrAdoptLateReplies() {
        let driver = SteppedNode(), hub = NodeHub(driver), clock = ManualClock()
        let a = NodeOwner(clock: clock, driver: hub.seat())
        let b = NodeOwner(clock: clock, driver: hub.seat())
        a.start(grant: "phone")
        a.stop()
        a.start(grant: "phone")
        XCTAssertEqual(driver.actions, [.start, .stop, .start])
        driver.respond(.start, owner: 81, at: 2)
        driver.respond(.start)
        driver.respond(.stop, "signedOut", owner: nil)
        XCTAssertEqual(a.owner, 81)
        a.pathChanged()
        a.stop()
        b.start(grant: "phone")
        driver.respond(.start, owner: 92, at: 2)
        driver.respond(.path, "failed", owner: nil)
        driver.respond(.stop, "signedOut", owner: nil)
        XCTAssertEqual(a.state, .signedOut)
        XCTAssertNil(a.owner)
        clock.advance(30_000)
        driver.respond(.status, owner: 92)
        XCTAssertEqual(b.owner, 92)
        XCTAssertTrue(b.usable)
    }

    func testDeallocationReleasesEvenWithAnOutstandingRequest() async {
        let driver = SteppedNode()
        let stopped = expectation(description: "Last seat stopped")
        driver.stopped = { stopped.fulfill() }
        var hub: NodeHub? = NodeHub(driver)
        weak let observed = hub
        var a = hub?.seat(), b = hub?.seat()
        hub = nil
        a?.request(.start) { _ in }
        b?.request(.start) { _ in XCTFail("Abandoned seat") }
        driver.respond(.start)
        a = nil
        await Task.yield()
        XCTAssertEqual(driver.actions, [.start, .start])
        b = nil
        await fulfillment(of: [stopped], timeout: 2)
        XCTAssertNil(observed)
        XCTAssertEqual(driver.actions, [.start, .start, .stop])
        driver.respond(.start)
        driver.respond(.stop, "signedOut", owner: nil)
    }

    func testExistingOwnerAndStoreScenariosThroughOneSeat() throws {
        var wrapped = 0
        try NodeReplay.$wrap.withValue({ driver in
            wrapped += 1
            return NodeHub(driver).seat()
        }) {
            let tests = NodeTests()
            try tests.testTheSetupLeadsStepByStep()
            try tests.testDefaultThenPrimaryAuthorizesOnlyItsOwnConfirmedCandidate()
            try tests.testOldHostTimeoutDisconnectAndRefusalRequireFreshConsent()
            try tests.testColdDeadlineIncludesNodeAndSocketAndNeverRaces()
            try tests.testNoFallbackWithoutExternalInterfaceAndRefusedEmbeddedNeedsPermission()
            try tests.testInFlightSendUsesSameNonceAndOnlyQueriesActionAcrossFallback()
            try tests.testLoginExpiryAndDiscardingStaleWork()
            try tests.testExternalOnlyUpdateDoesNotSilentlyDialWithSavedBuiltInPreference()
            tests.testInvalidHandlesFailClosedEvenWithoutArchive()
        }
        XCTAssertEqual(wrapped, 8)
    }
}

// NodeTests keeps its fixtures private. Only its manual-clock initializers
// need to substitute the driver, and only during the replay above.
private enum NodeReplay {
    @TaskLocal static var wrap: (@MainActor (NodeDriver) -> NodeDriver)?
}

extension NodeOwner {
    convenience init(clock: ManualClock, driver: NodeDriver) {
        self.init(clock: clock as LinkClock, driver: NodeReplay.wrap?(driver) ?? driver)
    }
}

extension AppStore {
    convenience init(clock: ManualClock, path: TestPath, disk: TestDisk, phone: PhoneSettings, driver: NodeDriver,
                     externalAvailable: @escaping () -> Bool,
                     makeEmbedded: @escaping @MainActor (PrivateMac, UInt64) -> LiveSocket = { EmbeddedSocket($0, owner: $1) },
                     jitter: @escaping () -> Double = { Double.random(in: -1.5...1.5) },
                     factory: @escaping (PrivateMac) -> LiveSocket) {
        self.init(clock: clock as LinkClock, path: path, disk: disk, phone: phone, driver: NodeReplay.wrap?(driver) ?? driver,
                  externalAvailable: externalAvailable, makeEmbedded: makeEmbedded, jitter: jitter, factory: factory)
    }
}

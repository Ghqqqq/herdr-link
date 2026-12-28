import XCTest
@testable import HerdrLink

/// Model and effort of a start, the settings of the Mac and those of the phone.
@MainActor final class SettingsTests: XCTestCase {
    private var defaults: UserDefaults!
    private let models = [EngineModel(model: "comet", label: "Comet 3", efforts: ["low", "medium", "high", "max"], effort: "high"),
                          EngineModel(model: "pebble", label: "Pebble 1", efforts: ["low", "medium"], effort: "medium"),
                          EngineModel(model: "dust", label: "Dust", efforts: [])]

    override func setUp() async throws {
        defaults = try XCTUnwrap(UserDefaults(suiteName: "SettingsTests"))
        defaults.removePersistentDomain(forName: "SettingsTests")
    }

    private func turn(_ milliseconds: Int = 30) async { try? await Task.sleep(for: .milliseconds(milliseconds)) }

    private func rig(_ features: [String] = ["engine", "look"], _ look: MacLook? = MacLook(items: [], defaults: [:])) async throws -> (Rig, AppModel) {
        for key in [Launches.accessKey, Engines.key] { UserDefaults.standard.removeObject(forKey: key) }
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: features))
        await turn()
        if let question = rig.current.sent("look.get").last { rig.current.emit(HostMessage(type: "look", look: look, nonce: question.nonce)) }
        await turn()
        return (rig, AppModel(store: store))
    }

    private func load(_ rig: Rig, _ app: AppModel, _ kind: AgentKind = .claude, _ list: [EngineModel]) async {
        let loading = Task { await app.launches.engines.load(kind) }
        await turn()
        rig.current.emit(HostMessage(type: "engine", models: list, nonce: rig.current.sent("engine.list").last?.nonce))
        await loading.value
    }

    func testRulesOfAChoice() {
        let nothing = EngineChoice()
        XCTAssertEqual(nothing.picking(models[0]), EngineChoice(model: "comet", label: "Comet 3", effort: "high"))
        XCTAssertEqual(EngineChoice(model: "comet", effort: "max").picking(models[1]).effort, "medium", "It does not have that level")
        XCTAssertEqual(EngineChoice(model: "comet", effort: "low").picking(models[1]).effort, "low")
        XCTAssertNil(EngineChoice(model: "comet", effort: "low").picking(models[2]).effort)
        XCTAssertEqual(nothing.efforts(models), ["low", "medium", "high", "max"])
        XCTAssertEqual(EngineChoice(model: "dust").efforts(models), [])
        XCTAssertTrue(nothing.fits(models))
        XCTAssertFalse(EngineChoice(model: "gone").fits(models))
        XCTAssertFalse(EngineChoice(model: "pebble", effort: "max").fits(models))
        XCTAssertEqual(EngineChoice(model: "comet", label: "Comet 3", effort: "high").words(), "Comet 3 · high")
        XCTAssertEqual(EngineChoice(effort: "high").words("跟随 Mac"), "跟随 Mac · high")
        XCTAssertEqual(EngineChoice(effort: "max").over(EngineChoice(model: "comet", label: "Comet 3", effort: "low")).words(), "Comet 3 · max")
    }

    func testTheOrderCarriesOnlyWhatWasChosen() async throws {
        let (rig, app) = try await rig()
        await load(rig, app, .claude, models)
        app.launches.agent = .claude
        XCTAssertNil(app.launches.start(.claude, in: .home, app: app))
        var sent = try XCTUnwrap(rig.current.sent("launch").last)
        XCTAssertNil(sent.model)
        XCTAssertNil(sent.effort)
        app.launches.engines.choose(EngineChoice().picking(models[0]), for: .claude)
        XCTAssertEqual(app.launches.quick?.words.contains("Comet 3 · high"), true)
        XCTAssertNil(app.launches.start(.claude, in: .home, app: app))
        sent = try XCTUnwrap(rig.current.sent("launch").last)
        XCTAssertEqual([sent.model, sent.effort], ["comet", "high"])
        // The others have their own, and a terminal has none.
        XCTAssertNil(app.launches.start(.codex, in: .home, app: app))
        XCTAssertNil(rig.current.sent("launch").last?.model)
        XCTAssertTrue(Engines(store: app.store, defaults: .standard).choice(for: .claude).model == "comet", "Kept on the phone")
        // The Mac does not offer it any more. An empty answer proves nothing.
        await load(rig, app, .claude, [])
        XCTAssertEqual(app.launches.engines.choice(for: .claude).model, "comet")
        await load(rig, app, .claude, [models[1]])
        XCTAssertTrue(app.launches.engines.choice(for: .claude).isEmpty)
    }

    func testNothingWithoutTheFeature() async throws {
        let (rig, app) = try await rig(["feed"])
        app.launches.engines.choose(EngineChoice().picking(models[0]), for: .claude)
        await app.launches.engines.load(.claude)
        XCTAssertTrue(app.launches.engines.choice(for: .claude).isEmpty)
        XCTAssertFalse(app.mac.isOffered)
        XCTAssertTrue(rig.current.sent("engine.list").isEmpty)
        XCTAssertTrue(rig.current.sent("look.get").isEmpty)
    }

    func testTheDefaultOfTheMacCountsUntilOneIsChosenHere() async throws {
        let (rig, app) = try await rig(["look"], MacLook(items: [], defaults: ["codex": .init(access: .ask)]))
        XCTAssertEqual(app.launches.access(for: .claude), .full)
        XCTAssertEqual(app.launches.access(for: .codex), .ask)
        XCTAssertNil(app.launches.start(.codex, in: .home, app: app))
        XCTAssertEqual(rig.current.sent("launch").last?.access, .ask, "What the screen said")
        app.launches.choose(.full, for: .codex)
        XCTAssertEqual(app.launches.access(for: .codex), .full)
        app.launches.choose(.ask, for: .codex)
        XCTAssertEqual(app.launches.access(for: .claude), .full, "Back to following, for all three")
    }

    func testSettingsAsTheMacSendsThem() throws {
        let message = try XCTUnwrap(HostMessage.decode("""
        {"type":"look","nonce":"n-1234567","items":[{"key":"wallpaper","label":"壁纸","value":"dusk","choices":[{"id":"night","label":"牧场 夜"}]}],
        "defaults":{"claude":{"model":"comet","effort":"high","access":"full"},"codex":{"access":"later","model":""},"agy":{}}}
        """))
        XCTAssertEqual(message.nonce, "n-1234567")
        XCTAssertEqual(message.look?.items.first?.choices.first?.label, "牧场 夜")
        XCTAssertEqual(message.look?.start(.claude), .init(model: "comet", effort: "high", access: .full))
        XCTAssertEqual(message.look?.start(.codex), .init())
        let result = HostMessage.decode(#"{"type":"result","nonce":"n-1234567","status":"delivered","look":{"items":[],"defaults":{}},"reload":true}"#)
        XCTAssertEqual(result?.reload, true)
        XCTAssertNotNil(result?.look)
    }

    func testATapIsSeenAtOnceAndGoesBackWhenRefused() async throws {
        let item = MacLook.Item(key: "wallpaper", label: "壁纸", value: "dusk", choices: [.init(id: "dusk", label: "黄昏"), .init(id: "dawn", label: "清晨")])
        let old = MacLook(items: [item], defaults: ["claude": .init(model: "comet", effort: "max")])
        let (rig, app) = try await rig(["look"], old)
        app.mac.set([("wallpaper", "dawn")])
        XCTAssertEqual(app.mac.value(item), "dawn")
        await turn()
        var new = old
        new.items[0].value = "dawn"
        rig.current.emit(HostMessage(type: "result", look: new, reload: true, nonce: rig.current.sent("look.set").last?.nonce, status: "delivered"))
        await turn()
        XCTAssertEqual(app.store.look?.items[0].value, "dawn")
        XCTAssertTrue(app.mac.needsReload)
        // The model first, then the level.
        app.mac.set(EngineChoice(model: "pebble", effort: "low"), for: .claude)
        XCTAssertEqual(app.mac.start(.claude), .init(model: "pebble", effort: "low"))
        await turn()
        XCTAssertEqual(rig.current.sent("look.set").last?.key, "claude.model")
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("look.set").last?.nonce, status: "rejected", code: "invalid", message: "这个不行"))
        await turn()
        XCTAssertEqual(app.mac.issue, "这个不行")
        XCTAssertEqual(app.mac.start(.claude), .init(model: "comet", effort: "max"))
        XCTAssertEqual(rig.current.sent("look.set").count, 2, "Nothing follows a refusal")
        XCTAssertTrue(app.mac.needsReload, "The wallpaper still waits")
    }

    /// What is drawn follows `steadyLink`. A heartbeat must not draw anything anew.
    func testAHeartbeatIsNoNews() async throws {
        let (rig, app) = try await rig([])
        rig.current.inbox([rig.card()], rtt: 40)
        let heard = expectation(description: "Nothing changes")
        heard.isInverted = true
        withObservationTracking { _ = (app.store.steadyLink, app.isOffline, app.canAct) } onChange: { heard.fulfill() }
        rig.current.onWrite = { [weak socket = rig.current] in if $0.type == "ping" { rig.clock.advance(7); socket?.emit(HostMessage(type: "pong", t: $0.t)) } }
        rig.clock.advance(10_000)
        XCTAssertEqual(app.store.link, .online(.init(kind: .direct, rtt: 7)), "Measured all the same")
        await fulfillment(of: [heard], timeout: 0.1)
        rig.current.closed?(nil)
        rig.clock.advance(3_000)
        if case .online = app.store.steadyLink { XCTFail("It follows what matters") }
    }

    func testTheSkyFollowsWhatWasChosen() {
        let busy = [SessionCard(id: "a", agent: .claude, title: "", folder: "", state: .needsYou, stateAt: 1, feed: .ready)]
        func light(_ choice: SceneModel.Choice, _ hour: Int = 12) -> SceneModel.Light { SceneModel(sessions: busy, link: .none, choice: choice, hour: hour).light }
        XCTAssertEqual(light(.sessions), .sunset)
        XCTAssertEqual([light(.night), light(.sunset), light(.blue)], [.night, .sunset, .blue])
        XCTAssertEqual([3, 6, 18, 21].map { light(.time, $0) }, [.night, .blue, .sunset, .night])
        XCTAssertTrue(SceneModel(sessions: busy, link: .none, choice: .night).animals[0].alert, "Who waits is still seen")
        func on(_ paper: String?) -> SceneModel { SceneModel(sessions: [], link: .none, choice: .mac, paper: paper) }
        XCTAssertEqual(["night", "dusk", "dawn", "plain", "picture-1", nil].map { on($0).light }, [.night, .sunset, .blue, .night, .night, .night])
        XCTAssertTrue(on("dusk").sun > 0 && on("dawn").sun == 0)
        XCTAssertEqual(SceneModel(sessions: busy, link: .none, choice: .mac, paper: "plain").light, .sunset, "Without a pasture it goes by the sessions")
    }

    func testThePhoneRemembers() {
        let phone = PhoneSettings(defaults: defaults)
        XCTAssertEqual([phone.look.rawValue, phone.sky.rawValue], ["system", "sessions"])
        XCTAssertTrue(phone.touches)
        phone.look = .light
        phone.sky = .night
        phone.touches = false
        XCTAssertFalse(Haptic.isOn)
        let next = PhoneSettings(defaults: defaults)
        XCTAssertEqual([next.look.rawValue, next.sky.rawValue], ["light", "night"])
        XCTAssertFalse(next.touches)
        phone.touches = true
    }
}

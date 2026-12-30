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
        XCTAssertEqual(nothing.efforts(models), [], "Dust has no levels")
        XCTAssertEqual(nothing.efforts(Array(models.prefix(2))), ["low", "medium"])
        XCTAssertEqual(EngineChoice(model: "dust").efforts(models), [])
        XCTAssertTrue(nothing.fits(models))
        XCTAssertFalse(EngineChoice(model: "gone").fits(models))
        XCTAssertFalse(EngineChoice(model: "pebble", effort: "max").fits(models))
        XCTAssertEqual(EngineChoice(model: "comet", label: "Comet 3", effort: "high").words(), "Comet 3 · high")
        XCTAssertEqual(EngineChoice(effort: "high").words("跟随 Mac"), "跟随 Mac · high")
        XCTAssertEqual(EngineChoice(effort: "max").over(EngineChoice(model: "comet", label: "Comet 3", effort: "low")).words(), "Comet 3 · max")
    }

    func testFollowMacShowsOnlyItsModelsLevels() async throws {
        let saved = MacLook(items: [], defaults: ["claude": .init(model: "pebble", effort: "low")])
        let (rig, app) = try await rig(["engine", "look"], saved)
        await load(rig, app, .claude, models)
        let engines = app.launches.engines
        let follow = app.launches.mac.look?.start(.claude).model
        XCTAssertEqual(follow, "pebble")
        XCTAssertEqual(engines.choice(for: .claude).efforts(models, following: follow), ["low", "medium"])
        XCTAssertEqual(EngineChoice().efforts(models, following: "dust"), [])
        XCTAssertEqual(EngineChoice().efforts(models, following: "unknown"), [])
        XCTAssertEqual(EngineChoice(model: "comet").efforts(models, following: follow), models[0].efforts)
        engines.choose(EngineChoice(effort: "medium"), for: .claude)
        XCTAssertEqual(engines.choice(for: .claude), EngineChoice(effort: "medium"))
        XCTAssertNil(app.launches.start(.claude, in: .home, app: app))
        let sent = try XCTUnwrap(rig.current.sent("launch").last)
        XCTAssertNil(sent.model)
        XCTAssertEqual(sent.effort, "medium")
        // A level remembered from before a change on the Mac. Its model stays, with the next lower level.
        engines.choose(EngineChoice(effort: "max"), for: .claude)
        XCTAssertEqual(engines.choice(for: .claude), EngineChoice(effort: "medium"))
        XCTAssertNil(app.launches.start(.claude, in: .home, app: app))
        XCTAssertNil(rig.current.sent("launch").last?.model)
        XCTAssertEqual(rig.current.sent("launch").last?.effort, "medium")
        rig.current.emit(HostMessage(type: "look", look: MacLook(items: [], defaults: ["claude": .init(model: "comet")])))
        XCTAssertEqual(engines.choice(for: .claude), EngineChoice(effort: "max"), "The phone still only remembers the level")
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
        XCTAssertTrue(Engines(store: app.store.front, defaults: .standard).choice(for: .claude).model == "comet", "Kept on the phone")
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

    // MARK: The wallpaper

    /// A Mac with this wallpaper, which can also send it.
    private func mac(_ value: String, sends: Bool = true) throws -> (Rig, AppModel, URL) {
        let rig = Rig(), store = rig.make(), app = AppModel(store: store)
        let folder = URL.temporaryDirectory.appending(path: "paper-" + UUID().uuidString, directoryHint: .isDirectory)
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: ["look"] + (sends ? ["look.picture"] : [])))
        rig.current.inbox([rig.card()])
        rig.current.emit(HostMessage(type: "look", look: look(value), nonce: rig.current.sent("look.get").last?.nonce))
        return (rig, app, folder)
    }

    private func look(_ value: String, strength: String = "medium") -> MacLook {
        MacLook(items: [.init(key: "wallpaper", label: "壁纸", value: value, choices: []), .init(key: "strength", label: "浓淡", value: strength, choices: [])], defaults: [:])
    }

    private func jpeg(_ color: UIColor) -> String {
        UIGraphicsImageRenderer(size: CGSize(width: 64, height: 40)).jpegData(withCompressionQuality: 0.8) { color.setFill(); $0.fill(CGRect(x: 0, y: 0, width: 64, height: 40)) }.base64EncodedString()
    }

    func testThePagesHaveTheWallpaperOfTheMac() throws {
        let (rig, app, folder) = try mac("dusk")
        let phone = PhoneSettings(defaults: defaults), paper = Wallpaper(store: app.store, phone: phone, folder: folder)
        XCTAssertEqual(phone.paper, .mac)
        let dusk = try XCTUnwrap(paper.paper(dark: true)?.image)
        XCTAssertEqual(paper.wish, .init(id: nil, canAsk: false), "The pastures are in the app")
        // Changed on the Mac. Nobody asked.
        rig.current.emit(HostMessage(type: "look", look: look("dawn", strength: "light")))
        XCTAssertFalse(try XCTUnwrap(paper.paper(dark: true)?.image) === dusk)
        XCTAssertLessThan(try XCTUnwrap(paper.paper(dark: true)?.opacity), 0.3)
        rig.current.emit(HostMessage(type: "look", look: look("plain")))
        XCTAssertNil(paper.paper(dark: true))
        phone.paper = .dusk
        XCTAssertTrue(paper.paper(dark: true)?.image === dusk, "This phone alone")
        phone.paper = .plain
        XCTAssertNil(paper.paper(dark: false))
        XCTAssertEqual(PhoneSettings(defaults: defaults).paper, .plain)
    }

    func testAPictureOfTheUserComesOnceAndGoesWithTheMac() async throws {
        let (rig, app, folder) = try mac("lake.png")
        let phone = PhoneSettings(defaults: defaults), paper = Wallpaper(store: app.store, phone: phone, folder: folder)
        XCTAssertEqual(paper.wish, .init(id: "lake.png", canAsk: true))
        XCTAssertNil(paper.paper(dark: true), "Nothing to show yet")
        func follow(_ paper: Wallpaper, answer: @escaping (PhoneMessage) -> HostMessage?) async -> PhoneMessage? {
            var asked: PhoneMessage?
            rig.current.onWrite = { [weak rig] in if $0.type == "look.picture" { asked = $0; if let reply = answer($0) { rig?.current.emit(reply) } } }
            await paper.follow(paper.wish)
            return asked
        }
        var asked = await follow(paper) { HostMessage(type: "look.picture", id: $0.id, nonce: $0.nonce, stamp: "s1", jpeg: self.jpeg(.darkGray)) }
        XCTAssertEqual([asked?.id, asked?.stamp], ["lake.png", nil])
        XCTAssertNotNil(paper.paper(dark: true))
        // The next start shows it at once and only asks whether it is still the same.
        let next = Wallpaper(store: app.store, phone: phone, folder: folder)
        asked = await follow(next) { HostMessage(type: "look.picture", id: $0.id, nonce: $0.nonce, stamp: "s1") }
        XCTAssertEqual(asked?.stamp, "s1")
        XCTAssertNotNil(next.paper(dark: true))
        // Another one, and the Mac cannot send it: not the old one under the new name.
        rig.current.emit(HostMessage(type: "look", look: look("sea.png")))
        asked = await follow(next) { HostMessage(type: "error", nonce: $0.nonce, code: "gone") }
        XCTAssertEqual([asked?.id, asked?.stamp], ["sea.png", nil])
        XCTAssertNil(next.paper(dark: true))
        next.forget()
        XCTAssertFalse(FileManager.default.fileExists(atPath: folder.path))
    }

    func testAnOlderMacIsNotAskedForPictures() throws {
        let (_, app, folder) = try mac("lake.png", sends: false)
        let paper = Wallpaper(store: app.store, phone: PhoneSettings(defaults: defaults), folder: folder)
        XCTAssertFalse(paper.wish.canAsk)
        XCTAssertNil(paper.paper(dark: true))
    }

    func testQuietWordsStayReadableOnEveryPicture() throws {
        func contrast(_ tile: SIMD3<Double>, _ much: Double, dark: Bool) -> Double {
            func light(_ c: SIMD3<Double>) -> Double {
                func one(_ v: Double) -> Double { v / 255 <= 0.04045 ? v / 255 / 12.92 : pow((v / 255 + 0.055) / 1.055, 2.4) }
                return 0.2126 * one(c.x) + 0.7152 * one(c.y) + 0.0722 * one(c.z)
            }
            func rgb(_ v: UInt32) -> SIMD3<Double> { .init(Double(v >> 16 & 255), Double(v >> 8 & 255), Double(v & 255)) }
            let ground = rgb(Tone.Role.ground.value(dark: dark, more: false)), word = light(rgb(Tone.Role.quiet.value(dark: dark, more: false)))
            let there = light(ground + (tile - ground) * much)
            return (max(there, word) + 0.05) / (min(there, word) + 0.05)
        }
        for value in stride(from: 0.0, through: 255, by: 15) {
            for dark in [true, false] {
                let tile = SIMD3(value, value, value), much = Wallpaper.opacity(1, on: Array(repeating: tile, count: 100), dark: dark)
                XCTAssertGreaterThanOrEqual(contrast(tile, much, dark: dark), 4.5, "\(value) \(dark)")
            }
        }
        // A picture that is out of the way of the words may be as strong as was wanted.
        XCTAssertEqual(Wallpaper.opacity(0.42, on: Array(repeating: .init(20, 20, 30), count: 100), dark: true), 0.42)
        let (_, app, folder) = try mac("night")
        let phone = PhoneSettings(defaults: defaults), paper = Wallpaper(store: app.store, phone: phone, folder: folder)
        for choice in [Wallpaper.Choice.night, .dusk, .dawn] {
            phone.paper = choice
            for dark in [true, false] {
                let seen = try XCTUnwrap(paper.paper(dark: dark))
                XCTAssertGreaterThan(seen.opacity, dark ? 0.25 : 0.4, "Still to be seen")
                let bad = Wallpaper.tiles(seen.image).filter { contrast($0, seen.opacity, dark: dark) < 4.4 }.count
                XCTAssertLessThan(Double(bad) / 1440, 0.03, "\(choice) \(dark)")
            }
        }
    }

    func testAPictureFillsTheRoomAndStandsOnItsLowerEdge() throws {
        let image = UIGraphicsImageRenderer(size: CGSize(width: 384, height: 240), format: { let f = UIGraphicsImageRendererFormat(); f.scale = 1; return f }()).image { _ in }
        for room in [CGSize(width: 402, height: 820), CGSize(width: 1100, height: 700), CGSize(width: 300, height: 300)] {
            for drawn in [true, false] {
                let place = PageGround.place(.init(image: image, isDrawn: drawn, opacity: 1, focus: 0.76), in: room, density: 3)
                XCTAssertLessThanOrEqual(place.minX, 0.01)
                XCTAssertGreaterThanOrEqual(place.maxX, room.width - 0.01)
                XCTAssertLessThanOrEqual(place.minY, 0.01)
                XCTAssertEqual(place.maxY, room.height, accuracy: 0.01)
                if drawn { XCTAssertEqual((place.width / 384 * 3).truncatingRemainder(dividingBy: 1), 0, accuracy: 0.001, "Whole pixels of the screen") }
            }
        }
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

    /// As the Mac writes it, so that no field gets lost on the way.
    func testTheUsageAsItIsWritten() throws {
        let json = #"{"type":"usage","nonce":"n","usage":[{"label":"Antigravity · Gemini","active":true,"kind":"agy","week":99,"fiveHour":98,"at":1790000000000,"weekAt":1790604800000,"fiveHourAt":1790018000000,"stale":false},{"label":"A","active":false,"stale":true,"at":"soon"}]}"#
        let rows = try XCTUnwrap(HostMessage.decode(json)?.usage)
        XCTAssertEqual(rows, [Usage(label: "Antigravity · Gemini", active: true, week: 99, fiveHour: 98, stale: false, kind: "agy", at: 1_790_000_000_000, weekAt: 1_790_604_800_000, fiveHourAt: 1_790_018_000_000),
                              Usage(label: "A", active: false, stale: true)])
    }

    /// The Mac reads it from the assistants themselves. What it cannot read stays as it was.
    func testTheUsageIsReadAnew() async throws {
        let rig = Rig(), store = try rig.online()
        let early = await store.refreshUsage()
        XCTAssertFalse(early, "An older Mac is not asked")
        XCTAssertTrue(rig.current.sent("usage.refresh").isEmpty)
        rig.current.emit(HostMessage(type: "welcome", features: ["usage.refresh"]))
        func ask(_ answer: @escaping (String?) -> HostMessage?) async -> Bool {
            let task = Task { await store.refreshUsage() }
            for _ in 0..<6 { await Task.yield() }
            if let message = answer(rig.current.sent("usage.refresh").last?.nonce) { rig.current.emit(message) } else { rig.clock.advance(18_000) }
            return await task.value
        }
        let fresh = [Usage(label: "账号 1", active: true, week: 75, stale: false, kind: "codex", at: 5), Usage(label: "Antigravity · Gemini", active: true, week: 99, fiveHour: 98, stale: false, kind: "agy", at: 5)]
        let came = await ask { HostMessage(type: "usage", usage: fresh, nonce: $0) }
        XCTAssertTrue(came)
        XCTAssertEqual(store.usage, fresh)
        let failed = await ask { HostMessage(type: "usage", usage: [], nonce: $0, code: "failed") }
        XCTAssertFalse(failed)
        XCTAssertEqual(store.usage, fresh)
        let silent = await ask { _ in nil }
        XCTAssertFalse(silent)
        XCTAssertEqual(store.usage, fresh)
    }
}

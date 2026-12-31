import SwiftUI
import XCTest
@testable import HerdrLink

final class UI2Tests: XCTestCase {
    private let online = AppStore.Link.online(.init(kind: .direct, rtt: 40))

    private func card(_ id: String, _ state: SessionCard.State, agent: AgentKind = .claude, at: Int64 = 0, last: Int64? = nil,
                      prompt: Prompt? = nil, crew: CrewCounts? = nil, activity: String? = nil, folder: String = "atlas") -> SessionCard {
        SessionCard(id: id, agent: agent, title: id, folder: folder, state: state, stateAt: at, activity: activity, lastItem: "i", lastAt: last,
                    feed: agent == .shell ? .none : .ready, prompt: prompt, crew: crew)
    }

    private func option(_ id: String, _ role: Prompt.Option.Role, _ label: String? = nil, hint: String? = nil) -> Prompt.Option {
        .init(id: id, label: label ?? id, hint: hint, role: role)
    }

    private func prompt(_ kind: Prompt.Kind, _ options: [Prompt.Option] = [], free: Bool = false) -> Prompt {
        Prompt(id: "p", fp: "f", kind: kind, title: "t", options: options, freeText: free, assurance: .checked)
    }

    // MARK: Sky

    func testLightFollowsTheMostUrgentState() {
        XCTAssertEqual(SceneModel(sessions: [card("a", .working), card("b", .needsYou)], link: online).light, .sunset)
        XCTAssertEqual(SceneModel(sessions: [card("a", .working), card("b", .done)], link: online).light, .blue)
        XCTAssertEqual(SceneModel(sessions: [card("a", .done), card("b", .shell, agent: .shell)], link: online).light, .night)
        XCTAssertEqual(SceneModel(sessions: [], link: online).light, .night)
        // Only workers are running: the card says working, so the sky is blue.
        let crew = card("a", .working, crew: CrewCounts(running: 3, waiting: 1, done: 0, failed: 0))
        XCTAssertEqual(SceneModel(sessions: [crew], link: online).light, .blue)
    }

    func testSunCountsRequests() {
        let suns = (0...5).map { count in SceneModel(sessions: (0..<count).map { card("\($0)", .needsYou) }, link: online).sun }
        XCTAssertEqual(suns, [0, 0.62, 0.86, 1, 1, 1])
    }

    func testFogOnlyWithoutALink() {
        let cards = [card("a", .needsYou)]
        XCTAssertFalse(SceneModel(sessions: cards, link: online).fog)
        // The first two seconds of a reconnect are not worth a change of weather.
        XCTAssertFalse(SceneModel(sessions: cards, link: .connecting).fog)
        XCTAssertTrue(SceneModel(sessions: cards, link: .waiting(since: .now)).fog)
        XCTAssertTrue(SceneModel(sessions: cards, link: .refused("")).fog)
        XCTAssertEqual(SceneModel(sessions: cards, link: .waiting(since: .now)).light, .sunset)
    }

    func testPosesAlertsAndStars() {
        let model = SceneModel(sessions: [card("ask", .needsYou), card("run", .working), card("new", .done), card("old", .done), card("idle", .idle)],
                               link: online, unread: ["ask", "run", "new"])
        XCTAssertEqual(model.animals.map(\.pose), [.look, .a, .rest, .rest, .rest])
        XCTAssertEqual(model.animals.map(\.alert), [true, false, false, false, false])
        XCTAssertEqual(model.animals.map(\.star), [false, false, true, false, false])
    }

    func testFlockIsSmallAndNeverAlarmed() {
        let crew = CrewCounts(running: 4, waiting: 2, done: 3, failed: 1)
        let model = SceneModel(sessions: [card("a", .working, crew: crew), card("b", .working, crew: crew)], link: online)
        XCTAssertEqual(model.animals.flatMap(\.followers).count, SceneModel.maxFollowers)
        XCTAssertEqual(model.animals[0].followers.map(\.pose), [.a, .a, .a, .a, .look])
        XCTAssertFalse(model.animals.contains(where: \.alert))
        XCTAssertEqual(SceneModel.pose(Worker.State.waiting), .look)
        XCTAssertEqual(SceneModel.pose(Worker.State.failed), .rest)
    }

    func testBeatChangesWithNews() {
        let before = SceneModel(sessions: [card("a", .working, activity: "one")], link: online).animals[0].beat
        XCTAssertEqual(before, SceneModel(sessions: [card("a", .working, activity: "one")], link: .connecting).animals[0].beat)
        XCTAssertNotEqual(before, SceneModel(sessions: [card("a", .working, activity: "two")], link: online).animals[0].beat)
    }

    func testHerdKeepsImportantAnimalsAndOrder() {
        var cards = (0..<20).map { card("idle\($0)", .idle) }
        cards.insert(card("ask", .needsYou), at: 7)
        cards.append(card("run", .working, crew: CrewCounts(running: 9, waiting: 0, done: 0, failed: 0)))
        let model = SceneModel(sessions: cards, link: online)
        for width in [342.0, 402, 463] {
            let herd = HerdLayout(model.animals, width: width)
            XCTAssertTrue(herd.spots.contains { $0.id == "ask" })
            XCTAssertTrue(herd.spots.contains { $0.id == "run" })
            XCTAssertEqual(herd.spots.map(\.x), herd.spots.map(\.x).sorted())
            XCTAssertLessThanOrEqual((herd.spots.last?.x ?? 0) + HerdLayout.body, width)
            XCTAssertGreaterThanOrEqual(herd.spots.flatMap(\.followers).min() ?? 0, 0)
            for spot in herd.spots { XCTAssertEqual(spot.x.truncatingRemainder(dividingBy: 3), 0) }
        }
        let small = HerdLayout(SceneModel(sessions: [card("a", .idle)], link: online).animals, width: 402)
        XCTAssertEqual(small.spots.count, 1)
        XCTAssertTrue(HerdLayout([], width: 402).spots.isEmpty)
    }

    func testAnimalStaysInPlaceWhenItsStateChanges() {
        let before = SceneModel(sessions: [card("a", .needsYou), card("b", .working), card("c", .done)], link: online)
        let after = SceneModel(sessions: [card("a", .working), card("b", .done), card("c", .done)], link: online)
        XCTAssertEqual(HerdLayout(before.animals, width: 402).spots.map(\.x), HerdLayout(after.animals, width: 402).spots.map(\.x))
    }

    func testLandHasThePageColourAndTextStandsOnAPlainSky() throws {
        let recipe = ScenePainter.SkyRecipe(width: 134, height: 63, base: 58, flat: 43, sunX: 60, sun: 14, moonX: 60, moonY: 40,
                                            from: .sunset, to: .sunset, blend: 12, fog: false, dark: true, ground: 0x161722)
        let pixels = ScenePainter.paint(recipe)
        XCTAssertEqual(pixels.count, 134 * 63)
        XCTAssertTrue(pixels.suffix(134 * 2).allSatisfy { $0.rgb == 0x161722 })
        let zenith = SceneData.shared.zenith(.sunset, dark: true, fog: false)
        let plain = pixels.prefix(134 * 40)
        XCTAssertGreaterThan(plain.filter { $0.rgb == zenith }.count, plain.count * 97 / 100)
        XCTAssertNotNil(ScenePainter.sky(recipe))
        XCTAssertNotNil(ScenePainter.cachedSky(recipe))
    }

    func testEverySpriteIsDrawn() {
        for kind in AgentKind.allCases {
            for pose in SceneData.Pose.allCases {
                let image = ScenePainter.sprite(.init(figure: .animal(kind, pose), dark: true, outline: 0x161722))
                XCTAssertEqual(image?.width, 14)
                XCTAssertEqual(image?.height, 12)
            }
        }
    }

    func testPaintingIsFast() {
        let start = ContinuousClock.now
        for sun in 1...16 {
            _ = ScenePainter.paint(.init(width: 317, height: 47, base: 42, flat: 20, sunX: 80, sun: sun, moonX: 0, moonY: 0, from: .blue, to: .sunset,
                                         blend: 6, fog: true, dark: true, ground: 0))
        }
        XCTAssertLessThan(start.duration(to: .now), .seconds(3))
    }

    // MARK: Palette

    func testTextContrast() {
        typealias R = Tone.Role
        let pairs: [(Tone.Swatch, Tone.Swatch, String)] = [
            (R.ink, R.ground, "ink/ground"), (R.dim, R.ground, "dim/ground"), (R.quiet, R.ground, "quiet/ground"),
            (R.ink, R.surface, "ink/surface"), (R.dim, R.surface, "dim/surface"), (R.quiet, R.surface, "quiet/surface"),
            (R.ink, R.raised, "ink/raised"), (R.dim, R.raised, "dim/raised"), (R.quiet, R.raised, "quiet/raised"),
            (R.ink, R.lit, "ink/lit"), (R.dim, R.lit, "dim/lit"), (R.ink, R.litFill, "ink/litFill"), (R.dim, R.litFill, "dim/litFill"),
            (R.onLamp, R.lamp, "onLamp/lamp"), (R.lampInk, R.lit, "lampInk/lit"), (R.bad, R.lit, "bad/lit"), (R.bad, R.ground, "bad/ground"),
            (R.bad, R.surface, "bad/surface"), (R.add, R.surface, "add/surface"), (R.add, R.lit, "add/lit"), (R.add, R.addBack, "add/addBack"),
            (R.bad, R.deleteBack, "bad/deleteBack"), (R.ink, R.addBack, "ink/addBack"), (R.ink, R.deleteBack, "ink/deleteBack"),
            (R.tint, R.ground, "tint/ground"), (R.ground, R.ink, "send"), (R.screenInk, R.screenKey, "terminal key"), (R.echo, R.screen, "echo")
        ]
        for (text, back, name) in pairs {
            for dark in [true, false] {
                for more in [true, false] {
                    let ratio = Contrast.ratio(text.value(dark: dark, more: more), back.value(dark: dark, more: more))
                    XCTAssertGreaterThanOrEqual(ratio, 4.5, "\(name) dark \(dark) more \(more)")
                }
            }
        }
    }

    func testTitleContrastOnEverySky() {
        for light in SceneModel.Light.allCases {
            for dark in [true, false] {
                for fog in [true, false] {
                    let sky = SceneData.shared.zenith(light, dark: dark, fog: fog)
                    XCTAssertGreaterThanOrEqual(Contrast.ratio(Tone.Role.ink.value(dark: dark, more: false), sky), 7, "\(light) \(dark) \(fog)")
                    XCTAssertGreaterThanOrEqual(Contrast.ratio(Tone.Role.dim.value(dark: dark, more: false), sky), 4.5, "\(light) \(dark) \(fog)")
                }
            }
        }
    }

    /// Glass over a dark sky, as sampled from the reply bar and the search of old conversations.
    func testHintsInFloatingFieldsCanBeRead() {
        for glass in [UInt32(0x30323F), 0x373948] {
            XCTAssertGreaterThanOrEqual(Contrast.ratio(Tone.Role.hint.value(dark: true, more: false), glass), 4.5)
        }
        XCTAssertGreaterThanOrEqual(Contrast.ratio(Tone.Role.hint.value(dark: false, more: false), 0xF4F4F9), 4.5)
        XCTAssertGreaterThan(Contrast.ratio(Tone.Role.ink.value(dark: true, more: false), Tone.Role.hint.value(dark: true, more: false)), 1.5, "A hint is not a text")
    }

    func testOnlyTheIdleTitleStandsAlone() {
        func card(_ state: SessionCard.State) -> SessionCard { SessionCard(id: "a", agent: .claude, title: "t", folder: "f", state: state, stateAt: 0, feed: .ready) }
        XCTAssertTrue(InboxDigest([card(.idle)]).isIdle)
        XCTAssertFalse(InboxDigest([card(.working)]).isIdle)
        XCTAssertFalse(InboxDigest([card(.needsYou)]).isIdle)
        XCTAssertFalse(InboxDigest([]).isIdle)
    }

    // MARK: Layout

    private let phone = Screenful(size: CGSize(width: 402, height: 874), insets: EdgeInsets(top: 62, leading: 0, bottom: 34, trailing: 0))
    private let wide = Screenful(size: CGSize(width: 951, height: 669), insets: EdgeInsets(top: 0, leading: 0, bottom: 24, trailing: 84),
                                 division: CGRect(x: 463.5, y: 0, width: 24, height: 669))

    func testOneColumn() {
        let deep = Arrangement(phone, route: Route(session: "a", terminal: true))
        XCTAssertEqual(deep.mode, .single)
        XCTAssertEqual(Column.allCases.map { deep.slots[$0]?.place }, [.under, .under, .shown, .aside])
        let shell = Arrangement(phone, route: Route(session: "a", isShell: true))
        XCTAssertEqual(Column.allCases.map { shell.slots[$0]?.place }, [.under, .aside, .shown, .aside])
        let outer = Screenful(size: CGSize(width: 466, height: 678), insets: EdgeInsets(top: 0, leading: 0, bottom: 34, trailing: 84))
        XCTAssertEqual(Arrangement(outer, route: Route()).mode, .single)
        XCTAssertEqual(Arrangement.mode(Screenful(size: CGSize(width: 669, height: 951))), .single)
        XCTAssertEqual(Arrangement.mode(Screenful(size: CGSize(width: 874, height: 402))), .single)
    }

    func testTwoColumnsLeaveTheHingeFree() throws {
        for route in [Route(), Route(session: "a"), Route(session: "a", terminal: true), Route(session: "a", isShell: true)] {
            let arrangement = Arrangement(wide, route: route)
            XCTAssertEqual(arrangement.mode, .pair)
            let shown = arrangement.slots.values.filter { $0.place == .shown }.sorted { $0.frame.minX < $1.frame.minX }
            XCTAssertEqual(shown.count, 2)
            XCTAssertEqual(shown[0].frame.maxX, shown[1].frame.minX)
            XCTAssertLessThanOrEqual(shown[0].frame.maxX - shown[0].insets.trailing, 463.5)
            XCTAssertGreaterThanOrEqual(shown[1].frame.minX + shown[1].insets.leading, 487.5)
            XCTAssertEqual(shown[1].insets.trailing, 84)
        }
        let terminal = Arrangement(wide, route: Route(session: "a", terminal: true))
        XCTAssertEqual(Column.allCases.map { terminal.slots[$0]?.place }, [.under, .shown, .shown, .aside])
        XCTAssertEqual(terminal.slots[.session]?.frame.minX, 0)
        let shell = Arrangement(wide, route: Route(session: "a", isShell: true))
        XCTAssertEqual(shell.slots[.inbox]?.place, .shown)
    }

    func testThreeColumnsOnALargeScreen() {
        let pad = Screenful(size: CGSize(width: 1366, height: 1024))
        XCTAssertEqual(Arrangement(pad, route: Route(session: "a", terminal: true)).slots.values.filter { $0.place == .shown }.count, 3)
        XCTAssertEqual(Arrangement(pad, route: Route(session: "a")).slots.values.filter { $0.place == .shown }.count, 2)
    }

    func testADrawerLeavesTheConversation() throws {
        let open = Arrangement(phone, route: Route(session: "a", terminal: true, share: 0.5))
        XCTAssertEqual(Column.allCases.map { open.slots[$0]?.place }, [.under, .shown, .shown, .aside])
        XCTAssertEqual(open.slots[.terminal]?.frame, CGRect(x: 0, y: 437, width: 402, height: 437))
        XCTAssertEqual(open.slots[.session]?.frame.height, 874)
        XCTAssertEqual(open.slots[.session]?.drawer, 437)
        let closed = Arrangement(phone, route: Route(session: "a", share: 0.5))
        XCTAssertEqual(closed.slots[.terminal]?.place, .below)
        XCTAssertEqual(closed.slots[.session]?.drawer, 0)
        XCTAssertEqual(Arrangement(phone, route: Route(share: 0.5)).slots[.terminal]?.place, .aside, "It leaves with its conversation")
        let page = Arrangement(phone, route: Route(session: "a", terminal: true, page: .terminal, share: 0.5))
        XCTAssertEqual(Column.allCases.map { page.slots[$0]?.place }, [.under, .under, .under, .shown])
        XCTAssertGreaterThanOrEqual(try XCTUnwrap(Arrangement(phone, route: Route(session: "a", terminal: true, share: 0.5), typing: 336).slots[.terminal]).drawer, 336 + 180)
        // A shell has no conversation, a phone on its side no room, and an opened Duo has both beside each other.
        XCTAssertEqual(Arrangement(phone, route: Route(session: "a", isShell: true, share: 0.5)).slots[.terminal]?.frame.height, 874)
        XCTAssertEqual(Arrangement(Screenful(size: CGSize(width: 874, height: 402)), route: Route(session: "a", terminal: true, share: 0.5)).slots[.terminal]?.drawer, 0)
        XCTAssertEqual(Arrangement(wide, route: Route(session: "a", terminal: true, share: 0.5)), Arrangement(wide, route: Route(session: "a", terminal: true)))
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 0, drawer: 437), 445)
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 336, drawer: 437), 445 - 336, "The keyboard lies on it")
    }

    func testWhereADrawerComesToRest() {
        XCTAssertEqual(Drawer.rest(0.55, speed: 0), 0.55)
        XCTAssertEqual(Drawer.rest(0.8, speed: 0), 1)
        XCTAssertEqual(Drawer.rest(0.35, speed: 0), Drawer.low)
        XCTAssertEqual(Drawer.rest(0.2, speed: 0), 0)
        XCTAssertEqual(Drawer.rest(0.5, speed: -2), 1)
        XCTAssertEqual(Drawer.rest(0.5, speed: 2), 0)
        XCTAssertEqual(Drawer.rest(0.9, speed: 2), Drawer.half)
    }

    func testSkyLeavesRoomForText() {
        XCTAssertEqual(SkyMetrics(single: true, size: CGSize(width: 402, height: 874), top: 62, text: 61, keyboard: false, largest: false).height, 189)
        XCTAssertEqual(SkyMetrics(single: true, size: CGSize(width: 466, height: 678), top: 0, text: 61, keyboard: false, largest: false).height, 150)
        XCTAssertEqual(SkyMetrics(single: false, size: CGSize(width: 475, height: 669), top: 0, text: 61, keyboard: false, largest: false).height, 141)
        let large = SkyMetrics(single: true, size: CGSize(width: 402, height: 874), top: 62, text: 150, keyboard: false, largest: false)
        XCTAssertGreaterThan(large.height, large.plain + 50)
        XCTAssertFalse(SkyMetrics(single: true, size: CGSize(width: 402, height: 874), top: 62, text: 190, keyboard: false, largest: true).showsHerd)
        XCTAssertFalse(SkyMetrics(single: false, size: CGSize(width: 475, height: 669), top: 0, text: 61, keyboard: true, largest: false).showsHerd)
    }

    func testBarsStandOnTheKeyboard() {
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 0), 22)
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(0, 0), 10)
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 300), 8)
        // While a finger pulls the keyboard down nothing jumps.
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 10), 12)
    }

    func testRailStandsWhereTheSystemPutsIt() throws {
        // Values that iOS 27.3 reports for the outer and the inner screen.
        let outer = try XCTUnwrap(Rail(side: UIEdgeInsets(top: 174, left: 394, bottom: 34, right: 24), bottom: UIEdgeInsets(top: 606, left: 2, bottom: 24, right: 84),
                                       size: CGSize(width: 466, height: 678)))
        XCTAssertEqual(outer, Rail(trailing: 48, top: 198, first: 48))
        XCTAssertEqual(outer.second - outer.first, 60)
        let inner = try XCTUnwrap(Rail(side: UIEdgeInsets(top: 124, left: 879, bottom: 34, right: 24), bottom: UIEdgeInsets(top: 597, left: 16, bottom: 24, right: 84),
                                       size: CGSize(width: 951, height: 669)))
        XCTAssertEqual(inner.top, 148)
        XCTAssertTrue(outer.fits(84))
        XCTAssertTrue(Rail.measured.fits(84))
        XCTAssertFalse(outer.fits(62), "A normal iPhone in landscape")
        XCTAssertFalse(outer.fits(0))
        XCTAssertNil(Rail(side: .zero, bottom: .zero, size: CGSize(width: 466, height: 678)))
        // The composer has its middle on the line of the lowest circle.
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 0, line: outer.first) + Size.bar / 2, outer.first)
        XCTAssertEqual(ColumnRoot<EmptyView>.lift(34, 300, line: outer.first), 8)
    }

    // MARK: Inbox

    func testInboxGroupsAndSentence() {
        let cards = [card("old", .done, at: 1, last: 50), card("late", .needsYou, at: 9), card("run", .working, at: 4), card("early", .needsYou, at: 2),
                     card("new", .done, at: 3, last: 90), card("shell", .shell, agent: .shell, at: 5)]
        let digest = InboxDigest(cards, unread: ["new"])
        XCTAssertEqual(digest.waiting.map(\.id), ["early", "late"])
        XCTAssertEqual(digest.working.map(\.id), ["run"])
        XCTAssertEqual(digest.recent.map(\.id), ["new", "old", "shell"])
        XCTAssertEqual(digest.title, "2 件事等你")
        XCTAssertEqual(digest.subtitle, "另有 1 个进行中，1 个新结果")
        XCTAssertEqual(InboxDigest([card("a", .working)]).title, "1 个进行中")
        XCTAssertEqual(InboxDigest([card("a", .done)], unread: ["a"]).title, "1 个新结果")
        XCTAssertEqual(InboxDigest([card("a", .done)]).title, "都忙完了")
        XCTAssertEqual(InboxDigest([]).title, "还没有会话")
    }

    func testAnsweredCardKeepsItsPlaceButTheSentenceFollowsTheMac() {
        let shown = card("a", .needsYou, at: 1, prompt: prompt(.approval))
        let digest = InboxDigest([card("a", .working, at: 99), card("b", .needsYou, at: 2)], held: ["a": shown])
        XCTAssertEqual(digest.waiting, [shown, card("b", .needsYou, at: 2)])
        XCTAssertTrue(digest.working.isEmpty)
        XCTAssertEqual(digest.title, "1 件事等你")
        XCTAssertEqual(digest.subtitle, "另有 1 个进行中")
    }

    // MARK: Requests

    func testChoices() {
        let approval = prompt(.approval, [option("yes", .accept, "允许这一次"), option("always", .acceptMore), option("no", .reject)])
        let choices = PromptChoices(approval)
        XCTAssertEqual(choices.accept?.id, "yes")
        XCTAssertEqual(choices.reject?.id, "no")
        XCTAssertEqual(choices.wider.map(\.id), ["always"])
        XCTAssertTrue(choices.picks.isEmpty)
        XCTAssertEqual(choices.accept.map { choices.label($0, in: approval) }, "批准")
        // More permission is never the main button, even when it is the only way to say yes.
        XCTAssertNil(PromptChoices(prompt(.approval, [option("always", .acceptMore), option("no", .reject)])).accept)
        let plan = prompt(.plan, [option("go", .accept, "开始执行")])
        XCTAssertEqual(PromptChoices(plan).label(plan.options[0], in: plan), "开始执行")
        XCTAssertTrue(PromptChoices(prompt(.choice, [option("a", .neutral), option("b", .neutral, hint: "快")])).isPair)
        XCTAssertFalse(PromptChoices(prompt(.choice, [option("a", .neutral, "一个很长很长很长很长的选项"), option("b", .neutral)])).isPair)
        XCTAssertEqual(PromptChoices(prompt(.choice, [option("a", .accept), option("b", .reject)])).picks.count, 2)
    }

    func testComposerRules() {
        func rules(_ card: SessionCard?, _ turn: Turn = .idle, _ draft: String = "", online: Bool = true, marked: Bool = false) -> ComposerRules {
            ComposerRules(card: card, turn: turn, draft: draft, online: online, marked: marked)
        }
        let idle = card("a", .idle), run = card("a", .working)
        XCTAssertNil(rules(idle, .idle, "  \n").send)
        XCTAssertEqual(rules(idle, .idle, "hi").send, .message)
        XCTAssertEqual(rules(idle, .idle, "hi", online: false).send, .message)
        XCTAssertNil(rules(idle, .idle, "ni hao", marked: true).send)
        XCTAssertTrue(rules(run, .working).showsStop)
        XCTAssertEqual(rules(run, .working, "more").send, .message)
        XCTAssertTrue(rules(run, .working, "more").showsStop)
        XCTAssertFalse(rules(run, .working, online: false).showsStop)
        // Only workers are running.
        XCTAssertFalse(rules(run, .idle).showsStop)
        let closed = card("a", .needsYou, prompt: prompt(.approval)), open = card("a", .needsYou, prompt: prompt(.plan, free: true))
        XCTAssertNil(rules(closed, .idle, "hi").send)
        XCTAssertEqual(rules(closed).placeholder, "先处理上面的请求")
        XCTAssertEqual(rules(open, .idle, "hi").send, .answer)
        XCTAssertNil(rules(open, .idle, "hi", online: false).send)
        XCTAssertNil(rules(card("a", .needsYou), .idle, "hi").send)
        XCTAssertNotNil(rules(idle, .idle, "a\tb").issue)
    }

    func testPermissionWordsAreARefusalAndPlanWordsAreFeedback() {
        for agent in [AgentKind.claude, .agy] {
            var p = prompt(.approval, [option("1", .accept), option("2", .reject)], free: true)
            p.assurance = .bound
            let ask = card("a", .needsYou, agent: agent, prompt: p)
            let rules = ComposerRules(card: ask, turn: .idle, draft: "OK", online: true, marked: false)
            XCTAssertEqual(p.writeAction, "拒绝并说明理由")
            XCTAssertEqual(rules.placeholder, p.writeAction)
            XCTAssertEqual(rules.answerLabel, p.writeAction)
            XCTAssertTrue(rules.answerNote?.contains("拒绝") == true)
            XCTAssertEqual(rules.send, .answer)
            XCTAssertEqual(Decisions.choice(p, .text("OK")).delivered, "拒绝和理由已送达")
            p.kind = .plan
            let plan = card("a", .needsYou, agent: agent, prompt: p)
            let feedback = ComposerRules(card: plan, turn: .idle, draft: "OK", online: true, marked: false)
            XCTAssertEqual(feedback.placeholder, "说说怎么改")
            XCTAssertNil(feedback.answerNote)
            XCTAssertEqual(Decisions.choice(p, .text("OK")), .text)
        }
    }

    func testDecisionHeadingAndEditorStopAskingTogether() {
        for choice in [Decisions.Choice.approve, .reject, .rejectWithReason] {
            for (phase, words) in [(Decisions.Phase.sending(choice), "正在送达"), (.delivered(choice), "已送达")] {
                XCTAssertEqual(phase.heading, words)
                for free in [true, false] {
                    let shown = card("a", .needsYou, prompt: prompt(.approval, free: free))
                    let rules = ComposerRules(card: shown, turn: .idle, draft: "OK", online: true, marked: false,
                                              accepts: false, decision: phase.heading)
                    XCTAssertEqual(rules.placeholder, words)
                    XCTAssertNil(rules.send)
                    XCTAssertNil(rules.answerNote)
                }
            }
        }
        XCTAssertNil(Decisions.Phase.open(nil).heading)
        XCTAssertEqual(Decisions.Phase.delivered(.settled).heading, "请求已处理")
    }

    func testOnlyAnOptionalCodexQuestionWorksMeanwhile() {
        var question = prompt(.choice, free: true)
        question.assurance = .bound
        for flag in [nil, false, true] {
            question.optional = flag
            var shown = card("a", .needsYou, agent: .codex, prompt: question)
            shown.turn = .working
            XCTAssertEqual(Words.state(shown), flag == true ? "问你，可稍后答" : "问你")
            XCTAssertEqual(shown.worksMeanwhile, flag == true)
            XCTAssertEqual(ComposerRules(card: shown, turn: .working, draft: "OK", online: true, marked: false).showsStop, flag == true)
        }
    }

    // MARK: Conversation

    private func item(_ id: String, _ kind: FeedItem.Kind, tool: FeedItem.Tool? = nil, event: FeedItem.WorkerEvent.Event? = nil, nonce: String? = nil) -> FeedItem {
        FeedItem(id: id, kind: kind, text: "t", label: "l", tool: tool, nonce: nonce, worker: event.map { .init(id: id, name: id, event: $0) })
    }

    func testFeedRowsMergeAndKeepTheirIdentity() {
        let tools = [item("1", .tool, tool: .read), item("2", .tool, tool: .read), item("3", .tool, tool: .run)]
        let rows = FeedRow.build([item("0", .user)] + tools + [item("4", .edit), item("5", .worker, event: .started), item("6", .worker, event: .started),
                                                              item("7", .worker, event: .finished), item("8", .assistant)])
        XCTAssertEqual(rows.map(\.id), ["0", "group-1", "4", "group-5", "7", "8"])
        XCTAssertEqual(FeedRow.build([item("0", .user), tools[0]]).last?.id, "group-1")
        XCTAssertEqual(FeedRow.summary(tools), "看了 2 个文件，运行了 1 条命令")
        XCTAssertEqual(FeedRow.summary([tools[0]]), "l")
        // The local message and its echo are the same row.
        var local = item("local-n1", .user, nonce: "n1")
        local.delivery = .sending
        XCTAssertEqual(FeedRow.build([local]).map(\.id), FeedRow.build([item("mac", .user, nonce: "n1")]).map(\.id))
    }

    func testDiffRows() {
        let diff = DiffRows("--- a/x.swift\n+++ b/x.swift\n@@ -12,3 +12,4 @@\n let a = 1\n-let b = 2\n+let b = 3\n+\tlet c = 4\n let d = 5\n@@ -40 +41 @@\n-x\n+中文\n")
        XCTAssertEqual(diff.added, 3)
        XCTAssertEqual(diff.deleted, 2)
        XCTAssertEqual(diff.rows.map(\.kind), [.context, .deleted, .added, .added, .context, .skip, .deleted, .added])
        XCTAssertEqual(diff.rows.map(\.number), [12, 13, 13, 14, 15, nil, 40, 41])
        XCTAssertEqual(diff.rows[3].text, "    let c = 4")
        XCTAssertEqual(Set(diff.rows.map(\.id)).count, diff.rows.count)
        XCTAssertTrue(DiffRows("").rows.isEmpty)
    }

    func testMarkdownPagesKeepBlocks() {
        let text = "# 标题\n\n有 `code`。\n\n- 一\n- 二"
        XCTAssertEqual(MarkdownPages.blocks(text).map(\.id), Markdown.parse(text).map(\.id))
    }

    // MARK: Words

    func testWords() {
        XCTAssertEqual(Words.elapsed(from: 0, to: 59_000), "不到 1 分钟")
        XCTAssertEqual(Words.elapsed(from: 0, to: 18 * 60_000), "18 分钟")
        XCTAssertEqual(Words.elapsed(from: 0, to: 125 * 60_000), "2 小时")
        XCTAssertEqual(Words.elapsed(from: 0, to: 49 * 3_600_000), "2 天")
        XCTAssertEqual(Words.elapsed(from: 10, to: 0), "不到 1 分钟")
        XCTAssertEqual(Words.crew(CrewCounts(running: 5, waiting: 1, done: 0, failed: 0)), "5 个 worker 在跑，1 个在等主会话")
        XCTAssertEqual(Words.crew(CrewCounts(running: 0, waiting: 2, done: 0, failed: 0)), "2 个 worker 在等主会话")
        XCTAssertEqual(Words.place(card("a", .idle, agent: .codex)), "Codex 在 atlas")
        XCTAssertEqual(Words.state(card("a", .needsYou, prompt: prompt(.choice))), "问你")
        XCTAssertEqual(Words.state(card("a", .needsYou, prompt: prompt(.approval))), "等你确认")
        XCTAssertEqual(Words.command("git push --force").replacingOccurrences(of: "\u{2060}", with: ""), "git push --force")
        let noon = Date(timeIntervalSince1970: 1_790_000_000)
        XCTAssertEqual(Words.stamp(noon.addingTimeInterval(-26 * 3600).linkMilliseconds, now: noon), "昨天")
    }

    func testLinkNotice() {
        XCTAssertNil(LinkNotice(link: online, inboxAt: nil))
        XCTAssertEqual(LinkNotice(link: .connecting, inboxAt: nil), .updating)
        XCTAssertEqual(LinkNotice(link: .waiting(since: .now), inboxAt: nil)?.text, "正在连接 Mac，请确认它没有睡眠")
        XCTAssertTrue(LinkNotice(link: .waiting(since: .now), inboxAt: .now)?.text.hasPrefix("正在重新连接，内容截至") == true)
        XCTAssertEqual(LinkNotice(link: .refused("no"), inboxAt: nil), .refused("no"))
        // Herdr is silent although the phone reaches the Mac.
        let silent = LinkNotice(link: .waiting(since: .now), inboxAt: .now, reason: "Mac 上的 Herdr 没有回应，正在重试")
        XCTAssertTrue(silent?.text.hasPrefix("Mac 上的 Herdr 没有回应") == true)
        XCTAssertTrue(silent?.isPassing == true)
        XCTAssertEqual(LinkNotice(link: .refused("no"), inboxAt: nil)?.isPassing, false)
    }

    func testUsageRows() {
        func one(_ label: String, _ active: Bool, _ kind: String?) -> Usage { Usage(label: label, active: active, week: 50, stale: false, kind: kind) }
        XCTAssertEqual(UsageLevel.rows([one("账号 1", true, "codex")]).map(\.name), ["Codex"], "One account needs no number")
        let rows = UsageLevel.rows([one("账号 1", false, "codex"), one("账号 2", true, "codex"), one("Antigravity · Gemini", true, "agy")])
        XCTAssertEqual(rows.map(\.name), ["Codex · 账号 2", "Codex · 账号 1", "Antigravity · Gemini"])
        XCTAssertEqual(rows.map(\.note), ["正在用", "备用", nil])
        XCTAssertEqual(UsageLevel.rows([one("账号 1", true, nil)]).map(\.name), ["账号 1"], "As an older Mac says it")
    }

    func testWhenALimitStartsAnew() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Asia/Shanghai")!
        // Tuesday, 29 December 2026, 12:00.
        let now = calendar.date(from: DateComponents(year: 2026, month: 12, day: 29, hour: 12))!
        func back(_ day: Int, _ hour: Int, month: Int = 12, year: Int = 2026, left: Double? = 40) -> String? {
            let date = calendar.date(from: DateComponents(year: year, month: month, day: day, hour: hour, minute: 5))!
            return UsageLevel.back(Int64(date.timeIntervalSince1970 * 1000), left: left, now: now, calendar: calendar)
        }
        XCTAssertEqual(back(29, 16), "今天 16:05 恢复")
        XCTAssertEqual(back(30, 0), "明天 0:05 恢复")
        XCTAssertEqual(back(3, 10, month: 1, year: 2027), "周日 10:05 恢复")
        XCTAssertEqual(back(20, 10, month: 1, year: 2027), "1月20日 恢复")
        XCTAssertNil(back(29, 11), "That is over, the value is old")
        XCTAssertNil(back(30, 10, left: 100), "Nothing is used")
        XCTAssertNil(back(30, 10, left: nil))
        XCTAssertNil(UsageLevel.back(nil, left: 40))
        XCTAssertEqual(UsageLevel.age([Usage(label: "a", active: true, stale: false, at: 1_000_000)], now: 1_030_000), "刚刚更新")
        XCTAssertEqual(UsageLevel.age([Usage(label: "a", active: true, stale: false, at: 0), Usage(label: "b", active: false, stale: true, at: -9_000_000)], now: 180_000), "3 分钟前更新")
        XCTAssertNil(UsageLevel.age([Usage(label: "a", active: true, stale: false)], now: 0))
        XCTAssertTrue(UsageLevel.needsReading([Usage(label: "a", active: true, stale: false)], now: 0))
    }

    func testUsageShowsOnlyWhatIsTight() {
        let usage = [Usage(label: "a", active: true, week: 72, fiveHour: 11.6, stale: false), Usage(label: "b", active: false, week: 3, stale: false)]
        XCTAssertEqual(UsageLevel.low(usage), 12)
        XCTAssertNil(UsageLevel.low([Usage(label: "a", active: true, week: 40, stale: false)]))
        XCTAssertNil(UsageLevel.percent(.nan))
    }

    func testJoystick() {
        XCTAssertNil(JoystickRule.direction(CGSize(width: 6, height: 6)))
        XCTAssertEqual(JoystickRule.direction(CGSize(width: 20, height: -4)), .right)
        XCTAssertEqual(JoystickRule.direction(CGSize(width: 3, height: -30)), .up)
        XCTAssertEqual(JoystickRule.interval(CGSize(width: 12, height: 0)), .milliseconds(300))
        XCTAssertEqual(JoystickRule.interval(CGSize(width: 30, height: 0)), .milliseconds(130))
        XCTAssertEqual(JoystickRule.interval(CGSize(width: 60, height: 0)), .milliseconds(55))
    }

    func testFoldersAreUniqueAndEndWithTheDefault() {
        let folders = Launches.folders([card("a", .idle, last: 1), card("b", .idle, last: 3, folder: "lumen"), card("c", .idle, last: 2)])
        XCTAssertEqual(folders.map(\.name), ["lumen", "atlas", "默认目录"])
        XCTAssertEqual(folders.map(\.like), ["b", "c", nil])
    }

    @MainActor func testSameFolderNameKeepsTheDistinguishingEnd() {
        let prefix = String(repeating: "项目", count: 24)
        let sessions = [card("a", .idle, folder: "api"), card("b", .idle, folder: "api")]
        let choices = Launches.unclear(Launches.Folder(sessions[0]), sessions)
        XCTAssertEqual(choices.count, 2)
        for session in choices {
            let caption = NewTaskPanel.beside(prefix + session.id)
            XCTAssertEqual(caption, "同目录 · " + prefix + session.id)
            XCTAssertEqual(NewTaskPanel.caption(Launches.Folder(session), mac: prefix + "Mac", detail: caption), prefix + "Mac · api")
        }
    }

    #if DEBUG
    func testLaunchOptions() {
        let options = LaunchOptions(["app", "--demo", "--latency", "600", "--screen", "crew", "--appearance", "light"])
        XCTAssertTrue(options.demo)
        XCTAssertEqual(options.latency, 600)
        XCTAssertEqual(options.target, "term_crew")
        XCTAssertEqual(options.appearance, .light)
        XCTAssertEqual(LaunchOptions(["--screen", "session", "--session", "x"]).target, "x")
        XCTAssertNil(LaunchOptions(["app"]).target)
    }
    #endif

    // MARK: Router and decisions on the demo

    @MainActor private func demo(latency: Int = 40) async throws -> AppModel {
        let app = AppModel(options: LaunchOptions(["--demo", "--latency", "\(latency)"]))
        for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertFalse(app.store.sessions.isEmpty)
        return app
    }

    @MainActor func testRouterOpensAndLeaves() async throws {
        let app = try await demo()
        app.router.open("term_done")
        XCTAssertEqual(app.router.route.stack, [.inbox, .session])
        app.router.openTerminal()
        XCTAssertEqual(app.router.route.stack, [.inbox, .session, .terminal])
        app.router.back()
        app.router.back()
        XCTAssertEqual(app.router.route.stack, [.inbox])
        XCTAssertNil(app.store.focus)
        app.router.open("term_shell")
        XCTAssertEqual(app.router.route.stack, [.inbox, .terminal])
        app.router.back()
        XCTAssertNil(app.router.route.session)
    }

    @MainActor func testTheHeightOfTheTerminalStaysWithItsSession() async throws {
        let app = try await demo()
        app.router.open("term_done", terminal: true)
        XCTAssertEqual(app.router.route.share, Drawer.half)
        app.router.pull(to: 1)
        app.router.back(whole: true)
        XCTAssertNil(app.router.route.session)
        app.router.open("term_work", terminal: true)
        XCTAssertEqual(app.router.route.share, Drawer.half)
        app.router.open("term_done", terminal: true)
        XCTAssertEqual(app.router.route.share, 1)
        XCTAssertEqual(app.router.returnPoint.share, 1)
        app.router.reset()
        app.router.restore(ReturnPoint(session: "term_done", terminal: true, at: Date(), share: 0.4))
        XCTAssertEqual(app.router.route.share, 0.4)
    }

    @MainActor func testUnfoldingFillsTheSecondColumnAndFoldingTakesItBack() async throws {
        let app = try await demo()
        app.router.adapt(to: .pair)
        XCTAssertEqual(app.router.route.session, "term_p1")
        XCTAssertNil(app.store.focus, "A choice of the app is not remembered")
        app.router.adapt(to: .single)
        XCTAssertNil(app.router.route.session)
        app.router.adapt(to: .pair)
        app.router.open("term_done")
        app.router.adapt(to: .single)
        XCTAssertEqual(app.router.route.session, "term_done")
    }

    @MainActor func testDecisionChangesAtOnceAndHoldsTheCard() async throws {
        let app = try await demo(latency: 150)
        let card = try XCTUnwrap(app.store.sessions.first { $0.id == "term_p1" })
        app.decisions.answer(try XCTUnwrap(card.prompt), on: card, with: .option("yes"))
        XCTAssertEqual(app.decisions.phase(card.id), .sending(.approve))
        XCTAssertEqual(InboxDigest(app.store.sessions, held: app.decisions.held).title, "4 件事等你", "The sentence waits for the Mac")
        for _ in 0..<60 where app.decisions.phase(card.id) == .sending(.approve) { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(app.decisions.phase(card.id), .delivered(.approve))
        XCTAssertEqual(app.store.sessions.first { $0.id == card.id }?.state, .working)
        XCTAssertNotNil(app.decisions.held[card.id])
        try await Task.sleep(for: .milliseconds(1300))
        XCTAssertNil(app.decisions.held[card.id])
    }

    @MainActor func testRefusedAnswerSaysWhyAndKeepsTheWords() async throws {
        let app = try await demo()
        let card = try XCTUnwrap(app.store.sessions.first { $0.id == "term_p4" })
        app.decisions.answer(try XCTUnwrap(card.prompt), on: card, with: .text("名字"))
        for _ in 0..<60 where app.decisions.phase(card.id) == .sending(.text) { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertEqual(app.decisions.phase(card.id), .open(Decisions.changed))
        XCTAssertEqual(app.store.conversation(card.id).draft, "名字")
    }
}

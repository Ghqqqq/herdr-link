import XCTest
@testable import HerdrLink

/// Old conversations and the start with one touch: the rules and what goes to the Mac.
@MainActor final class HistoryTests: XCTestCase {
    private func turn(_ milliseconds: Int = 30) async { try? await Task.sleep(for: .milliseconds(milliseconds)) }

    private func chat(_ n: Int, _ title: String? = nil, _ agent: AgentKind = .claude, ref: String? = nil) -> PastChat {
        PastChat(ref: ref ?? "h_\(n)", agent: agent, title: title ?? "Old \(n)", at: Int64(1_000_000 - n), folder: "atlas", path: "~/work/atlas", last: "Done \(n)")
    }

    private func rig() throws -> (Rig, AppModel) {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["history"]))
        return (rig, AppModel(store: store))
    }

    private func answer(_ rig: Rig, _ chats: [PastChat], after: String? = nil) async {
        rig.current.emit(HostMessage(type: "history", chats: chats, after: after, nonce: rig.current.sent("history.list").last?.nonce))
        await turn()
    }

    func testThePageOfTheMac() throws {
        let page = try XCTUnwrap(HostMessage.decode("""
        {"type":"history","nonce":"n-1234567","items":[{"ref":"h_a","agent":"codex","title":"Tidy","at":1790000000000,"folder":"atlas","path":"~/atlas","turns":3,"last":"ok","open":null},
        {"ref":"h_b","agent":"new-one","title":"?","at":1,"folder":"x"},{"broken":true},{"ref":"h_c","agent":"agy","title":"Gone","at":1,"folder":"x","gone":true,"open":"term_x"}],"after":"c2"}
        """))
        XCTAssertEqual(page.nonce, "n-1234567")
        XCTAssertEqual(page.after, "c2")
        XCTAssertEqual(page.chats?.map(\.ref), ["h_a", "h_c"])
        XCTAssertEqual(page.chats?.last?.gone, true)
        XCTAssertEqual(page.chats?.last?.open, "term_x")
        XCTAssertEqual(HostMessage.decode(#"{"type":"history","nonce":"n-1234567","items":[],"after":null}"#)?.chats, [])
    }

    func testWordsOfASearch() {
        let one = PastChat(ref: "h", agent: .codex, title: "Sort the invoices", at: 0, folder: "ledger", path: "~/work/ledger", last: "All 40 are sorted.")
        XCTAssertTrue(one.matches("", nil))
        XCTAssertTrue(one.matches(" LEDGER  sorted ", .codex))
        XCTAssertFalse(one.matches("ledger harbor", nil))
        XCTAssertFalse(one.matches("ledger", .claude))
    }

    func testHowLongAgo() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "Asia/Shanghai"))
        let now = try XCTUnwrap(calendar.date(from: DateComponents(year: 2026, month: 12, day: 27, hour: 15)))
        func ago(_ hours: Double) -> String { Words.ago(now.addingTimeInterval(-hours * 3600).linkMilliseconds, now: now, calendar: calendar) }
        XCTAssertEqual([0, 0.5, 3, 20, 24 * 3, 24 * 20, 24 * 400].map(ago), ["刚刚", "30 分钟前", "3 小时前", "昨天", "3 天前", "12月7日", "2025年11月22日"])
    }

    func testEveryRefusalHasAWayOn() {
        let one = chat(1)
        XCTAssertEqual(History.Refusal(one, code: "folder_gone", reason: "x").way, .new)
        XCTAssertEqual(History.Refusal(one, code: "gone", reason: "x").way, .new)
        XCTAssertEqual(History.Refusal(one, code: "busy", reason: "忙").reason, "忙")
        XCTAssertEqual(History.Refusal(one, code: "busy", reason: "忙").way, .again)
        XCTAssertEqual(History.Refusal(one, code: nil, reason: nil).way, .sessions, "Nobody knows whether it has started")
    }

    func testOnlyWithTheFeature() throws {
        let (rig, app) = try rig()
        XCTAssertTrue(app.store.hasHistory)
        rig.current.emit(HostMessage(type: "welcome", features: ["feed"]))
        XCTAssertFalse(app.store.hasHistory)
    }

    func testTheKeptPageStaysUntilTheNewOneIsAsLong() async throws {
        let (rig, app) = try rig()
        app.store.front.keepHistory((0..<10).map { chat($0) })
        app.history.show(in: .inbox)
        XCTAssertEqual(app.history.chats.count, 10, "There at once")
        await turn()
        // The Mac has just begun to look.
        await answer(rig, [chat(100)], after: "c1")
        XCTAssertEqual(app.history.chats.count, 10)
        await answer(rig, [], after: "c2")
        XCTAssertEqual(rig.current.sent("history.list").map(\.after), [nil, "c1", "c2"])
        await answer(rig, (101..<112).map { chat($0) })
        XCTAssertEqual(app.history.chats.map(\.ref), (100..<112).map { "h_\($0)" })
        XCTAssertEqual(app.history.phase, .ready)
        XCTAssertEqual(app.store.keptHistory, app.history.chats)
        rig.clock.advance(300)
        XCTAssertEqual(rig.disk.snapshot?.history?.count, 12)
    }

    func testSearchAnswersAtOnceAndGoesBack() async throws {
        let (rig, app) = try rig()
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, [chat(1, "Harbor"), chat(2, "Invoices", .codex)])
        app.history.query = "har"
        XCTAssertEqual(app.history.chats.map(\.title), ["Harbor"])
        app.history.query = "harb"
        await turn(260)
        XCTAssertEqual(rig.current.sent("history.list").map(\.query), ["", "harb"], "Not for every letter")
        await answer(rig, [chat(1, "Harbor"), chat(7, "Old harbor")])
        XCTAssertEqual(app.history.chats.count, 2)
        app.history.query = ""
        XCTAssertEqual(app.history.chats.map(\.title), ["Harbor", "Invoices"])
        XCTAssertEqual(app.store.keptHistory.count, 2, "Only the first page of all is kept")
        app.history.agent = .codex
        XCTAssertEqual(app.history.chats.map(\.title), ["Invoices"])
    }

    func testTheNextPageAndALostPlace() async throws {
        let (rig, app) = try rig()
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, (0..<40).map { chat($0) }, after: "p2")
        app.history.reached(chat(3))
        await turn()
        XCTAssertEqual(rig.current.sent("history.list").count, 1)
        app.history.reached(chat(35))
        await turn()
        XCTAssertEqual(rig.current.sent("history.list").last?.after, "p2")
        // One of them twice, because it went on meanwhile.
        await answer(rig, [chat(39), chat(40)], after: "p3")
        await answer(rig, [chat(41)])
        XCTAssertEqual(app.history.chats.count, 42)
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, (0..<40).map { chat($0) }, after: "p2")
        app.history.more()
        await turn()
        rig.current.emit(HostMessage(type: "error", nonce: rig.current.sent("history.list").last?.nonce, code: "gone"))
        await turn()
        XCTAssertNil(rig.current.sent("history.list").last?.after, "From the beginning")
    }

    func testOldOneStartsOnceAndIsShown() async throws {
        let (rig, app) = try rig()
        app.launches.access = .ask
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, [chat(1, "Harbor", .codex)])
        app.history.open(app.history.chats[0], app: app)
        app.history.open(app.history.chats[0], app: app)
        await turn()
        let order = try XCTUnwrap(rig.current.sent("launch").first)
        XCTAssertEqual(rig.current.sent("launch").count, 1)
        XCTAssertEqual([order.resume, order.kind?.rawValue, order.access?.rawValue], ["h_1", "codex", "ask"])
        XCTAssertNil(order.ref)
        XCTAssertNil(order.path)
        XCTAssertNil(order.title, "The Mac knows its name")
        XCTAssertEqual(app.launches.running.first?.title, "Harbor")
        rig.current.emit(HostMessage(type: "result", id: "term_old", nonce: order.nonce, status: "delivered", code: "open"))
        await turn()
        XCTAssertEqual(app.router.route.session, "term_old")
        XCTAssertNil(app.history.column)
        XCTAssertNil(app.router.wantsKeyboard)
        XCTAssertTrue(app.launches.running.isEmpty)
    }

    func testTheMacHasNewNames() async throws {
        let (rig, app) = try rig()
        app.store.front.keepHistory([chat(1, "Harbor", ref: "h_old")])
        app.history.show(in: .inbox)
        await turn()
        app.history.open(app.history.chats[0], app: app)
        await turn()
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch")[0].nonce, status: "rejected", code: "gone"))
        await turn()
        await answer(rig, [chat(1, "Harbor", ref: "h_new")])
        XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["h_old", "h_new"])
        XCTAssertTrue(app.launches.problems.isEmpty)
        // Still unknown: nothing goes round in circles.
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch")[1].nonce, status: "rejected", code: "gone"))
        await turn()
        await answer(rig, [chat(1, "Harbor", ref: "h_new")])
        XCTAssertEqual(rig.current.sent("launch").count, 2)
        XCTAssertEqual(app.history.refusal?.way, .new)
        XCTAssertNil(app.history.opening)
    }

    /// Who has closed the list finds it in the inbox, with its name.
    func testARefusalWithoutTheList() async throws {
        let (rig, app) = try rig()
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, [chat(1, "Harbor")])
        app.history.open(app.history.chats[0], app: app)
        await turn()
        app.history.close()
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch")[0].nonce, status: "rejected", code: "folder_gone", message: "没有这个目录"))
        await turn()
        XCTAssertNil(app.history.refusal)
        XCTAssertEqual(app.launches.problems.first?.title, "Harbor")
        XCTAssertEqual(app.launches.problems.first?.reason, "没有这个目录")
    }

    func testNothingStaysForTheNextMac() async throws {
        let (rig, app) = try rig()
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, [chat(1, "Harbor")])
        app.forget()
        XCTAssertTrue(app.history.chats.isEmpty)
        XCTAssertTrue(app.store.keptHistory.isEmpty)
        XCTAssertFalse(app.store.hasHistory)
    }

    // MARK: One touch

    func testWhatHoldingStarts() throws {
        let (rig, app) = try rig()
        app.launches.agent = .agy
        app.launches.agent = .shell
        XCTAssertEqual(app.launches.quick?.kind, .agy, "The last assistant, not the last terminal")
        XCTAssertEqual(app.launches.quick?.folder.like, "term_a")
        app.launches.draft = "not yet"
        let plan = try XCTUnwrap(app.launches.quick)
        XCTAssertNil(app.launches.start(plan.kind, in: plan.folder, usesDraft: false, app: app))
        XCTAssertNil(rig.current.sent("launch").first?.text)
        XCTAssertEqual(rig.current.sent("launch").first?.ref, "term_a")
        XCTAssertEqual(app.launches.draft, "not yet", "What was written stays")
        rig.current.closed?(nil)
        XCTAssertNil(app.launches.quick, "Not while the Mac is away")
    }

    func testATapIsNoHold() async {
        let quick = QuickStart(), plan = QuickStart.Plan(kind: .claude, folder: .home, access: .full)
        quick.touch(true) { plan }
        await turn(100)
        quick.touch(false) { plan }
        XCTAssertNil(quick.take())
        await turn(400)
        XCTAssertNil(quick.plan)
        quick.touch(true) { plan }
        await turn(450)
        XCTAssertEqual(quick.plan, plan)
        // Slid off.
        quick.touch(false) { plan }
        await turn(120)
        XCTAssertNil(quick.take())
        quick.touch(true) { plan }
        await turn(450)
        // Lifted on the key.
        quick.touch(false) { plan }
        XCTAssertEqual(quick.take(), plan)
        XCTAssertNil(quick.plan)
    }
}

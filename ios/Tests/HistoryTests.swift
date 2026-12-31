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

    func testLastWeekAcrossMidnightAndClockChanges() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "America/New_York"))
        calendar.firstWeekday = 1
        for (month, day, hours) in [(3, 9, 167), (11, 2, 169)] {
            let monday = try XCTUnwrap(calendar.date(from: DateComponents(year: 2026, month: month, day: day)))
            let range = try XCTUnwrap(History.lastWeek(now: monday, calendar: calendar))
            XCTAssertEqual(range.upperBound, monday.linkMilliseconds)
            XCTAssertEqual(range.upperBound - range.lowerBound, Int64(hours) * 3_600_000)
            XCTAssertEqual(History.lastWeek(now: monday.addingTimeInterval(-0.001), calendar: calendar)?.upperBound, range.lowerBound)
        }
    }

    func testWeekUsesTheSameBoundsOnEveryPage() async throws {
        for modern in [true, false] {
            let (rig, app) = try rig()
            if modern { rig.current.emit(HostMessage(type: "welcome", features: ["history", "history.recall"])) }
            app.history.show(in: .inbox)
            await turn()
            await answer(rig, [chat(0), chat(1), chat(2), chat(3)])
            app.history.week = 999_998..<1_000_000
            XCTAssertEqual(app.history.chats.map(\.ref), ["h_1", "h_2"])
            await turn(260)
            await answer(rig, [chat(0), chat(1)], after: "again")
            XCTAssertEqual(app.history.chats.count, 2)
            await answer(rig, [chat(2), chat(3)], after: "older")
            XCTAssertEqual(app.history.chats.map(\.ref), ["h_1", "h_2"])
            XCTAssertEqual(app.history.phase, .ready)
            XCTAssertEqual(rig.current.sent("history.list").suffix(2).map(\.before), modern ? ["1000000", "1000000"] : [nil, nil])
            app.history.week = nil
            XCTAssertEqual(app.history.chats.count, 4)
        }
    }

    func testOpeningExcerptAndEqualFolders() throws {
        let page = try XCTUnwrap(HostMessage.decode("""
        {"type":"history","items":[{"ref":"a","agent":"codex","title":"Same","at":2,"folder":"api","path":"~/East/api","last":"Later","match":{"field":"first","text":"Opening"}},
        {"ref":"b","agent":"codex","title":"Same","at":1,"folder":"api","path":"~/West/api","last":"Later"}]}
        """))
        let rows = try XCTUnwrap(page.chats)
        XCTAssertEqual(rows.map(\.place), ["East/api", "West/api"])
        XCTAssertEqual(rows.map(\.preview), ["开头 · Opening", "Later"])
        XCTAssertEqual(rows.first?.last, "Later")
    }

    func testLostCursorKeepsLongListUntilCaughtUp() async throws {
        let (rig, app) = try rig()
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, (0..<40).map { chat($0) }, after: "p2")
        app.history.more()
        await turn()
        await answer(rig, (40..<80).map { chat($0) }, after: "p3")
        app.history.more()
        await turn()
        rig.current.emit(HostMessage(type: "error", nonce: rig.current.sent("history.list").last?.nonce, code: "gone"))
        await turn()
        await answer(rig, (0..<40).map { chat($0) }, after: "fresh")
        XCTAssertEqual(app.history.chats.count, 80)
        XCTAssertEqual(rig.current.sent("history.list").last?.after, "fresh")
        await answer(rig, [chat(40)])
        XCTAssertEqual(app.history.chats.count, 41)
    }

    func testEveryRefusalHasAWayOn() {
        let one = chat(1)
        XCTAssertEqual(History.Refusal(one, code: "folder_gone", reason: "x").way, .new)
        XCTAssertEqual(History.Refusal(one, code: "gone", reason: "x").way, .list, "Another number, not another conversation")
        for code in ["denied", "waiting"] {
            XCTAssertEqual(History.Refusal(one, code: code, reason: "x").way, .again)
            XCTAssertTrue(History.Refusal(one, code: code, reason: "x").reason.contains("允许"), code)
        }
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

    func testRenameKeepsTheRecipientShownWhenEditingBegan() throws {
        let (rig, app) = try rig()
        var shown = rig.card()
        shown.agent = .claude
        shown.key = "first"
        rig.current.inbox([shown])
        let recipient = DraftRecipient(shown)
        app.actions.rename(shown.id, to: "Window", from: .inbox, recipient: recipient)
        let legacy = try XCTUnwrap(rig.current.sent("rename").last)
        XCTAssertNil(legacy.agent)
        XCTAssertNil(legacy.key)

        rig.current.emit(HostMessage(type: "welcome", features: ["history", "history.recall"]))
        var other = shown
        other.key = "second"
        other.title = "Other"
        rig.current.inbox([other])
        app.actions.rename(shown.id, to: "Orchard", from: .inbox, recipient: recipient)
        let request = try XCTUnwrap(rig.current.sent("rename").last)
        XCTAssertEqual(request.title, "Orchard")
        XCTAssertEqual(request.agent, .claude)
        XCTAssertEqual(request.key, "first")
        XCTAssertEqual(app.actions.title(other), "Other")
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

    func testWorkerRestartWithTwoSameTitleAndFolderDoesNotResumeFirstMatch() async throws {
        let (rig, app) = try rig()
        let old = chat(1, "Harbor", ref: "old")
        app.store.front.keepHistory([old])
        app.history.show(in: .inbox)
        await turn()
        app.history.open(old, app: app)
        await turn()
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch").first?.nonce, status: "rejected", code: "gone"))
        await turn()
        await answer(rig, [chat(2, "Harbor", ref: "other"), chat(1, "Harbor", ref: "chosen")])
        XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["old", "chosen"])
    }

    /// Longer lists come in pages. The same conversation on the first one is enough.
    func testRenewalInALongHistory() async throws {
        let (rig, app) = try rig()
        let old = chat(1, "Harbor", ref: "old")
        app.history.show(in: .inbox)
        await turn()
        await answer(rig, [old])
        app.history.open(old, app: app)
        await turn()
        rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch").first?.nonce, status: "rejected", code: "gone"))
        await turn()
        await answer(rig, [chat(1, "Harbor", ref: "new")] + (10...48).map { chat($0) }, after: "page")
        XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["old", "new"])
    }

    func testRenewalWithAmbiguousHistoryRequiresAnotherChoice() async throws {
        for kind in ["ambiguous", "renamed", "changed", "no preview"] {
            let (rig, app) = try rig()
            var old = chat(1, "Harbor", ref: "old")
            if kind == "no preview" { old.last = nil }
            app.history.show(in: .inbox)
            await turn()
            await answer(rig, [old])
            app.history.open(old, app: app)
            await turn()
            rig.current.emit(HostMessage(type: "result", nonce: rig.current.sent("launch").first?.nonce, status: "rejected", code: "gone"))
            await turn()
            var next = old
            next.ref = "new"
            if kind == "renamed" { next.title = "Elsewhere" }
            if kind == "changed" { next.last = "changed" }
            var rows = [next]
            if kind == "ambiguous" { rows.append(chat(1, "Harbor", ref: "other")) }
            await answer(rig, rows)
            XCTAssertNil(app.history.opening, kind)
            XCTAssertEqual(rig.current.sent("launch").map(\.resume), ["old"], kind)
        }
    }

    func testKeptOpenPaneCannotOpenAReplacementByID() async throws {
        let (rig, app) = try rig()
        var old = chat(1, "Harbor", .codex)
        old.open = rig.id
        app.store.front.keepHistory([old])
        app.history.show(in: .inbox)
        await turn()
        app.history.open(old, app: app)
        await turn()
        XCTAssertNotEqual(app.router.route.session, rig.id)
        XCTAssertNotNil(app.history.column)
    }

    func testFreshOpenPaneShortcutBelongsToTheCurrentKey() async throws {
        for changed in [false, true] {
            let (rig, app) = try rig()
            var chat = chat(1, "Harbor", .codex)
            chat.open = rig.id
            app.history.show(in: .inbox)
            await turn()
            await answer(rig, [chat])
            if changed {
                var card = rig.card()
                card.key = "new"
                rig.current.inbox([card])
            }
            app.history.open(chat, app: app)
            await turn()
            XCTAssertEqual(app.router.route.session == rig.id, !changed)
            XCTAssertEqual(rig.current.sent("launch").count, changed ? 1 : 0)
        }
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
        XCTAssertEqual(app.history.refusal?.way, .list)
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

    /// “/resume” alone asks for our own list. With a name, with files or on an older Mac it goes to the assistant.
    @MainActor func testResumeIsAskedOfThePhone() throws {
        for text in ["/resume", " /Resume\n", "／resume"] { XCTAssertTrue(History.isAsked(text), text) }
        for text in ["/resume abc", "resume", "/resumes", "please /resume", ""] { XCTAssertFalse(History.isAsked(text), text) }
        let rig = Rig(), app = AppModel(store: try rig.online())
        var card = rig.card()
        card.agent = .agy
        XCTAssertFalse(app.history.opens(for: "/resume", from: card, in: .session), "This Mac has no list")
        rig.current.emit(HostMessage(type: "welcome", features: ["history"]))
        rig.current.inbox([card])
        XCTAssertFalse(app.history.opens(for: "/resume abc", from: card, in: .session))
        XCTAssertTrue(app.history.opens(for: "/resume", from: card, in: .session))
        XCTAssertEqual(app.history.column, .session)
        XCTAssertEqual(app.history.agent, .agy)
        card.agent = .shell
        XCTAssertFalse(app.history.opens(for: "/resume", from: card, in: .session))
    }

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

    /// Without looking, somebody means the folder of the last time. When it is not there any more the
    /// panel asks, instead of something starting elsewhere.
    func testHoldingNeverStartsInAnotherFolder() throws {
        let before = UserDefaults.standard.data(forKey: Launches.placeKey), kind = UserDefaults.standard.string(forKey: "lastAssistant")
        let agent = UserDefaults.standard.string(forKey: "lastAgent")
        defer {
            UserDefaults.standard.set(before, forKey: Launches.placeKey)
            UserDefaults.standard.set(kind, forKey: "lastAssistant")
            UserDefaults.standard.set(agent, forKey: "lastAgent")
        }
        UserDefaults.standard.removeObject(forKey: Launches.placeKey)
        UserDefaults.standard.removeObject(forKey: "lastAssistant")
        UserDefaults.standard.removeObject(forKey: "lastAgent")
        let (rig, app) = try rig()
        func at(_ path: String, _ id: String, last: Int64 = 1) -> SessionCard {
            var card = rig.card(id)
            (card.folder, card.path, card.lastAt) = (String(path.split(separator: "/").last!), path, last)
            return card
        }
        let shop = at("~/shop/api", "s"), blog = at("~/blog/api", "b", last: 9), web = at("~/web", "w", last: 5)
        rig.current.inbox([shop, blog, web])
        XCTAssertEqual(app.launches.quick?.folder.like, "b", "Nothing has ever started: the latest one")
        XCTAssertEqual(app.launches.quick?.kind, .claude)
        XCTAssertNil(app.launches.start(.claude, in: Launches.Folder(shop), app: app))
        let plan = try XCTUnwrap(app.launches.quick)
        XCTAssertEqual(plan.folder.like, "s")
        XCTAssertTrue(plan.words.hasPrefix("Claude Code 在 shop/api，"), plan.words)
        // Another session in the same folder is as good.
        rig.current.inbox([at("~/shop/api", "s2"), blog, web])
        XCTAssertEqual(app.launches.quick?.folder.like, "s2")
        rig.current.inbox([blog, web])
        XCTAssertNil(app.launches.quick)
        XCTAssertTrue(Launches.isLost(app.launches.lastFolder, Launches.folders(app.store.sessions)))
        // Before the list is there it is not home either.
        rig.current.inbox([])
        XCTAssertNil(app.launches.quick)
        // An older Mac does not say which of two it is.
        var one = shop, two = blog
        (one.path, two.path) = (nil, nil)
        rig.current.inbox([one, two])
        XCTAssertNil(app.launches.quick)
    }

    /// Coming back from a conversation that was found, the search is still there. Closing the list ends it.
    func testTheSearchIsThereAfterAResult() async throws {
        let (rig, app) = try rig()
        var card = rig.card("term_a")
        card.agent = .codex
        rig.current.inbox([card])
        app.history.show(in: .inbox)
        await turn()
        var open = chat(1, "Harbor", .codex)
        open.open = "term_a"
        await answer(rig, [open, chat(2, "Invoices")])
        app.history.query = "harbor"
        app.history.agent = .codex
        app.history.open(app.history.chats[0], app: app)
        XCTAssertEqual(app.router.route.session, "term_a")
        XCTAssertNil(app.history.column)
        app.history.show(in: .inbox)
        XCTAssertEqual(app.history.query, "harbor")
        XCTAssertEqual(app.history.agent, .codex)
        XCTAssertEqual(app.history.chats.map(\.title), ["Harbor"], "What the phone knows stands there at once")
        await turn()
        XCTAssertEqual(rig.current.sent("history.list").last?.query, "harbor", "Without the pause for more letters")
        app.history.close()
        app.history.show(in: .inbox)
        XCTAssertEqual(app.history.query, "")
        XCTAssertNil(app.history.agent)
        // From the search for a folder.
        app.history.show(in: .inbox, looking: "lumen")
        XCTAssertEqual(app.history.query, "lumen")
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

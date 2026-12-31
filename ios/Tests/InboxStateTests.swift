import XCTest
@testable import HerdrLink

@MainActor private final class InboxBoard: NoticeBoard {
    var opened: ((SessionID) -> Void)?
    var posts: [Notice] = []
    func ask() async {}
    func isDenied() async -> Bool { false }
    func post(_ notice: Notice) { posts.append(notice) }
    func remove(_ ids: [SessionID]) {}
    func clear() {}
}

@MainActor final class InboxStateTests: XCTestCase {
    private func finished(_ end: String, outcome: String? = nil, background: Int = 0) throws -> SessionCard {
        let json = """
        {"type":"inbox","sessions":[{"id":"term_a","agent":"codex","key":"first","title":"测试","folder":"Atlas",
        "state":"done","stateAt":1000,"preview":"旧回答","feed":"ready","turn":"idle","lastItem":"i1",
        "end":"\(end)","outcome":"\(outcome ?? "")","background":\(background)}],"usage":[]}
        """
        return try XCTUnwrap(HostMessage.decode(json)?.sessions?.first)
    }

    private func notices(_ clock: ManualClock) -> (InboxBoard, Herald) {
        let board = InboxBoard(), herald = Herald(board: board, clock: clock)
        herald.choice = { .all }
        return (board, herald)
    }

    func testUnsuccessfulEndsSayWhatHappened() throws {
        var working = try finished("before")
        working.state = .working
        for (outcome, words) in [("failed", "出错了"), ("limit", "请求受限"), ("stopped", "已停止")] {
            var card = try finished("a", outcome: outcome)
            XCTAssertFalse(RootView.finished([working], [card]))
            for state in [SessionCard.State.done, .idle] {
                card.state = state
                XCTAssertEqual(Words.state(card), words)
                XCTAssertEqual(Herald.notice(card, .all)?.text, words)
                XCTAssertNil(Herald.notice(card, .waiting))
                for unread in [false, true] {
                    let row = RowText(card, title: card.title, unread: unread)
                    XCTAssertTrue(row.footer.contains(words))
                    XCTAssertNotEqual(row.line, card.preview)
                }
            }
        }
        let next = try finished("b")
        XCTAssertTrue(RootView.finished([working], [next]))
        XCTAssertEqual(Words.state(next), "已完成")
        XCTAssertEqual(Herald.notice(next, .all)?.text, "做完了：旧回答")
    }

    func testWorkLeftInTheBackground() throws {
        let card = try finished("a", background: 2)
        let words = "后台还有 2 个任务"
        XCTAssertEqual(Words.activity(card), words)
        XCTAssertEqual(RowText(card, title: card.title, unread: false).line, words)
        XCTAssertFalse(card.canStopTurn)
        let digest = InboxDigest([card])
        XCTAssertTrue([digest.title, digest.subtitle].contains(words))
        XCTAssertNotEqual(digest.title, "都忙完了")
        XCTAssertFalse(digest.subtitle.contains("没有任务在跑"))
    }

    func testAQuestionThatCanWaitDoesNotCountAsWaiting() throws {
        func asks(_ id: String, optional: Bool, works: Bool) throws -> SessionCard {
            var card = try finished("a")
            (card.id, card.state, card.turn, card.end) = (id, .needsYou, works ? .working : .idle, nil)
            card.prompt = Prompt(id: "p" + id, fp: "f", kind: .choice, title: "先做哪一件？", options: [.init(id: "1", label: "归档", role: .neutral)],
                                 freeText: false, assurance: .bound, optional: optional ? true : nil)
            return card
        }
        func words(_ cards: [SessionCard]) -> [String] { let digest = InboxDigest(cards); return [digest.title, digest.subtitle] }
        let calm = try asks("a", optional: true, works: true), over = try asks("b", optional: true, works: false), blocks = try asks("c", optional: false, works: true)
        XCTAssertEqual(words([calm]), ["1 个进行中", "另有 1 个问题可稍后答"])
        XCTAssertEqual(words([over]), ["1 个问题可稍后答", "没有任务在跑"])
        XCTAssertEqual(words([calm, blocks]), ["1 件事等你", "另有 1 个进行中，1 个问题可稍后答"])
        XCTAssertEqual(words([blocks]), ["1 件事等你", "没有别的任务在跑"])
        XCTAssertEqual(InboxDigest([calm, blocks]).waiting.count, 2, "Both stand on top as cards")
        let scenes = [[calm], [over], [calm, blocks]].map { SceneModel(sessions: $0, link: .connecting) }
        XCTAssertEqual(scenes.map(\.light), [.blue, .night, .sunset])
        XCTAssertEqual(scenes[2].sun, SceneModel(sessions: [blocks], link: .connecting).sun)
        XCTAssertEqual(scenes[2].animals.map(\.alert), [false, true])
    }

    func testReplyIsNotTheEndOfBackgroundWork() throws {
        for state in [SessionCard.State.done, .idle] {
            var card = try finished("a", background: 1)
            card.state = state
            XCTAssertEqual(Herald.notice(card, .all)?.text, "本轮已回复，后台还有 1 个任务：旧回答")
            XCTAssertEqual(Herald.notice(card, .all)?.buttons, [.reply])
            card.background = nil
            for running in [0, 1] {
                let crew = CrewCounts(running: running, waiting: 1 - running, done: 2, failed: 0)
                card.crew = crew
                XCTAssertEqual(Herald.notice(card, .all)?.text, "本轮已回复，" + Words.crew(crew) + "：旧回答")
            }
            card.crew?.running = 0
            XCTAssertEqual(Herald.notice(card, .all)?.text, "做完了：旧回答")
        }
    }

    func testLastBackgroundTaskEndsQuietly() throws {
        for named in [true, false] {
            let clock = ManualClock(), (board, herald) = notices(clock)
            var card = try finished("a", background: 1)
            if !named { card.end = nil }
            herald.leave([card])
            card.stateAt += 1
            card.background = nil
            herald.follow([card])
            clock.advance(3000)
            XCTAssertTrue(board.posts.isEmpty)
            card.end = "b"
            card.stateAt += 1
            herald.follow([card])
            clock.advance(3000)
            XCTAssertEqual(board.posts.map(\.text), ["做完了：旧回答"])
        }
    }

    func testRestartDoesNotAnnounceOldEnds() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        var cards = try (0..<12).map { index in
            var card = try finished("last")
            card.id = "term_\(index)"
            return card
        }
        herald.leave(cards)
        for i in cards.indices { cards[i].stateAt += 180_000 }
        herald.follow(cards)
        clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        var looking = cards
        for i in looking.indices { looking[i].state = .idle }
        herald.follow(looking)
        herald.follow(cards)
        clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
    }

    func testShortTurnWithTheSameTimestamp() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        herald.leave([try finished("a")])
        var next = try finished("b", outcome: "limit")
        herald.follow([next])
        clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["请求受限"])
        next.stateAt += 20
        herald.follow([next])
        clock.advance(3000)
        XCTAssertEqual(board.posts.count, 1)
        herald.follow([try finished("c")])
        clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["请求受限", "做完了：旧回答"])
    }

    func testTwoEndsDuringTheGracePeriod() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        herald.leave([try finished("a")])
        herald.follow([try finished("b", outcome: "failed")])
        clock.advance(500)
        herald.follow([try finished("c", outcome: "limit")])
        clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["出错了", "请求受限"])
    }

    func testDifferentMacsCanUseTheSameKeys() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        var a = try finished("a"), b = try finished("b")
        b.id = "m2." + b.id
        herald.leave([a, b])
        a = try finished("b")
        herald.follow([a, b])
        clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.id), [a.id])
    }

    func testOldEndInAnotherConversationIsNotNews() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        herald.leave([try finished("a")])
        var other = try finished("b")
        other.key = "second"
        other.stateAt += 500
        herald.follow([other])
        clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
    }

    func testPendingNoticeWaitsForTheMac() throws {
        let rig = Rig(), (board, herald) = notices(rig.clock)
        var question = rig.card()
        question.state = .needsYou
        herald.leave([rig.card()])
        herald.follow([question])
        rig.clock.advance(1000)
        herald.follow([question]) { _ in false }
        rig.clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow([rig.card()])
        rig.clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty, "Answered on the Mac while the phone was away")
        herald.follow([question])
        herald.follow([question]) { _ in false }
        rig.clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow([question])
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts.count, 1)
    }

    func testAStopOnThisPhoneIsQuietOnlyOnce() throws {
        let rig = Rig(), store = try rig.online(), (board, herald) = notices(rig.clock)
        let actions = Actions(store: store, toaster: Toaster())
        actions.herald = herald
        var working = try finished("before")
        working.state = .working
        working.turn = .working
        rig.current.inbox([working])
        actions.stop(working, from: .inbox)
        let stop = try XCTUnwrap(rig.current.sent("stop").last)
        rig.current.result(stop)
        herald.leave([working])
        herald.follow([try finished("here", outcome: "stopped")])
        rig.clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow([try finished("elsewhere", outcome: "stopped")])
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["已停止"])
    }

    func testAnEndWaitsForConfirmationAfterDisconnect() throws {
        let clock = ManualClock(), (board, herald) = notices(clock)
        let next = try finished("b")
        herald.leave([try finished("a")])
        herald.follow([next])
        herald.follow([next]) { _ in false }
        clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow([next])
        clock.advance(3000)
        XCTAssertEqual(board.posts.count, 1)
    }

    func testFirstScanIsNotAnEmptyRecord() throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.current.welcome()
        var late = rig.card(), empty = rig.card("term_b")
        late.lastItem = nil
        late.feed = .none
        empty.lastItem = nil
        rig.current.inbox([late, empty])
        store.markRead(late.id)
        rig.clock.advance(1000)
        late.feed = .ready
        late.lastItem = "old"
        late.lastAt = rig.clock.now.linkMilliseconds - 20_000
        empty.lastItem = "first"
        rig.current.inbox([late, empty])
        XCTAssertFalse(store.isUnread(late.id))
        XCTAssertTrue(store.isUnread(empty.id))
        late.lastItem = "new"
        rig.current.inbox([late, empty])
        XCTAssertTrue(store.isUnread(late.id))
    }

    func testReadMarksStayWithTheConversation() throws {
        let rig = Rig(), store = rig.make()
        try store.pair(rig.address)
        rig.current.welcome()
        var card = rig.card()
        card.agent = .agy
        card.key = "first"
        rig.current.inbox([card])
        XCTAssertFalse(store.isUnread(card.id))
        card.key = "second"
        card.lastAt = rig.clock.now.linkMilliseconds + 500
        rig.clock.advance(1000)
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id), "Both records end at the same step")
        card.lastItem = "later"
        rig.current.inbox([card])
        store.markRead(card.id)
        card.key = "first"
        card.lastItem = "i1"
        rig.current.inbox([card])
        XCTAssertFalse(store.isUnread(card.id))
        card.lastItem = "later"
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id))
    }

    func testProvisionalRecordKeepsItsFirstCutoffAndItsMark() throws {
        let rig = Rig(), store = try rig.online(), now = rig.clock.now.linkMilliseconds
        var card = rig.card("term_b")
        card.key = "provisional"
        card.feed = .none
        card.lastItem = nil
        rig.clock.advance(2000)
        rig.current.inbox([card])
        rig.clock.advance(1000)
        rig.current.inbox([card])
        card.feed = .ready
        card.lastAt = now + 1000
        card.lastItem = "first"
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id))
        store.markRead(card.id)
        card.was = card.key
        card.key = "known"
        card.lastItem = "second"
        rig.current.inbox([card])
        XCTAssertTrue(store.isUnread(card.id))
        store.scene(.background)
        let restored = rig.make()
        XCTAssertTrue(restored.isUnread(card.id))
    }

    private func connected(_ rig: Rig, skew: Int64) throws -> AppStore {
        let store = rig.make()
        try store.pair(rig.address)
        let at = rig.clock.now.linkMilliseconds + skew
        rig.current.emit(try XCTUnwrap(HostMessage.decode(#"{"type":"welcome","serverAt":\#(at)}"#)))
        return store
    }

    func testFirstSightingUsesTheLastListOnThatMac() throws {
        for skew: Int64 in [-180_000, 180_000] {
            let rig = Rig(), store = try connected(rig, skew: skew)
            let before = rig.clock.now.linkMilliseconds + skew
            rig.current.inbox([])
            rig.clock.advance(3000)
            var old = rig.card(), news = rig.card("term_b")
            old.lastAt = before - 1000
            news.lastAt = before + 1000
            rig.current.inbox([old, news])
            XCTAssertFalse(store.isUnread(old.id))
            XCTAssertTrue(store.isUnread(news.id))
        }
    }

    private func question(_ rig: Rig, _ id: String, at: Int64) -> SessionCard {
        var card = rig.card(id, at: at)
        card.state = .needsYou
        card.prompt = Prompt(id: id, fp: id, kind: .choice, title: "请选择", options: [], freeText: false, assurance: .checked)
        return card
    }

    func testQuestionsUseEachMacsClock() throws {
        let a = Rig(), b = Rig(), now = a.clock.now.linkMilliseconds
        let ahead = try connected(a, skew: 180_000), behind = try connected(b, skew: -180_000)
        let first = question(a, "first", at: now + 180_000 - 120_000)
        let last = question(b, "last", at: now - 180_000 - 10_000)
        a.current.inbox([first])
        b.current.inbox([last])
        XCTAssertEqual(ahead.card(first.id)?.began, now - 120_000)
        XCTAssertEqual(behind.card(last.id)?.began, now - 10_000)
        XCTAssertEqual(InboxDigest(ahead.sessions + behind.sessions).waiting.map(\.id), ["first", "last"])
        XCTAssertEqual(ahead.card(first.id)?.stateAt, first.stateAt, "The wire timestamp still guards Stop")
    }

    func testNextQuestionDoesNotInheritTheWait() throws {
        let rig = Rig(), store = try connected(rig, skew: 0)
        let now = rig.clock.now.linkMilliseconds
        var first = question(rig, "first", at: now - 120_000)
        let other = question(rig, "other", at: now - 60_000)
        rig.current.inbox([first, other])
        first.prompt?.id = "again"
        first.stateAt = now
        rig.current.inbox([first, other])
        XCTAssertEqual(InboxDigest(store.sessions).waiting.first?.id, first.id, "Same question after a restart")
        first.prompt?.fp = "next"
        first.prompt?.id = "next"
        first.stateAt = now - 120_000
        rig.current.inbox([first, other])
        XCTAssertEqual(InboxDigest(store.sessions).waiting.first?.id, other.id)
        rig.current.inbox([first, other])
        XCTAssertEqual(InboxDigest(store.sessions).waiting.first?.id, other.id)
    }

    func testTheSameQuestionAfterAnOutageKeepsItsWait() throws {
        let rig = Rig(), store = try rig.online()
        let start = rig.clock.now.linkMilliseconds - 120_000
        var card = question(rig, "ask", at: start)
        rig.current.inbox([card])
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertNil(store.card(card.id)?.prompt)
        card.prompt?.id = "again"
        card.stateAt = rig.clock.now.linkMilliseconds
        rig.current.inbox([card])
        XCTAssertEqual(store.card(card.id)?.began, start)
    }

    func testChangingTicksDoesNotBeginAnotherWait() throws {
        let rig = Rig(), store = try rig.online(), (board, herald) = notices(rig.clock)
        let start = rig.clock.now.linkMilliseconds - 120_000
        var card = question(rig, "ask", at: start)
        card.prompt?.multi = true
        card.prompt?.options = [.init(id: "1", label: "[ ] A", role: .neutral, checked: false)]
        rig.current.inbox([card])
        herald.leave([card])
        card.prompt?.id = "new"
        card.prompt?.fp = "ticked"
        card.prompt?.options = [.init(id: "1", label: "[x] A", role: .neutral, checked: true),
                                .init(id: "continue", label: "Submit", role: .neutral)]
        card.stateAt = rig.clock.now.linkMilliseconds
        rig.current.inbox([card])
        herald.follow(store.sessions)
        rig.clock.advance(3000)
        XCTAssertTrue(board.posts.isEmpty)
        XCTAssertEqual(store.card(card.id)?.began, start)
    }

    func testQuotaWindowsExpireIndependently() throws {
        let rig = Rig(), store = try rig.online(), now = rig.clock.now.linkMilliseconds
        var account = Usage(label: "a", active: true, week: 11, fiveHour: 0, stale: false,
                            weekAt: now + 5000, fiveHourAt: now + 2000)
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [account]))
        XCTAssertEqual(store.usage.first?.fiveHour, 0)
        rig.clock.advance(2000)
        XCTAssertNil(store.usage.first?.fiveHour)
        XCTAssertEqual(store.usage.first?.week, 11)
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [account]))
        XCTAssertNil(store.usage.first?.fiveHour)
        rig.clock.advance(3000)
        XCTAssertNil(store.usage.first?.week)
        account.weekAt = now + 10_000
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [account]))
        XCTAssertEqual(store.usage.first?.week, 11)
    }

    func testOnlyConfirmedQuotaCanRaiseTheAlarm() throws {
        let expired = Usage(label: "a", active: true, week: 0, stale: false, weekAt: 1)
        let stale = Usage(label: "b", active: true, week: 0, stale: true)
        let current = Usage(label: "c", active: true, week: 9, stale: false)
        XCTAssertEqual(UsageLevel.low([expired, stale, current]), 9)
        XCTAssertNil(UsageLevel.verdict(expired))
        XCTAssertNil(UsageLevel.verdict(stale))
        let a = Rig(), b = Rig(), one = try a.online(), two = b.make()
        try two.pair("100.95.2.4")
        b.current.welcome()
        let macs = Macs(MacShelf(folders: { [MacShelf.first, "other"] }, make: { $0 == MacShelf.first ? one : two }))
        a.current.emit(HostMessage(type: "inbox", sessions: [], usage: [Usage(label: "a", active: true, week: 0, stale: false)]))
        b.current.emit(HostMessage(type: "inbox", sessions: [], usage: [current]))
        XCTAssertEqual(UsageLevel.low(macs.usage), 0)
        a.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertEqual(UsageLevel.low(macs.usage), 9)
        a.current.inbox([])
        XCTAssertEqual(UsageLevel.low(macs.usage), 9)
    }

    func testOneLowGroupOnTheOtherMac() throws {
        let a = Rig(), b = Rig(), one = try a.online(), two = b.make()
        try two.pair("100.95.2.4")
        b.current.welcome()
        let macs = Macs(MacShelf(folders: { [MacShelf.first, "other"] }, make: { $0 == MacShelf.first ? one : two }))
        let now = Date().linkMilliseconds
        let normal = Usage(label: "账号 1", active: true, week: 67, stale: false, kind: "codex")
        let group = Usage(label: "Antigravity · Claude 和 GPT", active: true, week: 80, fiveHour: 0.4,
                          stale: false, kind: "agy", fiveHourAt: now + 60_000)
        let other = Usage(label: "Antigravity · Gemini", active: true, week: 90, stale: false, kind: "agy")
        a.current.emit(HostMessage(type: "inbox", sessions: [], usage: [normal]))
        b.current.emit(HostMessage(type: "inbox", sessions: [], usage: [normal, group, other]))
        let alarm = try XCTUnwrap(UsageLevel.alarm(macs))
        XCTAssertEqual(alarm.badge, "<1%")
        XCTAssertTrue(alarm.detail.contains(macs.title(two)))
        XCTAssertTrue(alarm.detail.contains(group.label))
        XCTAssertTrue(alarm.detail.contains("5 小时"))
        XCTAssertTrue(alarm.detail.contains("恢复"))
        XCTAssertTrue(UsageLevel.launch(.agy, model: "claude-opus-5-5", usage: two.usage).contains("不到 1%"))
        XCTAssertFalse(UsageLevel.launch(.agy, model: "gemini-4-neon", usage: two.usage).contains("不到 1%"))
        XCTAssertFalse(UsageLevel.launch(.codex, model: nil, usage: two.usage).contains("不到 1%"))
        XCTAssertEqual(UsageLevel.launch(.claude, model: nil, usage: two.usage), "")
        XCTAssertTrue(UsageLevel.claude.contains("/usage"))
        b.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertNil(UsageLevel.alarm(macs))
    }

    func testLaunchOnlySpeaksForACurrentReading() {
        let group = Usage(label: "Antigravity · Gemini", active: true, week: 80, stale: false, kind: "agy")
        let zero = Usage(label: "A", active: true, week: 0, stale: false)
        for kind in AgentKind.allCases {
            XCTAssertEqual(UsageLevel.launch(kind, model: nil, usage: []), "")
        }
        for kind in [AgentKind.claude, .shell] {
            XCTAssertEqual(UsageLevel.launch(kind, model: nil, usage: [zero, group]), "")
        }
        XCTAssertEqual(UsageLevel.launch(.agy, model: "claude-opus-5-5", usage: [group]), "")
        let unknown = [Usage(label: "A", active: true, stale: false), Usage(label: "B", active: false, week: 0, stale: false),
                       Usage(label: "C", active: true, week: 0, stale: true), Usage(label: "D", active: true, week: 0, stale: false, weekAt: 1)]
        XCTAssertEqual(UsageLevel.launch(.codex, model: nil, usage: unknown + [group]), "")
        XCTAssertTrue(UsageLevel.launch(.codex, model: nil, usage: [zero, group]).contains("用完了"))
    }

    func testLimitUsesOnlyAnActiveZeroForThatAssistant() throws {
        let rig = Rig(), store = try rig.online(), macs = Macs(store)
        let zero = Usage(label: "A", active: true, week: 0, stale: false, kind: "codex")
        let group = Usage(label: "Antigravity · Gemini", active: true, week: 80, stale: false, kind: "agy")
        let spent = Usage(label: "Antigravity · Claude 和 GPT", active: true, week: 50, fiveHour: 0, stale: false, kind: "agy")
        var card = try finished("a", outcome: "limit")
        func check(_ kind: AgentKind, _ usage: [Usage], _ words: String, line: UInt = #line) throws {
            card.agent = kind
            rig.current.emit(HostMessage(type: "inbox", sessions: [card], usage: usage))
            let shown = try XCTUnwrap(macs.sessions.first)
            XCTAssertEqual(macs.card(card.id), shown, line: line)
            XCTAssertEqual(Words.state(shown), words, line: line)
            XCTAssertEqual(InboxDigest(macs.sessions).title, words, line: line)
            XCTAssertTrue(RowText(shown, title: shown.title, unread: false).footer.contains(words), line: line)
            XCTAssertEqual(Herald.notice(shown, .all)?.text, words, line: line)
            XCTAssertEqual(store.card(card.id), card, line: line)
            XCTAssertEqual(try JSONDecoder().decode(SessionCard.self, from: JSONEncoder().encode(shown)), card, line: line)
        }
        try check(.codex, [zero], "额度用完了")
        let shown = try XCTUnwrap(macs.sessions.first)
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        XCTAssertEqual(try encoder.encode(shown), try encoder.encode(card))
        try check(.codex, [Usage(label: "B", active: true, fiveHour: 0, stale: false)], "额度用完了")
        XCTAssertEqual(macs.sessions.first, shown)
        try check(.codex, [Usage(label: "A", active: true, week: 0.4, stale: false), spent], "请求受限")
        try check(.codex, [], "请求受限")
        try check(.codex, [Usage(label: "A", active: true, week: 0, stale: true)], "请求受限")
        try check(.codex, [Usage(label: "A", active: false, week: 0, stale: false)], "请求受限")
        try check(.claude, [zero, spent], "请求受限")
        card.state = .idle
        try check(.agy, [zero, group], "请求受限")
        try check(.agy, [group, spent], "请求受限")
        card.engine = SessionEngine(model: "unknown")
        try check(.agy, [group, spent], "请求受限")
        card.engine = SessionEngine(model: "gemini-4-neon", next: EngineChoice(model: "claude-opus-5-5"))
        try check(.agy, [group, spent], "请求受限")
        try check(.agy, [spent], "请求受限")
        var gemini = group
        gemini.week = 0
        try check(.agy, [gemini], "额度用完了")
        card.engine = SessionEngine(model: "gpt-5")
        try check(.agy, [gemini], "请求受限")
        try check(.agy, [group, spent], "额度用完了")
        card.engine = SessionEngine(model: "claude-opus-5-5")
        try check(.agy, [group, spent], "额度用完了")
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertEqual(Words.state(try XCTUnwrap(macs.card(card.id))), "请求受限")
    }

    func testLimitOnOneMacCannotSpendTheOtherMacsQuota() throws {
        let a = Rig(), b = Rig(), one = try a.online(), two = b.make()
        try two.pair("100.95.2.4")
        b.current.welcome()
        let macs = Macs(MacShelf(folders: { [MacShelf.first, "other"] }, make: { $0 == MacShelf.first ? one : two }))
        let card = try finished("a", outcome: "limit")
        let zero = Usage(label: "A", active: true, week: 0, stale: false)
        b.current.emit(HostMessage(type: "inbox", sessions: [], usage: [zero]))
        a.current.inbox([card])
        XCTAssertEqual(macs.sessions.map(Words.state), ["请求受限"])
        XCTAssertEqual(Words.state(try XCTUnwrap(macs.card(card.id))), "请求受限")
        a.current.emit(HostMessage(type: "inbox", sessions: [card], usage: [zero]))
        XCTAssertEqual(macs.sessions.map(Words.state), ["额度用完了"])
        XCTAssertEqual(Words.state(try XCTUnwrap(macs.card(card.id))), "额度用完了")
    }

    func testQuotaResetDoesNotRewriteAnAnnouncedLimit() throws {
        let rig = Rig(), macs = Macs(try rig.online()), (board, herald) = notices(rig.clock)
        let card = try finished("b", outcome: "limit")
        let zero = Usage(label: "A", active: true, week: 20, fiveHour: 0, stale: false, fiveHourAt: rig.clock.now.linkMilliseconds + 4000)
        herald.leave([try finished("a")])
        rig.current.emit(HostMessage(type: "inbox", sessions: [card], usage: [zero]))
        herald.follow(macs.sessions)
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["额度用完了"])
        rig.clock.advance(1000)
        XCTAssertEqual(macs.sessions.map(Words.state), ["请求受限"])
        herald.follow(macs.sessions)
        rig.clock.advance(3000)
        XCTAssertEqual(board.posts.map(\.text), ["额度用完了"])
    }

    func testRefusalIsNotEvidenceOfZero() throws {
        XCTAssertEqual(Words.state(try finished("short", outcome: "limit")), "请求受限")
        XCTAssertEqual(UsageLevel.left(0), "用完了")
        XCTAssertEqual(UsageLevel.left(0.4), "还剩不到 1%")
        XCTAssertEqual(UsageLevel.left(nil), "还不知道")
        let low = Usage(label: "Codex", active: true, week: 0.4, stale: false, weekAt: 100)
        XCTAssertFalse(UsageLevel.verdict(low, now: 99)?.contains("用完了") == true)
        XCTAssertNil(UsageLevel.verdict(low, now: 100))
    }
}

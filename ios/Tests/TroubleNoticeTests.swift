import UserNotifications
import XCTest
@testable import HerdrLink

@MainActor private final class Board: NoticeBoard {
    var opened: ((SessionID) -> Void)?
    var posts: [Notice] = []
    var shown: [String: Notice] = [:]
    var restored: [String: NoticeEvent] = [:]
    func ask() async {}
    func isDenied() async -> Bool { false }
    func post(_ notice: Notice) { posts.append(notice); shown[notice.requestID] = notice }
    var delayed: (() -> Void)?
    func replace(_ notice: Notice, matching event: NoticeEvent, ifCurrent: @escaping () -> Bool) {
        delayed = { [weak self] in
            guard ifCurrent(), self?.shown[notice.id]?.event == event else { return }
            self?.post(notice)
        }
    }
    func remove(_ ids: [SessionID]) { for id in ids { shown[id] = nil } }
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void) { receive(restored) }
    /// What was heard.
    var sounds: [String] { posts.filter { $0.voice == .sound }.map(\.requestID) }
}

/// The phone rings when something cannot go on, and only then.
@MainActor final class TroubleNoticeTests: XCTestCase {
    private var kept: [Any] = []

    private func card(_ state: SessionCard.State, of id: String = "term_a", end: String? = nil, outcome: SessionCard.Outcome? = nil, asks: String? = nil, optional: Bool = false) -> SessionCard {
        var card = SessionCard(id: id, agent: .codex, title: "测试 " + id, folder: "Atlas", state: state, stateAt: 1_000, preview: "旧回答", lastItem: "i1", feed: .ready, key: "k-" + id)
        card.turn = state == .working || optional ? .working : .idle
        card.end = end
        card.outcome = outcome
        if let asks {
            card.prompt = Prompt(id: asks, fp: "f" + asks, kind: .choice, title: "先做哪一件？", options: [.init(id: "1", label: "归档", role: .neutral), .init(id: "2", label: "告警", role: .neutral)],
                                 freeText: false, assurance: .bound, optional: optional ? true : nil)
        }
        return card
    }

    private func herald(_ choice: Herald.Choice? = .trouble) -> (ManualClock, Board, Herald) {
        let clock = ManualClock(), board = Board(), herald = Herald(board: board, clock: clock)
        if let choice { herald.choice = { choice } }
        return (clock, board, herald)
    }

    func testMainTurnTroubleWhileWorkersContinue() throws {
        for outcome in [SessionCard.Outcome.failed, .limit] {
            let (clock, board, herald) = herald()
            var reply = card(.working, end: "first", outcome: outcome)
            reply.crew = CrewCounts(running: 1, waiting: 1, done: 0, failed: 0)
            func decoded() throws -> SessionCard { try JSONDecoder().decode(SessionCard.self, from: JSONEncoder().encode(reply)) }
            XCTAssertNil(try decoded().outcome)
            herald.leave([try decoded()])
            reply.turn = .idle
            reply.end = nil
            XCTAssertNil(try decoded().outcome)
            reply.end = "next"
            var result = try decoded()
            result.quotaSpent = true
            XCTAssertEqual(result.outcome, outcome)
            XCTAssertEqual(result.state, .working)
            let words = (outcome == .limit ? "额度用完了" : "没做完") + "，1 个 worker 在跑，1 个在等主会话"
            XCTAssertEqual(RowText(result, title: result.title, unread: false).line, words)
            herald.follow([result])
            clock.advance(3_000)
            XCTAssertEqual(board.posts.map(\.text), [words])
            result.stateAt += 100
            result.crew?.running = 0
            herald.follow([result])
            clock.advance(9_000)
            result.state = .done
            result.crew = nil
            herald.follow([result])
            clock.advance(3_000)
            XCTAssertEqual(board.sounds, [result.id])
            XCTAssertEqual(board.posts.count, 1)
            XCTAssertNil(Herald.notice(result, .waiting))
        }
    }

    private func screenQuestion(_ id: String, fp: String, wait: String) throws -> SessionCard {
        let json = """
        {"id":"term_a","agent":"claude","title":"测试","folder":"Atlas","key":"k","state":"needs_you","stateAt":1000,"feed":"ready",
         "prompt":{"id":"\(id)","fp":"\(fp)","waitID":"\(wait)","kind":"choice","title":"请选择","assurance":"checked","freeText":false,
                   "options":[{"id":"1","label":"甲","role":"neutral"},{"id":"2","label":"乙","role":"neutral"}]}}
        """
        return try JSONDecoder().decode(SessionCard.self, from: Data(json.utf8))
    }

    func testHighlightMovesWithoutStartingAnotherWait() throws {
        let rig = Rig(), store = try rig.online(), board = Board(), herald = Herald(board: board, clock: rig.clock)
        let first = try screenQuestion("a", fp: "first", wait: "w")
        rig.current.inbox([first])
        herald.leave([])
        herald.follow(store.sessions)
        rig.clock.advance(12_000)
        let moved = try screenQuestion("b", fp: "second", wait: "w")
        rig.current.inbox([moved])
        XCTAssertEqual(store.card(first.id)?.began, first.stateAt)
        herald.follow(store.sessions)
        let delayed = board.delayed
        rig.current.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        let after = try screenQuestion("again", fp: "third", wait: "w")
        rig.current.inbox([after])
        XCTAssertEqual(store.card(first.id)?.began, first.stateAt)
        herald.follow(store.sessions)
        delayed?()
        board.delayed?()
        rig.clock.advance(3_000)
        XCTAssertEqual(board.sounds, [first.id])
        XCTAssertEqual(board.shown[first.id]?.target?.prompt, "again")
        XCTAssertEqual(board.shown[first.id]?.target?.fp, "third")
        rig.clock.advance(9_000)
        let next = try screenQuestion("c", fp: "third", wait: "another")
        rig.current.inbox([next])
        XCTAssertGreaterThan(try XCTUnwrap(store.card(first.id)?.began), first.stateAt)
        herald.follow(store.sessions)
        rig.clock.advance(3_000)
        XCTAssertEqual(board.sounds.count, 2)
    }

    func testReconnectRefreshesOnlyTheStillDeliveredTicket() throws {
        for situation in ["live", "swiped", "changed", "forgotten", "answered", "read", "stale"] {
            let (clock, board, herald) = herald(), mac = UUID()
            let first = card(.needsYou, asks: "a")
            herald.owner = { _ in mac }
            herald.leave([])
            herald.follow([first])
            clock.advance(12_000)
            let original = try XCTUnwrap(board.shown[first.id])
            var again = first
            again.prompt?.id = "b"
            herald.follow([again]) { _ in false }
            XCTAssertNil(board.delayed)
            herald.follow([again])
            let replace = try XCTUnwrap(board.delayed)
            switch situation {
            case "swiped": board.shown[first.id] = nil
            case "changed": herald.follow([card(.needsYou, asks: "c")])
            case "forgotten": herald.forgotten = { _, _ in true }
            case "answered": herald.answered = { _ in true }
            case "read": herald.read(again.id, seeing: again)
            case "stale": herald.follow([again]) { _ in false }
            default: break
            }
            replace()
            if situation == "live" {
                let refreshed = try XCTUnwrap(board.shown[first.id])
                XCTAssertEqual(board.posts.map(\.voice), [.sound, .quiet])
                XCTAssertEqual(refreshed.target?.prompt, "b")
                XCTAssertEqual(refreshed.mac, mac)
                XCTAssertEqual(refreshed.buttons, original.buttons)
                XCTAssertFalse(refreshed.buttons.isEmpty)
                XCTAssertNotEqual(refreshed.target, original.target)
                herald.follow([again])
                clock.advance(3_000)
                XCTAssertEqual(board.posts.count, 2)
            } else {
                XCTAssertEqual(board.posts.count, 1, situation)
                if situation == "read" { XCTAssertNil(board.shown[first.id]) }
            }
        }
    }

    func testTerminalQuestionsKeepTheirOwnUrgency() throws {
        func terminal(_ blocking: Bool) throws -> SessionCard {
            let json = """
            {"id":"term_a","agent":"codex","title":"测试","folder":"Atlas","key":"k-term_a","state":"needs_you",
             "stateAt":1000,"turn":"working","feed":"ready","blocking":\(blocking)}
            """
            return try JSONDecoder().decode(SessionCard.self, from: Data(json.utf8))
        }
        let (clock, board, herald) = herald(), aside = card(.needsYou, asks: "p", optional: true)
        let secret = try terminal(false), blocker = try terminal(true)
        XCTAssertTrue(secret.worksMeanwhile)
        XCTAssertEqual(InboxDigest([secret]).title, "1 个进行中")
        XCTAssertEqual(Herald.notice(secret, .waiting)?.voice, .quiet)
        XCTAssertTrue(Herald.notice(secret, .trouble)?.text.contains("可稍后答") == true)
        XCTAssertEqual(InboxDigest([blocker]).title, "1 件事等你")
        for previous in [secret, aside] {
            herald.leave([])
            herald.follow([previous])
            clock.advance(3_000)
            herald.follow([blocker])
            clock.advance(3_000)
            XCTAssertEqual(board.posts.suffix(2).map(\.voice), [.quiet, .sound])
            XCTAssertTrue(board.shown[blocker.id]?.text.contains("终端") == true)
            XCTAssertTrue(board.shown[blocker.id]?.buttons.isEmpty == true)
            herald.follow([aside])
            clock.advance(3_000)
            XCTAssertEqual(board.shown[blocker.id]?.target?.prompt, "p")
            herald.follow([])
            herald.comeBack()
        }
    }

    func testLateQuestionUpdatesOnlyItsDeliveredPlaceholderOnce() throws {
        for state in ["delivered", "dismissed", "resolved", "read", "other", "noButtons"] {
            let (clock, board, herald) = herald()
            let blank = card(.needsYou), full = card(.needsYou, asks: "p")
            herald.canOffer = { _ in state != "noButtons" }
            herald.leave([card(.working)])
            herald.follow([blank])
            clock.advance(3_000)
            XCTAssertEqual(board.posts.map(\.text), ["在等你"])
            herald.follow([full]) { _ in false }
            XCTAssertNil(board.delayed)
            herald.follow([full])
            let replace = try XCTUnwrap(board.delayed)
            switch state {
            case "dismissed": board.shown[blank.id] = nil
            case "resolved": herald.follow([card(.working)])
            case "read": herald.read(blank.id)
            case "other": board.shown[blank.id]?.event?.at = 2000
            default: break
            }
            replace()
            board.delayed = nil
            if state == "resolved" || state == "read" { XCTAssertNil(board.shown[blank.id]) }
            else {
                herald.follow([full])
                clock.advance(3_000)
                XCTAssertNil(board.delayed)
                if state == "dismissed" { XCTAssertNil(board.shown[blank.id]) }
            }
            XCTAssertEqual(board.sounds, [blank.id])
            if state == "delivered" || state == "noButtons" {
                let notice = try XCTUnwrap(board.shown[blank.id])
                XCTAssertEqual(board.posts.map(\.voice), [.sound, .quiet])
                XCTAssertTrue(notice.text.contains("先做哪一件？"))
                XCTAssertEqual(notice.buttons.count, state == "noButtons" ? 0 : 2)
                XCTAssertEqual(notice.event?.fp, full.prompt?.fp)
                XCTAssertEqual(notice.target, state == "noButtons" ? nil : Herald.notice(full, .all)?.target)
            } else { XCTAssertEqual(board.posts.count, 1, state) }
        }
    }

    func testReviewNoticeNamesThePlanOrFileAndItsPlace() throws {
        var review = card(.needsYou, asks: "p")
        review.mac = "B"
        review.prompt?.kind = .plan
        review.prompt?.title = "Implement this plan?"
        review.prompt?.detail = "## 重试规则\n第二步"
        let plan = try XCTUnwrap(Herald.notice(review, .all))
        XCTAssertTrue(plan.text.contains("计划"))
        XCTAssertTrue(plan.text.contains("重试规则"))
        XCTAssertEqual(plan.place, "Codex 在 Atlas，B")
        XCTAssertTrue(plan.buttons.isEmpty)
        review.prompt?.kind = .approval
        review.prompt?.title = "Accept this file edit?"
        review.prompt?.detail = nil
        review.prompt?.diff = "--- a/docs/help.md\n+++ b/docs/help.md\n@@ -1 +1 @@\n-a\n+b"
        let edit = try XCTUnwrap(Herald.notice(review, .all))
        XCTAssertTrue(edit.text.contains("docs/help.md"))
        XCTAssertEqual(edit.place, plan.place)
        XCTAssertTrue(edit.buttons.isEmpty)
        XCTAssertEqual(SystemBoard.kind("wait", end: false, buttons: []).hiddenPreviewsBodyPlaceholder, "有会话在等你")
    }

    func testReplacementRequiresTheExactDeliveredWait() throws {
        let event = NoticeEvent(isEnd: false, mac: UUID(), agent: .codex, key: "k", at: 1000)
        let content = UNMutableNotificationContent()
        content.userInfo = ["session": "a", "event": try PropertyListEncoder().encode(event)]
        content.categoryIdentifier = "wait"
        content.body = "在等你"
        func matches(_ old: NoticeEvent) -> Bool {
            let request = UNNotificationRequest(identifier: "a", content: content, trigger: nil)
            return SystemBoard.placeholder(request, for: "a", matching: old)
        }
        XCTAssertTrue(matches(event))
        var changed = event
        changed.at = 1001
        XCTAssertFalse(matches(changed))
        changed = event
        changed.mac = UUID()
        XCTAssertFalse(matches(changed))
        content.body = "别的问题"
        XCTAssertFalse(matches(event))
        content.body = "在等你"
        content.categoryIdentifier = "end"
        XCTAssertFalse(matches(event))
    }

    func testReplacementRecognizesTheExactDeliveredTicket() throws {
        let question = card(.needsYou, asks: "p")
        let target = try XCTUnwrap(Herald.notice(question, .all)?.target)
        let ticket = NoticeTicket(mac: UUID(), target: target)
        let content = UNMutableNotificationContent()
        content.categoryIdentifier = "notice." + ticket.nonce
        content.userInfo = ["session": question.id, "ticket": try PropertyListEncoder().encode(ticket)]
        func request() -> UNNotificationRequest { UNNotificationRequest(identifier: question.id, content: content, trigger: nil) }
        let old = try XCTUnwrap(SystemBoard.event(request()))
        XCTAssertTrue(SystemBoard.placeholder(request(), for: question.id, matching: old))
        var other = old
        other.prompt = "another"
        XCTAssertFalse(SystemBoard.placeholder(request(), for: question.id, matching: other))
        content.categoryIdentifier = "notice.another"
        XCTAssertFalse(SystemBoard.placeholder(request(), for: question.id, matching: old))
    }

    func testWhatRingsAndWhatOnlyStandsInTheList() {
        let cases: [(String, SessionCard, [Herald.Choice: Notice.Voice])] = [
            ("a question", card(.needsYou, asks: "p"), [.trouble: .sound, .waiting: .sound, .all: .sound]),
            ("one that can wait", card(.needsYou, asks: "p", optional: true), [.trouble: .quiet, .waiting: .quiet, .all: .sound]),
            ("a question without words", card(.needsYou), [.trouble: .sound, .waiting: .sound, .all: .sound]),
            ("failed", card(.done, end: "e", outcome: .failed), [.trouble: .sound, .all: .sound]),
            ("the limit", card(.idle, end: "e", outcome: .limit), [.trouble: .sound, .all: .sound]),
            ("stopped", card(.idle, end: "e", outcome: .stopped), [.trouble: .quiet, .all: .sound]),
            ("done", card(.done, end: "e"), [.trouble: .quiet, .all: .sound]),
            ("work", card(.working), [:]), ("resting", card(.idle), [:])
        ]
        for (name, card, voices) in cases {
            for choice in Herald.Choice.allCases { XCTAssertEqual(Herald.notice(card, choice)?.voice, voices[choice], "\(name), \(choice)") }
        }
        XCTAssertEqual(Herald(board: Board()).choice(), .trouble, "Who has chosen nothing")
    }

    func testAChoiceOfTheUserIsKept() throws {
        XCTAssertEqual(Herald.Choice.allCases.map(\.name), ["等我或出错", "只在等我时", "全部", "关"])
        for (stored, choice) in [(nil, Herald.Choice.trouble), ("waiting", .waiting), ("all", .all), ("none", .none), ("unknown", .trouble)] {
            let name = "notices-" + UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: name))
            defer { defaults.removePersistentDomain(forName: name) }
            if let stored { defaults.set(stored, forKey: "notices") }
            XCTAssertEqual(PhoneSettings(defaults: defaults).notices, choice)
        }
    }

    /// Ten sessions ask at the same moment, and two have finished. That is one sound.
    func testABurstIsHeardOnce() {
        let (clock, board, herald) = herald(), ids = (0..<12).map { "term_\($0)" }
        herald.leave(ids.map { card(.working, of: $0) })
        var now = ids.map { card(.working, of: $0) }
        for (index, id) in ids.enumerated() {
            now[index] = index < 2 ? card(.done, of: id, end: "e") : card(.needsYou, of: id, asks: "p\(index)")
            herald.follow(now)
            clock.advance(300)
        }
        clock.advance(3_000)
        XCTAssertEqual(board.posts.count, 12, "Every one of them stands there")
        XCTAssertEqual(board.sounds.count, 1)
        XCTAssertEqual(board.posts.filter { $0.voice == .quiet }.count, 2)
        XCTAssertEqual(board.posts.filter { $0.voice == .still }.count, 9)
        clock.advance(20_000)
        now[0] = card(.working, of: "term_0")
        herald.follow(now)
        now[0] = card(.done, of: "term_0", end: "e2", outcome: .failed)
        herald.follow(now)
        clock.advance(3_000)
        XCTAssertEqual(board.sounds.count, 2, "Later something else has gone wrong")
        // Whoever was in the app meanwhile is told anew.
        herald.comeBack()
        herald.leave(now)
        now[1] = card(.needsYou, of: "term_1", asks: "q")
        herald.follow(now)
        clock.advance(2_100)
        XCTAssertEqual(board.sounds.count, 3)
    }

    /// The assistant went on, and now it does not any more without an answer.
    func testAQuestionThatCouldWaitBeginsToBlock() {
        let (clock, board, herald) = herald()
        herald.leave([card(.working)])
        herald.follow([card(.needsYou, asks: "p", optional: true)])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.voice), [.quiet])
        XCTAssertTrue(board.posts[0].text.hasPrefix("可稍后答：先做哪一件？"), board.posts[0].text)
        XCTAssertEqual(board.posts[0].buttons.count, 2)
        herald.follow([card(.needsYou, asks: "p", optional: true)])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.count, 1)
        herald.follow([card(.needsYou, asks: "p")])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.voice), [.quiet, .sound])
        XCTAssertEqual(board.shown.count, 1)
        // The same when it was in sight before.
        herald.leave([])
        herald.comeBack()
        herald.leave([card(.needsYou, asks: "q", optional: true)])
        herald.follow([card(.needsYou, asks: "q")])
        clock.advance(3_000)
        XCTAssertEqual(board.sounds.count, 2)
    }

    /// An answer from the notice counts, whether or not the question could wait and however many sessions share the name.
    func testUrgencyAndNamesAreNoPartOfTheTicket() {
        let calm = Herald.notice(card(.needsYou, asks: "p", optional: true), .trouble)
        let same = Herald.notice(card(.needsYou, asks: "p"), .all, isShared: true)
        XCTAssertNotNil(calm?.target)
        XCTAssertEqual(calm?.target, same?.target)
        XCTAssertEqual(same?.place, "Codex 在 Atlas")
        XCTAssertNil(calm?.place)
    }

    func testTheEndOfATurnSaysThatWorkGoesOnAndTheJobEndsWithoutAWord() {
        let (clock, board, herald) = herald()
        var now = card(.done, end: "e")
        now.background = 1
        herald.leave([card(.working)])
        herald.follow([now])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.text), ["本轮已回复，后台还有 1 个任务：旧回答"])
        now.background = nil
        now.stateAt += 60_000
        herald.follow([now])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.count, 1)
        XCTAssertTrue(board.posts[0].isRoutine)
    }

    func testSessionsWithOneNameSayWhichIsMeant() {
        let (clock, board, herald) = herald()
        var a = card(.working, of: "term_a"), b = card(.working, of: "term_b")
        (a.title, b.title) = ("修搜索", "修搜索")
        b.folder = "Birch"
        herald.leave([a, b])
        (b.state, b.turn, b.end, b.outcome) = (.done, .idle, "e", .failed)
        herald.follow([a, b])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.place), ["Codex 在 Birch"])
        a.title = "别的"
        b.end = "e2"
        herald.follow([a, b])
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.place), ["Codex 在 Birch", nil])
    }

    /// The list that the phone had kept says “working”. What the Mac says first can be hours old.
    func testEndsFromBeforeTheStartNeverRing() {
        for (at, last, rings) in [(-60_000, nil, false), (60_000, nil, true), (60_000, -60_000, false)] as [(Int64, Int64?, Bool)] {
            let (clock, board, herald) = herald(), start = clock.now.linkMilliseconds
            herald.startedAt = start
            herald.clockOffset = { _ in 5_000 }
            herald.leave([card(.working)])
            var end = card(.done, end: "e", outcome: .failed)
            end.stateAt = start - 5_000 + at
            end.lastAt = last.map { start - 5_000 + $0 }
            clock.advance(120_000)
            herald.follow([end])
            clock.advance(3_000)
            XCTAssertEqual(board.sounds.count, rings ? 1 : 0)
            clock.advance(10_000)
            // What this phone has seen running itself is news, whatever its clock says.
            herald.follow([card(.working)])
            end.end = "e2"
            herald.follow([end])
            clock.advance(10_000)
            XCTAssertEqual(board.sounds.count, rings ? 2 : 1)
        }
    }

    // MARK: Messages of the user

    private func lost(_ nonces: String..., uncertain: Bool = false) -> [SessionID: [LostSend]] {
        ["term_a": nonces.map { LostSend(nonce: $0, text: "**看一下** 缓存\n第二行", title: "测试", isUncertain: uncertain) }]
    }

    func testAMessageThatNewlyFailedRingsOnce() {
        let (clock, board, herald) = herald()
        herald.follow(lost("old"))
        herald.leave([card(.working)])
        herald.follow(lost("old"))
        clock.advance(5_000)
        XCTAssertTrue(board.posts.isEmpty, "That one was in sight")
        herald.follow(lost("old", "new"))
        clock.advance(1_000)
        XCTAssertTrue(board.posts.isEmpty)
        clock.advance(1_500)
        XCTAssertEqual(board.sounds, ["send.term_a"])
        XCTAssertEqual(board.posts[0].text, "2 条消息没发出去：看一下 缓存")
        XCTAssertEqual(board.posts[0].id, "term_a", "A tap opens its session")
        herald.follow(lost("old", "new"))
        clock.advance(20_000)
        XCTAssertEqual(board.posts.count, 1)
        // A question of the same session stands beside it.
        herald.follow([card(.needsYou, asks: "p")])
        clock.advance(3_000)
        XCTAssertEqual(Set(board.shown.keys), ["term_a", "send.term_a"])
        herald.follow([:])
        XCTAssertEqual(Set(board.shown.keys), ["term_a"], "It was sent again, or taken back")
    }

    func testALateReceiptIsNoNews() {
        let (clock, board, herald) = herald()
        herald.follow([:])
        herald.leave([card(.working)])
        herald.follow(lost("a", uncertain: true))
        clock.advance(1_500)
        herald.follow([:])
        clock.advance(5_000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow(lost("b", uncertain: true))
        clock.advance(3_000)
        XCTAssertEqual(board.posts.map(\.text), ["不确定有没有送到：看一下 缓存"])
        herald.comeBack()
        herald.read("term_a")
        XCTAssertTrue(board.shown.isEmpty)
        for choice in [Herald.Choice.waiting, .none] { XCTAssertNil(Herald.notice(lost("a")["term_a"] ?? [], in: "term_a", card: nil, choice)) }
    }

    /// Away before the phone had read its own record: what stands in it is old.
    func testWhatFailedBeforeTheStart() {
        let (clock, board, herald) = herald()
        herald.leave([card(.working)])
        herald.follow(lost("old"))
        clock.advance(5_000)
        XCTAssertTrue(board.posts.isEmpty)
        herald.follow(lost("old", "new"))
        clock.advance(5_000)
        XCTAssertEqual(board.sounds.count, 1)
    }

    func testANoticeOfTheLastStartGoesWithItsMessage() {
        let clock = ManualClock(), board = Board()
        board.shown = ["send.term_a": Notice(id: "term_a", title: "测试", text: "没发出去", isSend: true), "term_a": Notice(id: "term_a", title: "测试", text: "在等你")]
        board.restored = ["send.term_a": NoticeEvent(isEnd: false, sends: ["a"]), "term_a": NoticeEvent(isEnd: false)]
        let herald = Herald(board: board, clock: clock)
        herald.follow(lost("a"))
        herald.follow([card(.needsYou, asks: "p")])
        XCTAssertEqual(board.shown.count, 2)
        herald.follow([:])
        XCTAssertEqual(Set(board.shown.keys), ["term_a"])
    }

    /// The whole way: written, the app put away, refused by the Mac.
    func testARefusalBehindOtherAppsRings() async throws {
        let rig = Rig(), store = try rig.online(), board = Board(), macs = Macs(store)
        store.lingers = { nil }
        let app = AppModel(store: macs, herald: Herald(board: board, clock: rig.clock))
        app.herald.choice = { .trouble }
        kept += [rig, app]
        let line = rig.current
        line.onWrite = { [weak line] in if $0.type == "ping" { line?.emit(HostMessage(type: "pong", t: $0.t)) } }
        app.sceneChanged(.active)
        let chat = store.conversation(rig.id)
        chat.draft = "look at the cache"
        chat.send(.submit)
        for _ in 0..<10 { await Task.yield() }
        app.sceneChanged(.background)
        let message = try XCTUnwrap(line.sent("send").first)
        line.emit(HostMessage(type: "result", id: rig.id, nonce: message.nonce, status: "rejected", code: "draft", message: "Mac 上还有草稿"))
        for _ in 0..<10 { await Task.yield() }
        rig.clock.advance(2_500)
        XCTAssertEqual(board.sounds, ["send." + rig.id])
        XCTAssertEqual(board.posts.map(\.text), ["没发出去：look at the cache"])
        board.opened?(rig.id)
        app.sceneChanged(.active)
        XCTAssertEqual(app.router.route.session, rig.id)
        XCTAssertEqual(app.router.wantsMessage, message.nonce, "It opens at the message")
        XCTAssertTrue(board.shown.isEmpty)
    }

    /// The answer to a notice says itself what became of it. Two notices for one message would be one too many.
    func testTheAnswerToANoticeIsNotToldTwice() throws {
        let rig = Rig()
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [
            OutgoingItem(id: rig.id, nonce: "a", text: "one", mode: .submit, madeAt: rig.clock.now.linkMilliseconds, delivery: .failed("x"), isNoticeReply: true, agent: .codex),
            OutgoingItem(id: rig.id, nonce: "b", text: "two", mode: .submit, madeAt: rig.clock.now.linkMilliseconds, delivery: .failed("x"), agent: .codex)])
        let store = rig.make()
        XCTAssertEqual(store.lost[rig.id]?.map(\.nonce), ["b"])
        XCTAssertEqual(store.stuck[rig.id]?.failed, 2)
        rig.current.welcome()
        rig.current.inbox([])
        XCTAssertNil(store.stuck[rig.id])
        XCTAssertEqual(store.lost[rig.id]?.map(\.nonce), ["b"], "Its session has been closed on the Mac")
    }

    func testOnlyItsOwnEventMakesANoticeOfAMessage() throws {
        func request(_ identifier: String, _ event: NoticeEvent?) throws -> UNNotificationRequest {
            let content = UNMutableNotificationContent()
            content.categoryIdentifier = "send"
            content.userInfo = ["session": "term_a"]
            if let event { content.userInfo["event"] = try PropertyListEncoder().encode(event) }
            return UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        }
        let event = NoticeEvent(isEnd: false, sends: ["a"])
        XCTAssertEqual(SystemBoard.event(try request("send.term_a", event)), event)
        XCTAssertNil(SystemBoard.event(try request("send.term_a", nil)))
        XCTAssertNil(SystemBoard.event(try request("send.term_b", event)))
    }
}

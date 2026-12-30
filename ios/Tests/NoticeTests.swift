import XCTest
import Observation
import UIKit
import UserNotifications
@testable import HerdrLink

@MainActor final class NoticeTests: XCTestCase {
    private func question(_ rig: Rig, _ prompt: Prompt) -> SessionCard {
        var card = rig.card()
        card.key = "conversation"
        card.state = .needsYou
        card.prompt = prompt
        return card
    }

    func testNoticeShowsTheWholeQuestion() throws {
        var prompt = Samples.approval("p", "first\nsecond")
        prompt.options = [Samples.yes, Samples.no]
        prompt.note = "Environment: local"
        prompt.warning = "warning"
        let notice = try XCTUnwrap(Herald.notice(question(Rig(), prompt), .all))
        XCTAssertEqual(notice.text, "想运行\nfirst\nsecond\n环境：local\nwarning")
    }
}

@MainActor private final class ActionBoard: NoticeBoard {
    var opened: ((SessionID) -> Void)?
    var posts: [Notice] = []
    var dismissed: [NoticeTicket] = []
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void) { dismissed.append(ticket); done() }
    func ask() async {}
    func isDenied() async -> Bool { false }
    func post(_ notice: Notice) { posts.append(notice) }
    func remove(_ ids: [SessionID]) {}
    func clear() {}
}

@MainActor private final class NoticeStage: Backstage {
    var interrupted: ((Bool) -> Void)?
    var powerChanged: (() -> Void)?
    let isSparing = false
    var calls: [String] = []
    func borrow(over: @escaping @MainActor () -> Void) -> Bool { calls.append("borrow"); return true }
    func giveBack() { calls.append("giveBack") }
    func play() -> Bool { calls.append("play"); return true }
    func hush() { calls.append("hush") }
}

// Send the real UIKit delegate message with the state seen at launch, independently of the test host's window.
@objc private final class LaunchApplication: NSObject {
    @objc let applicationState = UIApplication.State.background
    @objc let connectedScenes: Set<UIScene> = []
}

@objc private protocol LaunchCallback {
    @objc(application:didFinishLaunchingWithOptions:)
    func finishLaunching(_ application: LaunchApplication, options: NSDictionary?) -> Bool
}

extension NoticeTests {
    func testOrdinaryLaunchKeepsTheConnectionInFrontBeforeTheFirstScene() throws {
        let rig = Rig(), store = try rig.online(), macs = Macs(store), stage = NoticeStage()
        macs.awake = Awake(stage: stage, clock: rig.clock)
        let app = AppModel(store: macs), socket = rig.current, flushes = rig.disk.flushes
        let delegate = LinkAppDelegate()
        delegate.model = app
        XCTAssertEqual((delegate as AnyObject).finishLaunching?(LaunchApplication(), options: nil), true)
        XCTAssertEqual(rig.disk.flushes, flushes)
        XCTAssertTrue(store.accepts)
        XCTAssertFalse(app.isBehind)
        app.sceneChanged(.inactive)
        app.sceneChanged(.active)
        XCTAssertTrue(store.accepts)
        XCTAssertTrue(socket.sent("ping").isEmpty)
        XCTAssertTrue(stage.calls.isEmpty)
        XCTAssertFalse(try XCTUnwrap(macs.awake).isAway)
    }

    func testCapturedPromptsAndEveryOfferedWord() throws {
        // Captures not named here have a draft, diff, plan, multiple selection, missing text,
        // or a body too large to show with the buttons.
        let groups: [(String, [Int])] = [
            ("option.1 option.2", [8,37,46,86,92,124,129,140]),
            ("option.1 option.2 option.3", [66,90,157]),
            ("option.1 option.2 option.3 write", [31]),
            ("option.1 option.2 write", [20,47,48,50,133,149,150]),
            ("option.1 option.3", [7,39,54,58,117,144,155,158]),
            ("option.1 option.4", [38,57]), ("option.3", [154]), ("write", [17,62])
        ]
        var expected: [String: [String]] = [:]
        for (actions, captures) in groups {
            for id in captures { expected["cap-\(id)"] = actions.components(separatedBy: " ") }
        }
        let rig = Rig()
        XCTAssertGreaterThan(CapturedPrompt.all.count, 140)
        for captured in CapturedPrompt.all {
            guard let p = captured.prompt else { continue }
            var card = question(rig, p)
            card.agent = captured.agent
            let notice = try XCTUnwrap(Herald.notice(card, .all))
            XCTAssertEqual(notice.buttons.map(\.id), expected[p.id] ?? [], p.id)
            if notice.buttons.isEmpty { XCTAssertNil(notice.target); continue }
            let ask = Ask(p, agent: card.agent), choices = PromptChoices(p)
            var words = [ask.lead, ask.body] + ask.code + ask.notes + choices.remarks(in: p)
            words += [ask.step, ask.warning].compactMap { $0 }
            words += ask.replies.flatMap { [$0.question, $0.answer] }
            words += choices.wider.flatMap { [$0.label, OptionWords.meaning($0)].compactMap { $0 } }
            if p.kind != .approval {
                for option in p.options {
                    let label = OptionWords.recommended(choices.label(option, in: p))
                    words.append(label.text)
                    if label.isRecommended { words.append("推荐") }
                    if let hint = OptionWords.hint(option, in: p) { words.append(hint) }
                }
            }
            for word in words where !word.isEmpty { XCTAssertTrue(notice.text.contains(word), p.id) }
            for option in p.options where option.role == .acceptMore {
                XCTAssertFalse(notice.buttons.contains { $0.id == "option." + option.id })
            }
        }
    }

    func testLimitsWarningsAndOptionCollisions() throws {
        let rig = Rig()
        var p = Prompt(id: "q", fp: "f", kind: .choice, title: "?", options: [], freeText: true, assurance: .checked)
        func offer() -> Notice { Herald.notice(question(rig, p), .waiting)! }
        XCTAssertEqual(offer().buttons, [.write])
        for i in 1...4 { p.options.append(.init(id: String(i), label: String(i), role: .neutral)) }
        XCTAssertEqual(offer().buttons.map(\.label), ["1","2","3","4"])
        XCTAssertTrue(offer().text.hasSuffix("\n想自己写，点开会话。"))
        p.options.append(.init(id: "5", label: "5", role: .neutral))
        XCTAssertTrue(offer().buttons.isEmpty)
        p.options.removeLast(3)
        let forty = String(repeating: "a", count: 40)
        p.options[0].label = forty + "b"
        p.options[1].label = forty + "c"
        XCTAssertTrue(offer().buttons.isEmpty)
        p.options[1].label = "two"
        XCTAssertEqual(offer().buttons.first?.label, forty)
        XCTAssertTrue(offer().text.contains(forty + "b"))
        p.flip = ["next"]; XCTAssertTrue(offer().buttons.isEmpty)
        p.flip = nil; p.more = true; XCTAssertTrue(offer().buttons.isEmpty)
        p.more = nil; p.multi = true; XCTAssertTrue(offer().buttons.isEmpty)
        p.multi = nil; p.note = "Draft: unfinished"; XCTAssertTrue(offer().buttons.isEmpty)
        p = Samples.approval("q", "test")
        p.options = [Samples.yes, Samples.no]
        p.freeText = true
        XCTAssertEqual(offer().buttons.map(\.label), ["批准","拒绝"])
        p.warning = "!"
        XCTAssertEqual(offer().buttons.map(\.label), ["拒绝"])
        XCTAssertTrue(offer().buttons[0].destructive)
        p.kind = .menu; XCTAssertTrue(offer().buttons.isEmpty)
        XCTAssertTrue(Notice.fits(String(repeating: "界", count: 190)))
        XCTAssertFalse(Notice.fits(String(repeating: "界", count: 191)))
        XCTAssertTrue(Notice.fits(String(repeating: "x", count: 380)))
        XCTAssertFalse(Notice.fits(String(repeating: "x", count: 381)))
        XCTAssertFalse(Notice.fits(String(repeating: "\n", count: 10)))
    }

    private func inbox() throws -> NoticeInbox {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        addTeardownBlock { try? FileManager.default.removeItem(at: folder) }
        return NoticeInbox(folder: folder)
    }

    private func response(_ card: SessionCard, mac: AppStore, button: String = "write", words: String? = "answer") throws -> NoticeResponse {
        let notice = try XCTUnwrap(Herald.notice(card, .all))
        let ticket = try NoticeTicket(mac: XCTUnwrap(mac.ownerForNotice()), target: XCTUnwrap(notice.target))
        return NoticeResponse(ticket: ticket, button: button, words: words, title: notice.title, place: notice.place)
    }

    private var written: Prompt {
        Prompt(id: "q", fp: "f", kind: .text, title: "?", options: [], freeText: true, assurance: .bound)
    }

    private func listen(_ app: AppModel, _ rig: Rig, _ ledger: NoticeInbox, _ board: ActionBoard,
                        hasScene: @escaping () -> Bool = { false }) throws -> (NoticeResponse, @escaping () -> Void) -> Void {
        let actions = NoticeActions(app.store, herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
        app.listenForNoticeActions(actions, hasScene: hasScene)
        return try XCTUnwrap(app.herald.acted)
    }

    func testChangedAnsweredAndRememberedCardsReturnOnlyToOriginalRecipient() throws {
        for change in ["question","fp","same fp","key","agent","answered elsewhere","already answered","remembered"] {
            let rig = Rig(), store = try rig.online(), shown = question(rig, written)
            rig.current.inbox([shown])
            let response = try response(shown, mac: store)
            let board = ActionBoard(), ledger = try inbox()
            let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
            var card = shown
            switch change {
            case "question": card.prompt?.id = "next"
            case "fp": card.prompt?.fp = "next"
            case "same fp": card.prompt?.title = "changed"
            case "key": card.key = "other"
            case "agent": card.agent = .claude
            case "already answered":
                _ = store.answer(written, in: rig.id, with: .text("before"))
                rig.current.result(try XCTUnwrap(rig.current.sent("answer").last))
            case "answered elsewhere": card.prompt = nil; card.state = .working
            default: break
            }
            rig.current.inbox([card])
            if change == "remembered" { rig.current.emit(HostMessage(type: "inbox", stale: true)) }
            let sent = change == "already answered" ? 1 : 0
            XCTAssertEqual(rig.current.sent("answer").count, sent, change)
            var finished = 0
            try ledger.issue(response.nonce)
            actions.receive(response) { finished += 1 }
            rig.clock.advance(25_100)
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("answer") }.count, sent, change)
            XCTAssertEqual(finished, 1, change)
            XCTAssertEqual(board.posts.count, 1, change)
            XCTAssertTrue(board.posts[0].buttons.isEmpty)
            XCTAssertEqual(rig.disk.record?.drafts[rig.id], "answer")
            XCTAssertEqual(rig.disk.record?.recipients?[rig.id], response.target.owner)
        }
    }

    func testColdActionWaitsForRestoreAndFreshInboxOrTimesOut() throws {
        for online in [true, false] {
            let previous = Rig(), original = try previous.online(), card = question(previous, written)
            previous.current.inbox([card])
            let response = try response(card, mac: original)
            let rig = Rig()
            rig.disk.record = previous.disk.record
            rig.disk.record?.focus = card.id
            rig.disk.snapshot = InboxCache(address: rig.address, sessions: [card], inboxAt: rig.clock.now)
            rig.disk.holdLoad = true
            let cold = rig.make(), macs = Macs(cold), board = ActionBoard(), ledger = try inbox()
            let app = AppModel(store: macs), stage = NoticeStage()
            macs.awake = Awake(stage: stage, clock: rig.clock)
            let receive = try listen(app, rig, ledger, board)
            var finished = 0
            try ledger.issue(response.nonce)
            app.recoverNoticeWords()
            receive(response) { finished += 1 }
            XCTAssertTrue(app.isBehind)
            XCTAssertTrue(app.router.isBehind)
            XCTAssertEqual(ledger.remaining().count, 1)
            rig.clock.advance(2_000)
            rig.disk.finishLoad?()
            XCTAssertTrue(rig.sockets.isEmpty)
            rig.clock.advance(200)
            let channel = try XCTUnwrap(rig.sockets.last)
            channel.welcome()
            XCTAssertNil(try XCTUnwrap(channel.sent("hello").first).open)
            XCTAssertFalse(cold.accepts)
            XCTAssertFalse(cold.delivers)
            XCTAssertTrue(channel.sent("answer").isEmpty)
            if !online { rig.clock.advance(18_000) }
            channel.inbox([card])
            rig.clock.advance(200)
            if online {
                let message = try XCTUnwrap(channel.sent("answer").first)
                XCTAssertEqual(message.text, "answer")
                XCTAssertEqual(rig.disk.record?.answers?[response.nonce]?.text, "answer")
                channel.result(message)
            }
            rig.clock.advance(28_000)
            XCTAssertEqual(finished, 1)
            XCTAssertEqual(channel.sent("answer").count, online ? 1 : 0)
            XCTAssertEqual(board.posts.map(\.text), online ? [] : [NoticeOutcome.offline.words!])
            XCTAssertEqual(rig.disk.record?.drafts[rig.id], online ? nil : "answer")
            XCTAssertTrue(channel.sent("feed.open").isEmpty)
            XCTAssertTrue(ledger.remaining().isEmpty)
            XCTAssertTrue(stage.calls.isEmpty)
            XCTAssertTrue(app.isBehind)
        }
    }

    func testOpeningTheAppWhileAHeadlessAnswerIsInFlight() throws {
        let rig = Rig(), store = try rig.online(), macs = Macs(store), stage = NoticeStage()
        macs.awake = Awake(stage: stage, clock: rig.clock)
        let app = AppModel(store: macs), board = ActionBoard(), ledger = try inbox()
        app.herald.choice = { .none }
        let receive = try listen(app, rig, ledger, board), card = question(rig, written), socket = rig.current
        socket.inbox([card])
        let response = try response(card, mac: store), flushes = rig.disk.flushes
        try ledger.issue(response.nonce)
        var finished = 0
        receive(response) { finished += 1 }
        receive(response) { finished += 1 }
        XCTAssertEqual(rig.disk.flushes, flushes + 1)
        XCTAssertTrue(app.isBehind)
        XCTAssertFalse(store.accepts)
        socket.emit(HostMessage(type: "pong", t: try XCTUnwrap(socket.sent("ping").last?.t)))
        rig.clock.advance(100)
        let answer = try XCTUnwrap(socket.sent("answer").first)
        XCTAssertTrue(store.noticeReady(response))
        XCTAssertFalse(store.delivers)
        XCTAssertEqual(finished, 0)

        app.sceneChanged(.inactive)
        app.sceneChanged(.active)
        socket.emit(HostMessage(type: "pong", t: try XCTUnwrap(socket.sent("ping").last?.t)))
        XCTAssertFalse(app.isBehind)
        XCTAssertFalse(app.router.isBehind)
        XCTAssertTrue(store.accepts)
        XCTAssertFalse(store.noticeReady(response))
        socket.result(answer)
        rig.clock.advance(200)
        XCTAssertEqual(finished, 2)
        XCTAssertEqual(socket.sent("answer").count, 1)
        XCTAssertTrue(board.posts.isEmpty)
        XCTAssertTrue(stage.calls.isEmpty)
        XCTAssertFalse(app.isBehind)
        XCTAssertFalse(try XCTUnwrap(macs.awake).isAway)
    }

    func testEmptyIntakeSkipsTheStoreAndWordsArrivingDuringSlowRestoreSurvive() async throws {
        let previous = Rig(), original = try previous.online(), card = question(previous, written)
        let response = try response(card, mac: original)
        let rig = Rig(), ledger = try inbox(), board = ActionBoard()
        rig.disk.record = previous.disk.record
        rig.disk.holdLoad = true
        let cold = rig.make(), app = AppModel(store: cold)
        let receive = try listen(app, rig, ledger, board)
        try ledger.issue(response.nonce)
        var inspectedStore = false
        withObservationTracking { app.recoverNoticeWords() } onChange: {
            MainActor.assumeIsolated { inspectedStore = true }
        }
        var finished = 0
        receive(response) { finished += 1 }
        rig.clock.advance(25_100)
        XCTAssertEqual(finished, 1)
        XCTAssertEqual(ledger.remaining().first?.words, response.words)
        rig.disk.finishLoad?()
        XCTAssertFalse(inspectedStore)
        if !cold.drafts.contains(card.id) {
            let recovered = expectation(description: "Words returned to the restored Mac")
            withObservationTracking { _ = cold.drafts } onChange: { recovered.fulfill() }
            await fulfillment(of: [recovered], timeout: 2)
        }
        XCTAssertEqual(rig.disk.record?.drafts[card.id], response.words)
        XCTAssertEqual(rig.disk.record?.recipients?[card.id], response.target.owner)
        XCTAssertTrue(ledger.remaining().isEmpty)
        XCTAssertTrue(rig.sockets.isEmpty)
        XCTAssertEqual(board.posts.map(\.text), [NoticeOutcome.offline.words!])
        XCTAssertTrue(app.isBehind)
    }

    func testNoticeWithAConnectingOrPreviouslyActiveSceneKeepsTheConnectionInFront() throws {
        for previouslyActive in [false, true] {
            let rig = Rig(), store = try rig.online(), macs = Macs(store), stage = NoticeStage()
            macs.awake = Awake(stage: stage, clock: rig.clock)
            let app = AppModel(store: macs), board = ActionBoard(), ledger = try inbox()
            app.herald.choice = { .none }
            let receive = try listen(app, rig, ledger, board) { !previouslyActive }
            if previouslyActive { app.sceneChanged(.active) }
            app.sceneChanged(.inactive)
            let card = question(rig, written), socket = rig.current
            socket.inbox([card])
            let response = try response(card, mac: store), flushes = rig.disk.flushes
            try ledger.issue(response.nonce)
            var finished = false
            receive(response) { finished = true }
            XCTAssertEqual(rig.disk.flushes, flushes)
            XCTAssertTrue(store.accepts)
            socket.result(try XCTUnwrap(socket.sent("answer").first))
            rig.clock.advance(100)
            XCTAssertTrue(finished)
            XCTAssertTrue(stage.calls.isEmpty)
            XCTAssertFalse(app.isBehind)
        }
    }

    func testEndReplyBindsToConversationAndNeverRepeatsAnUnknownResult() throws {
        for outcome in ["delivered","rejected","unknown","timeout","other owner"] {
            let rig = Rig(), store = try rig.online(), board = ActionBoard(), ledger = try inbox()
            var card = rig.card()
            card.state = .done; card.end = "end"; card.key = "first"
            let reply = try response(card, mac: store, button: "reply", words: "reply")
            card.state = .working; card.end = nil
            if outcome == "other owner" { card.key = "second" }
            rig.current.inbox([card])
            let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
            try ledger.issue(reply.nonce)
            var finished = 0
            actions.receive(reply) { finished += 1 }
            actions.receive(reply) { finished += 1 }
            let sends = rig.current.sent("send")
            let expected = outcome == "other owner" ? 0 : 1
            XCTAssertEqual(sends.count, expected, outcome)
            if outcome != "other owner" {
                let message = try XCTUnwrap(sends.first)
                XCTAssertEqual(message.mode, .submit)
                XCTAssertEqual(message.key, "first")
                XCTAssertEqual(message.agent, .codex)
                XCTAssertNil(message.files)
                if outcome != "timeout" { rig.current.result(message, outcome) }
            }
            rig.clock.advance(40_000)
            actions.receive(reply) { finished += 1 }
            XCTAssertEqual(finished, 3)
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }.count, expected, outcome)
            XCTAssertEqual(board.posts.count, outcome == "delivered" ? 0 : 1)
            XCTAssertEqual(rig.disk.record?.drafts[rig.id], outcome == "other owner" ? "reply" : nil)
            if outcome == "other owner" {
                XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
                XCTAssertEqual(rig.disk.record?.recipients?[rig.id], reply.target.owner)
            }
            if outcome == "unknown" || outcome == "timeout" {
                XCTAssertEqual(board.posts.first?.text, NoticeOutcome.unknown.words)
                XCTAssertEqual(rig.disk.record?.outbox.first { $0.nonce == reply.nonce }?.delivery, .unknown)
                XCTAssertFalse(store.uncertainDraft(in: rig.id))
            }
        }
    }

    func testCrashBeforeOrAfterJournalHandoffRecoversWithoutWriting() throws {
        for journaled in [false, true] {
            let rig = Rig(), store = try rig.online(), board = ActionBoard(), ledger = try inbox()
            var card = question(rig, written)
            card.state = .done; card.end = "end"; card.prompt = nil
            rig.current.inbox([card])
            let reply = try response(card, mac: store, button: "reply", words: "once")
            try ledger.issue(reply.nonce)
            try ledger.save(reply)
            if journaled {
                store.borrowNotice(reply)
                // The process can stop after the reservation and before the socket accepts it.
                var reserved: PhoneRecord?
                rig.current.onWrite = { _ in reserved = rig.disk.record }
                _ = store.replyToNotice(reply, inbox: ledger)
                XCTAssertNil(ledger.remaining().first?.words)
                XCTAssertEqual(ledger.remaining().first?.handed, true)
                rig.disk.record = try XCTUnwrap(reserved)
                XCTAssertEqual(rig.disk.record?.answers?[reply.nonce]?.text, "once")
                XCTAssertEqual(rig.disk.record?.noticeReceipts?[reply.nonce]?.outcome, .waiting)
            }
            let restart = Rig()
            restart.disk.record = rig.disk.record
            let cold = restart.make(), channel = restart.current
            channel.welcome(); channel.inbox([card])
            let actions = NoticeActions(Macs(cold), herald: Herald(board: board), clock: restart.clock, inbox: ledger, backgroundTasks: false)
            actions.recover()
            if journaled {
                XCTAssertTrue(channel.sent("outcome").contains { $0.nonces?.contains(reply.nonce) == true })
                channel.emit(HostMessage(type: "result", id: rig.id, nonce: reply.nonce, status: "rejected", code: "gone"))
            }
            restart.clock.advance(26_000)
            XCTAssertTrue(channel.sent("send").isEmpty)
            XCTAssertEqual(restart.disk.record?.drafts[rig.id], journaled ? nil : "once")
            XCTAssertEqual(restart.disk.record?.outbox.first { $0.nonce == reply.nonce }?.delivery, journaled ? .unknown : nil)
            XCTAssertEqual(board.posts.count, 1)
            XCTAssertTrue(ledger.remaining().isEmpty)
        }
    }

    func testBackgroundLeaseGrantsOnlyItsOneWriteAndOutcome() {
        for type in ["answer","send"] {
            let rig = Rig(), line = Connection(clock: rig.clock, path: rig.path, jitter: { 0 })
            let channel = TestChannel()
            line.start(monitor: false) { channel }
            line.scene(.background)
            line.borrowNotice("one", type: type)
            channel.welcome()
            XCTAssertFalse(line.isInFront)
            XCTAssertFalse(line.writable)
            XCTAssertFalse(line.delivers)
            for forbidden in ["hello","ping","send","answer","stop","close","rename","launch","outcome","history.list","resume",
                              "feed.open","feed.close","feed.peek","feed.before","feed.detail","feed.picture","crew.detail",
                              "term.open","term.close","term.key","term.history","term.scroll","term.size","term.text",
                              "engine.list","engine.set","commands.list","usage.refresh","inbox.refresh","node.allow","look.set","look.get","look.picture","file.put",
                              "web.open","web.file","web.watch","preview.open","other"] where forbidden != type {
                XCTAssertFalse(line.writeNotice(PhoneMessage(type: forbidden, nonce: "one")), forbidden)
                XCTAssertFalse(line.send(PhoneMessage(type: forbidden, nonce: "one")), forbidden)
            }
            XCTAssertFalse(line.send(PhoneMessage(type: type, nonce: "one")))
            XCTAssertFalse(line.send(PhoneMessage(type: "outcome", nonces: ["one","two"])))
            XCTAssertFalse(line.writeNotice(PhoneMessage(type: type, nonce: "other")))
            XCTAssertTrue(line.writeNotice(PhoneMessage(type: type, nonce: "one")))
            XCTAssertFalse(line.writeNotice(PhoneMessage(type: type, nonce: "one")))
            XCTAssertTrue(line.send(PhoneMessage(type: "outcome", nonces: ["one"])))
            line.endNotice("one")
            XCTAssertFalse(line.send(PhoneMessage(type: "outcome", nonces: ["one"])))
            line.borrowNotice("two", type: type)
            line.scene(.active)
            XCTAssertFalse(line.writeNotice(PhoneMessage(type: type, nonce: "two")))
        }
    }

    func testConcurrentCategoriesKeepLabelsAndHiddenPreviewsAcrossRestart() throws {
        let reject = NoticeButton(id: "option.2", label: "拒绝", destructive: true)
        let first = SystemBoard.kind("notice.a", end: false, buttons: [reject, .write])
        let second = SystemBoard.kind("notice.b", end: true, buttons: [.reply])
        let a = SystemBoard.registered([:], keeping: [], adding: first)
        let both = SystemBoard.registered(a, keeping: [first.identifier], adding: second)
        let restarted = SystemBoard.registered(both, keeping: [first.identifier, second.identifier])
        XCTAssertEqual(restarted[first.identifier]?.actions.map(\.title), ["拒绝","写一句"])
        XCTAssertEqual(restarted[second.identifier]?.actions.map(\.title), ["回复"])
        XCTAssertEqual(first.actions[0].options, [.authenticationRequired, .destructive])
        XCTAssertEqual(first.actions[1].options, [.authenticationRequired])
        XCTAssertEqual((first.actions[1] as? UNTextInputNotificationAction)?.textInputButtonTitle, "发送")
        XCTAssertEqual(second.actions[0].options, [.authenticationRequired])
        XCTAssertEqual(first.hiddenPreviewsBodyPlaceholder, "有会话在等你")
        XCTAssertEqual(second.hiddenPreviewsBodyPlaceholder, "有会话结束了")
        let remaining = SystemBoard.registered(restarted, keeping: [second.identifier])
        XCTAssertEqual(Set(remaining.keys), ["wait","end",second.identifier])
    }

    func testRestoresOldTicketsAndNoticesWithoutButtons() throws {
        let rig = Rig(), store = try rig.online(), waiting = question(rig, written)
        var done = rig.card()
        done.state = .done
        done.key = "conversation"
        done.end = "before"
        for card in [waiting, done] {
            let ticket = try response(card, mac: store).ticket
            let content = UNMutableNotificationContent()
            content.categoryIdentifier = "notice." + ticket.nonce
            content.userInfo = ["session": card.id, "ticket": try PropertyListEncoder().encode(ticket)]
            let request = UNNotificationRequest(identifier: card.id, content: content, trigger: nil)
            let restored = try XCTUnwrap(SystemBoard.event(request))
            XCTAssertEqual(restored.mac, ticket.mac)
            XCTAssertTrue(restored.matches(card))
            var other = card
            other.end = "after"
            other.prompt?.fp = "after"
            XCTAssertFalse(restored.matches(other))
            content.categoryIdentifier = card.end == nil ? "wait" : "end"
            content.userInfo = ["session": card.id]
            let plain = UNNotificationRequest(identifier: card.id, content: content, trigger: nil)
            let legacy = try XCTUnwrap(SystemBoard.event(plain))
            XCTAssertTrue(legacy.matches(card))
            XCTAssertFalse(legacy.matches(rig.card()))
            content.userInfo["event"] = try PropertyListEncoder().encode(restored)
            let fallback = UNNotificationRequest(identifier: card.id, content: content, trigger: nil)
            XCTAssertEqual(SystemBoard.event(fallback), restored)
        }
    }
}

extension NoticeTests {
    func testEndKindsAndMissingIdentity() {
        let rig = Rig()
        var card = rig.card()
        card.state = .done; card.key = "conversation"; card.end = "end"
        for outcome in [nil, SessionCard.Outcome.stopped, .failed, .limit] {
            card.outcome = outcome
            XCTAssertEqual(Herald.notice(card, .all)?.buttons, outcome == .limit ? [] : [.reply])
        }
        card.outcome = nil; card.key = nil
        XCTAssertEqual(Herald.notice(card, .all)?.buttons, [])
        card.key = "key"; card.end = nil
        XCTAssertEqual(Herald.notice(card, .all)?.buttons, [])
    }

    func testDeadlineCompletesOnceAndEndsTheWritePermission() throws {
        let rig = Rig(), store = try rig.online(), board = ActionBoard(), ledger = try inbox()
        var card = question(rig, written)
        card.lastItem = "new"
        rig.current.inbox([card])
        store.scene(.background)
        rig.clock.advance(3_100)
        let response = try response(card, mac: store)
        let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
        var finished = 0
        try ledger.issue(response.nonce)
        actions.receive(response) { finished += 1 }
        rig.clock.advance(19_000)
        let socket = rig.current
        socket.welcome()
        socket.inbox([card])
        rig.clock.advance(200)
        XCTAssertEqual(socket.sent("answer").count, 1)
        XCTAssertTrue(store.isUnread(card.id))
        XCTAssertTrue(socket.sent("feed.open").isEmpty)
        XCTAssertEqual(finished, 0)
        rig.clock.advance(6_000)
        XCTAssertEqual(finished, 1)
        XCTAssertFalse(store.noticeReady(response))
        XCTAssertTrue(socket.ended)
        XCTAssertEqual(board.posts.map(\.text), [NoticeOutcome.unknown.words!])
        socket.result(try XCTUnwrap(socket.sent("answer").first))
        rig.clock.advance(25_000)
        XCTAssertEqual(finished, 1)
        XCTAssertEqual(socket.sent("answer").count, 1)
    }

    func testOldTicketSurvivesUntilUsedAndReceiptsHaveBounds() throws {
        let rig = Rig(), store = try rig.online(), ledger = try inbox()
        let response = try response(question(rig, written), mac: store)
        try ledger.issue(response.nonce)
        let later = Date().addingTimeInterval(70 * 24 * 3600)
        ledger.prune(keeping: ["notice." + response.nonce], now: later)
        XCTAssertTrue(try ledger.issued(response.nonce))
        ledger.prune(keeping: [], now: later)
        XCTAssertTrue(try ledger.issued(response.nonce))
        XCTAssertTrue(try ledger.consume(response.nonce))
        XCTAssertFalse(try ledger.issued(response.nonce))
        var record = PhoneRecord(address: rig.address)
        let now = rig.clock.now
        for index in 0..<300 { record.rememberNotice(String(index), .delivered, now: now.addingTimeInterval(Double(index))) }
        XCTAssertEqual(record.noticeReceipts?.count, 256)
        record.trimNoticeReceipts(now: later)
        XCTAssertEqual(record.noticeReceipts?.count, 0)
        let legacy = try JSONDecoder().decode(PhoneRecord.self, from: JSONEncoder().encode(PhoneRecord(address: rig.address)))
        XCTAssertNil(legacy.noticeReceipts)
    }
}

extension NoticeTests {
    func testTwoMacsWithTheSameSessionNameAnswerOnTheirOwnSocket() throws {
        let a = Rig(), b = Rig(), diskA = TestDisk(), diskB = TestDisk()
        diskA.record = PhoneRecord(address: a.address)
        diskB.record = PhoneRecord(address: "100.95.2.4")
        let first = a.make(disk: diskA)
        let second = AppStore(clock: b.clock, path: b.path, disk: diskB, scope: "m2.", jitter: { 0 }) { _ in
            let socket = TestChannel()
            b.sockets.append(socket)
            return socket
        }
        let stores = Macs(MacShelf(folders: { ["first","second"] }, make: { $0 == "first" ? first : second }))
        let board = ActionBoard(), ledger = try inbox()
        let actions = NoticeActions(stores, herald: Herald(board: board), clock: a.clock, inbox: ledger, backgroundTasks: false)
        let card = question(a, written)
        a.current.welcome(); a.current.inbox([card])
        b.current.welcome(); b.current.inbox([card])
        XCTAssertEqual(stores.sessions.map(\.id), [a.id, "m2." + a.id])
        for (index, mac) in stores.all.enumerated() {
            let response = try response(stores.sessions[index], mac: mac, words: String(index))
            try ledger.issue(response.nonce)
            actions.receive(response) {}
        }
        XCTAssertEqual(a.current.sent("answer").map(\.text), ["0"])
        XCTAssertEqual(b.current.sent("answer").map(\.text), ["1"])
        XCTAssertEqual(b.current.sent("answer").map(\.id), [b.id])
        XCTAssertNotEqual(diskA.record?.noticeOwner, diskB.record?.noticeOwner)
    }
}

extension NoticeTests {
    func testReceiptAgingCannotReturnDeliveredWordsAfterACrash() throws {
        let rig = Rig(), store = try rig.online(), ledger = try inbox(), board = ActionBoard()
        var card = rig.card()
        card.key = "original"; card.end = "end"; card.state = .done
        rig.current.inbox([card])
        let reply = try response(card, mac: store, button: "reply", words: "once")
        try ledger.issue(reply.nonce)
        try ledger.save(reply)
        store.borrowNotice(reply)
        _ = store.replyToNotice(reply, inbox: ledger)
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
        // A crash before notification cleanup, then recovery after receipt retention.
        let restart = Rig()
        restart.clock.advance(31 * 24 * 3600 * 1000)
        restart.disk.record = rig.disk.record
        let cold = restart.make()
        XCTAssertNil(cold.noticeOutcome(reply))
        let actions = NoticeActions(Macs(cold), herald: Herald(board: board), clock: restart.clock, inbox: ledger, backgroundTasks: false)
        actions.recover()
        XCTAssertTrue(restart.current.sent("send").isEmpty)
        XCTAssertNil(restart.disk.record?.drafts[rig.id])
        XCTAssertTrue(ledger.remaining().isEmpty)
    }
}

extension NoticeTests {
    func testRedactionAllowsOnlyAnExplicitRefusal() throws {
        let rig = Rig()
        var p = Samples.approval("q", "echo [已隐藏]")
        p.options = [Samples.yes, Samples.no]
        p.freeText = true
        func buttons() -> [NoticeButton] { Herald.notice(question(rig, p), .all)!.buttons }
        XCTAssertEqual(buttons(), [.init(id: "option." + Samples.no.id, label: "拒绝", destructive: true)])
        p.kind = .choice
        XCTAssertEqual(buttons(), [.init(id: "option." + Samples.no.id, label: "拒绝", destructive: true)])
        p.options = [Samples.yes]
        XCTAssertTrue(buttons().isEmpty)
        p = written
        p.note = "[已隐藏]"
        XCTAssertTrue(buttons().isEmpty)
    }

    func testInlineEditsAndMultiPageOrUnreadableStepsHaveNoButtons() throws {
        let rig = Rig()
        let capture = try XCTUnwrap(CapturedPrompt.all.first { $0.prompt?.id == "cap-13" })
        let edit = try XCTUnwrap(capture.prompt)
        XCTAssertFalse(Ask(edit, agent: capture.agent).code.isEmpty)
        var card = question(rig, edit)
        card.agent = capture.agent
        XCTAssertTrue(try XCTUnwrap(Herald.notice(card, .all)).buttons.isEmpty)
        var p = written
        for step in ["1/1", "1/2", "2/2", "?", ""] {
            p.step = step
            XCTAssertEqual(Herald.notice(question(rig, p), .all)?.buttons, step == "1/1" ? [.write] : [], step)
        }
    }

    func testInvisibleFormattingInBodyOrOptionDisablesAllActions() {
        let rig = Rig()
        let scalars = [0x00AD, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF]
        for scalar in scalars {
            let hidden = "a" + String(UnicodeScalar(scalar)!) + "b"
            var p = written
            p.title = hidden
            XCTAssertEqual(Herald.notice(question(rig, p), .all)?.buttons, [], String(scalar))
            p.title = "?"
            p.kind = .choice
            p.options = [.init(id: "1", label: hidden, role: .neutral)]
            XCTAssertEqual(Herald.notice(question(rig, p), .all)?.buttons, [], String(scalar))
        }
        for text in ["👩🏽‍💻", "👨‍👩‍👦", "🏳️‍🌈"] {
            var p = written
            p.title = text
            XCTAssertEqual(Herald.notice(question(rig, p), .all)?.buttons, [.write])
        }
        for text in ["👩‍", "a‍💻", "👩‍a", "1‍2", "👩‍‍💻"] {
            var p = written
            p.title = text
            XCTAssertEqual(Herald.notice(question(rig, p), .all)?.buttons, [])
        }
    }

    func testEndReplyOutboxHandlesEchoDroppedAndLateDeliveryAfterRestart() throws {
        for result in ["delivered", "echo", "early echo", "early text echo", "unknown", "timeout", "rejected"] {
            let rig = Rig(), store = try rig.online(), ledger = try inbox(), board = ActionBoard()
            var card = rig.card()
            card.state = .done; card.key = "original"; card.end = "end"
            let socket = rig.current
            socket.inbox([card])
            let reply = try response(card, mac: store, button: "reply", words: "once")
            let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
            try ledger.issue(reply.nonce)
            var completions = 0
            actions.receive(reply) { completions += 1 }
            let sent = try XCTUnwrap(socket.sent("send").first)
            let early = result == "early echo" || result == "early text echo"
            let echo = FeedItem(id: "echo", kind: .user, at: rig.clock.now.linkMilliseconds, text: "once", nonce: result == "early text echo" ? nil : reply.nonce)
            if early {
                store.conversation(rig.id).open()
                socket.snapshot(rig.id, items: [echo])
            }
            if result == "timeout" { rig.clock.advance(25_100) }
            else { socket.result(sent, result == "echo" || early ? "delivered" : result) }
            rig.clock.advance(200)
            XCTAssertEqual(completions, 1, result)
            XCTAssertNil(rig.disk.record?.drafts[rig.id])
            XCTAssertNil(rig.disk.record?.answers?[reply.nonce])
            if early {
                XCTAssertFalse(rig.disk.record?.outbox.contains { $0.nonce == reply.nonce } == true)
                continue
            }
            let item = try XCTUnwrap(rig.disk.record?.outbox.first { $0.nonce == reply.nonce }, result)
            XCTAssertEqual(item.id, card.id)
            XCTAssertEqual(item.text, "once")
            XCTAssertEqual(item.madeAt, sent.madeAt)
            XCTAssertEqual(item.agent, card.agent)
            XCTAssertEqual(item.key, card.key)
            XCTAssertFalse(item.active)
            let restart = Rig()
            restart.disk.record = rig.disk.record
            let restored = restart.make(), next = restart.current
            next.welcome(); next.inbox([card])
            switch result {
            case "unknown", "timeout":
                XCTAssertEqual(item.delivery, .unknown)
                XCTAssertEqual(next.sent("outcome").contains { $0.nonces?.contains(reply.nonce) == true }, result == "timeout")
                next.result(sent, "unknown")
                next.result(sent, "delivered")
                XCTAssertEqual(restart.disk.record?.outbox.first?.delivery, .delivered)
            case "delivered":
                XCTAssertTrue(item.awaitsRecord)
                next.emit(HostMessage(type: "result", id: card.id, nonce: reply.nonce, status: "rejected", late: true, code: "dropped"))
                XCTAssertEqual(restart.disk.record?.outbox.first?.delivery, .failed("打断时它还在排队，没有被读到"))
                XCTAssertEqual(restored.recovery(reply.nonce, in: card.id), .retry)
            case "echo":
                XCTAssertTrue(item.awaitsRecord)
                restored.conversation(rig.id).open()
                next.snapshot(rig.id, items: [echo])
                XCTAssertTrue(restart.disk.record?.outbox.isEmpty == true)
            default:
                XCTAssertEqual(item.delivery, .failed("请求已变化"))
                XCTAssertEqual(restored.recovery(reply.nonce, in: card.id), .retry)
            }
            restart.clock.advance(26_000)
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("send") }.count, 1)
            XCTAssertTrue(restart.sockets.flatMap { $0.sent("send") }.isEmpty)
        }
    }

    func testFailureDismissesOnlyItsTicketAndToastsInFront() async throws {
        let rig = Rig(), store = try rig.online(), board = ActionBoard(), herald = Herald(board: board)
        let first = try response(question(rig, written), mac: store)
        var other = written
        other.id = "next"
        let second = try response(question(rig, other), mac: store)
        XCTAssertEqual(first.target.session, second.target.session)
        XCTAssertNotEqual(first.nonce, second.nonce)
        func request(_ response: NoticeResponse) -> UNNotificationRequest {
            let content = UNMutableNotificationContent()
            content.categoryIdentifier = "notice." + response.nonce
            return UNNotificationRequest(identifier: response.target.session, content: content, trigger: nil)
        }
        XCTAssertTrue(first.ticket.matches(request(first)))
        XCTAssertFalse(first.ticket.matches(request(second)))
        herald.report(first, .changed) {}
        XCTAssertEqual(board.dismissed, [first.ticket])
        XCTAssertEqual(board.posts.map(\.text), [NoticeOutcome.changed.words!])
        let report = try XCTUnwrap(board.posts.first)
        XCTAssertNotEqual(report.requestID, second.target.session)
        XCTAssertNil(report.supersededReport)
        let app = AppModel(store: store)
        app.sceneChanged(.active)
        await withCheckedContinuation { done in app.herald.report(first, .changed) { done.resume() } }
        XCTAssertEqual(app.toaster.toast?.text, NoticeOutcome.changed.words)
    }

    func testOpeningBeforeNoticeWriteRechecksTheCardInFront() throws {
        for changed in [false, true] {
            let rig = Rig(), store = try rig.online(), ledger = try inbox(), board = ActionBoard()
            let app = AppModel(store: store), socket = rig.current
            let receive = try listen(app, rig, ledger, board)
            var card = question(rig, written)
            socket.inbox([card])
            let response = try response(card, mac: store)
            try ledger.issue(response.nonce)
            var finished = 0
            receive(response) { finished += 1 }
            XCTAssertTrue(socket.sent("answer").isEmpty)
            app.sceneChanged(.inactive)
            app.sceneChanged(.active)
            if changed { card.prompt?.title = "changed" }
            socket.inbox([card])
            rig.clock.advance(100)
            XCTAssertTrue(socket.sent("answer").isEmpty)
            socket.emit(HostMessage(type: "pong", t: try XCTUnwrap(socket.sent("ping").last?.t)))
            rig.clock.advance(100)
            if !changed { socket.result(try XCTUnwrap(socket.sent("answer").first)) }
            rig.clock.advance(25_100)
            XCTAssertEqual(finished, 1)
            XCTAssertEqual(board.posts.map(\.text), changed ? [NoticeOutcome.changed.words!] : [])
            XCTAssertEqual(rig.sockets.flatMap { $0.sent("answer") }.count, changed ? 0 : 1)
        }
    }

    func testTicketConsumptionFailureKeepsWordsWithoutSending() throws {
        let rig = Rig(), store = try rig.online(), ledger = try inbox(), board = ActionBoard()
        let card = question(rig, written)
        rig.current.inbox([card])
        let response = try response(card, mac: store)
        // An invalid, non-file ticket cannot be unlinked.
        try FileManager.default.createDirectory(at: ledger.file(response.nonce).appendingPathExtension("ticket"), withIntermediateDirectories: true)
        let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
        var finished = 0
        actions.receive(response) { finished += 1 }
        actions.receive(response) { finished += 1 }
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        XCTAssertEqual(finished, 2)
        XCTAssertEqual(board.posts.map(\.text), [NoticeOutcome.storage.words!])
        XCTAssertEqual(rig.disk.record?.drafts[card.id], response.words)
        XCTAssertEqual(rig.disk.record?.recipients?[card.id], response.target.owner)
    }

    func testEndReplyThatCannotLeaveThePhoneStaysADraft() throws {
        for storage in [true, false] {
            let rig = Rig(), store = try rig.online(), ledger = try inbox()
            var card = rig.card()
            card.state = .done; card.key = "original"; card.end = "end"
            rig.current.inbox([card])
            let reply = try response(card, mac: store, button: "reply", words: "once")
            try ledger.issue(reply.nonce)
            XCTAssertTrue(try ledger.take(reply))
            if storage {
                let intake = ledger.file(reply.nonce)
                try FileManager.default.removeItem(at: intake)
                try FileManager.default.createDirectory(at: intake, withIntermediateDirectories: false)
            } else { rig.current.acceptingWrites = false }
            store.borrowNotice(reply)
            _ = store.replyToNotice(reply, inbox: ledger)
            XCTAssertEqual(store.noticeOutcome(reply), storage ? .storage : .offline)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertTrue(rig.disk.record?.outbox.isEmpty == true)
            XCTAssertEqual(rig.disk.record?.drafts[card.id], reply.words)
            XCTAssertEqual(rig.disk.record?.recipients?[card.id], reply.target.owner)
        }
    }

    func testThirtyDayIntakeExpiryIncludesPairedAndForgottenRecipients() throws {
        let rig = Rig(), store = try rig.online(), ledger = try inbox(), board = ActionBoard()
        let other = Rig(), gone = try other.online()
        let actions = NoticeActions(Macs(store), herald: Herald(board: board), clock: rig.clock, inbox: ledger, backgroundTasks: false)
        for (owner, age) in [(gone, 29), (gone, 30), (store, 31)] {
            let response = try response(question(rig, written), mac: owner)
            try ledger.issue(response.nonce)
            try ledger.save(response)
            try FileManager.default.setAttributes([.modificationDate: rig.clock.now.addingTimeInterval(Double(-age * 86400))], ofItemAtPath: ledger.file(response.nonce).path)
            actions.recover()
            XCTAssertEqual(ledger.remaining().contains { $0.nonce == response.nonce }, age < 30)
            XCTAssertEqual(try ledger.issued(response.nonce), age < 30)
        }
        XCTAssertNil(rig.disk.record?.drafts[rig.id])
        XCTAssertTrue(board.posts.isEmpty)
        XCTAssertTrue(rig.current.sent("answer").isEmpty)
        ledger.prune(keeping: [], now: rig.clock.now.addingTimeInterval(2 * 86400))
        XCTAssertTrue(ledger.remaining().isEmpty)
    }

    func testNoticeSocketReturnsToFileTransferGracePeriod() {
        let rig = Rig(), line = Connection(clock: rig.clock, path: rig.path, jitter: { 0 })
        var channels: [TestChannel] = []
        line.start(monitor: false) { let next = TestChannel(); channels.append(next); return next }
        line.scene(.background)
        rig.clock.advance(3_100)
        var carryingFile = true
        line.carries = { carryingFile }
        line.borrowNotice("one", type: "send")
        let borrowed = channels.last!
        borrowed.welcome()
        line.endNotice("one")
        XCTAssertFalse(borrowed.ended)
        carryingFile = false
        rig.clock.advance(25_100)
        XCTAssertTrue(borrowed.ended)
    }
}

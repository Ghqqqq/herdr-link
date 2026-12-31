import XCTest
@testable import HerdrLink

@MainActor final class AfterClearTests: XCTestCase {
    private func card(_ key: String?, _ agent: AgentKind = .codex, was: String? = nil) -> SessionCard {
        SessionCard(id: "term_a", agent: agent, title: "测试", folder: "A", state: .idle, stateAt: 1,
                    feed: .ready, key: key, was: was)
    }

    private func keepAlive(_ socket: TestChannel) {
        socket.onWrite = { [weak socket] message in
            if message.type == "ping" { socket?.emit(HostMessage(type: "pong", t: message.t)) }
        }
    }

    private func start(_ rig: Rig, _ agent: AgentKind = .codex) throws -> AppStore {
        let store = try rig.online()
        keepAlive(rig.current)
        rig.current.inbox([card("old", agent)])
        return store
    }

    private func restart(_ rig: Rig) throws -> AppStore {
        let bytes = try JSONEncoder().encode(XCTUnwrap(rig.disk.record))
        rig.disk.record = try JSONDecoder().decode(PhoneRecord.self, from: bytes)
        let store = rig.make()
        keepAlive(rig.current)
        rig.current.welcome()
        return store
    }

    @discardableResult private func send(_ text: String, in chat: Conversation, mode: SendMode = .submit) throws -> String {
        chat.draft = text
        XCTAssertTrue(chat.send(mode))
        return try XCTUnwrap(chat.items.last { $0.text == text && $0.isLocal }?.nonce)
    }

    func testEachCommandWithAnImmediateDelayedOrLateMessageAndAnEarlyLateOrMissingCard() throws {
        let commands: [(AgentKind, String)] = [(.claude, "/clear"), (.claude, "/new"), (.codex, "/clear"), (.codex, "/new"), (.agy, "/clear"), (.agy, "/new")]
        for (agent, command) in commands {
            for sent in [0, 300, 3000] {
                for arrival in [1000, 4000, 0] {
                    let rig = Rig(), store = try start(rig, agent), chat = store.conversation(rig.id)
                    let mac = rig.current, next = card("new", agent)
                    try send(command, in: chat)
                    let first = try XCTUnwrap(mac.sent("send").first)
                    XCTAssertEqual(first.key, "old")
                    if sent == 0 { try send("one", in: chat) }
                    rig.clock.advance(100)
                    mac.result(first)
                    if arrival > 0 && arrival < sent {
                        rig.clock.advance(arrival - 100)
                        mac.inbox([next])
                    }
                    if sent > 0 {
                        rig.clock.advance(sent - (arrival > 0 && arrival < sent ? arrival : 100))
                        try send("one", in: chat)
                    }
                    if sent < arrival || arrival == 0 {
                        XCTAssertEqual(mac.sent("send"), [first])
                        XCTAssertEqual(chat.items.last?.delivery, .queued)
                        XCTAssertNil(rig.disk.record?.outbox.last?.key)
                        let wait = (arrival == 0 ? 10_100 : arrival) - max(100, sent)
                        rig.clock.advance(wait - 1)
                        XCTAssertEqual(mac.sent("send"), [first])
                        rig.clock.advance(1)
                        if arrival > 0 { mac.inbox([next]) }
                    }
                    XCTAssertEqual(mac.sent("send").map(\.text), [command, "one"])
                    XCTAssertEqual(mac.sent("send").last?.key, arrival == 0 ? "old" : "new")
                }
            }
        }
    }

    func testTwoMessagesAndAnotherWindowKeepTheirOrderAndRecipients() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
        var other = rig.card("term_b")
        other.key = "other"
        mac.inbox([card("old"), other])
        try send("before", in: chat)
        try send("/new", in: chat)
        try send("one", in: chat)
        try send("two", in: chat)
        try send("separate", in: store.conversation(other.id))
        XCTAssertEqual(mac.sent("send").map(\.key), ["old", "other"])
        mac.result(try XCTUnwrap(mac.sent("send").first))
        let command = try XCTUnwrap(mac.sent("send").last)
        XCTAssertEqual(command.text, "/new")
        mac.inbox([card("new"), other])
        XCTAssertEqual(mac.sent("send").count, 3)
        mac.result(command)
        XCTAssertEqual(mac.sent("send").last?.text, "one")
        mac.result(try XCTUnwrap(mac.sent("send").last))
        XCTAssertEqual(mac.sent("send").map(\.key), ["old", "other", "old", "new", "new"])
        XCTAssertEqual(mac.sent("send").last?.text, "two")
    }

    func testEachOfTwoCommandsWaitsForItsOwnCard() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
        try send("/clear", in: chat)
        try send("/new", in: chat)
        try send("last", in: chat)
        chat.draft = "draft"
        mac.result(try XCTUnwrap(mac.sent("send").first))
        XCTAssertEqual(mac.sent("send").count, 1)
        mac.inbox([card("second")])
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertEqual(mac.sent("send").map(\.key), ["old", "second"])
        mac.result(try XCTUnwrap(mac.sent("send").last))
        mac.inbox([card("second")])
        XCTAssertEqual(mac.sent("send").count, 2)
        mac.inbox([card("third")])
        XCTAssertEqual(mac.sent("send").map(\.key), ["old", "second", "third"])
        XCTAssertEqual(chat.draft, "draft")
        XCTAssertEqual(chat.draftTarget, .same)
        mac.inbox([card("fourth")])
        XCTAssertEqual(chat.draftTarget, .newConversation)
    }

    func testRefusalOrUnknownStopsTheWholeChainAndPreservesRecoveryAcrossRelaunch() throws {
        for (status, code) in [("rejected", "unknown_command"), ("rejected", "busy"), ("unknown", "unavailable")] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            let command = try send("/clear", in: chat)
            let first = try send("first", in: chat)
            try send("/new", in: chat)
            let last = try send("last", in: chat)
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command, status: status, code: code, message: "请求已变化"))
            XCTAssertEqual(rig.current.sent("send").count, 1)
            XCTAssertEqual(chat.items.last?.delivery, .failed("请求已变化"))
            let restored = try restart(rig)
            rig.current.inbox([card("old")])
            let again = restored.conversation(rig.id)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertEqual(again.recovery(first), .retry)
            XCTAssertEqual(again.recovery(last), .retry)
            XCTAssertTrue(again.putBack(last))
            XCTAssertEqual(again.draft, "last")
            XCTAssertTrue(again.retry(first))
            XCTAssertEqual(rig.current.sent("send").map(\.text), ["first"])
        }
    }

    func testOnlyAStandaloneSubmittedCommandForThatAssistantStartsAConversation() throws {
        for text in ["/resume", "/compact", "/branch", "/newer", "/CLEAR", "/clearer", "/clear now", " /clear", "/clear\nsecond", "/clear"] {
            let rig = Rig(), store = try start(rig, .claude), chat = store.conversation(rig.id)
            try send(text, in: chat, mode: text == "/clear" ? .fill : .submit)
            try send("one", in: chat)
            rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
            XCTAssertEqual(rig.current.sent("send").map(\.key), ["old", "old"], text)
        }
    }

    /// Claude Code and Antigravity take /new as well, and neither lists it.
    func testTheOtherNameOfClearCountsAsLongAsClearIsListed() throws {
        for (agent, listed) in [(AgentKind.claude, true), (.agy, true), (.claude, false)] {
            let rig = Rig(), store = try start(rig, agent), chat = store.conversation(rig.id), mac = rig.current
            chat.open()
            mac.emit(HostMessage(type: "welcome", features: ["commands"]))
            mac.emit(HostMessage(type: "commands", id: rig.id, commands: [Command(name: listed ? "/clear" : "/compact")]))
            try send("/new", in: chat)
            try send("one", in: chat)
            mac.result(try XCTUnwrap(mac.sent("send").first))
            mac.inbox([card("new", agent)])
            XCTAssertEqual(mac.sent("send").map(\.key), ["old", listed ? "new" : "old"])
        }
    }

    func testAContraryMacListWinsAndAMacClearDoesNotAdoptMyDraft() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
        chat.open()
        mac.emit(HostMessage(type: "welcome", features: ["commands"]))
        mac.emit(HostMessage(type: "commands", id: rig.id, commands: [Command(name: "/compact")]))
        XCTAssertEqual(store.commands(in: rig.id)?.map(\.name), ["/compact"])
        try send("/new", in: chat)
        try send("old text", in: chat)
        chat.draft = "still typing"
        mac.result(try XCTUnwrap(mac.sent("send").first))
        XCTAssertEqual(mac.sent("send").map(\.key), ["old", "old"])
        mac.inbox([card("new")])
        XCTAssertEqual(chat.draftTarget, .newConversation)
        XCTAssertFalse(chat.send(.submit))
    }

    func testAResumedKeyShellDifferentAgentOrMissingWindowCannotTakeTheQueue() throws {
        for replacement in [[card("known")], [card("other", .agy)], [card(nil, .shell)], []] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
            mac.inbox([card("known")])
            mac.inbox([card("old")])
            try send("/new", in: chat)
            let waiting = try send("one", in: chat)
            chat.draft = "draft"
            mac.result(try XCTUnwrap(mac.sent("send").first))
            mac.inbox(replacement)
            XCTAssertEqual(rig.disk.record?.outbox.last?.deliveryCode, "changed")
            XCTAssertNotNil(store.recovery(waiting, in: rig.id))
            mac.inbox([card("another")])
            rig.clock.advance(11_000)
            XCTAssertEqual(chat.draftTarget, .newConversation)
            XCTAssertEqual(mac.sent("send").count, 1)
        }
    }

    func testTheOldProvisionalBindingIsNotAChangeAndNewOneKeepsItsReplayKey() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
        try send("/clear", in: chat)
        try send("one", in: chat)
        try send("two", in: chat)
        mac.inbox([card("named", was: "old")])
        mac.result(try XCTUnwrap(mac.sent("send").first))
        XCTAssertEqual(mac.sent("send").count, 1)
        var page = card("fresh")
        page.feed = .none
        mac.inbox([page])
        let one = try XCTUnwrap(mac.sent("send").last)
        XCTAssertEqual(one.key, "fresh")
        mac.inbox([card("permanent", was: "fresh")])
        mac.closed?(nil)
        rig.current.inbox([card("permanent")])
        XCTAssertEqual(rig.current.sent("send"), [one])
        rig.current.result(one)
        XCTAssertEqual(rig.current.sent("send").last?.key, "permanent")
    }

    func testOnlyTheEmptyNewPageCanHaveNoKey() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id), mac = rig.current
        try send("/new", in: chat)
        try send("one", in: chat)
        mac.result(try XCTUnwrap(mac.sent("send").first))
        mac.emit(HostMessage(type: "inbox", sessions: [card("stale")], usage: [], stale: true))
        mac.inbox([card("old")])
        var page = card(nil)
        page.lastItem = "existing"
        mac.inbox([page])
        XCTAssertEqual(mac.sent("send").count, 1)
        page.lastItem = nil
        mac.inbox([page])
        XCTAssertEqual(mac.sent("send").map(\.text), ["/new", "one"])
        XCTAssertNil(mac.sent("send").last?.key)
    }

    func testAnUnseenConversationWithHistoryCannotTakeTheQueueAfterAGap() throws {
        for restartApp in [false, true] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            let command = try send(restartApp ? "/clear" : "/new", in: chat)
            let waiting = try send("one", in: chat)
            chat.draft = "two"
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command, status: "pending"))
            rig.current.closed?(nil)
            let live = try restartApp ? restart(rig) : store
            if !restartApp { rig.current.welcome() }
            keepAlive(rig.current)
            var resumed = card("unseen")
            resumed.lastItem = "earlier"
            if restartApp { rig.current.inbox([card("old")]) }
            rig.current.inbox([resumed])
            rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command, status: "delivered"))
            rig.clock.advance(11_000)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertEqual(rig.disk.record?.outbox.last?.deliveryCode, "changed")
            XCTAssertEqual(live.conversation(rig.id).recovery(waiting), .retarget)
            XCTAssertEqual(live.conversation(rig.id).draftTarget, .newConversation)
        }
    }

    func testPendingCommandAndEarlyCardSurviveRestartWithoutRedispatch() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
        let command = try send("/clear", in: chat)
        let text = try send("one", in: chat)
        chat.draft = "draft"
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command, status: "pending"))
        rig.current.inbox([card("new")])
        XCTAssertEqual(chat.draftTarget, .same)
        let restored = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [command])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: command, status: "delivered"))
        XCTAssertEqual(rig.current.sent("send").map(\.nonce), [text])
        XCTAssertEqual(rig.current.sent("send").last?.key, "new")
        XCTAssertEqual(restored.conversation(rig.id).draftTarget, .same)
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: text, status: "pending"))
        let final = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertEqual(rig.current.sent("outcome").first?.nonces, [text])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: text, status: "delivered"))
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertFalse(final.hasOutgoing)
    }

    func testEchoCannotRemoveTheWaitAndRelaunchDoesNotResetTheDeadline() throws {
        for hasCard in [true, false] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            chat.open()
            let command = try send("/new", in: chat)
            rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
            rig.current.snapshot(rig.id, items: [FeedItem(id: "row", kind: .user, text: "/new", nonce: command)])
            XCTAssertEqual(rig.disk.record?.outbox.count, 0)
            rig.clock.advance(2000)
            let restored = try restart(rig)
            rig.current.inbox([card("old")])
            let text = try send("one", in: restored.conversation(rig.id))
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            rig.clock.advance(2000)
            let again = try restart(rig)
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            rig.current.inbox([card(hasCard ? "new" : "old")])
            if !hasCard {
                rig.clock.advance(5999)
                XCTAssertTrue(rig.current.sent("send").isEmpty)
                rig.clock.advance(1)
            }
            XCTAssertEqual(rig.current.sent("send").map(\.nonce), [text])
            XCTAssertEqual(rig.current.sent("send").first?.key, hasCard ? "new" : "old")
            rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
            XCTAssertFalse(again.hasOutgoing)
        }
    }

    func testAQueuedCommandAndPhotoSurviveReconnectAndRelaunch() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
        rig.current.closed?(nil)
        let command = try send("/new", in: chat)
        let now = rig.clock.now.linkMilliseconds
        let photo = Attachment(id: "photo", name: "one.jpg", kind: "image/jpeg", size: 8, at: now, token: "uploaded", tokenAt: now)
        let picture = OutgoingItem(id: rig.id, text: "caption", mode: .submit, madeAt: now, files: [photo])
        store.enqueue(picture)
        let restored = try restart(rig)
        rig.current.inbox([card("old")])
        XCTAssertEqual(rig.current.sent("send").map(\.nonce), [command])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
        rig.current.closed?(nil)
        rig.current.welcome()
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        rig.current.inbox([card("new")])
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        XCTAssertEqual(sent.nonce, picture.nonce)
        XCTAssertEqual(sent.key, "new")
        XCTAssertEqual(sent.files, ["uploaded"])
        XCTAssertEqual(restored.sentFiles[picture.nonce]?.files, [photo])
    }

    func testFailedStopWithdrawalAndJournalFailureDoNotReleaseFollowingText() throws {
        for cause in ["stop", "withdraw", "save"] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            rig.disk.holdWrites = cause == "save"
            chat.draft = "/clear"
            let command = try XCTUnwrap(cause == "save" ? try send("/clear", in: chat) : chat.sendAfterStop())
            let text = try send("one", in: chat)
            switch cause {
            case "stop": store.stopped(command, in: rig.id, problem: "请求已变化")
            case "withdraw": XCTAssertTrue(chat.cancelQueued(command))
            default:
                rig.disk.holdWrites = false
                try XCTUnwrap(rig.disk.writes.first)(false)
            }
            XCTAssertTrue(rig.current.sent("send").isEmpty)
            XCTAssertEqual(chat.recovery(text), .retry)
        }
    }

    func testAReplacementBeforeTheCommandLeftIsNotItsSuccessor() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
        try send("before", in: chat)
        try send("/new", in: chat)
        let text = try send("one", in: chat)
        rig.current.inbox([card("replacement")])
        XCTAssertEqual(chat.recovery(text), .retarget)
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["before"])
    }

    func testAnOldJournalDoesNotTurnAnEarlierCommandIntoPermission() throws {
        let rig = Rig()
        let old = OutgoingItem(id: rig.id, text: "/clear", mode: .submit, madeAt: rig.clock.now.linkMilliseconds,
                               delivery: .delivered, agent: .codex, key: "old", isCommand: true)
        let text = OutgoingItem(id: rig.id, text: "one", mode: .submit, madeAt: rig.clock.now.linkMilliseconds,
                                agent: .codex, key: "old")
        rig.disk.record = PhoneRecord(address: rig.address, outbox: [old, text])
        let store = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertEqual(rig.current.sent("send").map(\.key), ["old"])
        rig.current.emit(HostMessage(type: "result", id: rig.id, nonce: text.nonce, status: "rejected", code: "changed"))
        XCTAssertEqual(store.recovery(text.nonce, in: rig.id), .retarget)
    }

    func testARestartDuringEachUnacknowledgedWriteReplaysOnlyItsExactPayload() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
        try send("/new", in: chat)
        try send("one", in: chat)
        let command = try XCTUnwrap(rig.current.sent("send").first)
        let first = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertEqual(rig.current.sent("send"), [command])
        rig.current.result(command)
        let one = try XCTUnwrap(rig.current.sent("send").last)
        XCTAssertEqual(one.key, "new")
        XCTAssertTrue(first.hasOutgoing)
        let second = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertEqual(rig.current.sent("send"), [one])
        rig.current.result(one)
        XCTAssertFalse(second.hasOutgoing)
        let settled = try restart(rig)
        rig.current.inbox([card("new")])
        XCTAssertFalse(settled.hasOutgoing)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testKnownConversationCannotArriveThroughAnEarlyProvisionalCard() throws {
        for hasFeed in [true, false] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            var earlier = card("known")
            if !hasFeed { earlier.feed = .none }
            rig.current.inbox([earlier])
            rig.current.inbox([card("old")])
            try send("/new", in: chat)
            try send("one", in: chat)
            rig.current.inbox([card("starting")])
            rig.current.inbox([card("known", was: "starting")])
            rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
            XCTAssertEqual(rig.current.sent("send").count, 1)
            XCTAssertEqual(rig.disk.record?.outbox.last?.deliveryCode, "changed")
        }
    }

    func testAPhotoStillBeingReadWhenTheCardArrivesKeepsTheTap() async throws {
        for early in [true, false] {
            let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
            rig.current.emit(HostMessage(type: "welcome", features: ["files", "web"]))
            try send("/new", in: chat)
            let command = try XCTUnwrap(rig.current.sent("send").first)
            if !early { rig.current.result(command) }
            store.desk.take([FileChoice {
                let copy = try FileDesk.draft("one.jpg")
                try Data("test".utf8).write(to: copy)
                return copy
            }], for: rig.id)
            let photo = try XCTUnwrap(store.desk.reading[rig.id]?.first?.id)
            let text = try send("caption", in: chat)
            rig.current.inbox([card("new")])
            XCTAssertEqual(chat.items.last?.nonce, text)
            for _ in 0..<200 where store.desk.reading[rig.id] != nil { try await Task.sleep(for: .milliseconds(10)) }
            XCTAssertNil(store.desk.reading[rig.id])
            XCTAssertEqual(rig.disk.record?.outbox.last?.nonce, text)
            store.brought(photo, as: "uploaded")
            if early {
                XCTAssertEqual(rig.current.sent("send"), [command])
                rig.current.result(command)
            }
            XCTAssertEqual(rig.current.sent("send").map(\.key), ["old", "new"])
            XCTAssertEqual(rig.current.sent("send").last?.files, ["uploaded"])
        }
    }

    func testAnAttachedCommandIsOrdinaryTextAndAPreexistingDraftKeepsItsOwner() throws {
        let rig = Rig(), store = try start(rig), chat = store.conversation(rig.id)
        let now = rig.clock.now.linkMilliseconds
        let photo = Attachment(id: "photo", name: "one.jpg", kind: "image/jpeg", size: 8, at: now, token: "uploaded", tokenAt: now)
        store.enqueue(OutgoingItem(id: rig.id, text: "/new", mode: .submit, madeAt: now, files: [photo]))
        let nonce = try send("/clear", in: chat)
        rig.current.result(try XCTUnwrap(rig.current.sent("send").first))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["/new", "/clear"])
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last), "rejected")
        chat.draft = "earlier"
        XCTAssertTrue(chat.retry(nonce))
        rig.current.result(try XCTUnwrap(rig.current.sent("send").last))
        rig.current.inbox([card("new")])
        XCTAssertEqual(chat.draft, "earlier")
        XCTAssertEqual(chat.draftTarget, .newConversation)
    }
}

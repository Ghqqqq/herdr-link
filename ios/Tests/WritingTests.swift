import XCTest
import UIKit
@testable import HerdrLink

@MainActor final class WritingTests: XCTestCase {
    private func open(_ rig: Rig, _ card: SessionCard) throws -> (AppStore, Conversation) {
        let store = rig.make()
        try store.pair(rig.address)
        rig.current.emit(HostMessage(type: "welcome", features: ["web", "files", "history", "send.next"]))
        rig.current.inbox([card])
        let chat = store.conversation(card.id)
        chat.open()
        rig.current.emit(HostMessage(type: "feed.snapshot", id: card.id, gen: "g", cursor: "c", items: [], hasMore: false, turn: card.turn ?? .idle))
        rig.current.emit(HostMessage(type: "web.ready", nonce: rig.current.sent("web.open").last?.nonce, port: 43_120, ticket: String(repeating: "a", count: 48)))
        return (store, chat)
    }

    private func file(_ size: Int = 10) -> Attachment {
        let picture = size == 10
        return Attachment(id: UUID().uuidString, name: picture ? "a.jpg" : "a.pdf", kind: picture ? "image/jpeg" : "application/pdf", size: size, at: 1_790_000_000_000)
    }

    private func attach(_ file: Attachment, to id: SessionID, on store: AppStore) throws {
        let copy = try FileDesk.draft(file.name)
        try Data("copy".utf8).write(to: copy)
        XCTAssertTrue(store.attach(file, from: copy, to: id))
    }

    func testRefusedAttachmentCannotInterruptEvenFromAnOpenMenu() throws {
        let rig = Rig()
        var card = rig.card()
        card.state = .working
        card.turn = .working
        let (store, chat) = try open(rig, card)
        let actions = Actions(store: store, toaster: Toaster()), photo = file()
        chat.draft = "说明"
        try attach(photo, to: chat.id, on: store)
        XCTAssertTrue(actions.canInterrupt(card, with: chat))
        let put = try XCTUnwrap(rig.current.sent("file.put").first)
        rig.current.emit(HostMessage(type: "file.error", nonce: put.nonce, code: "full"))
        XCTAssertFalse(actions.canInterrupt(card, with: chat))
        XCTAssertFalse(actions.interrupt(card, with: chat))
        XCTAssertNil(chat.sendAfterStop())
        XCTAssertTrue(actions.stopping.isEmpty)
        XCTAssertTrue(rig.current.sent("stop").isEmpty)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertEqual(chat.draft, "说明")
        XCTAssertEqual(store.files(in: chat.id), [photo])
        store.desk.again([photo.id])
        XCTAssertEqual(rig.current.sent("file.put").count, 2)
        store.brought(photo.id, as: "f_" + String(repeating: "b", count: 32))
        XCTAssertTrue(actions.interrupt(card, with: chat))
        XCTAssertEqual(rig.current.sent("stop").count, 1)
    }

    func testTwoParagraphsAndOnePhotoUnderBothKindsOfQuestion() throws {
        for optional in [true, false] {
            for photo in [false, true] {
                let rig = Rig()
                var card = rig.card()
                card.state = .needsYou
                card.prompt = Prompt(id: "q", fp: "one", kind: .text, title: "问题", options: [], freeText: true, assurance: .bound, optional: optional)
                let (store, chat) = try open(rig, card)
                let text = photo ? "" : "一段\n\n另一段"
                chat.draft = text
                if photo {
                    let picture = file()
                    try attach(picture, to: chat.id, on: store)
                    store.brought(picture.id, as: "f_" + String(repeating: "b", count: 32))
                }
                let rules = ComposerRules(card: card, turn: .idle, draft: text, online: true, marked: false, files: store.files(in: chat.id))
                XCTAssertNil(rules.send)
                XCTAssertEqual(rules.messageInstead, optional ? "q" : nil)
                XCTAssertEqual(rules.sendAsMessage(text, in: chat, on: store), optional)
                XCTAssertEqual(rig.current.sent("send").count, optional ? 1 : 0)
                XCTAssertTrue(rig.current.sent("answer").isEmpty)
                if optional {
                    XCTAssertEqual(rig.current.sent("send").first?.text, text)
                    XCTAssertEqual(rig.current.sent("send").first?.files?.count ?? 0, photo ? 1 : 0)
                } else {
                    XCTAssertEqual(chat.draft, text)
                    XCTAssertEqual(store.files(in: chat.id).count, photo ? 1 : 0)
                }
            }
        }
    }

    func testOrdinaryMessageChecksTheQuestionAndRecipientAgain() throws {
        let rig = Rig()
        var card = rig.card()
        card.state = .needsYou
        card.key = "first"
        card.prompt = Prompt(id: "q", fp: "one", kind: .text, title: "问题", options: [], freeText: true, assurance: .bound, optional: true)
        let (store, chat) = try open(rig, card)
        chat.draft = "一\n二"
        let rules = ComposerRules(card: card, turn: .idle, draft: chat.draft, online: true, marked: false)
        XCTAssertEqual(rules.messageInstead, "q")
        XCTAssertNil(ComposerRules(card: card, turn: .idle, draft: chat.draft, online: true, marked: true).messageInstead)
        XCTAssertNil(ComposerRules(card: card, turn: .idle, draft: chat.draft, online: true, marked: false, accepts: false).messageInstead)
        XCTAssertNil(ComposerRules(card: card, turn: .idle, draft: chat.draft, online: true, marked: false, files: [file()], refused: true).messageInstead)
        for change in ["fingerprint", "required", "recipient"] {
            var now = card
            if change == "fingerprint" { now.prompt?.fp = "two" }
            if change == "required" { now.prompt?.optional = false }
            if change == "recipient" { now.key = "other" }
            rig.current.inbox([now])
            XCTAssertFalse(rules.sendAsMessage(chat.draft, in: chat, on: store))
        }
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(chat.draft, "一\n二")
    }

    func testPhotoNoteFollowsTheArrowUnderAQuestion() {
        var card = Rig().card()
        card.state = .needsYou
        card.prompt = Prompt(id: "q", fp: "one", kind: .text, title: "问题", options: [], freeText: true, assurance: .bound, optional: true)
        func rules(_ text: String) -> ComposerRules {
            ComposerRules(card: card, turn: .working, draft: text, online: true, marked: false, files: [file()])
        }
        let answer = rules("说明")
        XCTAssertEqual(answer.send, .answer)
        XCTAssertTrue(answer.fileNote?.contains("文件会留着") == true)
        XCTAssertTrue(answer.fileNote?.contains("当普通消息发送") == true)
        XCTAssertNil(rules("").fileNote)
        XCTAssertNil(rules("一\n二").fileNote)
        card.prompt?.freeText = false
        XCTAssertEqual(rules("").send, .message)
        XCTAssertEqual(rules("").fileNote, "发送会带上文件")
        card.prompt?.optional = false
        XCTAssertNil(rules("说明").send)
        XCTAssertTrue(rules("说明").fileNote?.contains("文件会留着") == true)
        card.prompt?.freeText = true
        XCTAssertEqual(rules("说明").fileNote, "只发送回答，文件会留着")
    }

    func testQuestionHintsHaveShortFormsAndKeepTheDecision() {
        var card = Rig().card()
        card.state = .needsYou
        let traits = UITraitCollection(preferredContentSizeCategory: .accessibilityExtraExtraExtraLarge)
        let font = UIFont.preferredFont(forTextStyle: .body, compatibleWith: traits)
        func width(_ text: String) -> CGFloat { (text as NSString).size(withAttributes: [.font: font]).width }
        // File picker, keyboard, Stop and Send beside an optional question.
        let room = 375 - 4 * Size.touch - 2 * Space.xs
        func rules(_ online: Bool = true, decision: String? = nil) -> ComposerRules {
            ComposerRules(card: card, turn: .idle, draft: "", online: online, marked: false, decision: decision)
        }
        for kind in [Prompt.Kind.approval, .plan, .choice, .text] {
            card.prompt = Prompt(id: "q", fp: "one", kind: kind, title: "问题", options: [], freeText: true, assurance: .bound)
            let hint = rules()
            XCTAssertLessThanOrEqual((hint.brief ?? hint.placeholder).count, 3)
            XCTAssertLessThanOrEqual(width(hint.brief ?? hint.placeholder), room)
            if kind == .approval {
                XCTAssertGreaterThan(width(hint.placeholder), room)
                XCTAssertEqual(hint.brief, "拒绝")
                XCTAssertEqual(hint.answerLabel, "拒绝并说明理由")
            }
            XCTAssertEqual(rules(false).brief, "待连接")
            XCTAssertNil(rules(decision: "已送达").brief)
        }
        card.prompt?.freeText = false
        XCTAssertEqual(rules().brief, "待处理")
    }

    func testOldCommandCacheWaitsUntilRefreshed() throws {
        let rig = Rig()
        let data = Data(#"{"agent":"codex","rev":"r","items":[{"name":"/check"},{"name":"/help","source":"builtin"}]}"#.utf8)
        let saved = try JSONDecoder().decode(CommandList.self, from: data)
        rig.disk.snapshot = InboxCache(address: rig.address, sessions: [rig.card()], commands: [rig.id: saved])
        rig.disk.record = PhoneRecord(address: rig.address)
        let store = rig.make()
        XCTAssertEqual(store.commands(in: rig.id)?.map(\.invocation), ["/check ", "/help"])
        rig.current.emit(HostMessage(type: "welcome", features: ["commands"]))
        rig.current.inbox([rig.card()])
        store.conversation(rig.id).open()
        rig.current.emit(HostMessage(type: "commands", id: rig.id, commands: [Command(name: "/check", source: "builtin")]))
        XCTAssertEqual(store.commands(in: rig.id)?.map(\.invocation), ["/check"])
    }

    func testSkillsWaitForArgumentsAndBuiltinsKeepTheirActions() throws {
        for name in ["/check", "$check"] {
            for hint in ["", "[范围]"] {
                for source in ["skill", "plugin"] {
                    let data = try JSONSerialization.data(withJSONObject: ["name": name, "hint": hint, "source": source])
                    let skill = try JSONDecoder().decode(Command.self, from: data)
                    XCTAssertEqual(skill.invocation, name + " ")
                    XCTAssertTrue(skill.edits)
                    XCTAssertEqual(skill.action, "放进输入框")
                }
            }
        }
        let clear = Command(name: "/clear", careful: true)
        XCTAssertFalse(clear.edits)
        XCTAssertEqual(clear.action, "会先问一次")
        let resume = Command(name: "/resume", hint: "[会话]", asks: true)
        XCTAssertTrue(History.isAsked(resume.invocation))
        XCTAssertFalse(resume.edits)
        XCTAssertEqual(Command(name: "/help").action, "马上发送")
        XCTAssertTrue(Command(name: "/compact", hint: "[要点]").edits)
    }

    func testPhraseLeavesPhotosAndDoesNotWriteOverDictationOrAQuestion() throws {
        let rig = Rig(), card = rig.card(), (store, chat) = try open(rig, card)
        let picture = file()
        try attach(picture, to: chat.id, on: store)
        func insert() -> Bool { Phrases.insert("看看", in: chat, for: card, on: store) }
        chat.isComposing = true
        XCTAssertFalse(insert())
        chat.isComposing = false
        var asking = card
        asking.state = .needsYou
        rig.current.inbox([asking])
        XCTAssertFalse(insert())
        rig.current.inbox([card])
        XCTAssertTrue(insert())
        XCTAssertFalse(insert())
        XCTAssertEqual(chat.draft, "看看")
        XCTAssertEqual(store.files(in: chat.id), [picture])
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testOtherSessionRequiresTheExactDraftAndRecipient() throws {
        let rig = Rig(), store = try rig.online()
        var target = rig.card("other")
        target.key = "old"
        rig.current.inbox([rig.card(), target])
        let chat = store.conversation(target.id)
        func insert(_ expected: String = "") -> Bool {
            LeftoverWords.insert("新", into: target, on: store, appendingTo: expected)
        }
        chat.draft = "已有"
        XCTAssertFalse(insert())
        XCTAssertEqual(chat.draft, "已有")
        chat.draft = "又写了"
        XCTAssertFalse(insert("已有"))
        XCTAssertTrue(insert("又写了"))
        XCTAssertEqual(chat.draft, "又写了\n新")
        chat.draft = ""
        chat.isComposing = true
        XCTAssertFalse(insert())
        chat.isComposing = false
        var changed = target
        changed.key = "other"
        rig.current.inbox([rig.card(), changed])
        XCTAssertFalse(insert())
        XCTAssertEqual(chat.draft, "")
        rig.current.inbox([rig.card(), target])
        XCTAssertTrue(insert())
        XCTAssertEqual(chat.draft, "新")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testOtherSessionChecksChosenFilesBeforeAppending() throws {
        let rig = Rig(), card = rig.card(), (store, chat) = try open(rig, card)
        let picture = file()
        try attach(picture, to: chat.id, on: store)
        XCTAssertFalse(LeftoverWords.insert("文字", into: card, on: store, appendingTo: ""))
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertTrue(LeftoverWords.insert("文字", into: card, on: store, appendingTo: "", files: [picture.id]))
        XCTAssertEqual(store.files(in: chat.id), [picture])
        XCTAssertEqual(chat.draft, "文字")
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testClosedSessionAppendsEvenEqualTextAndProtectsAnswers() throws {
        let rig = Rig(), store = try rig.online(), target = rig.card("other")
        let picture = file()
        store.conversation(rig.id).draft = "一段"
        try attach(picture, to: rig.id, on: store)
        rig.current.inbox([target])
        let shown = try XCTUnwrap(store.leftovers.first), chat = store.conversation(target.id)
        chat.draft = "一段"
        store.bindDraft(in: target.id, to: "q")
        XCTAssertFalse(store.moveLeftover(shown, to: target))
        XCTAssertEqual(store.draftRequest(in: target.id), "q")
        store.bindDraft(in: target.id, to: nil)
        rig.disk.failWrites = true
        XCTAssertFalse(store.moveLeftover(shown, to: target))
        XCTAssertEqual(store.leftovers, [shown])
        XCTAssertEqual(store.files(in: rig.id), [picture])
        XCTAssertEqual(chat.draft, "一段")
        rig.disk.failWrites = false
        XCTAssertTrue(store.moveLeftover(shown, to: target))
        XCTAssertEqual(chat.draft, "一段\n一段")
        XCTAssertEqual(rig.disk.record?.drafts[target.id], chat.draft)
        XCTAssertEqual(rig.disk.record?.attached?[target.id], [picture])
        XCTAssertTrue(store.leftovers.isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
    }

    func testPollingTerminalChecksTheRouteAfterStopOrWait() throws {
        let data = Data(#"{"id":"term_a","agent":"agy","title":"t","folder":"f","state":"working","turn":"working","stateAt":1,"feed":"ready","fallback":"terminal","inlineLimitAfterTurn":67108864}"#.utf8)
        let card = try JSONDecoder().decode(SessionCard.self, from: data)
        let rig = Rig(), (store, chat) = try open(rig, card), actions = Actions(store: store, toaster: Toaster())
        chat.draft = "说明"
        let files = [file(25 << 20), file(25 << 20)]
        try attach(files[0], to: chat.id, on: store)
        XCTAssertTrue(actions.canInterrupt(card, with: chat))
        XCTAssertTrue(actions.canSendLater(card, with: chat))
        try attach(files[1], to: chat.id, on: store)
        XCTAssertFalse(actions.canInterrupt(card, with: chat))
        XCTAssertFalse(actions.canSendLater(card, with: chat))
        XCTAssertFalse(actions.interrupt(card, with: chat))
        XCTAssertFalse(chat.sendLater())
        XCTAssertTrue(rig.current.sent("stop").isEmpty)
        XCTAssertTrue(rig.current.sent("send").isEmpty)
        XCTAssertEqual(chat.draft, "说明")
        XCTAssertEqual(store.files(in: chat.id), files)
        let rules = ComposerRules(card: card, turn: .working, draft: chat.draft, online: true, marked: false, files: files)
        XCTAssertEqual(rules.send, .message)
        XCTAssertTrue(rules.fileNote?.contains("分两次发") == true)
        XCTAssertTrue(chat.send(.submit))
    }

    func testNewLimitBeforeTheFirstWritePreservesBothDrafts() throws {
        for saving in [false, true] {
            for occupied in [false, true] {
                let rig = Rig()
                var card = rig.card()
                card.agent = .agy
                card.fallback = .terminal
                let (store, chat) = try open(rig, card)
                let files = [file(25 << 20), file(25 << 20)]
                chat.draft = "原文"
                for (index, file) in files.enumerated() {
                    try attach(file, to: chat.id, on: store)
                    if saving { store.brought(file.id, as: "f_" + String(repeating: String(index), count: 32)) }
                }
                rig.disk.holdWrites = saving
                XCTAssertTrue(chat.send(.submit))
                XCTAssertTrue(chat.draft.isEmpty)
                if occupied { chat.draft = "新草稿" }
                card.fallback = nil
                card.inlineLimit = 64 << 20
                rig.current.inbox([card])
                rig.disk.holdWrites = false
                if saving { try XCTUnwrap(rig.disk.writes.first)(true) }
                XCTAssertTrue(rig.current.sent("send").isEmpty)
                if occupied {
                    XCTAssertEqual(chat.draft, "新草稿")
                    let kept = try XCTUnwrap(rig.disk.record?.outbox.first)
                    guard case .failed(let issue) = kept.delivery else { return XCTFail("Expected a recoverable message") }
                    XCTAssertTrue(issue.contains("分两次发"))
                    XCTAssertEqual(kept.files?.map(\.id), files.map(\.id))
                    XCTAssertNil(kept.attemptedAt)
                } else {
                    XCTAssertEqual(chat.draft, "原文")
                    XCTAssertEqual(store.files(in: chat.id).map(\.id), files.map(\.id))
                    XCTAssertEqual(rig.disk.record?.outbox, [])
                }
            }
        }
    }

    func testNewLimitDoesNotWithdrawAnAttemptedMessage() throws {
        let rig = Rig()
        var card = rig.card()
        card.agent = .agy
        let (store, chat) = try open(rig, card)
        for index in 0...1 {
            let pdf = file(25 << 20)
            try attach(pdf, to: chat.id, on: store)
            store.brought(pdf.id, as: "f_" + String(repeating: String(index), count: 32))
        }
        XCTAssertTrue(chat.send(.submit))
        let sent = try XCTUnwrap(rig.current.sent("send").first)
        card.inlineLimit = 64 << 20
        rig.current.inbox([card])
        XCTAssertEqual(rig.disk.record?.outbox.first?.nonce, sent.nonce)
        XCTAssertEqual(rig.current.sent("send").count, 1)
        XCTAssertTrue(chat.draft.isEmpty)
        XCTAssertTrue(store.files(in: chat.id).isEmpty)
    }

    func testDirectAndTerminalPDFSizesIncludeCaption() throws {
        let json = #"{"id":"a","agent":"agy","title":"t","folder":"f","state":"working","stateAt":1,"feed":"ready","inlineLimit":67108864}"#
        let direct = try JSONDecoder().decode(SessionCard.self, from: Data(json.utf8))
        var terminal = direct
        terminal.fallback = .terminal
        let old = try JSONDecoder().decode(SessionCard.self, from: Data(json.replacingOccurrences(of: ",\"inlineLimit\":67108864", with: "").utf8))
        func rules(_ card: SessionCard, _ each: Int, _ text: String = "") -> ComposerRules {
            ComposerRules(card: card, turn: .working, draft: text, online: true, marked: false, files: [file(each), file(each)])
        }
        for card in [direct, terminal, old] {
            XCTAssertEqual(rules(card, 20 << 20).send, .message)
            XCTAssertEqual(rules(card, (24 << 20) - 4096).send, .message)
        }
        for card in [terminal, old] { XCTAssertEqual(rules(card, 25 << 20).send, .message) }
        for size in [24 << 20, 25 << 20] {
            XCTAssertNil(rules(direct, size).send)
            XCTAssertTrue(rules(direct, size).issue?.contains("分两次发") == true)
        }
        XCTAssertNil(rules(direct, (24 << 20) - 4096, String(repeating: "字", count: 4000)).send)
    }

    private func choosePDFs(_ store: AppStore, _ chat: Conversation) async throws {
        let choice = FileChoice(isPicture: false) {
            let copy = try FileDesk.draft("a.pdf")
            try Data("pdf".utf8).write(to: copy)
            let handle = try FileHandle(forWritingTo: copy)
            try handle.truncate(atOffset: 25 << 20)
            try handle.close()
            return copy
        }
        store.desk.take([choice, choice], for: chat.id)
        XCTAssertTrue(chat.send(.submit))
        for _ in 0..<200 where store.desk.reading[chat.id] != nil { try await Task.sleep(for: .milliseconds(10)) }
        XCTAssertNil(store.desk.reading[chat.id])
    }

    func testTerminalBatchUploadsBothPDFs() async throws {
        let rig = Rig()
        var card = rig.card()
        card.agent = .agy
        card.fallback = .terminal
        let (store, chat) = try open(rig, card)
        try await choosePDFs(store, chat)
        XCTAssertEqual(rig.current.sent("file.put").count, 2)
        XCTAssertEqual(rig.disk.record?.outbox.first?.files?.map(\.size), [25 << 20, 25 << 20])
    }

    func testDirectBatchWaitsForSizesBeforeUploadingAndCanBeSplit() async throws {
        let rig = Rig()
        var card = rig.card()
        card.agent = .agy
        card.inlineLimit = 64 << 20
        let (store, chat) = try open(rig, card)
        chat.draft = "说明"
        try await choosePDFs(store, chat)
        XCTAssertTrue(rig.current.sent("file.put").isEmpty)
        XCTAssertTrue(chat.items.isEmpty)
        XCTAssertFalse(chat.send(.submit))
        XCTAssertEqual(chat.draft, "说明")
        XCTAssertEqual(store.files(in: chat.id).count, 2)
        store.desk.remove(try XCTUnwrap(store.files(in: chat.id).last?.id), from: chat.id)
        XCTAssertEqual(rig.current.sent("file.put").count, 1)
        XCTAssertTrue(chat.send(.submit))
    }

    func testShortEngineConditionOnlyWhenKnown() {
        XCTAssertEqual(SessionEngines.brief("等 Mac 上空出来就立即生效"), "空闲后换")
        XCTAssertEqual(SessionEngines.brief("这一轮结束后生效"), "本轮后换")
        XCTAssertEqual(SessionEngines.brief(nil), "待切换")
        XCTAssertEqual(SessionEngines.brief("具体时间待定"), "待切换")
    }

    func testEngineTimingBelongsToThisSessionAndChoice() throws {
        for agent in [AgentKind.claude, .codex] {
            let rig = Rig(), store = try rig.online()
            var card = rig.card()
            card.agent = agent
            card.state = .working
            card.key = "first"
            card.engine = SessionEngine(model: "m", effort: "high")
            rig.current.inbox([card])
            let tuning = SessionEngines(store: Macs(store), toaster: Toaster())
            tuning.choose(EngineChoice(model: "m", effort: "max"), for: card)
            let call = try XCTUnwrap(rig.current.sent("engine.set").last)
            card.engine?.next = EngineChoice(effort: "max")
            let when = agent == .claude ? "等 Mac 上空出来就立即生效。" : "这一轮结束后生效。"
            rig.current.emit(HostMessage(type: "result", id: card.id, engine: card.engine, nonce: call.nonce, status: "queued", message: when))
            XCTAssertEqual(SessionEngines.brief(tuning.time(for: card)), agent == .claude ? "空闲后换" : "本轮后换")
            card.engine?.next = EngineChoice(effort: "low")
            XCTAssertNil(tuning.time(for: card))
            card.engine?.next = EngineChoice(effort: "max")
            card.key = "second"
            XCTAssertNil(tuning.time(for: card))
        }
    }
}

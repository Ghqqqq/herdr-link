import SwiftUI
import XCTest
@testable import HerdrLink

/// The gate on the real screen: real cards in a real window, a Mac that the test plays.
@MainActor final class AskLiveTests: XCTestCase {
    private func again(_ prompt: Prompt, _ id: String, detail: String? = nil) -> Prompt {
        var next = prompt
        next.id = id
        next.fp = "fp-" + id
        if let detail { next.detail = detail }
        return next
    }

    private func answers(_ stage: Stage) -> [PhoneMessage] { stage.channel.sent("answer") }

    func testAnswerNeedsAStandingCard() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A")
        let card = stage.card(prompt: a)
        stage.show([card])
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox), "Not on the screen yet")
        try await stage.wait(0.15)
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox), "Too early")
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
        XCTAssertTrue(answers(stage).isEmpty)

        // The Mac has another request in the same place now, with the same look.
        let b = again(Samples.short, "B", detail: "rm -rf x1")
        let other = stage.card(prompt: b)
        stage.show([other])
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox), "The old button")
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox), "The new button")
        try await stage.wait(0.2)
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox))
        try await stage.wait(0.4)
        XCTAssertTrue(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox))
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox), "A second tap")
        try await stage.wait(0.1)
        XCTAssertEqual(answers(stage).map(\.prompt), ["B"])
        XCTAssertEqual(answers(stage).first?.option, "1")
    }

    /// Exactly the same question once more, for example after the Mac was started again.
    func testTheSameWordsAgain() async throws {
        let stage = try Stage()
        defer { stage.close() }
        for kind in [Samples.short, Samples.command, Samples.plan, Samples.question] {
            for turn in 0..<3 {
                let prompt = again(kind, "\(kind.id)-\(turn)"), card = stage.card(prompt: prompt)
                stage.show([card])
                try await stage.wait(0.1)
                XCTAssertFalse(stage.app.decisions.answer(prompt, on: card, with: .options(["1"]), at: .inbox))
                let isLong = kind.id == "command" || kind.id == "plan"
                if isLong { stage.app.decisions.unfold(prompt); try await stage.wait(0.1) }
                if kind.id != "short" { try await stage.scrollToEnd(.inbox) }
                let opens = try await stage.opens(.inbox)
                XCTAssertTrue(opens, prompt.id)
                stage.scrollView(.inbox)?.contentOffset.y = 0
            }
        }
    }

    func testCardBelowMovesUpAndCloses() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let first = stage.card("one", prompt: again(Samples.short, "A")), second = stage.card("two", prompt: again(Samples.short, "B"), at: 10)
        stage.show([first, second])
        let opens = try await stage.opens(.inbox, "two")
        XCTAssertTrue(opens)
        // The first one is gone at once: closed on the Mac, not only answered.
        stage.show([second])
        try await stage.wait(0.12)
        XCTAssertFalse(stage.app.decisions.answer(second.prompt!, on: second, with: .option("1"), at: .inbox), "It has just slid under the finger")
        let again = try await stage.opens(.inbox, "two")
        XCTAssertTrue(again)
        XCTAssertTrue(stage.app.decisions.answer(second.prompt!, on: second, with: .option("1"), at: .inbox))
    }

    func testAnsweredOnTheMacStaysForAMoment() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let first = stage.card("one", prompt: again(Samples.short, "A")), second = stage.card("two", prompt: again(Samples.short, "B"), at: 10)
        stage.show([first, second])
        _ = try await stage.opens(.inbox, "two")
        var done = first
        done.prompt = nil
        done.state = .working
        stage.show([done, second])
        XCTAssertNotNil(stage.app.decisions.held["one"], "Before anything else runs")
        try await stage.wait(0.1)
        XCTAssertEqual(stage.app.decisions.phase("one"), .elsewhere)
        XCTAssertTrue(stage.isOpen(.inbox, "two"), "Nothing has moved")
        // The inbox keeps it longer while another request stands below.
        for _ in 0..<70 where stage.app.decisions.held["one"] != nil { try await stage.wait(0.1) }
        XCTAssertNil(stage.app.decisions.held["one"])
    }

    func testLongCommandIsAnsweredOnlyAfterItWasSeen() async throws {
        let stage = try Stage()
        defer { stage.close() }
        for (place, sample) in [(AnswerGate.Spot.Place.inbox, Samples.command), (.session, Samples.command), (.inbox, Samples.diff), (.session, Samples.diff)] {
            let prompt = again(sample, "\(sample.id)-\(place)")
            let card = stage.card(prompt: prompt)
            stage.show([card])
            if place == .session { stage.openSession() }
            try await stage.wait(1)
            XCTAssertFalse(stage.app.decisions.answer(prompt, on: card, with: .option("1"), at: place), "\(place): only the beginning")
            if place == .inbox {
                stage.app.decisions.unfold(prompt)
                try await stage.wait(1)
                XCTAssertFalse(stage.app.decisions.answer(prompt, on: card, with: .option("1"), at: place), "Opened, but the end is below the screen")
            }
            try await stage.scrollToEnd(place)
            let opens = try await stage.opens(place)
            XCTAssertTrue(opens, "\(prompt.id): \(stage.app.decisions.report(.init(session: "term_a", place: place)))")
            XCTAssertTrue(stage.app.decisions.answer(prompt, on: card, with: .option("1"), at: place), "\(place)")
            try await stage.wait(0.1)
            XCTAssertEqual(answers(stage).last?.prompt, prompt.id)
            stage.channel.result(try XCTUnwrap(answers(stage).last))
            try await stage.wait(0.05)
            if place == .session { stage.app.router.back(); try await stage.wait(0.6) }
        }
    }

    /// The other column is hidden while one is on the screen, and comes back as it was.
    func testColumnsThatWereHidden() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let prompt = again(Samples.short, "A"), card = stage.card(prompt: prompt)
        stage.show([card])
        // Long enough for the column beside the screen to be built and to fall asleep.
        try await stage.wait(2.6)
        XCTAssertTrue(stage.isOpen(.inbox))
        for _ in 0..<2 {
            stage.openSession()
            let session = try await stage.opens(.session)
            XCTAssertTrue(session, stage.app.decisions.report(.init(session: card.id, place: .session)))
            try await stage.wait(1.6)
            stage.app.router.back()
            try await stage.wait(1)
            XCTAssertTrue(stage.isOpen(.inbox), stage.app.decisions.report(.init(session: card.id, place: .inbox)))
            try await stage.wait(1.2)
        }
    }

    /// A question that comes up from below, by a pull that runs on.
    func testQuestionFurtherDown() async throws {
        let stage = try Stage()
        defer { stage.close() }
        var question = Samples.question
        question.options = Array(question.options.prefix(3)) + [question.options.last!]
        let prompts = [Samples.short, again(Samples.plan, "p"), again(Samples.short, "s2"), again(Samples.command, "c"), again(Samples.diff, "d"), question, again(Samples.plan, "p2")]
        let cards = prompts.enumerated().map { stage.card("s\($0.offset)", prompt: $0.element, at: Int64($0.offset)) }
        stage.show(cards)
        try await stage.wait(1)
        let scroll = try XCTUnwrap(stage.scrollView(.inbox)), spot = AnswerGate.Spot(session: "s5", place: .inbox)
        for _ in 0..<40 {
            if let top = stage.app.decisions.top(of: spot), top < 70 { break }
            let from = scroll.contentOffset.y
            for step in 1...20 { scroll.contentOffset.y = from + CGFloat(step) * 12; try await stage.wait(0.016) }
            try await stage.wait(0.3)
        }
        let opens = try await stage.opens(.inbox, "s5")
        XCTAssertTrue(opens, stage.app.decisions.report(spot))
        XCTAssertFalse(stage.app.decisions.hasMore(spot))
    }

    /// Only a little longer than the screen: the end is still to be read.
    func testALittleMoreThanTheScreen() async throws {
        let stage = try Stage()
        defer { stage.close() }
        for count in [20, 30, 36, 44, 60] {
            let lines = (1...count).map { ($0 % 2 == 0 ? "+" : "-") + "    static let capacity\($0) = \($0 * 100)" }.joined(separator: "\n")
            var prompt = again(Samples.approval("x", "Cache.swift", title: "Do you want to make this edit to Cache.swift?",
                                                diff: "--- a/Cache.swift\n+++ b/Cache.swift\n@@ -1,\(count) +1,\(count) @@\n" + lines), "edit-\(count)")
            prompt.warning = "Something to think about"
            let card = stage.card(prompt: prompt)
            stage.show([card])
            stage.openSession()
            try await stage.wait(1.5)
            let spot = AnswerGate.Spot(session: "term_a", place: .session)
            let fits = stage.app.decisions.fits(spot)
            XCTAssertEqual(stage.isOpen(.session), fits, "\(count): \(stage.app.decisions.report(spot))")
            XCTAssertEqual(stage.app.decisions.hasMore(spot), !fits, "\(count): the button says whether it counts")
            if count == 60 { XCTAssertFalse(fits) }
            stage.app.router.back()
            try await stage.wait(0.6)
        }
    }

    /// The buttons of a long plan stand at the lower edge while the reader goes back.
    func testLiftedButtonsCount() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let prompt = again(Samples.plan, "long"), card = stage.card(prompt: prompt)
        stage.show([card])
        stage.openSession()
        try await stage.wait(1)
        try await stage.scrollToEnd(.session)
        let end = try await stage.opens(.session)
        XCTAssertTrue(end)
        let scroll = try XCTUnwrap(stage.scrollView(.session))
        scroll.contentOffset.y -= 300
        try await stage.wait(0.1)
        XCTAssertFalse(stage.isOpen(.session))
        let back = try await stage.opens(.session)
        XCTAssertTrue(back)
        XCTAssertTrue(stage.app.decisions.answer(prompt, on: card, with: .text("keep the old name"), at: .session) || stage.app.decisions.phase(card.id) == .open(Decisions.otherQuestion))
    }

    func testWiderPermissionNeedsItsOwnConfirmation() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a)
        stage.show([card])
        _ = try await stage.opens(.inbox)
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("2"), at: .inbox), "Without asking again")
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("2"), asking: a.options[1], at: .inbox), "The card does not ask")
        XCTAssertTrue(answers(stage).isEmpty)
    }

    private func openQuestion(_ stage: Stage, _ prompt: Prompt) async throws -> SessionCard {
        let card = stage.card(prompt: prompt)
        stage.show([card])
        stage.openSession()
        let opens = try await stage.opens(.session)
        XCTAssertTrue(opens)
        return card
    }

    private let words = Prompt(id: "W", fp: "w", kind: .text, title: "Which name?", options: [], freeText: true, assurance: .checked)

    func testWordsStayUntilTheyAreAcceptedAndComeBack() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words)
        let chat = stage.app.store.conversation(card.id)
        stage.type("Lark", under: words)
        // The composer notices the first character.
        try await stage.wait(0.1)
        XCTAssertTrue(stage.app.decisions.answer(words, on: card, with: .text("Lark"), at: .session))
        XCTAssertEqual(chat.draft, "", "The store took it")
        // Something else is typed while the first text is on its way.
        stage.type("Robin", under: words)
        XCTAssertFalse(stage.app.decisions.accepts(card.id))
        XCTAssertFalse(stage.app.decisions.answer(words, on: card, with: .text("Robin"), at: .session))
        XCTAssertEqual(chat.draft, "Robin")
        try await stage.wait(0.1)
        let request = try XCTUnwrap(answers(stage).first)
        XCTAssertEqual(answers(stage).count, 1)
        stage.channel.result(request, "unknown")
        try await stage.wait(0.1)
        XCTAssertEqual(stage.app.decisions.phase(card.id), .uncertain(.text))
        XCTAssertEqual(chat.draft, "Robin")
        let nonce = try XCTUnwrap(request.nonce)
        let returned = try XCTUnwrap(chat.items.first { $0.nonce == nonce })
        XCTAssertEqual(returned.text, "Lark")
        XCTAssertEqual(returned.delivery, .unknown)
        XCTAssertEqual(chat.recovery(nonce), .draftOnly)
        XCTAssertFalse(chat.retry(nonce))
        XCTAssertFalse(stage.app.decisions.answer(words, on: card, with: .text("Lark"), at: .session), "Only the terminal can tell")
    }

    func testRefusedWordsComeBackAndAreAskedAboutForTheNewQuestion() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words)
        let chat = stage.app.store.conversation(card.id)
        stage.type("Lark", under: words)
        // The composer notices the first character.
        try await stage.wait(0.1)
        XCTAssertTrue(stage.app.decisions.answer(words, on: card, with: .text("Lark"), at: .session))
        try await stage.wait(0.1)
        let next = again(words, "W2"), other = stage.card(prompt: next)
        stage.channel.result(try XCTUnwrap(answers(stage).first), "rejected")
        stage.show([other])
        try await stage.wait(0.1)
        XCTAssertEqual(chat.draft, "Lark")
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(Decisions.changed))
        let opens = try await stage.opens(.session)
        XCTAssertTrue(opens)
        // They were written for the question before.
        XCTAssertFalse(stage.app.decisions.answer(next, on: other, with: .text("Lark"), at: .session))
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(Decisions.otherQuestion))
        _ = try await stage.opens(.session)
        XCTAssertTrue(stage.app.decisions.answer(next, on: other, with: .text("Lark"), at: .session))
    }

    // MARK: A tap that does not count

    func testATapThatDidNotCountSaysWhy() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a), spot = AnswerGate.Spot(session: card.id, place: .inbox)
        stage.show([card])
        try await stage.wait(0.15)
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
        XCTAssertEqual(stage.app.decisions.nudge(a, at: spot), .moving)
        _ = try await stage.opens(.inbox)
        let b = again(Samples.short, "B", detail: "rm -rf x1"), other = stage.card(prompt: b)
        stage.show([other])
        try await stage.wait(0.1)
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox))
        XCTAssertEqual(stage.app.decisions.nudge(b, at: spot), .renewed)
        // It is never sent later by itself.
        try await stage.wait(1)
        XCTAssertTrue(answers(stage).isEmpty)
        XCTAssertTrue(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .inbox))
    }

    /// Back in front the link is checked for one round trip. The card stood there meanwhile, so it does
    /// not have to stand again after the answer of the Mac, and it does not flash.
    func testACheckOfTheLinkClosesNothing() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a), spot = AnswerGate.Spot(session: card.id, place: .inbox)
        stage.show([card])
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
        let mac = stage.app.store.front
        mac.scene(.background)
        mac.scene(.active)
        XCTAssertFalse(mac.accepts, "It asks first")
        XCTAssertFalse(mac.isSilent)
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
        XCTAssertEqual(stage.app.decisions.nudge(a, at: spot), .checking)
        for _ in 0..<40 where !mac.accepts { try await stage.wait(0.01) }
        XCTAssertTrue(mac.accepts)
        try await stage.wait(0.05)
        XCTAssertTrue(stage.isOpen(.inbox), "Nothing has changed on the card")
        XCTAssertTrue(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
    }

    // MARK: Ticks of Antigravity

    private func ticks(_ id: String) -> Prompt {
        let options = ["Tests", "Docs", "Icons"].enumerated().map { Prompt.Option(id: "\($0.offset + 1)", label: $0.element, role: .neutral, checked: $0.offset == 0) }
        return Prompt(id: id, fp: id, kind: .choice, title: "What belongs to it?", options: options + [.init(id: "continue", label: "Submit", role: .neutral)],
                      freeText: true, assurance: .checked, multi: true)
    }

    func testChangingTicksAfterSendLeavesTheWordsInTheEditor() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let prompt = ticks("delayed"), card = try await openQuestion(stage, prompt)
        let chat = stage.app.store.conversation(card.id), decisions = stage.app.decisions
        let spot = AnswerGate.Spot(session: card.id, place: .session)
        stage.type("and notes", under: prompt)
        try await stage.wait(0.1)
        func editor(in view: UIView) -> MessageEditor.EditorView? {
            if let field = view as? MessageEditor.EditorView, field.text == chat.draft { return field }
            return view.subviews.lazy.compactMap { editor(in: $0) }.first
        }
        let field = try XCTUnwrap(editor(in: XCTUnwrap(stage.scrollView(.session)?.window)))
        // Already read, but the keyboard is still moving the card.
        decisions.gate.close(spot)
        XCTAssertTrue(field.pressed(.keyboardReturnOrEnter, []))
        try await stage.wait(0.08)
        decisions.toggle(prompt.options[1], of: prompt, in: card.id)
        try await stage.wait(1.1)
        XCTAssertTrue(answers(stage).isEmpty)
        XCTAssertEqual(chat.draft, "and notes")
        XCTAssertTrue(stage.isOpen(.session))
        // A fresh tap with no further change still works once the card stands.
        decisions.gate.close(spot)
        XCTAssertTrue(field.pressed(.keyboardReturnOrEnter, []))
        try await stage.wait(1.1)
        XCTAssertEqual(answers(stage).map(\.text), ["and notes"])
        XCTAssertEqual(answers(stage).first?.options, ["1", "2"])
    }

    /// Ticks that were changed on the phone go out together with the words, in one answer.
    func testWordsTakeTheChangedTicksAlong() async throws {
        for (agent, toggled, wanted) in [(AgentKind.agy, ["1", "3"], ["3"] as [String]?), (.agy, ["1"], []), (.agy, [], nil),
                                          (.claude, ["3"], ["1", "3"]), (.claude, ["1"], []), (.claude, [], nil)] {
            let stage = try Stage()
            defer { stage.close() }
            let prompt = ticks("T"), card = stage.card(agent: agent, prompt: prompt)
            stage.show([card])
            stage.openSession()
            let opens = try await stage.opens(.session)
            XCTAssertTrue(opens)
            for id in toggled { stage.app.decisions.toggle(try XCTUnwrap(prompt.options.first { $0.id == id }), of: prompt, in: card.id) }
            stage.type("and the changelog", under: prompt)
            try await stage.wait(0.1)
            XCTAssertTrue(stage.app.decisions.answer(prompt, on: card, with: .text("and the changelog"), at: .session), "\(agent) \(toggled)")
            try await stage.wait(0.1)
            XCTAssertEqual(answers(stage).count, 1)
            XCTAssertEqual(answers(stage).first?.text, "and the changelog")
            XCTAssertEqual(answers(stage).first?.options, wanted, "\(agent) \(toggled)")
            XCTAssertNil(answers(stage).first?.option)
            // The words come back when the Mac refuses, and the ticks are still as they were.
            stage.channel.result(try XCTUnwrap(answers(stage).first), "rejected")
            try await stage.wait(0.1)
            XCTAssertEqual(stage.app.store.conversation(card.id).draft, "and the changelog")
            XCTAssertEqual(stage.app.decisions.ticked(prompt, in: card.id).ids(prompt).contains("1"), !toggled.contains("1"))
        }
    }

    func testNothingTickedIsAnAnswerOnlyForAntigravity() async throws {
        for agent in [AgentKind.agy, .claude] {
            let stage = try Stage()
            defer { stage.close() }
            let prompt = ticks("T"), card = stage.card(agent: agent, prompt: prompt)
            stage.show([card])
            let opens = try await stage.opens(.inbox)
            XCTAssertTrue(opens)
            XCTAssertEqual(stage.app.decisions.answer(prompt, on: card, with: .options([]), at: .inbox), agent == .agy)
            try await stage.wait(0.1)
            XCTAssertEqual(answers(stage).map(\.options), agent == .agy ? [[]] : [])
        }
        XCTAssertEqual(Decisions.choice(ticks("T"), .options([])).said, "一项都没选")
    }

    // MARK: Review 4

    /// What stands below a panel was not seen.
    func testACoveredCardIsNotRead() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a)
        stage.show([card])
        stage.openSession()
        let first = try await stage.opens(.session)
        XCTAssertTrue(first)
        stage.cover.isOn = true
        try await stage.wait(0.2)
        XCTAssertFalse(stage.isOpen(.session))
        let b = again(Samples.short, "B", detail: "rm -r build"), other = stage.card(prompt: b)
        stage.show([other])
        try await stage.wait(1.5)
        stage.cover.isOn = false
        try await stage.wait(0.05)
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .session), "The panel is still on its way down")
        try await stage.wait(0.3)
        XCTAssertFalse(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .session))
        let opens = try await stage.opens(.session)
        XCTAssertTrue(opens)
        XCTAssertTrue(stage.app.decisions.answer(b, on: other, with: .option("1"), at: .session))
    }

    func testAPlanThatThePhoneDoesNotHaveIsNotApproved() async throws {
        let stage = try Stage()
        defer { stage.close() }
        var plan = again(Samples.plan, "P")
        plan.detail = nil
        let card = stage.card(agent: .codex, prompt: plan)
        stage.show([card])
        var opens = try await stage.opens(.inbox, within: 1)
        XCTAssertFalse(opens)
        stage.openSession()
        opens = try await stage.opens(.session, within: 1)
        XCTAssertFalse(opens)
        XCTAssertFalse(stage.app.decisions.answer(plan, on: card, with: .option("1"), at: .session))
        XCTAssertTrue(answers(stage).isEmpty)
    }

    /// Long code of a plan stands on the card, and it has to pass by like everything else.
    func testLongCodeOfAPlanIsRead() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let code = "# Move\n\n```sh\n" + (1...80).map { "echo step \($0)" }.joined(separator: "\n") + "\nrm -r build\n```"
        let plan = again(Samples.plan, "P", detail: code), card = stage.card(prompt: plan)
        stage.show([card])
        stage.openSession()
        try await stage.wait(1)
        let scroll = try XCTUnwrap(stage.scrollView(.session))
        XCTAssertGreaterThan(scroll.contentSize.height, 81 * 14)
        let early = try await stage.opens(.session, within: 0.5)
        XCTAssertFalse(early)
        try await stage.scrollToTop(.session)
        try await stage.scrollToEnd(.session)
        let opens = try await stage.opens(.session)
        XCTAssertTrue(opens, stage.app.decisions.report(.init(session: card.id, place: .session)))
    }

    /// The remark below the options leaves when all of them were seen. That is no new text.
    func testALongQuestionCanBeAnswered() async throws {
        for place in [AnswerGate.Spot.Place.inbox, .session] {
            let stage = try Stage()
            defer { stage.close() }
            let options = (1...14).map { Prompt.Option(id: "\($0)", label: "Choice number \($0)", hint: "What it means, in one more line", role: .neutral) }
            let prompt = Prompt(id: "Q", fp: "q", kind: .choice, title: "Which one?", options: options, freeText: true, assurance: .checked)
            let card = stage.card(prompt: prompt)
            stage.show([card])
            if place == .session { stage.openSession() }
            try await stage.wait(1)
            try await stage.scrollToTop(place)
            try await stage.scrollToEnd(place)
            let opens = try await stage.opens(place)
            XCTAssertTrue(opens, "\(place) " + stage.app.decisions.report(.init(session: card.id, place: place)))
            try await stage.wait(0.5)
            XCTAssertTrue(stage.isOpen(place), "It stays open")
        }
    }

    /// Typed while the last answer was on its way, below the old question.
    func testWordsBelongToTheQuestionThatWasShown() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words)
        stage.type("Lark", under: words)
        XCTAssertTrue(stage.app.decisions.answer(words, on: card, with: .text("Lark"), at: .session))
        let next = again(words, "W2"), other = stage.card(prompt: next)
        stage.show([other])
        try await stage.wait(0.1)
        XCTAssertEqual(stage.app.decisions.held[card.id]?.prompt?.id, "W", "The old question still stands there")
        stage.type("Robin", under: words)
        stage.channel.result(try XCTUnwrap(answers(stage).first), "delivered")
        _ = try await stage.opens(.session, within: 4)
        XCTAssertFalse(stage.app.decisions.answer(next, on: other, with: .text("Robin"), at: .session))
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(Decisions.otherQuestion))
        XCTAssertEqual(answers(stage).count, 1)
    }

    func testWordsForAQuestionThatHasGoneAreNoMessageYet() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words)
        stage.type("Lark", under: words)
        stage.show([stage.card(prompt: nil, state: .working)])
        try await stage.wait(0.2)
        XCTAssertFalse(stage.app.decisions.isMessage(in: card.id))
        XCTAssertTrue(stage.app.decisions.isMessage(in: card.id), "The second tap is meant")
        stage.app.store.conversation(card.id).draft = ""
        try await stage.wait(0.1)
        stage.type("Go on", under: nil)
        XCTAssertTrue(stage.app.decisions.isMessage(in: card.id))
    }

    /// The words come back with the question that they were begun for, also after a new start.
    func testADraftRemembersItsQuestion() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words), id = card.id
        stage.type("Lark", under: words)
        XCTAssertEqual(stage.app.store.draftRequest(in: id), "W")
        // Another life of the app, with the same store of drafts.
        let later = Decisions(store: stage.app.store)
        later.appeared(in: id, under: nil)
        XCTAssertFalse(later.isMessage(in: id))
        XCTAssertTrue(later.isMessage(in: id))
        XCTAssertNil(stage.app.store.draftRequest(in: id))
        stage.app.store.conversation(id).draft = ""
        XCTAssertNil(stage.app.store.draftRequest(in: id))
        // An answer from before comes back into a new message.
        later.typed(in: id, under: nil)
        stage.app.store.conversation(id).draft = "Go on"
        XCTAssertTrue(later.isMessage(in: id))
        stage.app.store.bindDraft(in: id, to: "W")
        XCTAssertFalse(later.isMessage(in: id))
        XCTAssertTrue(later.isMessage(in: id))
        stage.app.store.conversation(id).draft = ""
        later.began(false, in: id, under: nil)
        // Pinyin that was begun under the old question and chosen under the next one.
        later.began(true, in: id, under: "W")
        later.typed(in: id, under: "W2")
        XCTAssertEqual(stage.app.store.draftRequest(in: id), "W")
    }

    func testCanStayWithoutAPlan() async throws {
        for agent in [AgentKind.claude, .codex] {
            let stage = try Stage()
            defer { stage.close() }
            let plan = Prompt(id: "P", fp: "p", kind: .plan, title: "Implement this plan?",
                              options: agent == .claude ? [Samples.no] : [Samples.yes, Samples.again, Samples.no],
                              freeText: false, assurance: .checked)
            let card = stage.card(agent: agent, prompt: plan)
            stage.show([card])
            let opens = try await stage.opens(.inbox)
            XCTAssertTrue(opens)
            XCTAssertFalse(stage.app.decisions.answer(plan, on: card, with: .option("1"), at: .inbox))
            XCTAssertTrue(stage.app.decisions.answer(plan, on: card, with: .option("3"), at: .inbox))
            try await stage.wait(0.1)
            XCTAssertEqual(answers(stage).map(\.option), ["3"])
        }
    }

    func testCodexSettlementDoesNotNameAWinner() async throws {
        let stage = try Stage()
        defer { stage.close() }
        var prompt = again(Samples.short, "B")
        prompt.assurance = .bound
        let card = stage.card(agent: .codex, prompt: prompt)
        stage.show([card])
        _ = try await stage.opens(.inbox)
        XCTAssertTrue(stage.app.decisions.answer(prompt, on: card, with: .option("1"), at: .inbox))
        try await stage.wait(0.1)
        stage.channel.result(try XCTUnwrap(answers(stage).first))
        try await stage.wait(0.1)
        guard case .delivered(let choice) = stage.app.decisions.phase(card.id) else { return XCTFail() }
        XCTAssertEqual(choice.delivered, "请求已处理")
    }

    /// Four requests of Codex name a file and nothing else.
    func testAnEditWithoutLinesCanBeAnsweredInTheInbox() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let edit = Prompt(id: "E", fp: "e", kind: .approval, title: "Would you like to make the following edits?", detail: "Sources/App.swift",
                          options: [Samples.yes, Samples.no], freeText: false, assurance: .checked)
        let card = stage.card(agent: .codex, prompt: edit)
        stage.show([card])
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
        XCTAssertFalse(stage.app.decisions.answer(edit, on: card, with: .option("1"), at: .inbox))
        XCTAssertTrue(stage.app.decisions.answer(edit, on: card, with: .option("3"), at: .inbox))
    }

    /// The answer to the first question is lost while the second one is already there.
    func testAnUnclearAnswerDoesNotLockTheNextQuestion() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a)
        stage.show([card])
        _ = try await stage.opens(.inbox)
        XCTAssertTrue(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
        let b = again(Samples.short, "B", detail: "make test"), other = stage.card(prompt: b)
        stage.show([other])
        try await stage.wait(0.1)
        stage.channel.result(try XCTUnwrap(answers(stage).first), "unknown")
        try await stage.wait(0.1)
        guard case .open(let remark?) = stage.app.decisions.phase(card.id) else { return XCTFail("\(stage.app.decisions.phase(card.id))") }
        XCTAssertTrue(remark.contains("不确定"))
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
    }

    /// A text that was begun as a message, or for the question before, is not an answer yet.
    func testWordsForAnotherQuestionAskAgain() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let card = try await openQuestion(stage, words)
        let chat = stage.app.store.conversation(card.id)
        stage.type("Lark", under: words)
        try await stage.wait(0.1)
        let next = again(words, "W2", detail: "Another one"), other = stage.card(prompt: next)
        stage.show([other])
        _ = try await stage.opens(.session)
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(Decisions.movedOn))
        XCTAssertFalse(stage.app.decisions.answer(next, on: other, with: .text("Lark"), at: .session))
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(Decisions.otherQuestion))
        XCTAssertEqual(chat.draft, "Lark")
        _ = try await stage.opens(.session)
        XCTAssertTrue(stage.app.decisions.answer(next, on: other, with: .text("Lark"), at: .session))
        try await stage.wait(0.1)
        XCTAssertEqual(answers(stage).map(\.prompt), ["W2"])
    }

    func testBoundFormKeepsTicksAndWordsUntilAllAreSent() async throws {
        let stage = try Stage()
        defer { stage.close() }
        var first = ticks("first")
        first.assurance = .bound
        first.batch = "batch"
        first.step = "1/2"
        first.options.removeLast()
        first.options[0].checked = false
        let one = try await openQuestion(stage, first)
        let decisions = stage.app.decisions
        decisions.toggle(first.options[1], of: first, in: one.id)
        stage.type("and examples", under: first)
        try await stage.wait(0.1)
        XCTAssertTrue(decisions.answer(first, on: one, with: .text("and examples"), at: .session))
        XCTAssertEqual(decisions.phase(one.id).heading, "正在暂存")
        try await stage.wait(0.1)
        let request = try XCTUnwrap(answers(stage).first)
        XCTAssertEqual(request.options, ["2"])
        XCTAssertEqual(request.text, "and examples")
        stage.channel.result(request)
        try await stage.wait(0.1)
        XCTAssertEqual(decisions.phase(one.id), .delivered(.keep))
        XCTAssertEqual(decisions.phase(one.id).heading, "已暂存")
        XCTAssertFalse(decisions.accepts(one.id))

        var last = again(words, "last")
        last.kind = .choice
        last.assurance = .bound
        last.batch = first.batch
        last.step = "2/2"
        let two = stage.card(prompt: last)
        stage.show([two])
        try await stage.wait(0.1)
        XCTAssertEqual(decisions.phase(two.id), .open(nil))
        XCTAssertEqual(decisions.answersBefore(last, in: two.id).map(\.answer), ["Docs、and examples"])
        var unrelated = last
        unrelated.batch = "other"
        XCTAssertTrue(decisions.answersBefore(unrelated, in: two.id).isEmpty)
        let ready = try await stage.opens(.session)
        XCTAssertTrue(ready)
        stage.type("Fruit", under: last)
        try await stage.wait(0.1)
        XCTAssertTrue(decisions.answer(last, on: two, with: .text("Fruit"), at: .session))
        try await stage.wait(0.1)
        XCTAssertEqual(answers(stage).map(\.text), ["and examples", "Fruit"])
        stage.channel.result(try XCTUnwrap(answers(stage).last))
        try await stage.wait(0.1)
        XCTAssertEqual(decisions.phase(two.id), .delivered(.submitAll))
        XCTAssertEqual(Decisions.Choice.submitAll.delivered, "全部回答已送达")
    }

    func testNextQuestionComesAtOnceAndRemembersTheAnswer() async throws {
        let stage = try Stage()
        defer { stage.close() }
        func question(_ step: Int) -> Prompt {
            Prompt(id: "q\(step)", fp: "q\(step)", kind: .choice, title: "Question \(step)?", step: "\(step)/3",
                   options: [.init(id: "1", label: "(Recommended) CSV", role: .neutral), .init(id: "2", label: "JSON", role: .neutral)], freeText: true, assurance: .checked)
        }
        let one = stage.card(prompt: question(1)), two = stage.card(prompt: question(2))
        stage.show([one])
        _ = try await stage.opens(.inbox)
        XCTAssertTrue(stage.app.decisions.answer(one.prompt!, on: one, with: .option("1"), at: .inbox))
        XCTAssertEqual(stage.app.decisions.phase(one.id), .sending(.option("CSV")))
        try await stage.wait(0.1)
        stage.show([two])
        stage.channel.result(try XCTUnwrap(answers(stage).first))
        try await stage.wait(0.1)
        XCTAssertEqual(stage.app.decisions.phase(one.id), .open(nil), "Without a second of waiting")
        XCTAssertEqual(stage.app.decisions.answersBefore(two.prompt!, in: two.id).map(\.answer), ["CSV"])
        XCTAssertFalse(stage.app.decisions.answer(two.prompt!, on: two, with: .option("1"), at: .inbox), "A double tap does not reach it")
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
    }

    func testOfflineKeepsTheTextAndRefuses() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a)
        stage.show([card])
        _ = try await stage.opens(.inbox)
        // Herdr is silent. The list that comes then has no requests to answer.
        stage.channel.emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        try await stage.wait(0.2)
        let known = try XCTUnwrap(stage.app.store.sessions.first)
        XCTAssertNil(known.prompt)
        XCTAssertEqual(stage.app.decisions.shown(known).prompt, a, "The text stays readable")
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
        stage.show([card])
        try await stage.wait(0.1)
        XCTAssertFalse(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox), "The buttons have only just come back")
        let opens = try await stage.opens(.inbox)
        XCTAssertTrue(opens)
    }

    /// The real list, changed at random while every visible button is pressed again and again.
    func testRandomChangesOnTheRealScreen() async throws {
        let stage = try Stage()
        defer { stage.close() }
        var random = Seeded(seed: 42)
        var cards: [SessionCard] = []
        var since: [String: Double] = [:]
        var number = 0, sent = 0, tries = 0
        func fresh(_ id: String) -> SessionCard {
            number += 1
            return stage.card(id, prompt: again(Samples.short, "r\(number)", detail: String(repeating: "make part\(number) ", count: Int.random(in: 1...7, using: &random))), at: Int64(id.hashValue % 50))
        }
        let end = CACurrentMediaTime() + 14
        var change = 0.0
        while CACurrentMediaTime() < end {
            let now = CACurrentMediaTime()
            if now > change {
                change = now + Double.random(in: 0.05...1.1, using: &random)
                switch Int.random(in: 0..<5, using: &random) {
                case 0 where cards.count < 4: cards.append(fresh("s\(number)"))
                case 1 where cards.count > 1: cards.remove(at: Int.random(in: cards.indices, using: &random))
                case 2 where !cards.isEmpty:
                    let index = Int.random(in: cards.indices, using: &random)
                    cards[index] = fresh(cards[index].id)
                case 3: stage.scrollView(.inbox)?.contentOffset.y += CGFloat.random(in: -40...40, using: &random)
                default: if cards.count < 2 { cards.append(fresh("s\(number)")) }
                }
                for card in cards where since[card.prompt!.id] == nil { since[card.prompt!.id] = CACurrentMediaTime() }
                stage.show(cards)
            }
            for card in cards {
                tries += 1
                let prompt = card.prompt!
                if stage.app.decisions.answer(prompt, on: card, with: .option("1"), at: .inbox) {
                    sent += 1
                    XCTAssertGreaterThanOrEqual(CACurrentMediaTime() - since[prompt.id]!, AnswerGate.stand, prompt.id)
                    XCTAssertTrue(stage.app.store.sessions.contains { $0.prompt?.id == prompt.id })
                    try await stage.wait(0.02)
                    if let request = answers(stage).last { stage.channel.result(request) }
                    // The next request often comes right away, from the same session.
                    let index = cards.firstIndex { $0.id == card.id }!
                    cards[index] = fresh(card.id)
                    since[cards[index].prompt!.id] = CACurrentMediaTime()
                    stage.show(cards)
                    break
                }
            }
            try await stage.wait(0.03)
        }
        let ids = answers(stage).compactMap(\.prompt)
        XCTAssertEqual(ids.count, Set(ids).count, "Answered twice")
        XCTAssertEqual(ids.count, sent)
        XCTAssertGreaterThan(sent, 8)
        print("MEASURE real screen: \(tries) presses, \(sent) answers, \(number) requests")
    }

    /// Cards find their height when they come up from below. Nothing above may move then.
    func testScrollingDoesNotJump() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let prompts = [Samples.short, Samples.command, Samples.question, Samples.diff, Samples.plan, again(Samples.short, "s2"), again(Samples.command, "c2"), again(Samples.diff, "d2"), again(Samples.plan, "p2")]
        let cards = prompts.enumerated().map { stage.card("s\($0.offset)", prompt: $0.element, at: Int64($0.offset)) }
        stage.show(cards)
        try await stage.wait(0.8)
        let scroll = try XCTUnwrap(stage.scrollView(.inbox))
        func tops() -> [String: CGFloat] {
            Dictionary(uniqueKeysWithValues: cards.compactMap { card in stage.app.decisions.top(of: .init(session: card.id, place: .inbox)).map { (card.id, $0) } })
        }
        var before = tops(), worst: CGFloat = 0
        for direction in [CGFloat(1), -1] {
            for _ in 0..<150 {
                let end = scroll.contentSize.height + scroll.adjustedContentInset.bottom - scroll.bounds.height
                let step = direction > 0 ? min(24, end - scroll.contentOffset.y) : -min(24, scroll.contentOffset.y + scroll.adjustedContentInset.top)
                guard abs(step) > 1 else { break }
                scroll.contentOffset.y += step
                try await stage.wait(0.04)
                let after = tops()
                for (id, top) in after {
                    guard let old = before[id], top > -200, top < stage.height else { continue }
                    let jump = abs(old - step - top)
                    if jump > 1 { print("JUMP", direction, id, old, "->", top, "step", step) }
                    worst = max(worst, jump)
                }
                before = after
            }
        }
        print("MEASURE largest jump while scrolling: \(worst) points")
        XCTAssertLessThan(worst, 2)
    }

    /// Something opens on a card far down the list. Its first line stays where it is.
    func testOpeningACardMovesNothing() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let prompts = [Samples.short, again(Samples.short, "s1"), again(Samples.short, "s2"), again(Samples.short, "s3"), again(Samples.short, "s4"), Samples.command, again(Samples.diff, "d2"), again(Samples.short, "s5"), again(Samples.short, "s6")]
        let cards = prompts.enumerated().map { stage.card("s\($0.offset)", prompt: $0.element, at: Int64($0.offset)) }
        let rest = (0..<30).map { stage.card("w\($0)", prompt: nil, state: .done, at: Int64($0)) }
        stage.show(cards + rest)
        try await stage.wait(0.8)
        let scroll = try XCTUnwrap(stage.scrollView(.inbox))
        for (index, name) in [(5, "command"), (6, "diff")] {
            let spot = AnswerGate.Spot(session: "s\(index)", place: .inbox)
            for _ in 0..<200 {
                if let top = stage.app.decisions.top(of: spot), top < 260 { break }
                scroll.contentOffset.y += 20
                try await stage.wait(0.02)
            }
            try await stage.wait(0.5)
            let before = try XCTUnwrap(stage.app.decisions.top(of: spot))
            var low = before, high = before, sizes: [Int] = [], path: [Int] = []
            let watch = scroll.observe(\.contentSize) { view, _ in MainActor.assumeIsolated { let size = Int(view.contentSize.height); if sizes.last != size { sizes.append(size) } } }
            stage.app.decisions.unfold(prompts[index])
            for _ in 0..<60 {
                try await stage.wait(0.015)
                if let top = stage.app.decisions.top(of: spot) { low = min(low, top); high = max(high, top); path.append(Int(top - before)) }
            }
            watch.invalidate()
            print("MEASURE open \(name): ends \(Int((stage.app.decisions.top(of: spot) ?? 0) - before)) moved \(Int(low - before)) to \(Int(high - before)) points, \(path) sizes \(sizes)")
            XCTAssertLessThan(high - low, 3, name)
        }
    }

    /// Another Mac can have a session with the same name.
    func testNothingOfTheOldMacStays() async throws {
        let stage = try Stage()
        defer { stage.close() }
        let a = again(Samples.short, "A"), card = stage.card(prompt: a)
        stage.show([card])
        _ = try await stage.opens(.inbox)
        XCTAssertTrue(stage.app.decisions.answer(a, on: card, with: .option("1"), at: .inbox))
        XCTAssertFalse(stage.app.decisions.held.isEmpty)
        Purge.run()
        XCTAssertTrue(stage.app.decisions.held.isEmpty)
        XCTAssertEqual(stage.app.decisions.phase(card.id), .open(nil))
        XCTAssertFalse(stage.isOpen(.inbox))
    }

    /// At rest nothing is watched, so a waiting card costs nothing.
    func testNoWorkAtRest() async throws {
        let stage = try Stage()
        defer { stage.close() }
        stage.show([stage.card(prompt: Samples.short)])
        _ = try await stage.opens(.inbox)
        try await stage.wait(0.3)
        XCTAssertFalse(stage.app.decisions.isWatching(.init(session: "term_a", place: .inbox)))
    }
}

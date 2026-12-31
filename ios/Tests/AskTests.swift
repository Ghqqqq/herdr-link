import SwiftUI
import XCTest
@testable import HerdrLink

final class AskTests: XCTestCase {
    private func option(_ id: String, _ label: String, _ role: Prompt.Option.Role = .neutral, hint: String? = nil, checked: Bool? = nil) -> Prompt.Option {
        .init(id: id, label: label, hint: hint, role: role, checked: checked)
    }

    private func prompt(_ id: String, _ kind: Prompt.Kind = .approval, _ title: String = "Bash command", detail: String? = "make index", diff: String? = nil,
                        step: String? = nil, options: [Prompt.Option]? = nil, free: Bool = false, multi: Bool? = nil) -> Prompt {
        Prompt(id: id, fp: "fp-" + id, kind: kind, title: title, detail: detail, diff: diff, step: step,
               options: options ?? [option("1", "Yes", .accept), option("2", "Yes, and don’t ask again for: make *", .acceptMore), option("3", "No", .reject)],
               freeText: free, assurance: .checked, multi: multi)
    }

    // MARK: The gate

    private let inbox = AnswerGate.Spot(session: "a", place: .inbox)
    private let session = AnswerGate.Spot(session: "a", place: .session)
    private let place = CGRect(x: 20, y: 300, width: 320, height: 44)
    private var middle: CGPoint { CGPoint(x: 180, y: 322) }

    private func picture(_ prompt: Prompt, asking: Prompt.Option? = nil, at place: CGRect? = nil) -> AnswerGate.Picture {
        .init(prompt: prompt, asking: asking, place: place ?? self.place)
    }

    func testGateOpensAfterItsTime() {
        let shown = picture(prompt("p1"))
        var gate = AnswerGate()
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 5), "Nothing was painted")
        gate.painted(shown, at: inbox, now: 10)
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 10.34))
        XCTAssertFalse(gate.isOpen(inbox, now: 10.34))
        XCTAssertTrue(gate.isOpen(inbox, now: 10.36))
        // The same picture again changes nothing.
        gate.painted(shown, at: inbox, now: 10.3)
        let pass = gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 10.36)
        XCTAssertEqual(pass?.prompt, shown.prompt)
        XCTAssertEqual(pass?.answer, .option("1"))
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 20), "Once")
    }

    func testFingerHasToComeDownOnAnOpenGate() {
        let shown = picture(prompt("p1"))
        var gate = AnswerGate()
        gate.painted(shown, at: inbox, now: 10)
        // Down too early, however long the finger rests.
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: .init(down: 10.2, point: middle), now: 12))
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: .init(down: 11, point: CGPoint(x: 180, y: 500)), now: 11.1), "Another place")
        XCTAssertNotNil(gate.pass(.option("1"), shown, at: inbox, touch: .init(down: 11, point: middle), now: 11.1))
    }

    func testAnyChangeClosesTheGate() {
        let one = prompt("p1"), two = prompt("p2")
        let changes: [(String, AnswerGate.Picture?)] = [
            ("another request", picture(two)),
            ("the same words, asked again", picture(prompt("p1b"))),
            ("moved", picture(one, at: place.offsetBy(dx: 0, dy: 5))),
            ("another width", picture(one, at: place.insetBy(dx: 10, dy: 0))),
            ("asks again", picture(one, asking: one.options[1])),
            ("not complete", nil)
        ]
        for (name, change) in changes {
            var gate = AnswerGate()
            gate.painted(picture(one), at: inbox, now: 0)
            gate.painted(change, at: inbox, now: 1)
            let last = change ?? picture(one)
            let answer = Answer.option(last.asking?.id ?? "1")
            XCTAssertNil(gate.pass(answer, last, at: inbox, touch: .init(down: 0.9, point: middle), now: 1.1), name)
            XCTAssertNil(gate.pass(answer, last, at: inbox, touch: nil, now: 1.2), name)
        }
        // Less than anybody can feel, but never by many small steps.
        var gate = AnswerGate()
        for step in 0..<10 { gate.painted(picture(one, at: place.offsetBy(dx: 0, dy: CGFloat(step) * 0.6)), at: inbox, now: Double(step) * 0.1) }
        XCTAssertFalse(gate.isOpen(inbox, now: 1))
    }

    /// The last points of a page that runs out count as standing, but only so far as no other answer
    /// can have been under the finger. Measured: about seven points in 0.43 seconds.
    func testAPageThatRunsOutCountsAsStanding() {
        let one = prompt("p1")
        func at(_ y: CGFloat, _ prompt: Prompt) -> AnswerGate.Picture { picture(prompt, at: place.offsetBy(dx: 0, dy: y)) }
        var gate = AnswerGate()
        for step in 0...26 { gate.glided(at(-7 * (1 - pow(1 - CGFloat(step) / 26, 2)), one), at: inbox, now: Double(step) / 60) }
        gate.painted(at(-7, one), at: inbox, now: 0.45)
        XCTAssertTrue(gate.isOpen(inbox, now: 0.46))
        XCTAssertNotNil(gate.pass(.option("1"), at(-7, one), at: inbox, touch: .init(down: 0.46, point: CGPoint(x: middle.x, y: middle.y - 7)), now: 0.5))
        // Further than that it begins again, however slowly it goes.
        gate = AnswerGate()
        for step in 0...40 { gate.glided(at(CGFloat(step), one), at: inbox, now: Double(step) * 0.04) }
        XCTAssertFalse(gate.isOpen(inbox, now: 1.6))
        // And another request in the same place always does.
        gate = AnswerGate()
        gate.glided(at(0, one), at: inbox, now: 0)
        gate.glided(at(1, prompt("p2")), at: inbox, now: 1)
        XCTAssertFalse(gate.isOpen(inbox, now: 1.1))
        // What moves without a finger is not a page that runs out.
        gate = AnswerGate()
        gate.painted(at(0, one), at: inbox, now: 0)
        gate.painted(at(4, one), at: inbox, now: 1)
        XCTAssertFalse(gate.isOpen(inbox, now: 1.1))
    }

    func testEachColumnStandsForItself() {
        let shown = picture(prompt("p1"))
        var gate = AnswerGate()
        gate.painted(shown, at: inbox, now: 0)
        gate.painted(shown, at: session, now: 5)
        XCTAssertNil(gate.pass(.option("1"), shown, at: session, touch: nil, now: 5.1))
        gate.painted(shown, at: session, now: 5.2)
        XCTAssertNotNil(gate.pass(.option("1"), shown, at: session, touch: nil, now: 5.6))
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 9), "Answered in the other column")
    }

    func testRefusedAnswerCanBeGivenAgain() throws {
        let shown = picture(prompt("p1"))
        var gate = AnswerGate()
        gate.painted(shown, at: inbox, now: 0)
        let pass = try XCTUnwrap(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 1))
        gate.returned(pass)
        XCTAssertNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 1.1), "It has to stand again")
        gate.painted(shown, at: inbox, now: 1.2)
        XCTAssertNotNil(gate.pass(.option("1"), shown, at: inbox, touch: nil, now: 1.6))
    }

    /// The confirmation of A is open, and the Mac replaces A by B with the same options.
    func testConfirmationNeverMovesToAnotherRequest() {
        let a = prompt("A", detail: "make index"), b = prompt("B", detail: "rm -rf build")
        let wider = a.options[1]
        XCTAssertEqual(b.options[1].id, wider.id)
        var gate = AnswerGate()
        gate.painted(picture(a, asking: wider), at: inbox, now: 0)
        XCTAssertTrue(gate.isOpen(inbox, now: 1))
        // The button still belongs to A, the screen already shows B.
        XCTAssertNil(gate.pass(.option(wider.id), picture(b, asking: wider), at: inbox, touch: nil, now: 1))
        gate.painted(picture(b), at: inbox, now: 2)
        XCTAssertNil(gate.pass(.option(wider.id), picture(a, asking: wider), at: inbox, touch: nil, now: 3))
        gate.painted(picture(b), at: inbox, now: 4)
        // Without its own confirmation the wider option of B cannot be given at all.
        XCTAssertNil(gate.pass(.option(wider.id), picture(b), at: inbox, touch: nil, now: 5))
        XCTAssertNotNil(gate.pass(.option("1"), picture(b), at: inbox, touch: nil, now: 5))
    }

    func testOnlyWhatIsOffered() {
        let approval = picture(prompt("p"))
        XCTAssertTrue(AnswerGate.fits(.option("1"), approval))
        XCTAssertTrue(AnswerGate.fits(.option("3"), approval))
        XCTAssertFalse(AnswerGate.fits(.option("2"), approval), "Wider, asks again first")
        XCTAssertFalse(AnswerGate.fits(.option("9"), approval))
        XCTAssertFalse(AnswerGate.fits(.text("x"), approval))
        XCTAssertFalse(AnswerGate.fits(.options(["1"]), approval))
        XCTAssertFalse(AnswerGate.fits(.option("1"), picture(prompt("p"), asking: prompt("p").options[1])), "Another one is asking")
        XCTAssertTrue(AnswerGate.fits(.option("2"), picture(prompt("p"), asking: prompt("p").options[1])))
        let multi = picture(prompt("m", .choice, "Which?", options: [option("1", "[ ] A", checked: false), option("2", "[ ] B", checked: false), option("continue", "Submit")], free: true, multi: true))
        XCTAssertTrue(AnswerGate.fits(.options(["1", "2"]), multi))
        XCTAssertFalse(AnswerGate.fits(.options([]), multi))
        XCTAssertFalse(AnswerGate.fits(.options(["1", "1"]), multi))
        XCTAssertFalse(AnswerGate.fits(.options(["continue"]), multi))
        XCTAssertTrue(AnswerGate.fits(.text("both"), multi))
        XCTAssertFalse(AnswerGate.fits(.text(""), multi))
        XCTAssertFalse(AnswerGate.fits(.both(["1"], "x"), multi), "Only where the assistant takes both")
        var all = multi
        all.takesEveryTick = true
        XCTAssertTrue(AnswerGate.fits(.options([]), all))
        XCTAssertTrue(AnswerGate.fits(.both([], "x"), all))
        XCTAssertFalse(AnswerGate.fits(.both(["9"], "x"), all) || AnswerGate.fits(.both(["1"], ""), all))
    }

    /// Cards come, go, change, fold, move and scroll while fingers come down and go
    /// up at any time. A second bookkeeping, which knows nothing of the gate, says
    /// what stood where and for how long.
    func testRandomCardsAndTaps() {
        struct Card { var id: Int; var prompt: Prompt; var height: CGFloat; var complete: Bool; var asking: Prompt.Option? }
        struct Frame { var time: Double; var prompt: Prompt; var asking: Prompt.Option?; var place: CGRect; var complete: Bool }
        var sent = 0, refused = 0, wrong = 0, missed = 0
        for seed in 0..<60 {
            var random = Seeded(seed: UInt64(seed) &* 7919 &+ 1)
            var gate = AnswerGate()
            var cards: [Card] = []
            var next = 0, scroll: CGFloat = 0, time = 0.0
            var history: [Int: [Frame]] = [:]
            var answered: [String: Int] = [:]
            var finger: (down: Double, up: Double, point: CGPoint, card: Int?)?

            func new(_ id: Int) -> Card {
                next += 1
                return Card(id: id, prompt: prompt("p\(next)", detail: "make \(next % 3)"), height: CGFloat.random(in: 120...320, using: &random), complete: Double.random(in: 0...1, using: &random) > 0.2)
            }
            func place(_ index: Int) -> CGRect {
                let top = cards[..<index].reduce(scroll) { $0 + $1.height }
                return CGRect(x: 20, y: top + cards[index].height - 60, width: 300, height: 44)
            }
            func paint() {
                var present = Set<Int>()
                for index in cards.indices {
                    let card = cards[index], area = place(index)
                    present.insert(card.id)
                    history[card.id, default: []].append(Frame(time: time, prompt: card.prompt, asking: card.asking, place: area, complete: card.complete))
                    gate.painted(card.complete ? .init(prompt: card.prompt, asking: card.asking, place: area) : nil, at: .init(session: "\(card.id)", place: .inbox), now: time)
                }
                for id in history.keys where !present.contains(id) {
                    history[id] = nil
                    gate.painted(nil, at: .init(session: "\(id)", place: .inbox), now: time)
                }
            }
            /// Independent of the gate: every picture since 0.35 s before the finger came down.
            func allowed(_ card: Card, _ area: CGRect, down: Double, point: CGPoint, within drift: CGFloat) -> Bool {
                guard answered[card.prompt.id] == nil, area.insetBy(dx: -drift * 4, dy: -drift * 4).contains(point), let frames = history[card.id] else { return false }
                // 21 pictures are exactly 0.35 s, apart from the last digits.
                let start = down - 0.35 + (drift > 0 ? 1e-9 : -1e-9)
                let before = frames.last { $0.time <= start }
                let rest = frames.filter { $0.time > start }
                guard let before else { return false }
                return ([before] + rest).allSatisfy { frame in
                    frame.complete && frame.prompt == card.prompt && frame.asking == card.asking
                        && abs(frame.place.minY - area.minY) <= drift && abs(frame.place.maxY - area.maxY) <= drift
                }
            }

            while time < 40 {
                time += 1.0 / 60
                // The world changes now and then, in bursts.
                if Double.random(in: 0...1, using: &random) < 0.035 {
                    switch Int.random(in: 0..<8, using: &random) {
                    case 0 where cards.count < 5: cards.append(new((cards.map(\.id).max() ?? 0) + 1 + Int.random(in: 0...1, using: &random)))
                    case 1 where !cards.isEmpty: cards.remove(at: Int.random(in: cards.indices, using: &random))
                    case 2 where !cards.isEmpty:
                        let index = Int.random(in: cards.indices, using: &random)
                        let height = cards[index].height
                        cards[index] = new(cards[index].id)
                        // Often the next request looks exactly like the last one.
                        if Bool.random(using: &random) { cards[index].height = height; cards[index].complete = true }
                    case 3 where !cards.isEmpty: cards[Int.random(in: cards.indices, using: &random)].complete.toggle()
                    case 4: scroll += CGFloat.random(in: -90...90, using: &random)
                    case 5 where !cards.isEmpty:
                        let index = Int.random(in: cards.indices, using: &random)
                        cards[index].asking = cards[index].asking == nil ? cards[index].prompt.options[1] : nil
                    case 6 where cards.count > 1: cards.swapAt(0, cards.count - 1)
                    default: if cards.isEmpty { cards = [new(1), new(2), new(3)] }
                    }
                }
                paint()
                // A tap, sometimes a double tap, sometimes a finger that rests.
                if finger == nil, !cards.isEmpty, Double.random(in: 0...1, using: &random) < 0.06 {
                    let index = Int.random(in: cards.indices, using: &random), area = place(index)
                    let point = CGPoint(x: area.midX, y: area.midY + CGFloat.random(in: -21...21, using: &random))
                    finger = (time, time + Double.random(in: 0.02...0.7, using: &random), point, cards[index].id)
                }
                if let touch = finger, time >= touch.up {
                    finger = nil
                    // The button of a card takes the tap when the card is still there and under the finger.
                    guard let index = cards.firstIndex(where: { $0.id == touch.card }), place(index).insetBy(dx: -30, dy: -30).contains(touch.point) else { continue }
                    let card = cards[index], area = place(index)
                    let answer = Answer.option(card.asking?.id ?? ["1", "3"].randomElement(using: &random) ?? "1")
                    let must = allowed(card, area, down: touch.down, point: touch.point, within: 0)
                    let may = allowed(card, area, down: touch.down, point: touch.point, within: 2)
                    let pass = gate.pass(answer, card.complete ? .init(prompt: card.prompt, asking: card.asking, place: area) : nil,
                                         at: .init(session: "\(card.id)", place: .inbox), touch: .init(down: touch.down, point: touch.point), now: time)
                    if let pass {
                        sent += 1
                        if !may || pass.prompt != card.prompt { wrong += 1 }
                        answered[pass.prompt.id, default: 0] += 1
                    } else {
                        refused += 1
                        if must { missed += 1 }
                    }
                }
            }
            XCTAssertTrue(answered.values.allSatisfy { $0 == 1 }, "Seed \(seed): answered twice")
        }
        XCTAssertEqual(wrong, 0, "An answer went out for something that was not in view long enough")
        XCTAssertEqual(missed, 0, "A tap that should count was refused")
        print("MEASURE random taps: \(sent) sent, \(refused) refused")
        XCTAssertGreaterThan(sent, 500)
        XCTAssertGreaterThan(refused, 500)
    }

    func testSeenCollectsWhatPassedBy() {
        func size(_ height: CGFloat, _ width: CGFloat = 300) -> CGSize { CGSize(width: width, height: height) }
        func view(_ top: CGFloat, _ height: CGFloat = 400) -> ClosedRange<CGFloat> { top...(top + height) }
        var seen = Seen()
        // The end was there for a second before the page went to the beginning.
        for step in 0..<60 { seen.look(view(600), at: size(1000), now: Double(step) / 60) }
        seen.look(view(0), at: size(1000), now: 1.01)
        XCTAssertEqual(seen.reach, 0)
        XCTAssertTrue(seen.isWaiting(1.01))
        for step in 1...10 { seen.look(view(0), at: size(1000), now: 1.01 + Double(step) / 60) }
        XCTAssertEqual(seen.reach, 400)
        // A finger pulls the page.
        for step in 1...29 { seen.look(view(CGFloat(step * 20)), at: size(1000), now: 1.2 + Double(step) * 0.03) }
        XCTAssertFalse(seen.isComplete)
        for step in 0...7 { seen.look(view(600), at: size(1000), now: 2.1 + Double(step) / 60) }
        XCTAssertTrue(seen.isComplete)
        // Turned or unfolded: the same lines, broken elsewhere.
        seen.look(view(0, 100), at: size(600, 500), now: 3)
        XCTAssertTrue(seen.isComplete)
        // The same width and more text: that part is new.
        seen.look(view(0, 100), at: size(900, 500), now: 4)
        XCTAssertFalse(seen.isComplete)

        // The first lines fit, the others are still to come, and the card finds its width.
        var early = Seen()
        for step in 0...12 { early.look(view(0), at: size(300, 280), isAll: false, now: Double(step) / 60) }
        XCTAssertFalse(early.isComplete)
        early.look(view(0), at: size(900), now: 0.3)
        XCTAssertFalse(early.isComplete)

        // Lines that come in below do not take away what was read above.
        var growing = Seen()
        for step in 0...12 { growing.look(view(0), at: size(1000 + CGFloat(step) * 50), now: Double(step) / 60) }
        growing.look(view(0), at: size(2000), now: 0.3)
        XCTAssertEqual(growing.reach, 400)
        growing.look(view(0), at: size(500), now: 0.4)
        XCTAssertEqual(growing.reach, 0)

        // 3600 points in a second: each line is there for more than a tenth, also when the
        // phone is busy and looks only four times.
        for pictures in [60, 8] {
            var pulled = Seen()
            for step in 0...pictures { pulled.look(view(CGFloat(step) * 3600 / CGFloat(pictures)), at: size(4000), now: Double(step) / Double(pictures)) }
            for step in 1...8 { pulled.look(view(3600), at: size(4000), now: 1 + Double(step) / 60) }
            XCTAssertTrue(pulled.isComplete, "\(pictures): \(pulled.reach)")
        }
        // 9000 points: nobody can see that. The reader has to go back to where he was.
        var fast = Seen()
        for step in 0...12 { fast.look(view(0), at: size(9400), now: Double(step) / 60) }
        for step in 0...60 { fast.look(view(CGFloat(step * 150)), at: size(9400), now: 1 + Double(step) / 60) }
        for step in 0...20 { fast.look(view(9000), at: size(9400), now: 2.1 + Double(step) / 60) }
        XCTAssertLessThan(fast.reach, 1000)
        XCTAssertFalse(fast.isComplete)

        // Out of sight in between.
        var away = Seen()
        away.look(view(0), at: size(1000), now: 0)
        away.lookAway()
        away.look(view(0), at: size(1000), now: 5)
        XCTAssertEqual(away.reach, 0)
        away.look(view(2000), at: size(1000), now: 6)
        XCTAssertEqual(away.reach, 0)

        var short = Seen()
        short.look(-200...300, at: size(50), now: 0)
        XCTAssertTrue(short.isComplete, "All at once")
    }

    // MARK: Long texts

    func testFoldCutsBetweenLinesAndCounts() throws {
        let lines = (0..<30).map { CGRect(x: 0, y: CGFloat($0) * 23, width: 200, height: 20) }
        let cut = try XCTUnwrap(FoldCut(lines: lines.shuffled(), full: 690, limit: 184))
        XCTAssertEqual(cut.hidden, 22)
        XCTAssertEqual(cut.height, 7 * 23 + 23)
        XCTAssertNil(FoldCut(lines: Array(lines.prefix(8)), full: 184, limit: 184))
        // A tap for five lines is not worth it.
        XCTAssertNil(FoldCut(lines: Array(lines.prefix(13)), full: 299, limit: 184))
        XCTAssertNotNil(FoldCut(lines: Array(lines.prefix(14)), full: 322, limit: 184))
        // Line number and text stand in one row.
        let pairs = lines + lines.map { $0.offsetBy(dx: 220, dy: 1) }
        XCTAssertEqual(FoldCut(lines: pairs, full: 690, limit: 184)?.hidden, 22)
        // 276 more lines of a change, which break twice as often as they are.
        XCTAssertEqual(FoldCut(lines: lines, full: 690, limit: 184, more: 285, laid: 15)?.hidden, 22 + 570)
    }

    // MARK: Words

    func testCommandsSayWhatWillRun() {
        for title in ["Bash command", "Run this command?", "Would you like to run the following command?"] {
            let ask = Ask(prompt("p", .approval, title))
            XCTAssertEqual(ask.lead, "想运行")
            XCTAssertEqual(ask.body, "make index")
        }
        // The command is never touched, also when it looks like a label.
        XCTAssertEqual(Ask(prompt("p", detail: "Command: x\n$ y")).body, "Command: x\n$ y")
        var codex = prompt("p", .approval, "Would you like to run the following command?", detail: "touch a.txt\n--flag")
        codex.note = "Environment: local\n\nThe sandbox is read-only."
        XCTAssertEqual(Ask(codex).notes, ["环境：local", "The sandbox is read-only."])
        var quoted = prompt("p")
        quoted.warning = "Quoted text in this command can't be checked before it runs"
        XCTAssertEqual(Ask(quoted).warning, "引号里的内容，运行前检查不了。")
        quoted.warning = "Something new"
        XCTAssertEqual(Ask(quoted).warning, "Something new")
        // Nothing is translated that only looks similar.
        let other = Ask(prompt("p", .approval, "Bash command?"))
        XCTAssertEqual(other.lead, "Bash command?")
        XCTAssertEqual(other.body, "make index")
        XCTAssertTrue(Ask(prompt("p", detail: nil)).isIncomplete)
    }

    func testPartialQuestionHasNoAnswersUntilItFits() {
        var cropped = prompt("q", .choice, "Which?", detail: nil, options: [option("1", "A")], free: true)
        cropped.more = true
        XCTAssertTrue(Ask(cropped).isIncomplete)
        XCTAssertFalse(AnswerGate.fits(.option("1"), picture(cropped)))
        XCTAssertFalse(AnswerGate.fits(.text("other"), picture(cropped)))
        cropped.more = nil
        XCTAssertFalse(Ask(cropped).isIncomplete)
        XCTAssertTrue(AnswerGate.fits(.option("1"), picture(cropped)))
    }

    func testOnlyRefusalForMissingOrTruncatedChanges() {
        var edit = prompt("e", .approval, "Would you like to make the following edits?", detail: "unavailable")
        for cut in [false, true] {
            if cut {
                edit.diff = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-x\n+y"
                edit.note = "Diff truncated at a line boundary (32 KiB limit)."
            }
            XCTAssertTrue(Ask(edit).isIncomplete)
            XCTAssertFalse(AnswerGate.fits(.option("1"), picture(edit)))
            XCTAssertFalse(AnswerGate.fits(.option("2"), picture(edit, asking: edit.options[1])))
            XCTAssertTrue(AnswerGate.fits(.option("3"), picture(edit)))
        }
        // A large edit names the target and shows whole lines with a cut notice.
        edit.detail = "x"
        XCTAssertFalse(Ask(edit).isIncomplete)
        XCTAssertTrue(AnswerGate.fits(.option("1"), picture(edit)))
    }

    func testFiles() {
        let edit = Ask(prompt("p", .approval, "Do you want to make this edit to src/a b.css?", detail: "src/a b.css", diff: "--- a/src/a b.css\n+++ b/src/a b.css\n@@ -1 +1 @@\n-a\n+b"))
        XCTAssertEqual([edit.lead, edit.body], ["想修改", "src/a b.css"])
        XCTAssertNil(edit.file)
        XCTAssertFalse(edit.lacksChanges)
        XCTAssertEqual(Ask(prompt("p", .approval, "Do you want to overwrite a.md?", detail: "a.md")).lead, "想覆盖")
        var codex = prompt("p", .approval, "Would you like to make the following edits?", detail: "~/demo/guide.md")
        codex.note = "Apply proposed file edits"
        let ask = Ask(codex)
        XCTAssertEqual([ask.lead, ask.body], ["想修改文件", "~/demo/guide.md"])
        XCTAssertTrue(ask.notes.isEmpty)
        XCTAssertTrue(ask.lacksChanges, "The card says that the lines are not on the phone")
        let agy = Ask(prompt("p", .approval, "Accept this file edit?", detail: "~/a.py  +1 -1\n  4 -   return 1\n  4 +   return 2"))
        XCTAssertEqual(agy.body, "~/a.py  +1 -1")
        XCTAssertEqual(agy.code.count, 2)
        XCTAssertFalse(agy.lacksChanges)
        XCTAssertEqual(Ask.file(of: "--- a/x.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-a"), "x.py")
    }

    func testFileFragmentsNameTheOperationAndKeepBothReplacements() {
        let pair = "@@ -1,1 +1,1 @@\n-a\n+A\n@@ -1,1 +1,1 @@\n-b\n+B\n"
        for (kind, name, word) in [(Ask.Preview.overwrite, "Overwrite this file?", "覆盖"),
                                   (.append, "Append to this file?", "追加"), (.replace, "Accept this file edit?", "替换")] {
            var p = prompt("file", .approval, name, detail: "notes.txt", diff: kind == .replace ? pair : "@@ -0,0 +1,1 @@\n+A\n")
            p.assurance = .bound
            for preview in [nil, kind.rawValue] {
                p.preview = preview
                let ask = Ask(p, agent: .agy)
                XCTAssertEqual(ask.preview, kind)
                XCTAssertTrue(ask.lead.contains(word))
                XCTAssertEqual(ask.body, "notes.txt")
                XCTAssertTrue(ask.notes.joined().contains(kind == .replace ? "上下文" : "原文"))
                XCTAssertFalse(ask.isIncomplete)
            }
            p.diff = nil
            XCTAssertTrue(Ask(p).isIncomplete)
            XCTAssertFalse(AnswerGate.fits(.option("1"), picture(p)))
        }
        XCTAssertEqual(DiffRows.parsed(pair).rows.map(\.text), ["a", "A", "", "b", "B"])
        XCTAssertNil(Ask(prompt("file", .approval, "Accept this file edit?", diff: pair)).preview)
    }

    /// The Mac sends the beginning of a long question as title and all of it as detail.
    func testALongQuestionStandsOnce() {
        let whole = String(repeating: "两边的结果偶尔会差几条，", count: 20) + "\n你希望怎样切换？"
        let prompt = Prompt(id: "q", fp: "q", kind: .choice, title: String(whole.prefix(159)) + "…", detail: whole, options: [], freeText: true, assurance: .checked)
        let ask = Ask(prompt, agent: .claude)
        XCTAssertEqual(ask.body, whole)
        XCTAssertEqual(ask.notes, [])
        XCTAssertNil(ask.draft)
    }

    func testQuestions() {
        let draft = Ask(prompt("p", .choice, "Which?", detail: "3.11 please", options: [option("1", "3.12")]), agent: .claude)
        XCTAssertEqual(draft.draft, "3.11 please")
        XCTAssertTrue(draft.notes.isEmpty)
        XCTAssertEqual(Ask(prompt("p", .choice, "Which?", detail: "Draft: a\nb", options: [option("1", "x")]), agent: .codex).draft, "a\nb")
        var plan = prompt("p", .plan, "Would you like to proceed?", detail: "1. Do it")
        plan.note = "Draft: keep the alias"
        XCTAssertEqual(Ask(plan).draft, "keep the alias")
        XCTAssertEqual(Ask(plan).plan, "1. Do it")
        let notes = Ask(prompt("p", .choice, "Which?", detail: "Notes for: Canvas", options: [option("1", "Canvas")], free: true), agent: .codex)
        XCTAssertEqual(notes.notes, ["写的话会作为「Canvas」的备注。"])
        let review = Ask(prompt("p", .choice, "Submit answers", detail: "Output format:  CSV\nChecks:         Lint, Unit"))
        XCTAssertEqual(review.replies, [.init(question: "Output format", answer: "CSV"), .init(question: "Checks", answer: "Lint, Unit")])
        XCTAssertNil(Ask(prompt("p", .choice, "Which?", step: "1/1")).step)
        XCTAssertEqual(OptionWords.recommended("(Recommended) JSON").text, "JSON")
        XCTAssertEqual(OptionWords.recommended("JSON (Recommended)").text, "JSON")
        XCTAssertFalse(OptionWords.recommended("Recommended JSON").isRecommended)
    }

    func testBrokenLinesOfAPlanStayOneStep() {
        let text = "1. Rename it.\n2. Verify: assert calc.plus(2,\n   3) == 5 and more\n3. Done"
        XCTAssertEqual(Ask.unbroken(text), "1. Rename it.\n2. Verify: assert calc.plus(2, 3) == 5 and more\n3. Done")
        for plan in ["1. a\n2. b\n   - c\n3. d", "Text\n\n5. five", "```\n3) x\n```", "## Steps\n1. a\n\n## More\n1. b\n2. c", "1. a\n3. c", "1) a\n2) b"] { XCTAssertEqual(Ask.unbroken(plan), plan) }
    }

    /// Every option of every captured request has a place, and none is lost.
    func testEveryCaptureIsComplete() {
        XCTAssertGreaterThan(CapturedPrompt.all.count, 140)
        for item in CapturedPrompt.all {
            guard let prompt = item.prompt else { continue }
            let name = "\(item.agent.rawValue) \(item.name)"
            let choices = PromptChoices(prompt)
            let placed = [choices.accept, choices.reject, choices.submit].compactMap { $0 } + choices.picks + choices.wider
            XCTAssertEqual(Set(placed.map(\.id)), Set(prompt.options.map(\.id)), name)
            XCTAssertEqual(placed.count, prompt.options.count, name)
            XCTAssertNotEqual(choices.accept?.role, .acceptMore, name)
            for option in choices.wider where option.role == .acceptMore { XCTAssertNotNil(OptionWords.meaning(option), "\(name): \(option.label)") }
            let ask = Ask(prompt, agent: item.agent)
            XCTAssertFalse(ask.summary.isEmpty, name)
            if prompt.kind == .approval { XCTAssertFalse(ask.body.isEmpty, "\(name) does not say what it is about"); XCTAssertFalse(ask.lead.isEmpty, name) }
            // Every word of the Mac is on the card, or is one of the fixed ones.
            let shown = ([ask.lead, ask.body, ask.plan, ask.draft ?? "", ask.file ?? "", ask.warning ?? ""] + ask.notes + ask.code + ask.replies.flatMap { [$0.question, $0.answer] }).joined(separator: " ")
            let known: Set = ["Description:", "Apply", "proposed", "file", "edits", "Environment:", "Reason:", "url:", "prompt:", "Notes", "for:", "Submit", "All", "Draft:"]
            let words = [prompt.detail, prompt.note].compactMap { $0 }.joined(separator: " ").split(whereSeparator: \.isWhitespace).map(String.init)
            for word in words where !known.contains(word) && !word.hasPrefix("Read(") {
                XCTAssertTrue(shown.contains(word.trimmingCharacters(in: CharacterSet(charactersIn: ":"))), "\(name): “\(word)” is missing")
            }
        }
    }

    func testMainButtonsAndWhatTheyLeaveOut() {
        let codex = prompt("p", options: [option("1", "Yes, proceed", .accept, hint: "y"), option("4", "No, continue without running it", .reject, hint: "d"),
                                          option("5", "No, and tell Codex what to do differently", .reject, hint: "esc")])
        let choices = PromptChoices(codex)
        XCTAssertEqual(choices.reject?.id, "4")
        XCTAssertEqual(choices.wider.map(\.id), ["5"], "The other way to say no asks again")
        XCTAssertEqual(choices.remarks(in: codex), ["拒绝后，它跳过这条命令，继续往下做。"])
        let plan = prompt("p", .plan, "Would you like to proceed?", options: [option("1", "Yes, and use auto mode", .acceptMore), option("2", "Yes, manually approve edits", .accept)], free: true)
        XCTAssertEqual(PromptChoices(plan).label(plan.options[1], in: plan), "批准")
        XCTAssertEqual(PromptChoices(plan).remarks(in: plan), ["批准后，每次改文件还会先问你。"])
        let strange = prompt("p", options: [option("1", "Yes, but only on Friday", .accept), option("2", "No", .reject)])
        XCTAssertEqual(PromptChoices(strange).remarks(in: strange), ["批准：Yes, but only on Friday"])
        XCTAssertEqual(Decisions.choice(codex, .option("5")), .reject)
        XCTAssertEqual(Decisions.choice(codex, .option("1")), .approve)
        XCTAssertEqual(Decisions.Choice.options(["代码格式", "单元测试"]).sending, "已选 2 项：代码格式、单元测试，正在送达")
        XCTAssertEqual(Decisions.Choice.option("JSON").sending, "已选「JSON」，正在送达")
    }

    func testTicksBelongToOneRequest() {
        let options = [option("1", "[ ] A", checked: false), option("2", "[✔] B", checked: true), option("continue", "Next")]
        let first = prompt("m1", .choice, "Which?", options: options, multi: true)
        var ticks = Ticks(first)
        ticks.toggle("1")
        ticks.toggle("2")
        XCTAssertEqual(ticks.ids(first), ["1"])
        XCTAssertEqual(PromptChoices(first).submit?.id, "continue")
        XCTAssertEqual(PromptChoices(first).picks.map(\.id), ["1", "2"])
    }

    @MainActor func testOnlyFoldableCardsMeasureLines() throws {
        var edit = Samples.diff
        edit.diff = "@@ -0,0 +1,600 @@\n" + String(repeating: "+new line\n", count: 600)
        var measure = TextMeasure(prompt: edit.id)
        XCTAssertEqual(measure.fold(isWhole: true, of: edit), .unknown)
        for whole in [false, true] {
            if whole { measure.rows = TextMeasure.lines(edit) }
            let before = PromptBody.meteredLines
            let window = try feedWindow(ScrollView {
                PromptBody(prompt: edit, ask: Ask(edit), before: [], isWhole: whole, measure: .constant(measure))
                    .environment(Pane(.session))
            })
            defer { window.isHidden = true }
            if whole {
                XCTAssertEqual(measure.fold(isWhole: true, of: edit), .whole)
                XCTAssertEqual(PromptBody.meteredLines - before, 0)
            } else { XCTAssertGreaterThan(PromptBody.meteredLines, before) }
        }
    }

    func testEarlierAnswersSayTheEntireQuestionAndAnswer() {
        let step = Trail.Step(id: 1, question: "只处理这个文件吗？", answer: "是，保留其他文件")
        XCTAssertEqual(step.spoken(kept: true), "第 1 题，只处理这个文件吗？ 已暂存的回答：是，保留其他文件")
        XCTAssertEqual(step.spoken(kept: false), "第 1 题，只处理这个文件吗？ 已回答：是，保留其他文件")
    }

    @MainActor func testEarlierQuestionsWrapWithLargeType() {
        let next = prompt("two", .choice, "下一题？", detail: nil, step: "2/2")
        func height(_ question: String, _ answer: String) -> CGFloat {
            let step = Trail.Step(id: 1, question: question, answer: answer)
            let body = PromptBody(prompt: next, ask: Ask(next), before: [step], isWhole: true, measure: .constant(TextMeasure()))
                .environment(Pane(.session)).dynamicTypeSize(.accessibility5)
            return UIHostingController(rootView: body).sizeThatFits(in: CGSize(width: 230, height: 4000)).height
        }
        let short = height("继续吗？", "是")
        XCTAssertGreaterThan(height(String(repeating: "是否继续处理这个文件？", count: 4), "是"), short + 40)
        XCTAssertGreaterThan(height("继续吗？", String(repeating: "只处理这个文件。", count: 4)), short + 40)
    }

    func testTrail() {
        var trail = Trail()
        let one = prompt("1", .choice, "Format?", step: "1/3"), two = prompt("2", .choice, "Checks?", step: "2/3"), three = prompt("3", .choice, "Name?", step: "3/3")
        trail.answered(one, with: "CSV")
        XCTAssertEqual(trail.before(two).map(\.answer), ["CSV"])
        trail.answered(two, with: "Lint、Unit")
        XCTAssertEqual(trail.before(three).map(\.answer), ["CSV", "Lint、Unit"])
        XCTAssertTrue(trail.before(one).isEmpty)
        // Somebody went back on the Mac.
        trail.answered(one, with: "JSON")
        XCTAssertEqual(trail.before(two).map(\.answer), ["JSON"])
        XCTAssertTrue(trail.before(prompt("x", .choice, "Other?", step: "2/4")).isEmpty)
        trail.answered(prompt("y", .choice, "Only one?", step: "1/1"), with: "x")
        XCTAssertEqual(trail.steps.count, 1)
    }

    func testOnlyGroupedAnswersAreKept() {
        var p = prompt("q", .choice, "Fruit?", step: "1/2", options: [option("a", "Apple"), option("b", "取消请求", .reject)], free: true)
        p.assurance = .bound
        p.optional = true
        XCTAssertNil(p.batchAction)
        XCTAssertEqual(Decisions.choice(p, .option("a")), .option("Apple"))
        p.batch = "batch"
        p.options[1].endsBatch = true
        XCTAssertEqual(p.writeAction, "下一题")
        XCTAssertEqual(Decisions.choice(p, .text("Pear")).delivered, "已暂存，尚未提交")
        XCTAssertEqual(Decisions.choice(p, .option("b")), .option("取消请求"))
        p.step = "2/2"
        XCTAssertEqual(p.writeAction, "全部提交")
        XCTAssertEqual(Decisions.choice(p, .option("a")), .submitAll)
        XCTAssertEqual(Decisions.choice(p, .option("b")), .option("取消请求"))
    }

    func testRecapIncludesTheTicksThatTravelWithTheWords() {
        var p = prompt("q", .choice, "Fruit?", step: "1/2", options: [
            option("1", "[x] Pear", checked: true), option("2", "[ ] Apple", checked: false)
        ], free: true, multi: true)
        XCTAssertEqual(Decisions.words(p, .text("Lime")), "Pear、Lime")
        XCTAssertEqual(Decisions.words(p, .both([], "Lime")), "Lime")
        p.assurance = .bound
        XCTAssertEqual(Decisions.words(p, .text("Lime")), "Lime")
        XCTAssertEqual(Decisions.words(p, .both(["2"], "Lime")), "Apple、Lime")
    }

    @MainActor func testPlanVerdictsRequireIdenticalBytesAndLeaveOnPurge() {
        let plain = "# Caf\u{e9} \(UUID())", other = plain.decomposedStringWithCanonicalMapping
        let lossy = plain + "\n[step](https://example.test/step)"
        XCTAssertEqual(plain, other)
        XCTAssertTrue(PlanPage.isExact(plain))
        XCTAssertFalse(PlanPage.isExact(lossy))
        XCTAssertEqual(PlanPage.cached(plain), true)
        XCTAssertEqual(PlanPage.cached(lossy), false)
        XCTAssertNil(PlanPage.cached(other))
        Purge.run()
        XCTAssertNil(PlanPage.cached(plain))
        XCTAssertNil(PlanPage.cached(lossy))
    }

    /// What Markdown would leave out of a plan makes the card show the text itself.
    func testAPlanIsLaidOutOnlyWhenNothingIsMissing() throws {
        let fine = [
            try XCTUnwrap(Samples.plan.detail),
            "# Plan\n\n**Goal:** move `a*b*c` now, then **读取 `x`**。\n\n- [ ] one\n- [x] two\n  - three\n\n> **quoted text** here\n\n---\n\n```sh\nrm build/*\n# not a heading\n```\n",
            "| Step | Command |\n|---|:--:|\n| 1 | `make` |\n| 2 | make test |\n\nafter",
            "1. Edit `/Users/me/Projects/atlas/Sources/Search/Index.swift`\n2. Run rm build/* once\n10) last",
            "~~~\n2) Publish\n~~~", "- one\n  - **two words** x\n    - three\n1. four\n   - **five:** y\n\n   more of four", "- **Goal** first\n- **Why:** `x/**` stays\n\nThen **two words** and 把**索引**拆开。", "a | b", "x > 5 and y < 3", "Keep snake_case_name and 2 * 3 * 4"
        ]
        for plan in fine { XCTAssertTrue(PlanPage.isExact(plan), "\(plan.debugDescription)\n\(PlanPage.bare(plan))") }
        let lossy = [
            "| Step | Command |\n|---|---|\n| 1 | make | publish --prod |",
            "See [the script](https://example.test/run.sh) first",
            "``` sh publish --prod\nmake\n```",
            "Rename \\*all\\* files", "Use __init__ here", "Run: rsync --exclude=*.db* src/ dest/", "Copy **/a and b/** there", "A *slanted* word",
            "Run: rsync --include=\"**prod**\" --exclude=\"*\" src/ dest/", "Run rsync --include **prod** src/ dest/", "Use '**my dir**' only",
            "Stage the files:\n\n    git add -- \\\n    **prod**.env", "Stage:\ngit add \\\n**prod** x", "Stage:\n\n\trm **a b** c", "**prod**.env is first",
            "- Apply these filter rules:\n\n      + /public/\n      - /private/", "> Run this:\n>\n>     git add -- **密钥**", "> > **deep text**",
            "1. Run\n\n        - **a b**", "Stage:\n\n    - **a b** c", "Text\n\n    | **a b** |\n    |---|", "**prod** alone"
        ]
        for plan in lossy { XCTAssertFalse(PlanPage.isExact(plan), plan.debugDescription) }
        // The join of broken lines must not reach into a fence.
        let fenced = "Release:\n~~~\n2) Publish to production\n~~~"
        XCTAssertTrue(PlanPage.isExact(fenced))
        XCTAssertEqual(Ask(Prompt(id: "p", fp: "p", kind: .plan, title: "Implement this plan?", detail: fenced, options: [], freeText: false, assurance: .checked)).source, fenced)
    }

    /// Code of a plan that is being decided on is laid out completely, in parts that can be drawn.
    func testWholeCodeLeavesNothingOut() {
        let short = (0..<40).map { "echo \($0)" }.joined(separator: "\n") + "\n\n"
        XCTAssertEqual(WholeCode.parts(short).joined(separator: "\n"), short)
        XCTAssertGreaterThan(WholeCode.parts(short).count, 2)
        let long = String(repeating: "x", count: 5000)
        XCTAssertEqual(WholeCode.parts("a\n" + long + "\nb").joined(), "a" + long + "b")
        XCTAssertTrue(WholeCode.parts(long).allSatisfy { $0.count <= 1200 })
        XCTAssertNil(FoldCut(lines: [], full: 900, limit: 184, more: 40, laid: 7), "Nothing is laid out yet")
    }
}

struct Seeded: RandomNumberGenerator {
    private var state: UInt64
    init(seed: UInt64) { state = seed }
    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}

extension AskTests {
    func testWiderExplanationIncludesTheScopeAndSkipsKeys() throws {
        let label = "Yes, and don’t ask again for: make *"
        let rule = try XCTUnwrap(OptionWords.meaning(option("more", label, .acceptMore)))
        for scope in ["session", "userSettings"] {
            let hint = scope + " · Bash(make *)"
            let more = option("more", label, .acceptMore, hint: hint)
            XCTAssertEqual(OptionWords.meaning(more), rule + "\n" + hint)
        }
        XCTAssertEqual(OptionWords.meaning(option("more", label, .acceptMore, hint: "2")), rule)
    }

    func testWiderActionsKeepScopeAndUnknownWords() {
        for p in CapturedPrompt.all.compactMap(\.prompt) where p.kind == .approval {
            for option in p.options where option.role == .acceptMore {
                XCTAssertNotNil(OptionWords.action(option), option.label)
            }
        }
        for (label, hint, name) in [
            ("Yes, and don’t ask again for: make *", "userSettings · Bash(make *)", "允许并记住"),
            ("Yes, grant these permissions for this session", "a", "本次会话允许"),
            ("Yes, and always allow (Persist to settings.json)", "PERMISSION_SCOPE_GLOBAL · commands that start with 'make'", "始终允许")
        ] {
            let more = option("2", label, .acceptMore, hint: hint)
            XCTAssertEqual(OptionWords.action(more), name)
            if hint.count > 1 { XCTAssertTrue(OptionWords.meaning(more)?.contains(hint) == true) }
            let p = prompt("p", options: [more])
            XCTAssertFalse(AnswerGate.fits(.option("2"), picture(p)))
            XCTAssertTrue(AnswerGate.fits(.option("2"), picture(p, asking: more)))
        }
        let label = String(repeating: "Yes, but only on Friday ", count: 15)
        let other = option("2", label, .acceptMore, hint: "Specific scope")
        XCTAssertNil(OptionWords.action(other))
        XCTAssertEqual(OptionWords.label(other), label)
        XCTAssertEqual(OptionWords.meaning(other), "Specific scope")
    }
}

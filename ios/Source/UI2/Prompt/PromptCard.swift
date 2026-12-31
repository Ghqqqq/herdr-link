import SwiftUI

/// A request that waits for the user. The only warm surface of the app.
struct PromptCard: View {
    enum Place {
        /// Names the session, because it stands between others.
        case inbox
        /// Names the state, because the session is already on the screen.
        case session
        /// Two lines without buttons: the request is open in the next column.
        case brief
    }

    let card: SessionCard
    var place: Place
    var open: () -> Void = {}
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.writtenPlan) private var writtenPlan
    @Environment(\.isCovered) private var isCovered
    @State private var watch = CardWatch()
    /// An option that grants more was chosen and asks again.
    @State private var confirming: Confirming?
    @State private var measured = TextMeasure()

    private struct Confirming: Equatable { var prompt: Prompt.ID; var option: Prompt.Option }

    static let space = "request"

    private var phase: Decisions.Phase { app.decisions.phase(card.id) }
    private var isLit: Bool {
        switch phase {
        case .open, .uncertain: return true
        case .sending, .delivered, .elsewhere: return false
        }
    }
    /// Warm is only what waits. A question that the assistant works past stands on a calm card.
    private var isCalm: Bool { card.hasOptionalQuestion }

    var body: some View {
        let shown = app.decisions.shown(card)
        VStack(alignment: .leading, spacing: 0) {
            Button(action: open) { header(shown) }.buttonStyle(FadeStyle(pressed: place == .session ? 1 : 0.6))
                .disabled(place == .session)
                .accessibilityIdentifier("card-\(card.id)")
            if place != .brief {
                if shown.list != nil || shown.screen?.isEmpty == false {
                    if place == .session { PageBody(card: shown, isWarm: true).padding(.top, Space.m) }
                    else {
                        Button("打开会话", action: open).buttonStyle(.pill(.lit)).padding(.top, 13).accessibilityIdentifier("openPage-\(card.id)")
                    }
                } else if let prompt = shown.prompt { request(prompt) }
                else { UnreadableRequest(card: card) }
            }
        }
        .padding(.horizontal, Space.l).padding(.top, 14).padding(.bottom, place == .brief ? 14 : Space.l)
        .frame(maxWidth: .infinity, alignment: .leading)
        // Only the light fades. The words change in the same frame as the tap.
        .background { RoundedRectangle.soft(Radius.card).fill(isLit && !isCalm ? Tone.lit : Tone.surface).motion(.lamp, value: isLit && !isCalm) }
        .environment(\.isCalmRequest, isCalm)
        .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { _ in watch.wake() }
        // A column that was hidden comes back without any change of its own.
        .onChange(of: pane.isShown) { watch.wake() }
        .coordinateSpace(.named(PromptCard.space))
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private func request(_ prompt: Prompt) -> some View {
        let ask = Ask(prompt, agent: card.agent)
        let spot = AnswerGate.Spot(session: card.id, place: place == .session ? .session : .inbox)
        let asking = confirming?.prompt == prompt.id ? confirming?.option : nil
        let isWhole = place == .session || app.decisions.isUnfolded(prompt)
        // Text and buttons read the same value. A row that changes its height twice
        // in one pass makes the list forget all heights, and it jumps.
        let measure = measure(prompt)
        let fold = measure.fold(isWhole: isWhole, of: prompt)
        let plan = prompt.kind == .plan ? writtenPlan ?? ask.source : nil
        let isKnown = !ask.isIncomplete
        let canRefuse = (prompt.kind == .approval || prompt.kind == .plan) && PromptChoices(prompt).reject != nil
        let mark = CardWatch.Mark(prompt: prompt, asking: asking, isCut: fold != .whole || !(isKnown || canRefuse), spot: spot, plan: plan, isCovered: isCovered, takesEveryTick: card.takesEveryTick)
        PromptBody(prompt: prompt, ask: ask, before: app.decisions.answersBefore(prompt, in: card.id), isWhole: isWhole,
                   measure: Binding { self.measure(prompt) } set: { measured = $0 })
            .background { CardProbe(watch: watch, part: .text, mark: mark, decisions: app.decisions) }
            .accessibilityActions { if isKnown { spoken(prompt, fold) } }
        remark(prompt, ask)
        PromptAnswers(card: card, prompt: prompt, ask: ask, phase: phase, spot: spot, fold: fold, isKnown: isKnown, watch: watch, mark: mark,
                      confirming: Binding { asking } set: { confirming = $0.map { Confirming(prompt: prompt.id, option: $0) } })
    }

    private func measure(_ prompt: Prompt) -> TextMeasure { measured.prompt == prompt.id ? measured : TextMeasure(prompt: prompt.id) }

    /// The main answers as actions of the text, so that they follow right after it was read.
    @ViewBuilder private func spoken(_ prompt: Prompt, _ fold: Fold) -> some View {
        let choices = PromptChoices(prompt)
        if app.canAct(card.id), isLit, fold == .whole, prompt.kind != .choice {
            if let accept = choices.accept {
                Button(choices.label(accept, in: prompt)) { answer(prompt, accept) }
            }
            if let reject = choices.reject {
                Button(choices.label(reject, in: prompt)) { answer(prompt, reject) }
            }
        }
    }

    private func answer(_ prompt: Prompt, _ option: Prompt.Option) {
        let spot = AnswerGate.Spot(session: card.id, place: place == .session ? .session : .inbox)
        if !app.decisions.answer(prompt, on: card, with: .option(option.id), at: spot.place) {
            UIAccessibility.post(notification: .announcement, argument: app.decisions.nudge(prompt, at: spot).text)
        }
    }

    private func header(_ shown: SessionCard) -> some View {
        let heading = phase.heading
        return HStack(alignment: .top, spacing: Space.m) {
            if place == .session {
                MarkView(mark: !isLit ? .seen : card.worksMeanwhile ? .working : isCalm ? .idle : .waiting, frozen: app.frozenAt(card.id) != nil).padding(.top, 2)
            } else {
                AnimalView(kind: card.agent, pose: isLit ? SceneModel.pose(card) : .rest)
            }
            VStack(alignment: .leading, spacing: 1) {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Text(place == .session ? heading ?? Words.state(shown) : app.actions.title(card)).role(.name).foregroundStyle(Tone.ink)
                        .lineLimit(place == .session ? nil : 2)
                    Spacer(minLength: 0)
                    if let heading {
                        if place != .session { Text(heading).role(.note).foregroundStyle(Tone.dim).layoutPriority(1) }
                    } else {
                        ElapsedText(start: shown.began, frozen: app.frozenAt(card.id), prefix: isCalm ? "" : "等了 ").role(.note).monospacedDigit().foregroundStyle(Tone.dim)
                            .layoutPriority(1)
                    }
                }
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    let lost = place == .session ? nil : app.store.stuck[card.id].map(Words.stuck)
                    Text("\(Text(lost ?? "").fontWeight(.semibold).foregroundStyle(Tone.bad))\(lost == nil ? "" : "，")\(second(shown))")
                        .role(place == .brief ? .live : .note).foregroundStyle(Tone.dim).lineLimit(2)
                    if place != .session, let mac = card.mac {
                        Spacer(minLength: 0)
                        MacTag(name: mac).layoutPriority(1)
                    }
                }
            }
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityHint(place == .session ? "" : "打开会话")
    }

    /// Below the name.
    private func second(_ shown: SessionCard) -> String {
        guard place == .brief else {
            guard isCalm, isLit else { return Words.place(card) }
            return place == .session ? card.worksMeanwhile ? "它先继续做，不等这个回答" : "这一轮已经结束，不答也能接着发消息" : "可稍后答，" + Words.place(card)
        }
        if isCalm, isLit, let prompt = shown.prompt { return Herald.later + Ask(prompt, agent: card.agent).summary }
        return shown.prompt.map { $0.kind == .menu ? $0.title : Ask($0, agent: card.agent).summary } ?? Words.state(card)
    }

    @ViewBuilder private func remark(_ prompt: Prompt, _ ask: Ask) -> some View {
        switch phase {
        case .open(let reason?): RequestRemark(text: reason).accessibilityIdentifier("remark-\(card.id)")
        case .uncertain(let choice):
            RequestRemark(text: "不确定有没有\(choice.deed)。到终端里看一眼再决定。").accessibilityIdentifier("remark-\(card.id)")
        case .open(nil), .sending, .delivered, .elsewhere: EmptyView()
        }
    }
}

private struct RequestRemark: View {
    let text: String
    var body: some View {
        Label { Text(text).fixedSize(horizontal: false, vertical: true) } icon: { Image(systemName: "exclamationmark.triangle") }
            .role(.live).foregroundStyle(Tone.bad).padding(.top, Space.m)
    }
}

/// Something waits, but it could not be described safely.
private struct UnreadableRequest: View {
    let card: SessionCard
    @Environment(AppModel.self) private var app
    /// A new request takes the Mac a moment to read.
    @State private var isNew = true

    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            Text(app.store.of(card.id).isSilent ? "连上后才能看到问题和回答。" : isNew ? "正在看它在问什么。" : Words.terminalQuestion(card))
                .role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            if !app.store.of(card.id).isSilent, !isNew {
                Button("打开终端") { app.router.open(card.id, terminal: true) }.buttonStyle(.pill(.lit))
                    .accessibilityIdentifier("terminal-\(card.id)")
            }
        }
        .padding(.top, Space.m)
        .task {
            let age = Double(Date().linkMilliseconds - card.began) / 1000
            if age < 1.5 { try? await Task.sleep(for: .seconds(1.5 - max(0, age))) }
            isNew = false
        }
    }
}

import SwiftUI

/// The buttons, and what stands in their place once one was pressed. Both have
/// the same height, so nothing below moves.
struct PromptAnswers: View {
    let card: SessionCard
    let prompt: Prompt
    let ask: Ask
    let phase: Decisions.Phase
    let spot: AnswerGate.Spot
    let fold: Fold
    /// All of what this is about is on the card.
    let isKnown: Bool
    let watch: CardWatch
    let mark: CardWatch.Mark
    @Binding var confirming: Prompt.Option?
    @Environment(AppModel.self) private var app
    @Environment(\.promptFloor) private var floor
    @Environment(\.isCalmRequest) private var isCalm
    @State private var opened: Prompt.ID?
    /// Where the main buttons stand inside of the card.
    @State private var shelf: CGFloat = 0
    /// The key that was touched without effect. It says so for a moment.
    @State private var nudged: Nudged?

    private struct Nudged: Equatable { var key: String; var words: Nudge; var prompt: Prompt.ID; var at = CACurrentMediaTime() }

    private var choices: PromptChoices { PromptChoices(prompt) }
    private var isInbox: Bool { spot.place == .inbox }
    /// Every answer but the main one, in the light of its card.
    private var side: PillStyle.Kind { isCalm ? .raised : .lit }

    var body: some View {
        Group {
            if case .uncertain = phase { terminal("在终端里核对") }
            else if isAnswered { buttons }
            else if case .cut(let lines) = fold { rest(lines) }
            else if !isKnown { elsewhere }
            else { buttons }
        }
        .opacity(status == nil ? 1 : 0)
        .disabled(status != nil)
        .accessibilityHidden(status != nil)
        .overlay {
            if let status {
                Label { Text(status.text).multilineTextAlignment(.leading) } icon: { Image(systemName: status.symbol) }
                    .role(.liveStrong).foregroundStyle(Tone.ink)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .accessibilityElement(children: .ignore).accessibilityLabel(status.text)
                    .accessibilityIdentifier("answered-\(card.id)")
            }
        }
        .padding(.top, 13)
    }

    private var isAnswered: Bool { status != nil }

    /// A list lets the text of a row slide in from the side of its middle while the
    /// row grows. There it opens at once, in a session it unfolds.
    private func open(_ change: () -> Void) {
        if isInbox { change() } else { Motion.expand.run(change) }
    }

    private var status: (text: String, symbol: String)? {
        switch phase {
        case .sending(let choice): return (choice.sending, "arrow.up")
        case .delivered(let choice): return (choice.delivered, "checkmark")
        case .elsewhere: return ("不用回答了，它已经往下做了", "checkmark")
        case .open, .uncertain: return nil
        }
    }

    // MARK: Not here

    /// The text is longer than the card. One tap shows the rest in place.
    private func rest(_ lines: Int) -> some View {
        VStack(spacing: Space.s) {
            Button { open { app.decisions.unfold(prompt) } } label: {
                HStack(spacing: Space.s) {
                    Image(systemName: "chevron.down").font(.system(.subheadline, weight: .semibold))
                    Text(verbatim: "显示剩下的 \(lines) 行").fixedSize(horizontal: false, vertical: true)
                }
            }
            .buttonStyle(.pill(side)).accessibilityIdentifier("unfold-\(card.id)")
            hint(prompt.kind == .approval || prompt.kind == .plan ? "看完才能批准" : "看完才能回答")
        }
    }

    /// The Mac did not get the text that this is about.
    private var elsewhere: some View {
        VStack(spacing: Space.s) {
            if prompt.kind == .choice || prompt.kind == .text {
                hint("窗口里只显示了部分问题，请到终端里回答")
                terminal("打开终端")
            } else if prompt.kind == .plan, isInbox {
                Button("打开会话看计划") { app.router.open(card.id) }.buttonStyle(.pill(side)).accessibilityIdentifier("openPlan-\(card.id)")
                hint("看过计划再回答")
            } else {
                terminal("在终端里查看")
                hint(prompt.kind == .plan ? "手机上没有完整的计划" : "手机没有收到具体内容")
            }
            if prompt.kind == .plan || prompt.kind == .approval, let reject = choices.reject {
                pill(prompt.kind == .plan ? "继续规划" : "拒绝", side, by: "reject") { answer(.option(reject.id), by: "reject") }
                    .disabled(blocked != nil)
                    .accessibilityIdentifier("reject-\(card.id)")
                    .background { CardProbe(watch: watch, part: .buttons, mark: mark, decisions: app.decisions) }
            }
        }
    }

    private func terminal(_ title: String) -> some View {
        Button(title) { app.router.open(card.id, terminal: true) }.buttonStyle(.pill(side)).accessibilityIdentifier("terminal-\(card.id)")
    }

    private func hint(_ text: String) -> some View {
        Text(text).role(.note).foregroundStyle(Tone.dim).multilineTextAlignment(.center).frame(maxWidth: .infinity)
    }

    // MARK: Buttons

    private var buttons: some View {
        VStack(spacing: Space.s) {
            let choices = choices
            if !choices.picks.isEmpty || choices.submit != nil {
                questions(choices)
            } else if choices.accept != nil || choices.reject != nil || confirming != nil {
                main(choices)
            }
            if confirming == nil {
                if !choices.picks.isEmpty || prompt.options.isEmpty, prompt.freeText, isInbox { write }
                extras(choices)
            }
        }
        .frame(minHeight: 1)
        .background { if !hasButtons { CardProbe(watch: watch, part: .buttons, mark: mark, decisions: app.decisions) } }
    }

    /// A question in words is answered in the composer. Its card has nothing to tap.
    private var hasButtons: Bool { !prompt.options.isEmpty }

    private func answer(_ answer: Answer, asking: Prompt.Option? = nil, by key: String) {
        guard !app.decisions.answer(prompt, on: card, with: answer, asking: asking, at: spot.place) else { return }
        let new = Nudged(key: key, words: app.decisions.nudge(prompt, at: spot), prompt: prompt.id)
        Haptic.failure.play()
        UIAccessibility.post(notification: .announcement, argument: new.words.text)
        // At the place of the finger, and without a line of its own: a card that moves cannot be answered.
        nudged = new
        Task {
            try? await Task.sleep(for: .seconds(2))
            if nudged == new { nudged = nil }
        }
    }

    private func nudge(_ key: String) -> Nudge? { nudged.flatMap { $0.key == key && $0.prompt == prompt.id ? $0.words : nil } }

    /// The words of a key, or what it has to say about the last tap.
    private func pill(_ title: String, _ kind: PillStyle.Kind, by key: String, act: @escaping () -> Void) -> some View {
        let nudge = nudge(key)
        // One goes in the same picture in which the other comes. Together they cannot be read.
        return Button(action: act) { Text(title).opacity(nudge == nil ? 1 : 0).transaction(value: nudge) { $0.animation = nil } }
            .buttonStyle(.pill(kind))
            .overlay {
                if let nudge { NudgeText(nudge: nudge, ink: kind == .lamp ? Tone.onLamp : kind == .ink ? Tone.ground : Tone.ink).padding(.horizontal, Space.m) }
            }
            .accessibilityLabel(title).accessibilityValue(nudge?.text ?? "")
    }

    /// While the link is only being checked everything stays as it is. It would flash each time
    /// somebody comes back to the app, and a tap says what is going on.
    private var isSilent: Bool { app.store.of(card.id).isSilent }

    private var blocked: String? {
        if isSilent { return app.store.of(card.id).waitingReason != nil ? "Herdr 恢复后才能" : "连上后才能" }
        // A long change is still being laid out, or lines of it were not in view yet.
        let isGrowing = fold == .unknown && (!isInbox || app.decisions.isUnfolded(prompt))
        return isGrowing || watch.hasMore(prompt) ? "看完才能" : nil
    }

    // MARK: Yes and no

    /// Reject and approve keep their places, approve is wider. On a request that
    /// is longer than the screen they stay at its lower edge.
    private func main(_ choices: PromptChoices) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            if let option = confirming {
                Confirmation(option: option, prompt: prompt)
                confirm(option)
            } else { decide(choices) }
        }
        .background { CardProbe(watch: watch, part: .buttons, mark: mark, decisions: app.decisions) }
        .modifier(Sticky(shelf: shelf, floor: floor))
        .background { Shelf(shelf: shelf, floor: floor) }
        .onGeometryChange(for: CGFloat.self) { $0.frame(in: .named(PromptCard.space)).minY } action: { shelf = $0 }
        .zIndex(1)
    }

    private func decide(_ choices: PromptChoices) -> some View {
        Proportional(ratio: 1.7) {
            if let reject = choices.reject {
                pill(choices.label(reject, in: prompt), side, by: "reject") { answer(.option(reject.id), by: "reject") }
                    .disabled(blocked != nil)
                    .accessibilityHint(OptionWords.meaning(reject) ?? "")
                    .accessibilityIdentifier("reject-\(card.id)")
            } else if prompt.kind == .plan, prompt.freeText {
                Button("说说怎么改", action: startWriting).buttonStyle(.pill(side)).accessibilityIdentifier("write-\(card.id)")
                    .disabled(isSilent)
            }
            if let accept = choices.accept {
                let word = prompt.kind == .choice ? "提交" : "批准"
                pill(blocked.map { $0 + word } ?? choices.label(accept, in: prompt), isCalm ? .ink : .lamp, by: "accept") { answer(.option(accept.id), by: "accept") }
                    .disabled(blocked != nil)
                    .accessibilityHint(OptionWords.meaning(accept) ?? "")
                    .accessibilityIdentifier("approve-\(card.id)")
            }
        }
    }

    private func confirm(_ option: Prompt.Option) -> some View {
        HStack(spacing: Space.s) {
            Button("返回") { open { confirming = nil } }.buttonStyle(.pill(side)).accessibilityIdentifier("widerBack")
            pill(blocked.map { $0 + "确认" } ?? (option.role == .acceptMore ? "确认允许" : "确认"), side, by: "confirm") { answer(.option(option.id), asking: option, by: "confirm") }
                .disabled(blocked != nil)
                .accessibilityIdentifier("widerConfirm")
        }
    }

    // MARK: Below the main buttons

    @ViewBuilder private func extras(_ choices: PromptChoices) -> some View {
        let remarks = choices.remarks(in: prompt)
        if !remarks.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(remarks, id: \.self) { Text($0).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true) }
            }
            .frame(maxWidth: .infinity, alignment: .leading).padding(.top, Space.xs).padding(.horizontal, Space.xs)
        }
        if let action = prompt.writeAction, prompt.kind == .plan || prompt.kind == .approval, choices.reject != nil {
            Button(action: startWriting) { quiet(action) }.buttonStyle(.link).accessibilityIdentifier("write-\(card.id)")
        }
        if choices.wider.count > 1, isInbox, opened != prompt.id {
            Button { open { opened = prompt.id } } label: { quiet("更多选择") }
                .buttonStyle(.link).padding(.bottom, -Space.s).accessibilityIdentifier("more-\(card.id)")
        } else if !choices.wider.isEmpty {
            VStack(spacing: 0) {
                ForEach(choices.wider) { option in
                    Button { open { confirming = option } } label: { WiderLabel(option: option, single: choices.wider.count == 1) }
                        .buttonStyle(.link)
                        .disabled(isSilent).opacity(isSilent ? 0.5 : 1)
                        .accessibilityHint("会再确认一次")
                        .accessibilityIdentifier("wider-\(card.id)-\(option.id)")
                }
            }
            .padding(.bottom, -Space.s)
        }
    }

    private func quiet(_ text: String) -> some View {
        Text(text).role(.live).fontWeight(.medium).foregroundStyle(Tone.dim).frame(maxWidth: .infinity, minHeight: Size.touch)
    }

    // MARK: Questions

    @ViewBuilder private func questions(_ choices: PromptChoices) -> some View {
        VStack(spacing: Space.s) {
            let layout = choices.isPair && prompt.multi != true ? AnyLayout(HStackLayout(spacing: Space.s)) : AnyLayout(VStackLayout(spacing: Space.s))
            let ticks = prompt.multi == true ? app.decisions.ticked(prompt, in: card.id) : nil
            // With a text that was begun on the Mac only that state can be handed in.
            let fixed = prompt.multi == true && ask.draft != nil
            layout {
                ForEach(choices.picks) { option in
                    let isTick = option.checked != nil && ticks != nil
                    Button {
                        if isTick { app.decisions.toggle(option, of: prompt, in: card.id) } else { answer(.option(option.id), by: option.id) }
                    } label: {
                        OptionTile(option: option, prompt: prompt, ticked: isTick ? ticks?.chosen.contains(option.id) : nil,
                                   tall: choices.picks.contains { $0.hint != nil }, nudge: nudge(option.id))
                    }
                    .buttonStyle(FadeStyle(pressed: 0.7))
                    .disabled(fixed || (isTick ? isSilent : blocked != nil))
                    .accessibilityIdentifier("option-\(card.id)-\(option.id)")
                }
            }
            if let ticks { submit(ticks, choices, fixed: fixed) }
        }
        .background { CardProbe(watch: watch, part: .buttons, mark: mark, decisions: app.decisions) }
        // Outside of what is measured: it leaves when all of that was seen.
        if prompt.multi != true, let blocked { hint(blocked + "回答") }
    }

    private func submit(_ ticks: Ticks, _ choices: PromptChoices, fixed: Bool) -> some View {
        let ids = ticks.ids(prompt)
        let word = prompt.batchAction?.rawValue ?? choices.submit.map { OptionWords.label($0) } ?? "提交"
        let none = card.takesEveryTick ? word == "下一题" ? "都不选，下一题" : "都不选，提交" : "至少选一项"
        let selected = word == "下一题" || word == "全部提交" ? "选好 \(ids.count) 项，\(word)" : "提交 \(ids.count) 项"
        let title = blocked.map { $0 + "提交" } ?? (fixed ? word : ids.isEmpty ? none : selected)
        let isReady = blocked == nil && (fixed ? choices.submit != nil : !ids.isEmpty || card.takesEveryTick)
        return pill(title, isReady ? .ink : side, by: "submit") {
            if fixed, let submit = choices.submit { answer(.option(submit.id), by: "submit") } else { answer(.options(ids), by: "submit") }
        }
        .disabled(!isReady)
        .accessibilityIdentifier("submit-\(card.id)")
    }

    // MARK: Words

    private var write: some View {
        Button(prompt.options.isEmpty ? "写回答" : "写别的", action: startWriting)
            .buttonStyle(.pill(side)).accessibilityIdentifier("write-\(card.id)")
    }

    private func startWriting() {
        app.router.wantsKeyboard = card.id
        if isInbox { app.router.open(card.id) }
    }
}

/// As much of it as the key has room for. It never makes the key larger.
private struct NudgeText: View {
    let nudge: Nudge
    var ink = Tone.ink
    var body: some View {
        ViewThatFits(in: .horizontal) { Text(nudge.text); Text(nudge.short).minimumScaleFactor(0.5) }
            .role(.name).lineLimit(1).foregroundStyle(ink).allowsHitTesting(false).accessibilityHidden(true)
    }
}

/// One answer to a question, with a box when several can be chosen.
private struct OptionTile: View {
    let option: Prompt.Option
    let prompt: Prompt
    let ticked: Bool?
    let tall: Bool
    var nudge: Nudge?
    @Environment(\.isEnabled) private var enabled
    @Environment(\.isCalmRequest) private var isCalm

    var body: some View {
        let label = OptionWords.recommended(OptionWords.label(option))
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            if let ticked {
                Image(systemName: ticked ? "checkmark.square.fill" : "square").font(.system(.body, weight: .medium))
                    .foregroundStyle(ticked ? Tone.ink : Tone.dim)
                    .contentTransition(.identity)
            }
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Text(label.text).role(.name).foregroundStyle(enabled ? Tone.ink : Tone.dim)
                    if label.isRecommended { Text("推荐").role(.note).foregroundStyle(Tone.dim) }
                }
                if let hint = OptionWords.hint(option, in: prompt) {
                    // Several lines are a picture made of letters.
                    Text(hint).role(hint.contains("\n") ? .diff : .note).foregroundStyle(Tone.dim)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .multilineTextAlignment(.leading)
        .opacity(nudge == nil ? 1 : 0).transaction(value: nudge) { $0.animation = nil }
        .overlay(alignment: .leading) { if let nudge { NudgeText(nudge: nudge) } }
        .padding(.horizontal, 14).padding(.vertical, Space.s)
        .frame(maxWidth: .infinity, minHeight: tall ? 56 : 48, alignment: .leading)
        .background(isCalm ? Tone.raised : Tone.litFill, in: RoundedRectangle.soft(Radius.option))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel([label.text, label.isRecommended ? "推荐" : nil, OptionWords.hint(option, in: prompt)].compactMap { $0 }.joined(separator: "，"))
        .accessibilityAddTraits(ticked == true ? .isSelected : [])
        .accessibilityValue(nudge?.text ?? "")
    }
}

/// An option that grants more, in the words of the agent and with their meaning.
private struct WiderLabel: View {
    let option: Prompt.Option
    let single: Bool
    var body: some View {
        let meaning = OptionWords.meaning(option)
        let action = OptionWords.action(option)
        let centered = single && meaning == nil && action == nil
        VStack(alignment: centered ? .center : .leading, spacing: 1) {
            if let action { Text(action).role(.liveStrong).foregroundStyle(Tone.ink) }
            Text(option.label).role(action == nil ? .live : .note).fontWeight(.medium).foregroundStyle(Tone.dim)
            if let meaning { Text(meaning).role(.note).foregroundStyle(Tone.dim) }
        }
        .fixedSize(horizontal: false, vertical: true)
        .multilineTextAlignment(centered ? .center : .leading)
        .padding(.vertical, Space.s).padding(.horizontal, Space.xs)
        .frame(maxWidth: .infinity, minHeight: Size.touch, alignment: centered ? .center : .leading)
        .accessibilityElement(children: .combine)
    }
}

/// What the second tap would allow, in full.
private struct Confirmation: View {
    let option: Prompt.Option
    let prompt: Prompt
    var body: some View {
        VStack(alignment: .leading, spacing: Space.xs) {
            Text(option.label).role(.live).fontWeight(.semibold).foregroundStyle(Tone.ink)
            Text(OptionWords.meaning(option) ?? OptionWords.hint(option, in: prompt)
                 ?? (option.role == .acceptMore ? "范围比这一次更大。" : "它会按这个选项往下做。"))
                .role(.live).foregroundStyle(Tone.dim)
        }
        .fixedSize(horizontal: false, vertical: true)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

// MARK: Long requests in a session

extension EnvironmentValues {
    /// Lower edge of the part of the window in which the conversation can be seen.
    @Entry var promptFloor: CGFloat = .infinity
    /// The assistant does not wait for this answer, so nothing on the card is warm.
    @Entry var isCalmRequest = false
}

/// Lifts the buttons of a request to the lower edge of the conversation while
/// their own place is still below it. They never rise above the first lines.
private struct Sticky: ViewModifier {
    let shelf: CGFloat
    let floor: CGFloat

    nonisolated static func lift(_ frame: CGRect, shelf: CGFloat, floor: CGFloat) -> CGFloat {
        guard floor.isFinite else { return 0 }
        return -max(0, min(frame.maxY + Space.m - floor, shelf - 150))
    }

    func body(content: Content) -> some View {
        content.visualEffect { [shelf, floor] content, proxy in
            content.offset(y: Self.lift(proxy.frame(in: .global), shelf: shelf, floor: floor))
        }
    }
}

/// Covers the text below lifted buttons.
private struct Shelf: View {
    let shelf: CGFloat
    let floor: CGFloat
    @Environment(\.isCalmRequest) private var isCalm
    var body: some View {
        let ground = isCalm ? Tone.surface : Tone.lit
        Color.clear
            .overlay {
                VStack(spacing: 0) {
                    LinearGradient(colors: [ground.opacity(0), ground], startPoint: .top, endPoint: .bottom).frame(height: 22)
                    ground
                }
                .padding(.top, -30).padding(.bottom, -Space.m - 1).padding(.horizontal, -Space.l)
            }
            .visualEffect { [shelf, floor] content, proxy in
                let lift = Sticky.lift(proxy.frame(in: .global), shelf: shelf, floor: floor)
                return content.offset(y: lift).opacity(lift < -1 ? 1 : 0)
            }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

/// Two children side by side, the second `ratio` times as wide. One child gets
/// everything. Falls back to a column when the text does not fit.
struct Proportional: Layout {
    var ratio: CGFloat
    var spacing: CGFloat = Space.s

    private func widths(_ total: CGFloat, _ count: Int) -> [CGFloat] {
        guard count == 2 else { return Array(repeating: total, count: count) }
        let first = (total - spacing) / (1 + ratio)
        return [first, total - spacing - first]
    }

    private func stacked(_ subviews: Subviews, _ widths: [CGFloat]) -> Bool {
        zip(subviews, widths).contains { $0.sizeThatFits(.unspecified).width > $1 + 0.5 }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let total = proposal.width ?? 320
        let widths = widths(total, subviews.count)
        if subviews.count == 2, stacked(subviews, widths) {
            let heights = subviews.map { $0.sizeThatFits(.init(width: total, height: nil)).height }
            return CGSize(width: total, height: heights.reduce(spacing, +))
        }
        return CGSize(width: total, height: zip(subviews, widths).map { $0.sizeThatFits(.init(width: $1, height: nil)).height }.max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let widths = widths(bounds.width, subviews.count)
        if subviews.count == 2, stacked(subviews, widths) {
            // The main action comes first, where the thumb expects it last on a line.
            var y = bounds.minY
            for view in [subviews[1], subviews[0]] {
                let height = view.sizeThatFits(.init(width: bounds.width, height: nil)).height
                view.place(at: CGPoint(x: bounds.minX, y: y), proposal: .init(width: bounds.width, height: height))
                y += height + spacing
            }
            return
        }
        var x = bounds.minX
        for (view, width) in zip(subviews, widths) {
            view.place(at: CGPoint(x: x, y: bounds.minY), proposal: .init(width: width, height: bounds.height))
            x += width + spacing
        }
    }
}

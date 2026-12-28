import SwiftUI

/// What was last done with a list or page of the Mac. It belongs to exactly this one.
struct PageChoice: Equatable {
    enum Phase: Equatable { case sending, refused(String) }
    var page: Prompt.ID
    /// A row, or “esc”.
    var option: String
    var phase: Phase
}

extension Decisions {
    static let esc = "esc"

    func choice(in card: SessionCard) -> PageChoice? {
        guard let list = card.list, let choice = choices[card.id], choice.page == list.id else { return nil }
        return choice
    }

    /// A row of a list, or closing it. The Mac looks once more before it presses a key.
    func choose(_ option: String, on card: SessionCard) {
        guard store.of(card.id).accepts, let list = card.list, choice(in: card)?.phase != .sending else { return }
        Haptic.decide.play()
        let mine = PageChoice(page: list.id, option: option, phase: .sending)
        choices[card.id] = mine
        let pending = store.answer(list, in: card.id, with: .option(option))
        Task {
            let result = await pending.outcome()
            guard choices[card.id] == mine else { return }
            switch result {
            case .done, .sending:
                Haptic.success.play()
                // The card goes, or becomes another one, with the next news from the Mac.
                try? await Task.sleep(for: .seconds(3))
                if choices[card.id] == mine { choices[card.id] = nil }
            case .rejected(let reason):
                Haptic.failure.play()
                choices[card.id]?.phase = .refused(reason)
            case .unknown:
                Haptic.failure.play()
                choices[card.id]?.phase = .refused("不确定有没有生效，在终端里看一眼")
            }
        }
    }
}

/// A list or page that the user's own command has opened on the Mac. Calm: it waits for nobody.
struct PageCard: View {
    let card: SessionCard
    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            Text(PageWords.title(card)).role(.name).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
            PageBody(card: card, isWarm: false)
        }
        .padding(Space.l).frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.card))
        .accessibilityElement(children: .contain).accessibilityIdentifier("page-\(card.id)")
    }
}

enum PageWords {
    /// Tabs of a page stand in one line: “Settings  Status  Config”.
    static func title(_ card: SessionCard) -> String {
        guard let title = card.prompt?.title, !title.isEmpty else { return "Mac 上打开了一个页面" }
        return title
    }

    /// What only the terminal can do.
    static func beyond(_ list: Prompt?) -> String? {
        let keys = (list?.keys ?? []).joined(separator: "、")
        switch (list?.more == true, keys.isEmpty) {
        case (true, true): return "这里没有列全，其余的在终端里"
        case (true, false): return "这里没有列全。其余的，还有按键 \(keys)，在终端里"
        case (false, false): return "还能用按键 \(keys)，在终端里"
        case (false, true): return nil
        }
    }

    /// Rows that are shown at first. A few more are not worth a fold.
    static func few(_ options: [Prompt.Option]) -> [Prompt.Option] { options.count > 9 ? Array(options.prefix(7)) : options }
}

/// The rows, or the lines of the screen, and the ways out. Also inside of a request.
struct PageBody: View {
    let card: SessionCard
    let isWarm: Bool
    @Environment(AppModel.self) private var app
    @State private var opened: Prompt.ID?
    /// The list has stood long enough that a tap was meant for it.
    @State private var stands: Prompt.ID?

    private var list: Prompt? { card.list }
    private var fill: Color { isWarm ? Tone.litFill : Tone.raised }

    var body: some View {
        let choice = app.decisions.choice(in: card), isBusy = choice?.phase == .sending
        let beyond = PageWords.beyond(list)
        VStack(alignment: .leading, spacing: Space.m) {
            if isWarm, let title = card.prompt?.title, !title.isEmpty { Text(title).role(.name).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true) }
            if let note = card.prompt?.note, !note.isEmpty { Text(note).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true) }
            if let options = card.prompt?.options, !options.isEmpty { rows(options, choice) } else { ScreenLines(lines: card.screen ?? []) }
            if case .refused(let reason) = choice?.phase {
                Text(reason).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("pageRefused")
            }
            if let beyond { Text(beyond).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true) }
            if !app.canAct(card.id) { Text("连上后才能选").role(.note).foregroundStyle(Tone.dim) }
            HStack(spacing: Space.s) {
                if list != nil {
                    Button(isBusy && choice?.option == Decisions.esc ? "正在关闭" : "关闭") { app.decisions.choose(Decisions.esc, on: card) }
                        .disabled(!app.canAct(card.id) || isBusy).accessibilityIdentifier("pageClose")
                }
                if beyond != nil || card.prompt == nil { Button("打开终端") { app.router.open(card.id, terminal: true) }.accessibilityIdentifier("pageTerminal") }
            }
            .buttonStyle(.pill(isWarm ? .lit : .raised))
        }
        .allowsHitTesting(list == nil || stands == list?.id)
        .task(id: list?.id) {
            try? await Task.sleep(for: .seconds(AnswerGate.stand))
            if !Task.isCancelled { stands = list?.id }
        }
    }

    private func rows(_ options: [Prompt.Option], _ choice: PageChoice?) -> some View {
        let shown = opened == list?.id ? options : PageWords.few(options)
        let isBusy = choice?.phase == .sending
        return VStack(spacing: 0) {
            ForEach(shown) { option in
                if option.id != shown.first?.id { Color.clear.frame(height: 0).hairline(leading: 14) }
                Button { app.decisions.choose(option.id, on: card) } label: {
                    PageRow(option: option, isChosen: isBusy && choice?.option == option.id)
                }
                .buttonStyle(FadeStyle(pressed: 0.7)).disabled(!app.canAct(card.id) || isBusy)
                .accessibilityIdentifier("row-\(option.id)")
            }
            if shown.count < options.count {
                Button { opened = list?.id } label: {
                    Text("显示全部 \(options.count) 项").role(.liveStrong).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch + 4)
                }
                .buttonStyle(.fade).hairline(.top, leading: 14).accessibilityIdentifier("pageAll")
            }
        }
        // A finger that came down on the list before never presses a row of this one.
        .id(list?.id)
        .background(fill, in: RoundedRectangle.soft(Radius.option))
        .clipShape(RoundedRectangle.soft(Radius.option))
    }
}

private struct PageRow: View {
    let option: Prompt.Option
    let isChosen: Bool
    @Environment(\.isEnabled) private var enabled

    var body: some View {
        HStack(spacing: Space.m) {
            VStack(alignment: .leading, spacing: 1) {
                Text(option.label).role(.name).fontWeight(option.current == true ? .semibold : .regular).foregroundStyle(enabled || isChosen ? Tone.ink : Tone.dim)
                if let note = option.note, !note.isEmpty { Text(note).role(.note).foregroundStyle(Tone.dim).lines(3) }
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if isChosen { ProgressView().controlSize(.small) }
            else if option.current == true { Image(systemName: "checkmark").font(.system(.subheadline, weight: .semibold)).foregroundStyle(Tone.ink) }
        }
        .multilineTextAlignment(.leading)
        .padding(.horizontal, 14).padding(.vertical, 10)
        .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityValue(isChosen ? "正在选" : option.current == true ? "现在用的" : "")
    }
}

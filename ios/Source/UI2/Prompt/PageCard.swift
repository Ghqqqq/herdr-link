import SwiftUI

/// What was last done with a list or page of the Mac. It belongs to exactly this one.
struct PageChoice: Equatable {
    enum Phase: Equatable { case sending, refused(String) }
    var page: Prompt.ID
    /// A row, or “esc”.
    var option: String
    var phase: Phase
    /// Another page of the same list.
    var isFlip: Bool { PageWords.ways.contains(option) }
}

extension Decisions {
    static let esc = "esc"

    func choice(in card: SessionCard) -> PageChoice? {
        guard let list = card.list, let choice = choices[card.id], choice.page == list.id else { return nil }
        return choice
    }

    /// A row of a list, or closing it. The Mac looks once more before it presses a key.
    func choose(_ option: String, on card: SessionCard) {
        guard let list = card.list, choice(in: card)?.phase != .sending else { return }
        guard store.of(card.id).canAnswer else {
            choices[card.id] = PageChoice(page: list.id, option: option, phase: .refused(Nudge.checking.text))
            return Haptic.failure.play()
        }
        let mine = PageChoice(page: list.id, option: option, phase: .sending)
        (mine.isFlip ? Haptic.tick : .decide).play()
        choices[card.id] = mine
        let pending = store.answer(list, in: card.id, with: .option(option))
        Task {
            let result = await pending.outcome()
            guard choices[card.id] == mine else { return }
            switch result {
            case .done, .sending:
                if !mine.isFlip { Haptic.success.play() }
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

    static let ways = ["prev", "next"]

    /// It comes in pages, and they can be turned here.
    static func flips(_ list: Prompt?) -> Bool { list?.flip?.contains(where: ways.contains) == true }

    /// What only the terminal can do.
    static func beyond(_ list: Prompt?) -> String? {
        let keys = (list?.keys ?? []).joined(separator: "、")
        switch (list?.more == true && !flips(list), keys.isEmpty) {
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
    /// The largest page so far. The last one has fewer rows, and nothing below moves for it.
    @State private var page = CGSize.zero

    private var list: Prompt? { card.list }
    /// Not while the link is only being checked: a line that comes and goes would move everything.
    private var isSilent: Bool { app.store.of(card.id).isSilent }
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
            if isSilent { Text("连上后才能选").role(.note).foregroundStyle(Tone.dim) }
            HStack(spacing: Space.s) {
                if list != nil {
                    Button(isBusy && choice?.option == Decisions.esc ? "正在关闭" : "关闭") { app.decisions.choose(Decisions.esc, on: card) }
                        .disabled(isSilent || isBusy).accessibilityIdentifier("pageClose")
                }
                if beyond != nil || card.prompt == nil { Button("打开终端") { app.router.open(card.id, terminal: true) }.accessibilityIdentifier("pageTerminal") }
            }
            .buttonStyle(.pill(isWarm ? .lit : .raised))
        .allowsHitTesting(isStanding)
        }
        .onChange(of: PageWords.flips(list)) { _, flips in if !flips { page = .zero } }
        .task(id: list?.id) {
            try? await Task.sleep(for: .seconds(AnswerGate.stand))
            if !Task.isCancelled { stands = list?.id }
        }
    }

    private var isStanding: Bool { list == nil || stands == list?.id }

    /// The rows, and below them the way to the other pages. That one does not wait until the list
    /// has stood: whoever turns pages taps the same key again, and nothing is decided with it.
    private func rows(_ options: [Prompt.Option], _ choice: PageChoice?) -> some View {
        let flips = PageWords.flips(list), isTurning = choice?.phase == .sending && choice?.isFlip == true
        return VStack(spacing: 0) {
            lines(options, choice)
                .opacity(isTurning ? 0.45 : 1).animation(.easeOut(duration: 0.12), value: isTurning)
                .allowsHitTesting(isStanding)
                .onGeometryChange(for: CGSize.self) { $0.size } action: { page = CGSize(width: $0.width, height: $0.width == page.width ? max(page.height, $0.height) : $0.height) }
                // The last page has fewer rows. They stand at the keys that turn, not a screen above them.
                .frame(minHeight: flips ? page.height : 0, alignment: .bottom)
            if flips { turner(isBusy: choice?.phase == .sending) }
        }
        .background(fill, in: RoundedRectangle.soft(Radius.option))
        .clipShape(RoundedRectangle.soft(Radius.option))
    }

    /// Both keys keep their places, also where one of them leads nowhere.
    private func turner(isBusy: Bool) -> some View {
        HStack(spacing: Space.s) {
            turn("prev", "上一页", isBusy)
            Text(list?.range ?? "").role(.note).monospacedDigit().foregroundStyle(Tone.dim).lineLimit(1).minimumScaleFactor(0.6)
                .frame(maxWidth: .infinity).accessibilityIdentifier("pageRange")
            turn("next", "下一页", isBusy)
        }
        .padding(.horizontal, Space.xs).hairline(.top, leading: 14)
    }

    private func turn(_ way: String, _ title: String, _ isBusy: Bool) -> some View {
        let isThere = list?.flip?.contains(way) == true
        return Button { app.decisions.choose(way, on: card) } label: {
            Text(title).role(.liveStrong).foregroundStyle(isBusy || isSilent ? Tone.dim : Tone.ink).fixedSize()
                .padding(.horizontal, Space.m).frame(minHeight: Size.touch + 4).contentShape(Rectangle())
        }
        .buttonStyle(.fade).disabled(isBusy || isSilent || !isThere).opacity(isThere ? 1 : 0).accessibilityHidden(!isThere)
        .accessibilityIdentifier("page-\(way)")
    }

    private func lines(_ options: [Prompt.Option], _ choice: PageChoice?) -> some View {
        // A page of a longer list is short enough, and its end is where the next one is.
        let shown = opened == list?.id || PageWords.flips(list) ? options : PageWords.few(options)
        let isBusy = choice?.phase == .sending
        return VStack(spacing: 0) {
            ForEach(shown) { option in
                if option.id != shown.first?.id { Color.clear.frame(height: 0).hairline(leading: 14) }
                Button { app.decisions.choose(option.id, on: card) } label: {
                    PageRow(option: option, isChosen: isBusy && choice?.option == option.id)
                }
                .buttonStyle(FadeStyle(pressed: 0.7)).disabled(isSilent || isBusy)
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

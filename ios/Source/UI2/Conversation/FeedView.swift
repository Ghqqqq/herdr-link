import SwiftUI

/// The scrolling part. A piece of the feed is laid out exactly, not lazily,
/// because only then the end is really the end. It grows upwards, a few rows in
/// each frame, long before the reader gets there.
struct FeedView: View {
    let chat: Conversation
    let card: SessionCard?
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    /// First item that is laid out. nil: only the last few rows, for the first picture.
    @State private var start: String?
    @State private var isFilling = false
    @State private var loadsOlder = false
    /// The last message by the user is above the page.
    @State private var askIsAbove = false
    /// The first messages are simply there. Only what comes later moves in.
    @State private var hadRows = false
    /// Lower edge of the visible part. Buttons of a long request stay above it.
    @State private var floor: CGFloat = .infinity
    @State private var phraseHeight: CGFloat = Size.touch
    /// Height of the visible part.
    @State private var room: CGFloat = 400

    private static let few = 8, step = 6, many = 160

    var body: some View {
        // The number belongs to the text. A task below begins later than this.
        let deck = memory.dealer.deck(chat.items), epoch = Purge.epoch
        let first = first(deck)
        // The open request shows this plan or question itself.
        let end = isInRequest(deck.rows.last) ? deck.rows.count - 1 : deck.rows.count
        let ask = deck.lastAsk
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                FeedProbe(keeper: memory.keeper).frame(width: 0, height: 0)
                if let reason = chat.unavailable { NoRecord(isFresh: FeedWords.isFresh(card, reason), reason: reason) }
                if first > 0 || chat.hasMore, !deck.rows.isEmpty {
                    Text(loadsOlder ? "正在取更早的内容" : "更早的内容").role(.note).foregroundStyle(Tone.quiet)
                        .frame(maxWidth: .infinity, minHeight: Size.touch)
                }
                ForEach(Array(zip(deck.rows.indices, deck.rows))[min(first, end)..<end], id: \.1.id) { index, row in
                    FeedRowView(row: row, time: deck.times[row.id], chat: chat, memory: memory).equatable()
                        .background(alignment: .top) {
                            if index == ask {
                                FeedProbe(keeper: memory.keeper, name: "ask").frame(height: 0).accessibilityHidden(true)
                                    .onGeometryChange(for: Bool.self) { $0.frame(in: .scrollView).minY < -8 } action: { askIsAbove = $0 }
                            }
                        }
                        .padding(.top, FeedRowView.gap(row, after: index > first ? deck.rows[index - 1] : nil))
                        .transition(.offset(y: 44).combined(with: .opacity))
                }
                FeedTail(chat: chat, card: card, keeper: memory.keeper, last: deck.rows.last, plan: end < deck.rows.count ? Self.plan(deck.rows.last) : nil,
                         toStart: ask != nil && (askIsAbove || first > (ask ?? 0)) ? { toAsk() } : nil)
            }
            .padding(.horizontal, Margin.text).padding(.top, Space.m).padding(.bottom, Space.l + (offersPhrases ? phraseHeight : 0))
            .readingWidth()
            // Whatever a row wants, the page is as wide as its column. A lower
            // limit is what keeps a frame from growing with its content.
            .frame(minWidth: 0, maxWidth: .infinity)
            .transaction(value: deck.rows.last?.id) { if !hadRows { $0.animation = nil } }
            .motion(.move, value: deck.rows.last?.id)
            .coordinateSpace(.named("feed"))
        }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { floor = $0.maxY; room = $0.height }
        .onGeometryChange(for: CGFloat.self) { $0.frame(in: .named("session")).minY } action: { memory.keeper.top = $0 }
        .environment(\.promptFloor, floor)
        .onChange(of: deck.rows.isEmpty, initial: true) { _, isEmpty in hadRows = !isEmpty }
        .scrollDismissesKeyboard(.interactively)
        // Only what is laid out. `fill` prepares the rest before it is.
        .task(id: chat.items.count) { await prepare(deck.rows[min(first, end)..<end].flatMap(\.items), since: epoch) }
        .onChange(of: chat.request.gen, initial: true) { _, gen in memory.follow(gen) }
        .task {
            // The rest follows once the column has arrived.
            try? await Task.sleep(for: .milliseconds(520))
            fill()
        }
        .onChange(of: memory.keeper.isNearTop) { _, near in if near { fill() } }
        .onChange(of: memory.keeper.isReading) { _, reading in
            memory.mark = reading ? chat.items.last?.id : nil
            if reading { fill() }
        }
        .onChange(of: deck.rows.count) { trim(deck) }
        .onChange(of: memory.jump) { toAsk() }
        // Whoever comes back for a request finds it, not the place where he read before.
        .onChange(of: [card?.prompt?.id ?? "", pane.isShown ? "shown" : ""]) {
            if !pane.isShown, card?.prompt != nil { memory.keeper.toEnd(animated: false) }
        }
        // The options of a new question would stand behind the keyboard. Who is writing goes on.
        .onChange(of: card?.prompt?.title) { _, title in
            guard title != nil, card?.prompt?.options.isEmpty == false, pane.isShown,
                  memory.focus.isActive, chat.draft.isEmpty, !memory.focus.isMarked else { return }
            memory.focus.dismiss()
            memory.keeper.toEnd()
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            // Always there: sending, stopping and answering need no record.
            Composer(chat: chat, card: card, focus: memory.focus, room: room) { memory.keeper.toEnd() }
                .frame(maxWidth: .infinity)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { memory.barHeight = $0 }
                .padding(.bottom, pane.isTypedOver ? -memory.barHeight : 0).offset(y: pane.isTypedOver ? Space.s : 0)
                .overlay(alignment: .top) {
                    if memory.keeper.isReading, !memory.focus.listsCommands {
                        let new = deck.place(of: memory.mark).map { deck.rows.count - 1 - $0 } ?? 0
                        latest(new: new, waits: waits).offset(y: -Size.touch - Space.xs)
                    }
                }
                .motion(.strip, value: memory.keeper.isReading)
                .overlay(alignment: .top) { phrases }
                // VoiceOver reads the messages before the place to answer.
                .accessibilityElement(children: .contain).accessibilitySortPriority(-1)
        }
    }

    // MARK: The laid out piece

    private func first(_ deck: FeedDeck) -> Int { deck.place(of: start) ?? max(0, deck.rows.count - Self.few) }

    /// Adds rows above until there are some screens in reserve, then asks the Mac.
    private func fill() {
        guard !isFilling else { return }
        isFilling = true
        Task {
            defer { isFilling = false }
            while memory.keeper.isNearTop {
                let deck = memory.dealer.deck(chat.items), first = first(deck)
                if first > 0 {
                    let next = max(0, first - Self.step)
                    await prepare(deck.rows[next..<first].flatMap(\.items), since: Purge.epoch)
                    grow(to: next, of: deck)
                    try? await Task.sleep(for: .milliseconds(20))
                } else {
                    guard chat.hasMore, memory.keeper.isReading, app.canAct else { return }
                    start = deck.rows.first?.items.first?.id
                    let count = chat.items.count
                    loadsOlder = true
                    await chat.loadOlder()
                    loadsOlder = false
                    guard chat.items.count > count else { return }
                }
            }
        }
    }

    private func grow(to index: Int, of deck: FeedDeck) {
        guard deck.rows.indices.contains(index) else { return }
        memory.keeper.willAddAbove()
        start = deck.rows[index].items.first?.id
    }

    /// A session that works all day does not keep everything on the screen.
    private func trim(_ deck: FeedDeck) {
        guard !memory.keeper.isReading, deck.rows.count - first(deck) > Self.many else { return }
        start = deck.rows[deck.rows.count - Self.many / 3].items.first?.id
    }

    private func prepare(_ items: [FeedItem], since epoch: Int) async {
        let texts = items.reversed().compactMap { item -> String? in
            switch item.kind {
            case .assistant: return item.text
            case .plan: return item.text.map { FeedWords.plan($0).body }
            default: return nil
            }
        }
        guard !texts.isEmpty else { return }
        await MarkdownPages.prepare(texts, since: epoch)
    }

    /// Brings the last message of the user to the top. The answer begins there.
    private func toAsk() {
        let deck = memory.dealer.deck(chat.items)
        guard let ask = deck.lastAsk else { return }
        guard first(deck) > ask else { memory.keeper.show("ask"); return }
        memory.keeper.hold()
        grow(to: max(0, ask - 2), of: deck)
        Task {
            for _ in 0..<10 {
                try? await Task.sleep(for: .milliseconds(30))
                if memory.keeper.show("ask") { return }
            }
        }
    }

    // MARK: 常用语

    /// Decides about the free place. The first letter only takes the row away, so nothing moves for it.
    private var offersPhrases: Bool { !app.phone.phrases.isEmpty && !chat.isGone && Phrases.fit(card, isWriting: memory.focus.isActive) }

    private var phrases: some View {
        let isShown = offersPhrases && chat.draft.isEmpty && chat.draftTarget == .same && !memory.keeper.isReading
        return Color.clear.frame(height: 0).overlay(alignment: .bottom) {
            if isShown {
                PhraseRow(say: say) { memory.focus.dismiss(); memory.editsPhrases = true }
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { phraseHeight = $0 }
                    .transition(.opacity)
            }
        }
        .motion(.strip, value: isShown)
    }

    private func say(_ text: String) {
        guard chat.draft.isEmpty, app.decisions.isMessage(in: chat.id) else { return }
        chat.draft = text
        // One that throws something away is asked about by the send key.
        guard CommandSearch.called(text, in: app.store.commands(in: chat.id) ?? [])?.careful != true, chat.send(.submit) else { return }
        Haptic.send.play()
        memory.keeper.toEnd()
    }

    // MARK: Requests

    private var waits: Bool { card.map { $0.state == .needsYou && app.decisions.held[$0.id] == nil } ?? false }

    private static func plan(_ row: FeedRow?) -> String? { if case .plan(let item)? = row { return item.text } else { return nil } }

    private func isInRequest(_ row: FeedRow?) -> Bool {
        guard let card, let prompt = card.prompt, card.state == .needsYou || app.decisions.held[card.id] != nil else { return false }
        switch row {
        case .plan(let item):
            guard prompt.kind == .plan, item.state == nil || item.state == .running else { return false }
            return memory.dealer.isSamePlan(item, prompt)
        case .question(let item): return item.questions?.contains { $0.answer != nil } != true && (prompt.kind == .choice || prompt.kind == .text)
        default: return false
        }
    }

    /// Back to the end. Warm only when a request stands there.
    private func latest(new: Int, waits: Bool) -> some View {
        Button { memory.keeper.toEnd() } label: {
            HStack(spacing: 7) {
                if waits { MarkView(mark: .waiting) }
                Text(FeedWords.latest(new: new, waits: waits)).role(.liveStrong).monospacedDigit().contentTransition(.numericText())
                Image(systemName: "arrow.down").font(.system(.footnote, weight: .bold)).accessibilityHidden(true)
            }
            .foregroundStyle(Tone.ink).padding(.horizontal, 14).frame(minHeight: 36)
            // Words move below it, so it is less transparent than the bars.
            .background(waits ? Tone.lit : Tone.ground.opacity(0.6), in: Capsule())
            .floating(in: Capsule(), interactive: true)
            .frame(minHeight: Size.touch)
        }
        .buttonStyle(.fade).transition(.opacity)
        .motion(.strip, value: new)
        .accessibilityLabel(new > 0 || waits ? "\(FeedWords.latest(new: new, waits: waits))，回到最新" : "回到最新")
        .accessibilityIdentifier("latest")
    }
}

/// What comes after the last message. A view of its own, because it changes with
/// every line that the assistant writes.
private struct FeedTail: View {
    let chat: Conversation
    let card: SessionCard?
    let keeper: FeedKeeper
    let last: FeedRow?
    /// The plan that the open request is about, as it was written.
    let plan: String?
    let toStart: (() -> Void)?
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(spacing: 0) {
            if last == nil, chat.unavailable == nil {
                Text(chat.isStale && !app.isOffline ? "正在取内容" : "说说要做什么。").role(.said).foregroundStyle(Tone.dim)
                    .frame(maxWidth: .infinity).padding(.vertical, Space.xxl)
            }
            if let card, card.state == .needsYou || app.decisions.held[card.id] != nil {
                PromptCard(card: card, place: .session).environment(\.writtenPlan, plan)
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { keeper.request = $0 }
                    .onDisappear { keeper.request = nil }
                    .padding(.horizontal, -Space.s).padding(.top, 18).id("prompt")
            } else if FeedWords.turn(chat.turn, card, hasRecord: chat.unavailable == nil) == .working, let card {
                // Without a record the inbox still knows what is going on.
                LiveRow(lines: chat.unavailable == nil ? chat.live : [card.activity].compactMap { $0 }, since: card.stateAt, frozen: app.frozenAt).padding(.top, Space.m)
            } else if let last, !last.isAsk, card?.isPage != true {
                FeedFooter(at: last.items.last?.at, toStart: toStart).padding(.top, Space.m)
            }
            if let card, card.isPage {
                PageCard(card: card)
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { keeper.request = $0 }
                    .onDisappear { keeper.request = nil }
                    .padding(.horizontal, -Space.s).padding(.top, 18).id("page")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Stands where the conversation would be. One sentence and the terminal; the
/// rest of the screen works as always.
private struct NoRecord: View {
    let isFresh: Bool
    let reason: Unavailable
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            Text(FeedWords.noRecord(reason, isFresh: isFresh)).role(.said).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("noRecord")
            Button { app.router.openTerminal() } label: {
                Label("打开终端", systemImage: "apple.terminal").role(.liveStrong).foregroundStyle(Tone.ink)
                    .padding(.horizontal, Space.l).frame(minHeight: Size.touch).background(Tone.raised, in: Capsule())
            }
            .buttonStyle(.fade).accessibilityIdentifier("openTerminalInstead")
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, Space.xl)
    }
}

private struct WrittenPlan: EnvironmentKey { static let defaultValue: String? = nil }

extension EnvironmentValues {
    /// The plan of an open request as the assistant wrote it. The request itself
    /// was read from a screen, with lines cut to its width.
    var writtenPlan: String? {
        get { self[WrittenPlan.self] }
        set { self[WrittenPlan.self] = newValue }
    }

    /// Code and tables of a plan that is being decided on. Nothing of them is left
    /// out, and long lines break, because nobody approves what stands beyond the edge.
    @Entry var showsAllCode = false
}

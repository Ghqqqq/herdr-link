import SwiftUI

/// What a key says in its own place when it was touched and the answer did not count. Nothing is
/// sent later by itself. `short` is for a narrow key.
struct Nudge: Equatable {
    var text: String
    var short: String
    static let moving = Nudge(text: "停稳后再点一下", short: "再点一下")
    static let renewed = Nudge(text: "刚换了内容，看过再点", short: "看过再点")
    static let checking = Nudge(text: "正在连 Mac，稍后再点", short: "稍后再点")
    static let answered = Nudge(text: "已经回答过了", short: "答过了")
}

extension AppStore {
    /// It cannot be asked, for longer than the moment that a check of the link takes.
    var isSilent: Bool { isAway || waitingReason != nil }
}

/// Answers to requests, shared by inbox and session. The screen changes with the
/// tap. If the Mac refuses, the light goes on again and the reason is shown.
/// Nothing is queued, nothing is sent twice, and nothing passes without the gate.
@MainActor @Observable final class Decisions {
    enum Choice: Equatable {
        case approve, reject, rejectWithReason, option(String), options([String]), text, keep, submitAll, settled

        /// The part that names what was chosen: “已批准”, “已选「JSON」”.
        var said: String {
            switch self {
            case .approve: return "已批准"
            case .reject: return "已拒绝"
            case .rejectWithReason: return "拒绝并说明理由"
            case .keep: return "暂存回答"
            case .submitAll: return "提交全部回答"
            case .option(let label): return "已选「\(Self.short(label))」"
            case .options(let labels):
                if labels.isEmpty { return "一项都没选" }
                return labels.count == 1 ? "已选「\(Self.short(labels[0]))」" : "已选 \(labels.count) 项：" + Self.short(labels.joined(separator: "、"), 60)
            case .text: return "已回答"
            case .settled: return "请求已处理"
            }
        }

        var sending: String {
            switch self {
            case .keep: return "正在暂存回答"
            case .submitAll: return "正在提交全部回答"
            default: return said + "，正在送达"
            }
        }

        var delivered: String {
            switch self {
            case .approve: return "批准已送达"
            case .reject: return "拒绝已送达"
            case .rejectWithReason: return "拒绝和理由已送达"
            case .keep: return "已暂存，尚未提交"
            case .submitAll: return "全部回答已送达"
            case .option, .options, .text: return "回答已送达"
            case .settled: return said
            }
        }

        /// The end of “不确定有没有…”.
        var deed: String {
            switch self {
            case .approve: return "批准"
            case .reject: return "拒绝"
            case .rejectWithReason: return "送到拒绝和理由"
            case .keep: return "暂存回答"
            case .submitAll: return "提交全部回答"
            case .option(let label): return "选上「\(Self.short(label))」"
            case .options: return "提交"
            case .text: return "送到你的回答"
            case .settled: return "处理请求"
            }
        }

        nonisolated static func short(_ text: String, _ limit: Int = 40) -> String {
            let line = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            return line.count > limit ? line.prefix(limit - 1) + "…" : line
        }
    }

    enum Phase: Equatable {
        /// Waits for the user. The text says why an earlier answer did not count.
        case open(String?)
        case sending(Choice)
        case delivered(Choice)
        /// The Mac may or may not have it. Only the terminal can tell.
        case uncertain(Choice)
        /// It does not wait any more, and it was not this phone that answered.
        case elsewhere

        /// Shared by the card and the editor while the controls stay in place.
        var heading: String? {
            switch self {
            case .open: return nil
            case .sending(.keep): return "正在暂存"
            case .sending: return "正在送达"
            case .delivered(.keep): return "已暂存"
            case .delivered(.settled): return "请求已处理"
            case .delivered: return "已送达"
            case .uncertain: return "结果待核对"
            case .elsewhere: return "不用回答了"
            }
        }
    }

    private struct Entry {
        var card: SessionCard
        var phase: Phase
        /// Marks the end of the entry, so that a late timer does not remove its successor.
        let token = UUID()
        var pass: AnswerGate.Pass?
        /// The request that the Mac refused an answer for.
        var refused: Prompt.ID?
    }

    private var entries: [SessionID: Entry] = [:]
    /// Requests that were on the screen when the inbox was last looked at.
    private var waiting: [SessionID: SessionCard] = [:]
    private var ticks: [SessionID: Ticks] = [:]
    private var trails: [SessionID: Trail] = [:]
    /// The last choice in a list, or that a page is being closed. See `PageCard`.
    var choices: [SessionID: PageChoice] = [:]
    /// Texts that were opened in place, by request.
    private var unfolded: Set<Prompt.ID> = []
    @ObservationIgnored var gate = AnswerGate()
    @ObservationIgnored private var watches: [AnswerGate.Spot: Weak] = [:]
    @ObservationIgnored let store: Macs

    private struct Weak { weak var watch: CardWatch? }

    static let hold = Duration.seconds(1)
    /// Nothing moves before the finger has been away for this long.
    static let calm: TimeInterval = 0.8
    static let changed = "Mac 上的提示刚刚变了，这次没有生效。请看过新的内容再决定。"

    /// How long an answered card keeps its place. The inbox decides it, so that
    /// nothing slides under a finger that is still answering.
    @ObservationIgnored var rest: @MainActor (SessionID) async -> Void = { _ in try? await Task.sleep(for: Decisions.hold) }

    convenience init(store: AppStore) { self.init(store: Macs(store)) }
    init(store: Macs) {
        self.store = store
        // What stood there before the phone was put away was not in view since.
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.closeAll() }
        }
        Purge.register("decisions") { [weak self] in self?.forget() }
        observe()
    }

    /// Nothing of one Mac is left when another one takes its place.
    private func forget() {
        entries = [:]
        farewells = [:]
        waiting = [:]
        ticks = [:]
        trails = [:]
        unfolded = []
        choices = [:]
        written = [:]
        answering = [:]
        gate = AnswerGate()
        closeAll()
    }

    /// Every card has to stand again, or every one of a single Mac.
    private func closeAll(of mac: AppStore? = nil) {
        guard let mac, store.several else {
            gate.closeAll()
            watches.values.forEach { $0.watch?.wake() }
            return
        }
        for (spot, card) in watches where store.of(spot.session) === mac {
            gate.close(spot)
            card.watch?.wake()
        }
    }

    /// Macs whose line is gone. Before the first one there is none.
    @ObservationIgnored private var lost: Set<ObjectIdentifier> = []

    /// The list from the last start is there before any screen is.
    private func observe() {
        // The buttons come back in the place of “连上后才能批准”, and have to stand again. While a line
        // that is there was only checked, for one round trip, they stood all the time.
        for mac in store.all {
            let id = ObjectIdentifier(mac)
            if mac.accepts { if lost.remove(id) != nil { closeAll(of: mac) } }
            else if !isLive(mac), lost.insert(id).inserted { closeAll(of: mac) }
        }
        follow(store.sessions)
        withObservationTracking {
            _ = store.sessions
            for mac in store.all {
                _ = mac.steadyLink
                _ = mac.accepts
            }
        } onChange: { [weak self] in
            Task { @MainActor in self?.observe() }
        }
    }

    func phase(_ id: SessionID) -> Phase { entries[id]?.phase ?? (settledElsewhere(id) ? .elsewhere : farewell(id) ?? .open(nil)) }

    /// The last words of an answered card. Without them it would light up again
    /// with all its buttons while it fades out of the list.
    @ObservationIgnored private var farewells: [SessionID: Phase] = [:]
    private func farewell(_ id: SessionID) -> Phase? {
        guard let words = farewells[id], store.card(id)?.state != .needsYou else { return nil }
        return words
    }

    /// Cards that stay in their place for a moment after they were answered,
    /// although the Mac already counts them as running.
    var held: [SessionID: SessionCard] {
        var cards = entries.compactMapValues { entry -> SessionCard? in
            guard let current = store.card(entry.card.id), current.owns(DraftRecipient(entry.card)) else { return nil }
            switch entry.phase {
            case .sending: return entry.card
            case .delivered: return current.prompt == nil || current.prompt == entry.card.prompt ? entry.card : nil
            case .elsewhere: return current.state == .needsYou ? nil : entry.card
            case .open, .uncertain: return nil
            }
        }
        for (id, card) in waiting where cards[id] == nil && settledElsewhere(id) { cards[id] = card }
        return cards
    }

    /// The card as it is shown. While the Mac cannot be asked, the text of the last
    /// request stays, without a way to answer it.
    func shown(_ card: SessionCard) -> SessionCard {
        guard card.state == .needsYou, card.prompt == nil, !isLive(card.id), let known = waiting[card.id]?.prompt else { return card }
        var card = card
        card.prompt = known
        return card
    }

    private func isLive(_ id: SessionID) -> Bool { isLive(store.of(id)) }
    private func isLive(_ mac: AppStore) -> Bool { if case .online = mac.steadyLink { return true } else { return false } }

    /// Holds between the change of the inbox and `follow`, so that the card never leaves in between.
    private func settledElsewhere(_ id: SessionID) -> Bool {
        guard isLive(id), entries[id] == nil, let old = waiting[id], let card = store.card(id),
              card.owns(DraftRecipient(old)) else { return false }
        return card.state != .needsYou
    }

    // MARK: Several answers, rows of questions, folded text

    func ticked(_ prompt: Prompt, in id: SessionID) -> Ticks {
        if let value = ticks[id], value.prompt == prompt.id { return value }
        return Ticks(prompt)
    }

    func toggle(_ option: Prompt.Option, of prompt: Prompt, in id: SessionID) {
        store.snags?.button([id, prompt.id, option.id].hashValue)
        guard case .open = phase(id) else { return }
        Haptic.tick.play()
        var value = ticked(prompt, in: id)
        value.toggle(option.id)
        ticks[id] = value
    }

    func answersBefore(_ prompt: Prompt, in id: SessionID) -> [Trail.Step] { trails[id]?.before(prompt) ?? [] }

    func isUnfolded(_ prompt: Prompt) -> Bool { unfolded.contains(prompt.id) }
    func unfold(_ prompt: Prompt) { unfolded.insert(prompt.id) }

    // MARK: Answers

    func register(_ watch: CardWatch, at spot: AnswerGate.Spot) { watches[spot] = Weak(watch: watch) }

    func unregister(_ watch: CardWatch, at spot: AnswerGate.Spot) {
        guard watches[spot]?.watch === watch || watches[spot]?.watch == nil else { return }
        watches[spot] = nil
        gate.close(spot)
    }

    /// The only way to answer. Returns false when the tap did not count.
    @discardableResult
    func answer(_ prompt: Prompt, on card: SessionCard, with answer: Answer, asking: Prompt.Option? = nil, at place: AnswerGate.Spot.Place) -> Bool {
        let spot = AnswerGate.Spot(session: card.id, place: place), answer = withTicks(answer, prompt, card)
        if let snags = store.snags {
            var key = Hasher()
            key.combine(spot)
            key.combine(prompt.id)
            if case .option(let option) = answer { key.combine(option) }
            else { key.combine(answer.words != nil) }
            snags.button(key.finalize())
        }
        guard store.of(card.id).canAnswer, isIdle(card.id), let watch = watches[spot]?.watch else { return false }
        var touch = FingerWatch.current
        if answer.words != nil {
            touch?.point = nil
            guard isWritten(for: prompt, in: card.id) else { return false }
            guard watch.hasSeen(prompt) else {
                entries[card.id] = Entry(card: card, phase: .open(Self.unread))
                return false
            }
        }
        var picture = watch.now()
        picture?.takesTicksWithWords = card.agent == .claude
        guard let picture, picture.prompt == prompt, picture.asking == asking,
              store.sessions.first(where: { $0.id == card.id })?.prompt == prompt,
              let pass = gate.pass(answer, picture, at: spot, touch: touch, now: CACurrentMediaTime()) else {
            // The next tap finds it open, once it has stood still.
            watch.wake()
            return false
        }
        send(pass.prompt, on: card, with: pass.answer, pass: pass)
        return true
    }

    /// The screen keeps its own ticks. A bound answer must name every selection.
    private func withTicks(_ answer: Answer, _ prompt: Prompt, _ card: SessionCard) -> Answer {
        guard case .text(let text) = answer, prompt.multi == true else { return answer }
        let ticks = ticked(prompt, in: card.id)
        if prompt.assurance == .bound { return ticks.chosen.isEmpty ? answer : .both(ticks.ids(prompt), text) }
        return (card.takesEveryTick || card.agent == .claude) && ticks != Ticks(prompt) ? .both(ticks.ids(prompt), text) : answer
    }

    /// Why the tap did not count, for the key that took it.
    func nudge(_ prompt: Prompt, at spot: AnswerGate.Spot) -> Nudge {
        if !store.of(spot.session).canAnswer { store.snags?.tap(.checking); return .checking }
        if gate.wasAnswered(prompt.id, in: spot.session) { store.snags?.tap(.answered); return .answered }
        if watches[spot]?.watch?.isRenewed == true { store.snags?.tap(.renewed); return .renewed }
        store.snags?.tap(.moving)
        return .moving
    }

    // MARK: Words that belong to one question

    /// What stood above the composer when a text was begun. `nil`: no request, so it is a message.
    private struct Begun: Equatable { var prompt: Prompt.ID? }
    @ObservationIgnored private var written: [SessionID: Begun] = [:]
    /// Text answers on their way. When one comes back, it belongs to the same request.
    @ObservationIgnored private var answering: [SessionID: Prompt.ID] = [:]
    static let otherQuestion = "这句话不是对着这个问题写的。要用它来回答，请再点一次发送。"
    static let unread = "看完上面的内容才能回答。"
    static let gone = "上面的问题已经不在了。要当作新消息发出去，请再点一次发送"
    static let movedOn = "问题换了。写好的话还在，看过再发。"

    /// The composer got its first character, or was emptied. `shown` is the request
    /// that stands above it, which can be older than what the Mac says by now.
    func began(_ isWriting: Bool, in id: SessionID, under shown: Prompt.ID?) {
        if isWriting { bind(id, to: answering[id] ?? shown); return }
        written[id] = nil
        if case .sending = phase(id) { return }
        answering[id] = nil
    }

    /// The first character, unless Pinyin had been begun before.
    func typed(in id: SessionID, under shown: Prompt.ID?) {
        if written[id] == nil { began(true, in: id, under: shown) }
    }

    private func bind(_ id: SessionID, to prompt: Prompt.ID?) {
        written[id] = Begun(prompt: prompt)
        store.bindDraft(in: id, to: prompt)
    }

    /// A text that did not come from the keyboard: it was returned, or kept from before.
    func appeared(in id: SessionID, under shown: Prompt.ID?) {
        if written[id] == nil { bind(id, to: answering[id] ?? store.draftRequest(in: id) ?? shown) }
    }

    /// Words for a request that has gone are not sent as a message by the first tap.
    func isMessage(in id: SessionID) -> Bool {
        // An answer can come back into a draft that was begun as a message.
        guard written[id]?.prompt != nil || store.draftRequest(in: id) != nil else { return true }
        bind(id, to: nil)
        Haptic.failure.play()
        return false
    }

    /// A text that was begun for another question, or as a message, is not sent as
    /// an answer by the first tap. The card says so, the second tap counts.
    private func isWritten(for prompt: Prompt, in id: SessionID) -> Bool {
        if written[id]?.prompt == prompt.id, [nil, prompt.id].contains(store.draftRequest(in: id)) { return true }
        bind(id, to: prompt.id)
        if let card = store.sessions.first(where: { $0.id == id }) { entries[id] = Entry(card: card, phase: .open(Self.otherQuestion)) }
        Haptic.failure.play()
        return false
    }

    /// Whether an answer could be given at all, apart from the gate.
    func accepts(_ id: SessionID) -> Bool { isIdle(id) }

    private func isIdle(_ id: SessionID) -> Bool {
        switch phase(id) {
        case .open: return true
        case .sending, .delivered, .uncertain, .elsewhere: return false
        }
    }

    #if DEBUG
    /// For tests of what happens after the tap. Does not exist in the app that is shipped.
    func answer(_ prompt: Prompt, on card: SessionCard, with answer: Answer) {
        guard isIdle(card.id) else { return }
        send(prompt, on: card, with: answer, pass: nil)
    }

    func hasMore(_ spot: AnswerGate.Spot) -> Bool { watches[spot]?.watch?.saysMore ?? false }
    func fits(_ spot: AnswerGate.Spot) -> Bool { watches[spot]?.watch?.fits ?? false }
    func report(_ spot: AnswerGate.Spot) -> String { watches[spot]?.watch?.report ?? "no card" }
    func top(of spot: AnswerGate.Spot) -> CGFloat? { watches[spot]?.watch?.top }
    func isWatching(_ spot: AnswerGate.Spot) -> Bool { watches[spot]?.watch?.isLooking ?? false }
    #endif

    private func send(_ prompt: Prompt, on card: SessionCard, with answer: Answer, pass: AnswerGate.Pass?) {
        let choice = Self.choice(prompt, answer)
        Haptic.decide.play()
        var shown = card
        shown.prompt = prompt
        let entry = Entry(card: shown, phase: .sending(choice), pass: pass)
        entries[card.id] = entry
        if answer.words != nil { answering[card.id] = prompt.id }
        let pending = store.answer(prompt, in: card.id, with: answer)
        Task { await settle(pending, entry: entry, prompt: prompt, choice: choice, answer: answer) }
    }

    nonisolated static func choice(_ prompt: Prompt, _ answer: Answer) -> Choice {
        func words(_ option: Prompt.Option) -> String { OptionWords.recommended(OptionWords.label(option)).text }
        if let action = prompt.batchAction {
            if case .option(let id) = answer, let option = prompt.options.first(where: { $0.id == id && $0.endsBatch == true }) {
                return .option(words(option))
            }
            return action == .next ? .keep : .submitAll
        }
        switch answer {
        case .text, .both: return prompt.kind == .approval ? .rejectWithReason : .text
        case .options(let ids): return .options(prompt.options.filter { ids.contains($0.id) }.map(words))
        case .option(let id):
            let choices = PromptChoices(prompt)
            guard let option = prompt.options.first(where: { $0.id == id }) else { return .option("") }
            if prompt.kind != .choice {
                if choices.accept?.id == id, choices.label(option, in: prompt) == "批准" { return .approve }
                if option.role == .reject { return .reject }
            }
            if choices.submit?.id == id { return .options(prompt.options.filter { $0.checked == true }.map(words)) }
            return .option(words(option))
        }
    }

    private func settle(_ pending: Pending, entry: Entry, prompt: Prompt, choice: Choice, answer: Answer) async {
        let id = entry.card.id
        let result = await pending.outcome()
        guard entries[id]?.token == entry.token else { return }
        switch result {
        case .done, .sending:
            // Codex announces resolution to every client without naming the winner.
            let settled = entry.card.agent == .codex && prompt.assurance == .bound && choice != .keep
            entries[id]?.phase = .delivered(settled ? .settled : choice)
            trails[id, default: Trail()].answered(prompt, with: Self.words(prompt, answer))
            answering[id] = nil
            Haptic.success.play()
            follow(store.sessions)
            await release(id, entry.token)
        case .rejected(let reason):
            // The new prompt arrives in the same burst as the refusal.
            await Task.yield()
            if let pass = entry.pass { gate.returned(pass) }
            let now = store.sessions.first { $0.id == id }
            let isOther = now?.prompt != nil && now?.prompt?.id != prompt.id
            entries[id]?.phase = .open(isOther ? Self.changed : reason)
            entries[id]?.refused = isOther ? nil : prompt.id
            if let now { entries[id]?.card = now }
            Haptic.failure.play()
            // Written words are never lost. They still belong to the question that they
            // were written for. For another one they are asked about again.
            if answer.words != nil { bind(id, to: prompt.id) }
        case .unknown:
            entries[id]?.phase = .uncertain(choice)
            Haptic.failure.play()
            // The text itself comes back through the store.
            if answer.words != nil { bind(id, to: prompt.id) }
            follow(store.sessions)
        }
    }

    nonisolated static func words(_ prompt: Prompt, _ answer: Answer) -> String {
        func checked() -> [String] { prompt.options.filter { $0.checked == true }.map(\.id) }
        let ids: [String]
        switch answer {
        case .option(let id):
            ids = PromptChoices(prompt).submit?.id == id ? checked() : [id]
        case .options(let selected), .both(let selected, _): ids = selected
        case .text:
            // The screen keeps unchanged ticks. Bound answers list theirs explicitly.
            ids = prompt.assurance == .checked && prompt.multi == true ? checked() : []
        }
        let labels = prompt.options.filter { ids.contains($0.id) }.map { OptionWords.recommended($0.text).text }
        return (labels + [answer.words].compactMap { $0 }).joined(separator: "、")
    }

    private func release(_ id: SessionID, _ token: UUID) async {
        await rest(id)
        // Not while a finger goes on tapping there.
        while FingerWatch.rest < Self.calm, entries[id]?.token == token { try? await Task.sleep(for: .milliseconds(120)) }
        guard entries[id]?.token == token else { return }
        farewells[id] = entries[id]?.phase
        if waiting[id] == nil { ticks[id] = nil }
        Motion.move.run { entries[id] = nil }
    }

    /// Keeps up with the inbox: requests that changed, that were answered on the
    /// Mac, and remarks about requests that are gone.
    func follow(_ sessions: [SessionCard]) {
        let now = Dictionary(sessions.map { ($0.id, $0) }) { first, _ in first }
        for (id, old) in waiting where now[id]?.owns(DraftRecipient(old)) != true {
            waiting[id] = nil
            ticks[id] = nil
            trails[id] = nil
        }
        for (id, entry) in entries {
            let card = now[id]
            if let card, !card.owns(DraftRecipient(entry.card)) {
                // The store still follows a pending result, separately from this screen.
                entries[id] = nil
                answering[id] = nil
                ticks[id] = nil
                trails[id] = nil
                continue
            }
            switch entry.phase {
            case .open:
                // A remark belongs to the request that it was made about.
                if card?.state != .needsYou { entries[id] = nil }
                else if let card, let prompt = card.prompt, prompt.id != entry.card.prompt?.id {
                    let isAnswer = entry.refused != nil && (entry.card.prompt == nil || entry.refused == entry.card.prompt?.id)
                    entries[id] = isAnswer ? Entry(card: card, phase: .open(Self.changed)) : nil
                }
            case .uncertain(let choice):
                if card?.state != .needsYou { entries[id] = nil }
                else if let prompt = card?.prompt, prompt.id != entry.card.prompt?.id {
                    entries[id]?.phase = .open("不确定上一次有没有\(choice.deed)。请看过现在的内容再决定。")
                }
            case .delivered:
                // The next question takes the place at once.
                if let prompt = card?.prompt, prompt != entry.card.prompt { Motion.lamp.run { entries[id] = nil } }
            case .elsewhere:
                if card?.state == .needsYou {
                    if card?.prompt != entry.card.prompt { ticks[id] = nil }
                    Motion.lamp.run { entries[id] = nil }
                }
            case .sending: break
            }
        }
        for (id, card) in waiting where entries[id] == nil && now[id] != nil && now[id]?.state != .needsYou && isLive(id) {
            let entry = Entry(card: card, phase: .elsewhere)
            entries[id] = entry
            Task { await release(id, entry.token) }
        }
        for (id, begun) in written {
            // Somebody is writing, and the question above has become another one.
            if let card = now[id], let prompt = card.prompt, let begun = begun.prompt, prompt.id != begun, waiting[id]?.prompt?.id == begun, entries[id] == nil {
                entries[id] = Entry(card: card, phase: .open(Self.movedOn))
            }
        }
        var next: [SessionID: SessionCard] = [:]
        for card in sessions where card.state == .needsYou {
            farewells[card.id] = nil
            // A list keeps its own state, and goes without a word when it was closed.
            if card.prompt?.kind == .menu { continue }
            if card.prompt != nil { next[card.id] = card } else if !isLive(card.id) { next[card.id] = waiting[card.id] }
        }
        if next != waiting { waiting = next }
        if store.all.allSatisfy(isLive) {
            let open = Set(next.values.compactMap { $0.prompt?.id })
            if !unfolded.isSubset(of: open) { unfolded.formIntersection(open) }
        }
        for id in trails.keys where now[id]?.state != .needsYou && isLive(id) { trails[id] = nil }
        for id in ticks.keys where next[id]?.prompt?.multi != true && isLive(id) && entries[id]?.phase != .elsewhere { ticks[id] = nil }
    }
}

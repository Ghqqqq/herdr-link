import SwiftUI

/// Changes model and effort of sessions that run. What is in force says the card
/// alone, here is only what was tapped and what became of it.
@MainActor @Observable final class SessionEngines {
    /// The session whose panel is open.
    private(set) var shown: SessionID?
    private(set) var models: [SessionID: [EngineModel]] = [:]
    private(set) var shared: Set<SessionID> = []
    /// Tapped, and the Mac has not answered yet.
    private(set) var sending: [SessionID: EngineChoice] = [:]
    /// When the one that waits will count, in the words of its Mac. An older one waits for the end of the turn.
    private(set) var times: [SessionID: String] = [:]
    /// Why it did not work, and what was wanted.
    private(set) var problems: [SessionID: (reason: String, wanted: EngineChoice?)] = [:]
    @ObservationIgnored private var turns: [SessionID: Int] = [:]
    @ObservationIgnored private let store: Macs
    @ObservationIgnored private let toaster: Toaster

    init(store: Macs, toaster: Toaster) {
        self.store = store
        self.toaster = toaster
    }

    /// Something to show at the editor: what is known, or a way to choose.
    func isOffered(_ card: SessionCard?) -> Bool {
        guard let card, card.canReceiveDraft, store.of(card.id).abilities.contains("engine") else { return false }
        return store.of(card.id).accepts || card.engine?.value.isEmpty == false
    }

    func show(_ id: SessionID) {
        problems[id] = nil
        shown = id
    }

    func close() { shown = nil }

    func forget() {
        shown = nil
        models = [:]
        shared = []
        sending = [:]
        times = [:]
        problems = [:]
        turns = [:]
    }

    /// What there is, and once more what is in force.
    func load(_ id: SessionID) async {
        let mac = store.of(id)
        guard mac.accepts else { return }
        let answer = await mac.ask(PhoneMessage(type: "engine.list", id: id))
        mac.noteEngine(answer?.current, of: id)
        if let list = answer?.models, !list.isEmpty {
            models[id] = list
            if answer?.shared == true { shared.insert(id) } else { shared.remove(id) }
            if problems[id]?.wanted == nil { problems[id] = nil }
        } else if mac.accepts, models[id] == nil { problems[id] = ("没有收到 Mac 的回音", nil) }
    }

    /// It goes out at once. A later tap counts instead of an earlier one.
    func choose(_ wanted: EngineChoice, for card: SessionCard) {
        let id = card.id, now = card.engine?.value ?? EngineChoice(), turn = (turns[id] ?? 0) + 1
        turns[id] = turn
        problems[id] = nil
        guard sending[id] != nil || card.engine?.waiting != nil || wanted.model != now.model || wanted.effort != now.effort else { return }
        sending[id] = wanted
        times[id] = nil
        store.setEngine(wanted.change(from: now), for: card) { [weak self] answer in
            guard let self, self.turns[id] == turn else { return }
            self.sending[id] = nil
            switch answer?.status {
            case "delivered": break
            case "queued": self.times[id] = Self.time(answer?.message)
            case nil where answer == nil, "unknown": self.verify(wanted, id)
            // Somebody has chosen something else on the Mac or here.
            default: if answer?.code != "replaced" { self.fail(Self.reason(answer?.code, answer?.message), wanted, id) }
            }
        }
    }

    func again(_ card: SessionCard) {
        guard let wanted = problems[card.id]?.wanted else {
            problems[card.id] = nil
            Task { await load(card.id) }
            return
        }
        choose(wanted, for: card)
    }

    /// Nobody knows whether it has worked. The assistant does.
    private func verify(_ wanted: EngineChoice, _ id: SessionID) {
        let turn = turns[id]
        Task {
            await load(id)
            guard turns[id] == turn, let engine = store.sessions.first(where: { $0.id == id })?.engine else { return }
            let truth = engine.waiting ?? engine.value
            if truth.model != wanted.model || truth.effort != wanted.effort { fail("没有换成，这里是它现在用的", wanted, id) }
        }
    }

    private func fail(_ reason: String, _ wanted: EngineChoice, _ id: SessionID) {
        problems[id] = (reason, wanted)
        Haptic.failure.play()
        if shown != id { toaster.show(reason, symbol: "exclamationmark.triangle", in: .session) }
    }

    /// In the middle of a sentence. Pure, tested.
    nonisolated static func time(_ message: String?) -> String? {
        let words = (message ?? "").trimmingCharacters(in: CharacterSet(charactersIn: "。. ").union(.whitespacesAndNewlines))
        return words.isEmpty ? nil : words
    }

    /// Pure, tested.
    nonisolated static func reason(_ code: String?, _ message: String?) -> String {
        switch code {
        case "draft": return "Mac 的输入框里有没发的文字，先处理它"
        case "prompt_pending": return "先回答上面的问题"
        default: return message.flatMap { $0.isEmpty ? nil : $0 } ?? "没有换成"
        }
    }
}

/// What is in force, beside the keys of the editor. It never makes the bar higher:
/// where there is no room for all of it, it says less.
struct EngineKey: View {
    let card: SessionCard
    let act: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        let when = app.tuning.times[card.id] ?? EngineWords.later
        let waiting = card.engine?.waiting, value = waiting ?? card.engine?.value ?? EngineChoice(), words = value.words()
        let symbol = waiting == nil ? "cpu" : "clock"
        Button(action: act) {
            ViewThatFits(in: .horizontal) {
                if !words.isEmpty { text(words, isWaiting: waiting != nil) }
                if value.model != nil, value.effort != nil { text(value.label ?? value.model ?? "", isWaiting: waiting != nil) }
                Image(systemName: symbol).font(.system(size: 16, weight: .medium))
            }
            .foregroundStyle(Tone.dim)
            // The bar has one height. A long press shows it large.
            .dynamicTypeSize(...DynamicTypeSize.large)
            .frame(minWidth: Size.touch).frame(height: Size.bar).contentShape(Rectangle())
        }
        .buttonStyle(.fade)
        .accessibilityShowsLargeContentViewer { Label(words.isEmpty ? "模型" : words, systemImage: symbol) }
        .accessibilityLabel("模型").accessibilityValue(waiting == nil ? words : words + "，" + when)
        .accessibilityIdentifier("sessionEngine")
    }

    private func text(_ words: String, isWaiting: Bool) -> some View {
        VStack(alignment: .trailing, spacing: 0) {
            Text(words).font(.footnote)
            // Short, or the name of the model has to go for it.
            if isWaiting { Text(EngineWords.later).font(.caption2) }
        }
        .lineLimit(1).padding(.horizontal, Space.s)
    }
}

extension View {
    /// Model and effort of this session rise over the conversation. Attach it to the outermost view.
    func showsEngine(of id: SessionID) -> some View { modifier(EngineHost(id: id)) }
}

private struct EngineHost: ViewModifier {
    let id: SessionID
    @Environment(AppModel.self) private var app

    func body(content: Content) -> some View {
        content.panel("模型", isPresented: Binding { app.tuning.shown == id } set: { if !$0 { app.tuning.close() } }) { SessionEnginePage(id: id) }
    }
}

private struct SessionEnginePage: View {
    let id: SessionID
    @Environment(AppModel.self) private var app

    var body: some View {
        let tuning = app.tuning, problem = tuning.problems[id], sending = tuning.sending[id]
        if let card = app.store.sessions.first(where: { $0.id == id }) {
            EnginePicker(models: tuning.models[id], current: card.engine?.value ?? EngineChoice(), waiting: sending ?? card.engine?.waiting, when: tuning.times[id] ?? EngineWords.later, isSending: sending != nil,
                         isShared: tuning.shared.contains(id), issue: app.store.of(id).isSilent ? "连上 Mac 后才能换" : problem?.reason,
                         retry: app.canAct(id) ? { tuning.again(card) } : nil) { tuning.choose($0, for: card) }
                .disabled(app.store.of(id).isSilent)
                .task(id: app.canAct(id)) { await tuning.load(id) }
        }
    }
}

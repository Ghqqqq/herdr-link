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
    /// When the one that waits will count, in the words of its Mac.
    private(set) var times: [SessionID: String] = [:]
    @ObservationIgnored private var timed: [SessionID: (DraftRecipient, EngineChoice)] = [:]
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
        timed = [:]
        problems = [:]
        turns = [:]
    }

    /// What there is, and once more what is in force.
    @discardableResult func load(_ id: SessionID) async -> SessionEngine? {
        let mac = store.of(id)
        guard mac.accepts else { return nil }
        let reply = await mac.ask(PhoneMessage(type: "engine.list", id: id))
        let answer = reply?.type == "engine" && (reply?.id == nil || reply?.id == id) ? reply : nil
        mac.noteEngine(answer?.current, of: id)
        if let list = answer?.models, !list.isEmpty {
            models[id] = list
            if answer?.shared == true { shared.insert(id) } else { shared.remove(id) }
            if problems[id]?.wanted == nil { problems[id] = nil }
        } else if mac.accepts, models[id] == nil { problems[id] = ("没有收到 Mac 的回音", nil) }
        return answer?.current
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
            if answer?.status != "queued", self.times[id] != nil { self.times[id] = nil }
            switch answer?.status {
            case "delivered": break
            case "queued":
                self.timed[id] = (DraftRecipient(card), wanted)
                self.times[id] = Self.time(answer?.message)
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
            let engine = await load(id)
            guard turns[id] == turn, store.card(id) != nil else { return }
            guard let truth = engine?.waiting ?? engine?.value,
                  wanted.model == nil || truth.model != nil, wanted.effort == nil || truth.effort != nil else {
                let reason = "还没确认换成没有，连上后会再看一次"
                problems[id] = (reason, nil)
                if shown != id { toaster.show(reason, in: .session) }
                return
            }
            if wanted.model != nil && truth.model != wanted.model || wanted.effort != nil && truth.effort != wanted.effort {
                fail("没有换成，这里是它现在用的", wanted, id)
            }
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

    func time(for card: SessionCard) -> String? {
        guard let words = times[card.id], let (owner, wanted) = timed[card.id], card.owns(owner),
              let next = card.engine?.waiting, next.model == wanted.model, next.effort == wanted.effort else { return nil }
        return words
    }

    nonisolated static func brief(_ when: String?) -> String {
        switch when {
        case "等 Mac 上空出来就立即生效": return "空闲后换"
        case "这一轮结束后生效": return "本轮后换"
        default: return "待切换"
        }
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
        let when = app.tuning.time(for: card)
        let waiting = card.engine?.waiting, value = waiting ?? card.engine?.value ?? EngineChoice(), words = value.words()
        let brief = waiting == nil ? nil : SessionEngines.brief(when)
        let symbol = waiting == nil ? "cpu" : "clock"
        Button(action: act) {
            ViewThatFits(in: .horizontal) {
                if !words.isEmpty { text(words, when: brief) }
                if value.model != nil, value.effort != nil { text(value.label ?? value.model ?? "", when: brief) }
                if let brief { Text(brief).font(.caption2).lineLimit(1) }
                Image(systemName: symbol).font(.system(size: 16, weight: .medium))
            }
            .foregroundStyle(Tone.dim)
            // The bar has one height. A long press shows it large.
            .dynamicTypeSize(...DynamicTypeSize.large)
            .frame(minWidth: Size.touch).frame(height: Size.bar).contentShape(Rectangle())
        }
        .buttonStyle(.fade)
        .accessibilityShowsLargeContentViewer { Label(words.isEmpty ? "模型" : words, systemImage: symbol) }
        .accessibilityLabel("模型").accessibilityValue(waiting == nil ? words : words + "，" + (when ?? "待切换"))
        .accessibilityIdentifier("sessionEngine")
    }

    private func text(_ words: String, when: String?) -> some View {
        VStack(alignment: .trailing, spacing: 0) {
            Text(words).font(.footnote)
            // Short, or the name of the model has to go for it.
            if let when { Text(when).font(.caption2) }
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
            EnginePicker(models: tuning.models[id], current: card.engine?.value ?? EngineChoice(), waiting: sending ?? card.engine?.waiting, when: tuning.time(for: card) ?? "待切换", isSending: sending != nil,
                         isShared: tuning.shared.contains(id), issue: app.store.of(id).isSilent ? "连上 Mac 后才能换" : problem?.reason,
                         retry: app.canAct(id) ? { tuning.again(card) } : nil) { tuning.choose($0, for: card) }
                .disabled(app.store.of(id).isSilent)
                .task(id: app.canAct(id)) { await tuning.load(id) }
        }
    }
}

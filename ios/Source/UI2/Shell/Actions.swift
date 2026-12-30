import SwiftUI

extension Pending {
    /// Waits for the Mac without blocking anything. Only for work after a tap,
    /// never before the screen has changed.
    @MainActor func outcome() async -> State {
        while state == .sending {
            await withCheckedContinuation { resume in
                withObservationTracking { _ = state } onChange: { resume.resume() }
            }
            await Task.yield()
        }
        return state
    }
}

/// Stop, rename and close, from the inbox and from a session. Shows at once that the
/// request is on its way and says so when it failed.
@MainActor @Observable final class Actions {
    private(set) var stopping: Set<SessionID> = []
    /// New names that the Mac has not confirmed yet.
    private(set) var names: [SessionID: String] = [:]
    /// On their way out. They stay in the list until the Mac has taken them away.
    private(set) var closing: Set<SessionID> = []
    /// Their Claude leaves, and the same conversation goes on in a new window.
    private(set) var reopening: Set<SessionID> = []
    private var unclear: (SessionID, DraftRecipient)?

    func needsCloseWarning(_ card: SessionCard) -> Bool {
        guard let (id, owner) = unclear else { return false }
        return card.id == id && card.agent == owner.agent && card.key == owner.key
    }
    /// Closed on this phone, also when nobody knows whether it worked. When such a
    /// session disappears, that is no news.
    @ObservationIgnored private var ended: Set<SessionID> = []
    @ObservationIgnored private let store: Macs
    @ObservationIgnored private let toaster: Toaster
    @ObservationIgnored weak var herald: Herald?

    convenience init(store: AppStore, toaster: Toaster) { self.init(store: Macs(store), toaster: toaster) }
    init(store: Macs, toaster: Toaster) {
        self.store = store
        self.toaster = toaster
    }

    /// Another Mac may use the same ids.
    func forget() {
        stopping = []
        names = [:]
        closing = []
        reopening = []
        unclear = nil
        ended = []
    }

    /// Whether the turn on the screen is still the one that runs. Pure, tested.
    nonisolated static func isSameTurn(_ seen: SessionCard, _ now: SessionCard?) -> Bool {
        guard let now else { return false }
        return seen.canStopTurn && now.canStopTurn && now.stateAt == seen.stateAt
    }

    /// `seen` is the card that was under the finger. Only its turn is stopped,
    /// never one that began meanwhile.
    func stop(_ seen: SessionCard, from column: Column) {
        let id = seen.id
        store.snags?.button(["stop", id, String(column.rawValue)].hashValue)
        guard !stopping.contains(id) else { return }
        Haptic.stop.play()
        guard Self.isSameTurn(seen, store.sessions.first { $0.id == id }) else {
            toaster.show(seen.canStopTurn ? "这一轮已经结束了，没有停下别的" : "刚刚才开始，再点一次就停", symbol: "exclamationmark.triangle", in: column)
            return
        }
        stopping.insert(id)
        let mac = store.of(id), pairing = mac.pairing
        let pending = mac.stop(seen)
        herald?.stopping(seen, request: pending)
        Task {
            let result = await pending.outcome()
            // The end of a pairing settles everything, but nobody asks any more.
            guard pairing == mac.pairing else { return }
            stopping.remove(id)
            switch result {
            case .done, .sending: break
            case .rejected(let reason): toaster.show(reason, symbol: "exclamationmark.triangle", in: column)
            case .unknown: toaster.show("不确定有没有停下，请在终端里看一眼", symbol: "exclamationmark.triangle", in: column)
            }
        }
    }

    /// The main turn runs, and what is written is a message. A command that throws something away asks on its own first.
    func canInterrupt(_ card: SessionCard?, with chat: Conversation) -> Bool {
        guard let card, store.of(card.id).accepts, card.state != .needsYou, card.turn != .idle, !stopping.contains(card.id), chat.draftTarget == .same,
              FeedWords.turn(chat.turn, card, hasRecord: chat.unavailable == nil) == .working,
              !chat.draft.allSatisfy(\.isWhitespace), !History.isAsked(chat.draft), InputRule.issue(chat.draft, submit: true) == nil else { return false }
        return CommandSearch.called(chat.draft, in: store.commands(in: card.id) ?? [])?.careful != true
    }

    /// Stops this turn and then sends what was written. False: nothing was done, the text is still in the editor.
    func interrupt(_ seen: SessionCard, with chat: Conversation) -> Bool {
        let id = seen.id
        store.snags?.button(["interrupt", id].hashValue)
        guard !stopping.contains(id), let nonce = chat.sendAfterStop() else { return false }
        Haptic.send.play()
        stopping.insert(id)
        let mac = store.of(id), pairing = mac.pairing
        let pending = mac.stop(seen)
        herald?.stopping(seen, request: pending)
        Task {
            let result = await pending.outcome()
            guard pairing == mac.pairing else { return }
            stopping.remove(id)
            mac.stopped(nonce, in: id, problem: Self.problem(result, code: pending.code, now: mac.sessions.first { $0.id == id }))
        }
        return true
    }

    /// Why the message has to stay. A turn that ended by itself is no reason. Pure, tested.
    nonisolated static func problem(_ result: Pending.State, code: String?, now: SessionCard?) -> String? {
        switch result {
        case .done, .sending: return nil
        case .rejected:
            let isWorking = now?.state == .working && now?.turn != .idle || now?.state == .needsYou
            return code == "not_running" || !isWorking ? nil : "没有停下来，这一条还没有发出去"
        case .unknown: return "不确定有没有停下，这一条还没有发出去"
        }
    }

    /// `seen` is the card of the confirmation, `stopsWork` what its words said.
    func close(_ seen: SessionCard, stopsWork: Bool, from column: Column) {
        let id = seen.id
        store.snags?.button(["close", id, String(column.rawValue)].hashValue)
        guard !closing.contains(id) else { return }
        if unclear?.0 == id { unclear = nil }
        Haptic.stop.play()
        closing.insert(id)
        ended.insert(id)
        UIAccessibility.post(notification: .announcement, argument: "正在关闭")
        let mac = store.of(id), pairing = mac.pairing
        let pending = mac.close(seen, working: stopsWork)
        Task {
            let result = await pending.outcome()
            guard pairing == mac.pairing else { return }
            let isListed = mac.sessions.contains { $0.id == id }
            switch result {
            case .done, .sending:
                Haptic.success.play()
                // The list without it follows. Never leave a row that cannot be used.
                guard isListed else { break }
                try? await Task.sleep(for: .seconds(10))
                guard pairing == mac.pairing else { return }
            case .rejected(let reason):
                // Somebody else was faster. That is what the user wanted.
                guard isListed else { break }
                ended.remove(id)
                if !stopsWork, pending.code == "unavailable" || pending.code == "busy" {
                    unclear = (id, DraftRecipient(seen))
                }
                toaster.show(reason, symbol: "exclamationmark.triangle", in: column)
            case .unknown:
                guard isListed else { break }
                toaster.show("不确定有没有关闭，请看一眼列表", symbol: "exclamationmark.triangle", in: column)
            }
            closing.remove(id)
        }
    }

    /// It has to be at rest for this. While it works the entry stays and says so.
    func canReopen(_ card: SessionCard) -> Bool { store.of(card.id).accepts && store.of(card.id).offersReopen(card) && !reopening.contains(card.id) }

    func reopen(_ seen: SessionCard, from column: Column) {
        let id = seen.id
        guard !reopening.contains(id) else { return }
        Haptic.send.play()
        reopening.insert(id)
        UIAccessibility.post(notification: .announcement, argument: "正在重新打开")
        let mac = store.of(id), pairing = mac.pairing
        let pending = mac.reopen(seen)
        Task {
            let result = await pending.outcome()
            guard pairing == mac.pairing else { return }
            reopening.remove(id)
            switch result {
            case .done, .sending:
                ended.insert(id)
                Haptic.success.play()
                toaster.show("重新打开了，现在是直接连接", symbol: "checkmark", in: column)
            case .rejected(let reason): toaster.show(reason, symbol: "exclamationmark.triangle", in: column)
            case .unknown: toaster.show("还不能确认有没有重新打开，请看一眼列表", symbol: "exclamationmark.triangle", in: column)
            }
        }
    }

    /// The inbox no longer has them.
    func follow(_ sessions: [SessionCard]) {
        if unclear != nil, !sessions.contains(where: needsCloseWarning) { unclear = nil }
        guard !closing.isEmpty else { return }
        let left = closing.intersection(sessions.map(\.id))
        if left != closing { closing = left }
    }

    func wasClosedHere(_ id: SessionID?) -> Bool { id.map(ended.contains) ?? false }

    /// Closing needs a Mac that answers and somebody whose name it knows.
    func canClose(_ card: SessionCard) -> Bool {
        store.of(card.id).accepts && card.unsupportedAgent != true && !closing.contains(card.id) && !reopening.contains(card.id)
    }

    /// What the title says while something of this phone is on its way.
    func progress(_ id: SessionID) -> String? {
        closing.contains(id) ? "正在关闭" : reopening.contains(id) ? "正在重新打开" : nil
    }

    func rename(_ id: SessionID, to title: String, from column: Column) {
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        names[id] = name
        let mac = store.of(id), pairing = mac.pairing
        let pending = mac.rename(id, to: name)
        Task {
            let result = await pending.outcome()
            guard pairing == mac.pairing else { return }
            names[id] = nil
            if case .rejected(let reason) = result { toaster.show(reason, symbol: "exclamationmark.triangle", in: column) }
            if result == .unknown { toaster.show("不确定名称有没有改好", symbol: "exclamationmark.triangle", in: column) }
        }
    }

    /// The Mac falls back to “agy” or “codex”. Everywhere in the app that is the
    /// full name of the assistant.
    func title(_ card: SessionCard) -> String {
        names[card.id] ?? (RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title)
    }
}

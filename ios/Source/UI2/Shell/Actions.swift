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
    private(set) var names: [SessionID: DraftRecipient] = [:]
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
        sweep = nil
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
              !chat.isPreparing, !chat.hasRefusedFile, store.of(card.id).desk.reading[card.id] == nil,
              FileRules.issue(store.files(in: card.id), text: chat.draft, limit: card.nextMessageLimit) == nil,
              !chat.draft.allSatisfy(\.isWhitespace), !History.isAsked(chat.draft), InputRule.issue(chat.draft, submit: true) == nil else { return false }
        return CommandSearch.called(chat.draft, in: store.commands(in: card.id) ?? [])?.careful != true
    }

    /// The main turn runs, and the Mac can keep what is written until it has ended.
    func canSendLater(_ card: SessionCard?, with chat: Conversation) -> Bool {
        guard let card else { return false }
        let mac = store.of(card.id), files = mac.files(in: card.id)
        guard mac.accepts, mac.keepsForLater, card.canReceiveDraft, card.turn != .idle, card.state != .needsYou || card.worksMeanwhile && card.prompt?.freeText != true,
              !stopping.contains(card.id), !chat.isPreparing, chat.draftTarget == .same,
              FeedWords.turn(chat.turn, card, hasRecord: chat.unavailable == nil) == .working || card.worksMeanwhile,
              !chat.draft.allSatisfy(\.isWhitespace) || !files.isEmpty || mac.desk.reading[card.id]?.isEmpty == false,
              InputRule.issue(chat.draft, submit: true) == nil || chat.draft.isEmpty, FileRules.issue(files, text: chat.draft, limit: card.nextMessageLimit) == nil,
              !AppStore.startsOver(chat.draft), !History.isAsked(chat.draft) else { return false }
        return CommandSearch.called(chat.draft, in: store.commands(in: card.id) ?? [])?.careful != true
    }

    /// Stops this turn and then sends what was written. False: nothing was done, the text is still in the editor.
    func interrupt(_ seen: SessionCard, with chat: Conversation) -> Bool {
        let id = seen.id
        store.snags?.button(["interrupt", id].hashValue)
        guard !stopping.contains(id), store.of(id).desk.reading[id] == nil, let nonce = chat.sendAfterStop() else { return false }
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

    // MARK: Several at once

    /// Stays until somebody has seen what was left open.
    private(set) var sweep: Sweep?
    func sweepSeen() { sweep = nil }

    /// Why this one is not closed together with others, asked of the newest list.
    func obstacle(_ card: SessionCard) -> String? {
        if closing.contains(card.id) || reopening.contains(card.id) { return "正在关闭或重新打开" }
        let mac = store.of(card.id)
        return Finished.obstacle(card, hasDraft: mac.drafts.contains(card.id) || mac.draftFiles[card.id] != nil, hasMessage: mac.holdsMessage(in: card.id))
            // A check of the link is no outage. The order itself needs a Mac that answers.
            ?? (mac.isSilent ? "没有连上它的 Mac" : mac.closesSeveral ? nil : "它的 Mac 要先更新，现在只能单独关闭")
    }

    /// The same for one that was chosen: another conversation in its terminal is not meant.
    func obstacle(_ now: SessionCard, named seen: SessionCard) -> String? { now.goesOn(with: seen) ? obstacle(now) : "已经换成另一个对话" }

    /// More than one could go. What was left open the last time can still be read.
    var offersSweep: Bool { sweep != nil || store.sessions.lazy.filter { self.obstacle($0) == nil }.prefix(2).count == 2 }

    /// `seen` are the cards that stood there by name. Each one is looked at again, and is closed with the
    /// same guard as a single one that rests. One after the other on each Mac, so none has to wait there.
    func closeTogether(_ seen: [SessionCard], from column: Column) {
        guard sweep?.isOver != false, !seen.isEmpty else { return }
        store.snags?.button(["sweep", String(column.rawValue)].hashValue)
        Haptic.stop.play()
        let sweep = Sweep(seen.map { Sweep.Row(card: $0, title: title($0)) })
        self.sweep = sweep
        UIAccessibility.post(notification: .announcement, argument: "正在关闭")
        let skipped = Dictionary(seen.compactMap { card in store.card(card.id).flatMap { obstacle($0, named: card) }.map { (card.id, $0) } }) { first, _ in first }
        for card in seen where skipped[card.id] == nil { closing.insert(card.id) }
        let macs = seen.reduce(into: [AppStore]()) { list, card in
            let mac = store.of(card.id)
            if !list.contains(where: { $0 === mac }) { list.append(mac) }
        }
        for mac in macs {
            let own = seen.filter { store.of($0.id) === mac }, pairing = mac.pairing
            Task {
                for card in own {
                    guard pairing == mac.pairing, self.sweep === sweep else { return }
                    let state = if let why = skipped[card.id] { Sweep.State.kept(why) } else { await closeOne(card, on: mac, in: sweep) }
                    if state == .closed, mac.sessions.contains(where: { $0.id == card.id }) { release(card.id, on: mac) } else { closing.remove(card.id) }
                    sweep.set(card.id, state)
                }
                if sweep.isOver { finish(sweep, in: column) }
            }
        }
    }

    private func closeOne(_ seen: SessionCard, on mac: AppStore, in sweep: Sweep) async -> Sweep.State {
        let id = seen.id
        func isListed() -> Bool { mac.sessions.contains { $0.id == id } }
        guard let now = store.card(id) else { return .closed }
        // It is marked as closing already, and that is no obstacle here.
        closing.remove(id)
        if let why = obstacle(now, named: seen) { return .kept(why) }
        closing.insert(id)
        ended.insert(id)
        sweep.set(id, .closing)
        // Only the Mac sees what stands in the editor there.
        let pending = mac.close(seen, working: false, clean: true)
        switch await pending.outcome() {
        case .done, .sending:
            // The list without it follows in a moment.
            for _ in 0..<40 where isListed() { try? await Task.sleep(for: .milliseconds(50)) }
            return .closed
        case .rejected(let reason):
            guard isListed() else { return .closed }
            ended.remove(id)
            return .kept(reason)
        case .unknown:
            if mac.hasConfirmedInbox, !isListed() { return .closed }
            ask(about: id, on: mac, in: sweep)
            return .unsure
        }
    }

    /// Nobody has said what became of it. The next list that the Mac confirms does.
    private func ask(about id: SessionID, on mac: AppStore, in sweep: Sweep) {
        let last = mac.inboxAt
        Task {
            // Somebody may have put the whole answer away meanwhile, or forgotten the Mac.
            while self.sweep === sweep, mac.inboxAt == last || !mac.hasConfirmedInbox {
                await withCheckedContinuation { next in
                    withObservationTracking { _ = mac.inboxAt; _ = mac.hasConfirmedInbox } onChange: { next.resume() }
                }
                await Task.yield()
            }
            guard self.sweep === sweep else { return }
            sweep.set(id, mac.sessions.contains { $0.id == id } ? .kept("还开着") : .closed)
            if !sweep.isWatched, sweep.isDone { self.sweep = nil }
        }
    }

    /// The Mac says that it is closed and still lists it. Never leave a row that cannot be used.
    private func release(_ id: SessionID, on mac: AppStore) {
        let pairing = mac.pairing
        Task {
            try? await Task.sleep(for: .seconds(10))
            if pairing == mac.pairing { closing.remove(id) }
        }
    }

    private func finish(_ sweep: Sweep, in column: Column) {
        guard self.sweep === sweep else { return }
        if sweep.isDone { Haptic.success.play() } else { Haptic.failure.play() }
        let open = sweep.kept + sweep.unsure
        UIAccessibility.post(notification: .announcement, argument: ([sweep.words] + open.map { "\($0.title) \(Sweep.reason($0) ?? "")" }).joined(separator: "；"))
        guard !sweep.isWatched else { return }
        if let first = open.first {
            toaster.show("\(sweep.words)：\(first.title) \(Sweep.reason(first) ?? "")", symbol: "exclamationmark.triangle", in: column)
        } else { self.sweep = nil }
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

    func rename(_ id: SessionID, to title: String, from column: Column, recipient: DraftRecipient? = nil) {
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        let mac = store.of(id), pairing = mac.pairing
        var owner = recipient ?? DraftRecipient(mac.card(id))
        owner.title = name
        names[id] = owner
        let pending = mac.rename(id, to: name, recipient: owner)
        Task {
            let result = await pending.outcome()
            guard pairing == mac.pairing else { return }
            if names[id] == owner { names[id] = nil }
            if case .rejected(let reason) = result { toaster.show(reason, symbol: "exclamationmark.triangle", in: column) }
            if result == .unknown { toaster.show("不确定名称有没有改好", symbol: "exclamationmark.triangle", in: column) }
        }
    }

    /// The Mac falls back to “agy” or “codex”. Everywhere in the app that is the
    /// full name of the assistant.
    func title(_ card: SessionCard) -> String {
        if let owner = names[card.id], owner.agent == card.agent, owner.key == card.key, let name = owner.title { return name }
        return RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title
    }
}

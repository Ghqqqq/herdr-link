import Foundation
import os
import UIKit

struct OutgoingItem: Codable, Equatable {
    var id: SessionID
    var nonce = UUID().uuidString
    var text: String
    var mode: SendMode
    var madeAt: Int64
    var attemptedAt: Int64?
    var deliveredAt: Int64?
    var delivery: Delivery = .queued
    // Launch owns the submission. This row can be reconciled but never sent.
    var isLaunch: Bool?
    // The notice made the only write. This row receives results and echoes.
    var isNoticeReply: Bool?
    var agent: AgentKind?
    var key: String?
    var echoID: String?
    var nonceEcho: Bool?
    var checkingOutcome: Bool?
    var duplicateRisk: Bool?
    var deliveryMessage: String?
    var deliveryCode: String?
    var restoredDraft: Bool?
    var launchConfirmed: Bool?
    var awaitingRecipient: Bool?
    var needsAdoption: Bool?
    var title: String?
    /// A returned answer can be edited, but cannot be retried as an ordinary message.
    var draftRequest: Prompt.ID?
    // A resolved recipient can be used for recovery, but a replay of a
    // previously attempted nonce must retain the exact original payload.
    var replayKey: String?
    /// How it goes on after a refusal, and what that refusal showed.
    var sure: Bool?
    var close: Bool?
    var mac: MacText?
    var refusal: Refusal?
    var isCommand: Bool?
    /// Held back until the turn that was on the screen has been stopped.
    var afterStop: Bool?
    /// Not before the running turn has ended. The Mac keeps it until then.
    var later: Bool?
    /// The Mac keeps it itself and has said so.
    var kept: Bool?
    /// The queue of the assistant was seen to move on with it.
    var hasBegun: Bool?
    /// It is wanted back. Nothing but the answer to that ends this, or the record that shows the message.
    var recall: Recall?
    var into: Landing?
    /// The command whose successor will be the recipient. No key until then.
    var afterClear: String?
    /// Sent before the text. Without a token one is still on its way to the Mac.
    var files: [Attachment]?

    var isUncertain: Bool { delivery == .unknown || nonceEcho == true || duplicateRisk == true }
    /// How far a message is that is read only after the running turn: the Mac keeps it, it lies in the queue
    /// of the assistant, or a later turn has taken it from there and its record is still to come.
    enum Wait { case held, queued, begun }
    var wait: Wait? {
        if later == true, attemptedAt != nil, active { return .held }
        guard delivery == .delivered, into == .queue else { return nil }
        return hasBegun == true ? .begun : .queued
    }
    var isHeld: Bool { wait == .held }
    var isQueued: Bool { wait == .queued }
    /// Stands at the end, also while it is still on the phone.
    var waits: Bool { wait != nil || later == true && active }
    /// Somebody can write the same words meanwhile. Only its own name says that this one was read.
    var needsName: Bool { wait != nil || recall != nil }

    var recipient: DraftRecipient {
        var owner = DraftRecipient(agent: agent, key: key, title: title)
        owner.afterClear = afterClear
        owner.request = draftRequest
        owner.awaitingFirstCard = awaitingRecipient
        if needsAdoption == true, draftRequest == nil { owner.mixed = true }
        if isUncertain { owner.isUncertain = true }
        return owner
    }

    static func unsent(_ text: String, in id: SessionID, for owner: DraftRecipient,
                       nonce: String = UUID().uuidString, at time: Int64) -> Self {
        // 3.5.0 ignores draftRequest. Its adoption guard still allows editing, never a direct retry.
        Self(id: id, nonce: nonce, text: text, mode: .submit, madeAt: time,
             delivery: owner.isUncertain == true ? .unknown : .failed("这条消息没有发出去"),
             agent: owner.agent, key: owner.key, awaitingRecipient: owner.awaitingFirstCard,
             needsAdoption: owner.request == nil ? owner.mixed : true, title: owner.title, draftRequest: owner.request, afterClear: owner.afterClear)
    }

    var message: PhoneMessage {
        PhoneMessage(type: "send", id: id, nonce: nonce, text: text, mode: mode, madeAt: madeAt,
                     key: replayKey ?? key, agent: agent, when: later == true ? "next" : nil, sure: sure, close: close, mac: mac, files: files?.compactMap(\.token))
    }

    var local: FeedItem {
        FeedItem(id: "local-" + nonce, kind: .user, at: madeAt, text: text, nonce: nonce, delivery: delivery,
                 mayDuplicate: delivery == .unknown || duplicateRisk == true, deliveryMessage: deliveryMessage,
                 deliveryCode: deliveryCode, refusal: refusal, isCommand: isCommand == true, afterStop: afterStop == true,
                 later: later == true && active, isHeld: isHeld && kept == true || isQueued,
                 canHurry: later == true && (active || isQueued), recall: recall, isFill: mode == .fill, into: into,
                 sentAt: deliveredAt ?? attemptedAt, nonceEcho: nonceEcho == true)
    }

    func matches(_ row: FeedItem) -> Bool {
        !row.isLocal && row.id == echoID && row.kind == .user && (nonceEcho != true || row.nonce == nonce)
    }

    func joined(to row: FeedItem) -> FeedItem {
        guard row.nonce == nonce, delivery != .delivered else { return row.withoutOutcome }
        var joined = row
        joined.recorded = true
        joined.delivery = delivery
        joined.deliveryCode = deliveryCode
        joined.deliveryMessage = deliveryMessage
        joined.refusal = refusal
        joined.mayDuplicate = delivery == .unknown || duplicateRisk == true
        joined.later = later == true && active
        joined.into = into
        return joined
    }

    /// Its files for another try. The Mac keeps its word for a file only when it
    /// refused the message before anything was written.
    var filesAgain: [Attachment]? {
        let isUnused = attemptedAt == nil || !isUncertain && ["draft", "unavailable", "prompt_pending", "changed", "busy"].contains(deliveryCode ?? "")
        return isUnused ? files : files?.map(\.withoutToken)
    }

    var active: Bool { isLaunch != true && isNoticeReply != true && (delivery == .queued || delivery == .sending) }

    // Even after the assistant reports a discard, its record takes precedence.
    var awaitsRecord: Bool {
        delivery == .delivered || deliveryCode == "restored" || deliveryCode == "dropped" || deliveredAt != nil && deliveryCode == Self.unsureRecall
    }
    /// The connection broke while it was being taken out of the queue.
    static let unsureRecall = "recall"

    var expiresAt: Int64? {
        // Its words and files may be here alone now, until the Mac has said so.
        if recall != nil { return nil }
        if isLaunch == true && launchConfirmed != true { return nil }
        if active { return madeAt + 12 * 60 * 60 * 1000 }
        if delivery == .delivered {
            // Older phone records predate the delivery timestamp.
            return (deliveredAt ?? attemptedAt ?? madeAt) + 24 * 60 * 60 * 1000
        }
        return nil
    }
}

// A launch is never replayed. Before the session exists there is no conversation
// in which to store the text, so journal the intent under its own nonce.
struct LaunchIntent: Codable {
    var kind: AgentKind
    var reopen: SessionID?
    var turnAt: Int64?
    var followReopen: Bool?
    var ref: SessionID?
    var path: String?
    var folderKey: String?
    var referenceAgent: AgentKind?
    var referenceKey: String?
    var text: String?
    var madeAt: Int64
    var session: SessionID?
    var created = false
    // Explicit pending/created differs from a legacy early delivered reply.
    var awaitingSubmission: Bool?
    var overdue: Bool?
    var needsAdoption: Bool?
    /// What the user saw when the order was given. Nil for a shell and for older records.
    var access: LaunchAccess?
    /// Name of the old conversation that it goes on with.
    var title: String?
    /// A folder where nobody was, by the word of the Mac for it, and what the text was meant for.
    var folder: String?
    var plan: TaskPlan?
    /// Which draft it was. Records from before go by the nonce.
    var draft: TaskDraft.ID?

    var warnAt: Int64? { overdue == true ? nil : madeAt + 24 * 60 * 60 * 1000 }
}

struct ReopenedFocus: Codable {
    let old: SessionID
    let id: SessionID
    let key: String?
}

struct LaunchIssue: Identifiable, Codable, Equatable {
    let id: String // nonce
    let kind: AgentKind
    let ref: SessionID?
    let text: String?
    let delivery: Delivery
    var access: LaunchAccess?
    var title: String?
    var plan: TaskPlan?
    var draft: TaskDraft.ID?
}

struct AnswerIntent: Codable {
    let id: SessionID
    let prompt: String
    let text: String?
    var recipient: DraftRecipient?
    var noticeReply: Bool?
    var madeAt: Int64?
}

struct DraftRecipient: Codable, Equatable {
    var agent: AgentKind?
    var key: String?
    var title: String?
    var mixed: Bool?
    /// A launch returned the first message before its session appeared in the inbox.
    var awaitingFirstCard: Bool?
    // An unconfirmed answer or message can return to a draft before its
    // session disappears. Keep the warning across composition and relaunch.
    var isUncertain: Bool?
    // The request that the text was begun for. Without it the text is a message.
    var request: Prompt.ID?
    var afterClear: String?

    init(agent: AgentKind?, key: String?, title: String? = nil) {
        self.agent = agent
        self.key = key
        self.title = title
    }

    init(_ card: SessionCard?) {
        self.init(agent: card?.agent, key: card?.key, title: card?.title)
    }
}

/// A command can disappear from the outbox on echo, before its new card arrives.
/// Either the receipt or the card can come first.
struct PendingClear: Codable, Equatable {
    let id: SessionID
    let nonce: String
    var from: DraftRecipient
    var successor: DraftRecipient?
    var deadline: Int64?
    var needsFreshCard: Bool?
}

/// Settled workers that the user took out of the list of one conversation. They
/// are not deleted anywhere. One that works again is an ordinary worker again.
struct ClearedCrew: Codable, Equatable {
    struct Mark: Codable, Equatable {
        var round: Int
        var endedAt: Int64?
        var isDone: Bool
        var state: Worker.State?

        var outcome: Worker.State { state ?? (isDone ? .done : .failed) }
    }

    /// Conversations that are remembered, the latest ones.
    static let most = 40
    var workers: [String: Mark] = [:]
    /// Everybody was hidden who had ended by then (time of the Mac), also the earlier ones that the Mac
    /// only counts. They move up into its list when later ones are removed there.
    var through: Int64?
    /// At work when everybody was hidden, or again since. Their end is news, whatever time it carries.
    var later: Set<String>?
    /// How many of those that the Mac counts are hidden ones. Without a number: as many as there are marks.
    var done: Int?
    var failed: Int?
    var at: Int64

    var hiddenDone: Int { done ?? marks(.done) }
    var hiddenFailures: Int { failed ?? marks(.failed) }
    var isEmpty: Bool { workers.isEmpty && through == nil }

    private func marks(_ outcome: Worker.State) -> Int { workers.values.filter { $0.outcome == outcome }.count }

    func hides(_ worker: Worker) -> Bool {
        guard worker.isSettled else { return false }
        if let mark = workers[worker.id] { return mark.round == worker.round && mark.endedAt == worker.endedAt && mark.outcome == worker.state }
        guard let through, later?.contains(worker.id) != true else { return false }
        return worker.settledAt <= through
    }

    /// Marks of workers that are gone or work again are not kept.
    mutating func reconcile(_ crew: CrewState) {
        // Until 3.6.3 only the listed ones were hidden. With nothing left to hide there was no key for the earlier ones.
        if through == nil, crew.isCut, !crew.settled.isEmpty, crew.settled.allSatisfy(hides) { hideAll(crew) }
        let present = Dictionary(crew.workers.map { ($0.id, $0) }) { first, _ in first }
        for (id, mark) in workers {
            if let worker = present[id], hides(worker) { continue }
            workers[id] = nil
            if present[id] != nil, through != nil { later = (later ?? []).union([id]) }
            // Out of the list, but still hidden by its time.
            else if let through, let end = mark.endedAt, end <= through { continue }
            if mark.outcome == .done { done = done.map { max(0, $0 - 1) } }
            if mark.outcome == .failed { failed = failed.map { max(0, $0 - 1) } }
        }
        later = later?.filter { present[$0] != nil }
        if later?.isEmpty == true { later = nil }
    }

    private mutating func hideAll(_ crew: CrewState) {
        guard let last = crew.settled.map(\.settledAt).max() else { return }
        through = max(through ?? last, last)
        let open = crew.workers.filter { !$0.isSettled }.map(\.id)
        later = open.isEmpty ? nil : Set(open)
    }

    /// `all`: everybody who has ended. Otherwise only `settled`.
    mutating func add(_ settled: [Worker], of crew: CrewState, all: Bool, counts: CrewCounts?, at now: Int64) {
        reconcile(crew)
        let fresh = settled.filter { $0.isSettled && !hides($0) }
        let before = (done: hiddenDone, failed: hiddenFailures)
        for worker in settled where worker.isSettled {
            workers[worker.id] = Mark(round: worker.round, endedAt: worker.endedAt, isDone: worker.state == .done, state: worker.state)
        }
        if all { hideAll(crew) }
        if all, crew.isCut, let counts { (done, failed) = (counts.done, counts.failed) }
        else {
            done = before.done + fresh.filter { $0.state == .done }.count
            failed = before.failed + fresh.filter { $0.state == .failed }.count
        }
        count(counts, in: crew)
        at = now
    }

    /// With the list of the open conversation the numbers are exact: what it doesn't show is hidden.
    mutating func count(_ counts: CrewCounts?, in crew: CrewState) {
        guard let counts, crew.running.count == counts.running, crew.waiting.count == counts.waiting else { return }
        let listed = (done: crew.workers.filter { $0.state == .done }.count, failed: crew.workers.filter { $0.state == .failed }.count)
        if crew.isCut {
            // Of the earlier ones it is only known that they are hidden when everybody was hidden up to a time.
            guard listed.done <= counts.done, listed.failed <= counts.failed, let through, let last = crew.settled.last,
                  last.settledAt <= through else { return }
        } else {
            guard listed.done == counts.done, listed.failed == counts.failed else { return }
        }
        let shown = crew.workers.filter { !hides($0) }
        done = counts.done - shown.filter { $0.state == .done }.count
        failed = counts.failed - shown.filter { $0.state == .failed }.count
    }
}

/// The newest message of this phone that the record of a session shows. The outbox has let go of
/// it, and a Mac that has started anew does not know whose message it was.
struct Landed: Codable, Equatable {
    static let most = 60
    var nonce: String
    /// Only when the Mac has named it itself. A row that was found by its words stays without a name.
    var row: String?
    var at: Int64?
    var into: Landing?
}

/// How far the queue of an assistant is. A turn ends and the next one takes the first message: the card at rest, the
/// record of that message and the working card tell of one and the same step, in any order and not always all of them.
struct QueueStep: Codable, Equatable {
    var owner: DraftRecipient?
    /// The last end before the turn that the queue stands behind.
    var end: String?
    /// Who goes with the next turn, once this one is over.
    var head: String?
    var hasRested = false
}

struct ReturnedDraft: Codable {
    let text: String
    var recipient: DraftRecipient?
}

struct PhoneRecord: Codable {
    var embeddedID: String?
    var address: String
    /// As the Mac calls itself, and as the user calls it.
    var host: String?
    var name: String?
    /// Under which name WebKit keeps what its pages store. Nil: in the common place, as before there were several Macs.
    var web: UUID?
    var focus: SessionID?
    var reopenedFocus: ReopenedFocus?
    var drafts: [SessionID: String] = [:]
    var outbox: [OutgoingItem] = []
    var read: [SessionID: String] = [:]
    var launches: [String: LaunchIntent]?
    var answers: [String: AnswerIntent]?
    // Optional for older records. A forgotten pairing cannot inherit a delivered ticket.
    var noticeOwner: UUID?
    var noticeReceipts: [String: NoticeReceipt]?
    var answered: [SessionID: Set<String>]?
    var launchIssues: [LaunchIssue]?
    var textEchoes: [SessionID: [String: Int64]]?
    var recipients: [SessionID: DraftRecipient]?
    var returned: [SessionID: [ReturnedDraft]]?
    var taskDraft: String?
    var taskPlan: TaskPlan?
    /// Names the text in the panel, see `TaskDraft`.
    var taskID: TaskDraft.ID?
    var otherTasks: [TaskDraft]?
    /// By the key of the conversation, so that a new one in the same terminal starts with everybody.
    var cleared: [String: ClearedCrew]?
    /// Files of the drafts, and by nonce those of messages that have left.
    var attached: [SessionID: [Attachment]]?
    var sent: [String: SentFiles]?
    var sentRecipients: [String: DraftRecipient]?
    var pendingClears: [PendingClear]?
    var landed: [SessionID: Landed]?
    var queues: [SessionID: QueueStep]?
    /// Unlike ready feeds, these keys need not have a read mark.
    var unmarkedKeys: Set<String>?

    func hasFiles(_ id: SessionID) -> Bool { attached?[id]?.isEmpty == false }

    /// The outbox still owns its copies for a retry. Once recorded, pictures and
    /// documents share one budget, newest messages first. Each copy has its own age.
    mutating func trimSentFiles(at now: Int64) -> (removed: [Attachment], next: Int64?) {
        let waiting = Set(outbox.map(\.nonce))
        var room = FileRules.together, removed: [Attachment] = []
        var next: Int64?
        let newest = (sent ?? [:]).sorted { ($0.value.files.first?.at ?? 0) > ($1.value.files.first?.at ?? 0) }
        for (nonce, message) in newest where !waiting.contains(nonce) {
            var kept = message.files.filter { $0.at > now - FileRules.days }
            room -= kept.reduce(0) { $0 + $1.size }
            if room < 0 { kept.removeAll() }
            if kept.count != message.files.count {
                removed += message.files.filter { !kept.contains($0) }
                if kept.isEmpty { sent?[nonce] = nil }
                else { sent?[nonce]?.files = kept }
            }
            if let oldest = kept.map(\.at).min() { next = min(next ?? .max, oldest + FileRules.days) }
        }
        sentRecipients = sentRecipients?.filter { sent?[$0.key] != nil }
        return (removed, next)
    }

    func draftOwner(_ card: SessionCard?) -> DraftRecipient {
        var owner = DraftRecipient(card)
        owner.afterClear = pendingClears?.last { $0.id == card?.id && $0.from.agent == card?.agent }?.nonce
        return owner
    }

    /// Release only the messages up to and including the next command. A
    /// refusal also stops every command that depended on this one.
    @discardableResult mutating func finishClear(_ nonce: String, failure: String? = nil, code: String? = nil) -> [OutgoingItem] {
        guard var pending = pendingClears, let index = pending.firstIndex(where: { $0.nonce == nonce }) else { return [] }
        let clear = pending[index]
        let id = clear.id
        let target = failure == nil ? clear.successor ?? clear.from : clear.from
        let chain = Set(pending[index...].filter { $0.id == id }.map(\.nonce))
        let finished: Set<String> = failure == nil ? [nonce] : chain
        pending.removeAll { finished.contains($0.nonce) }
        for i in pending.indices where chain.contains(pending[i].nonce) { pending[i].from = target }
        pendingClears = pending.isEmpty ? nil : pending
        var stopped = [OutgoingItem]()
        for i in outbox.indices {
            guard let parent = outbox[i].afterClear, finished.contains(parent) else { continue }
            outbox[i].afterClear = nil
            outbox[i].key = target.key
            outbox[i].title = target.title
            if let failure, outbox[i].active {
                outbox[i].delivery = .failed(failure)
                outbox[i].deliveryCode = code
                outbox[i].afterStop = nil
                stopped.append(outbox[i])
            }
        }
        func resolved(_ value: DraftRecipient?) -> DraftRecipient? {
            guard var owner = value, let parent = owner.afterClear, chain.contains(parent) else { return value }
            if finished.contains(parent) { owner.afterClear = nil }
            if failure == nil, owner.mixed != true {
                owner.key = target.key
                owner.title = target.title
            }
            return owner
        }
        if let owner = recipients?[id] { recipients?[id] = resolved(owner) }
        for (i, draft) in (returned?[id] ?? []).enumerated() { returned?[id]?[i].recipient = resolved(draft.recipient) }
        return stopped
    }

    // After a gap, the first card we see can already be a replacement.
    mutating func lostLaunchRecipients() {
        for nonce in (launches ?? [:]).keys where launches?[nonce]?.text != nil {
            launches?[nonce]?.needsAdoption = true
        }
        for index in outbox.indices where outbox[index].isLaunch == true && outbox[index].key == nil {
            outbox[index].awaitingRecipient = nil
            outbox[index].needsAdoption = true
        }
        for id in (recipients ?? [:]).keys where recipients?[id]?.awaitingFirstCard == true {
            recipients?[id]?.awaitingFirstCard = nil
            recipients?[id]?.mixed = true
        }
        for (id, drafts) in returned ?? [:] {
            for index in drafts.indices where drafts[index].recipient?.awaitingFirstCard == true {
                returned?[id]?[index].recipient?.awaitingFirstCard = nil
                returned?[id]?[index].recipient?.mixed = true
            }
        }
    }

    mutating func attach(_ files: [Attachment], to id: SessionID, for recipient: DraftRecipient? = nil) {
        guard !files.isEmpty else { return }
        let owner = mergedRecipient(recipient, in: id)
        attached = (attached ?? [:]).merging([id: files]) { $0 + $1 }
        setDraft(drafts[id] ?? "", in: id, for: owner)
    }

    /// Apply only a bridge-confirmed provisional → permanent binding. Update
    /// deferred returns too, so unmarking text cannot bring the old key back.
    mutating func resolveRecipients(_ cards: [SessionCard], preparing: Set<String>) -> Bool {
        var changed = false
        // Creation can precede the first card of the new session.
        for card in cards where recipients?[card.id]?.awaitingFirstCard == true {
            guard card.canReceiveDraft, recipients?[card.id]?.agent == card.agent else { continue }
            recipients?[card.id]?.key = card.key
            recipients?[card.id]?.awaitingFirstCard = nil
            changed = true
        }
        for index in outbox.indices where outbox[index].awaitingRecipient == true {
            let item = outbox[index]
            guard let card = cards.first(where: { $0.id == item.id && $0.agent == item.agent && $0.canReceiveDraft }) else { continue }
            outbox[index].key = card.key
            outbox[index].awaitingRecipient = nil
            changed = true
        }
        var bindings: [SessionID: SessionCard] = [:]
        for card in cards where card.was != nil && card.canReceiveDraft { bindings[card.id] = card }
        guard !bindings.isEmpty else { return changed }
        for (nonce, owner) in sentRecipients ?? [:] {
            guard let id = sent?[nonce]?.id, let card = bindings[id], card.replaces(owner.key, for: owner.agent) else { continue }
            sentRecipients?[nonce]?.key = card.key
            changed = true
        }
        for (id, card) in bindings {
            if let owner = recipients?[id], owner.mixed != true, card.replaces(owner.key, for: owner.agent) {
                recipients?[id]?.key = card.key
                changed = true
            }
            for (index, value) in (returned?[id] ?? []).enumerated() {
                guard let owner = value.recipient, owner.mixed != true, card.replaces(owner.key, for: owner.agent) else { continue }
                returned?[id]?[index].recipient?.key = card.key
                changed = true
            }
        }
        for (nonce, answer) in answers ?? [:] {
            guard answer.noticeReply == nil, let card = bindings[answer.id], let owner = answer.recipient,
                  card.replaces(owner.key, for: owner.agent) else { continue }
            answers?[nonce]?.recipient?.key = card.key
            changed = true
        }
        for index in outbox.indices {
            let item = outbox[index]
            guard let card = bindings[item.id], card.replaces(item.key, for: item.agent) else { continue }
            if item.attemptedAt != nil, !preparing.contains(item.nonce), item.replayKey == nil {
                outbox[index].replayKey = item.key
            }
            outbox[index].key = card.key
            changed = true
        }
        return changed
    }

    mutating func setDraft(_ text: String, in id: SessionID, for recipient: DraftRecipient?) {
        drafts[id] = text.isEmpty ? nil : text
        if recipients == nil, recipient != nil { recipients = [:] }
        let isEmpty = text.isEmpty && !hasFiles(id)
        recipients?[id] = isEmpty ? nil : recipient
    }

    /// Automatic returns never join the editor, even when the two texts are identical.
    /// A marked range or a file still being read can occupy a visually empty editor.
    mutating func keepUnsent(_ item: OutgoingItem, busy: Bool) -> OutgoingItem? {
        let id = item.id, owner = item.recipient
        guard !item.text.isEmpty || item.files?.isEmpty == false else { return nil }
        if !busy, drafts[id, default: ""].isEmpty, !hasFiles(id), returned?[id]?.isEmpty != false,
           recipients?[id] == nil || recipients?[id] == owner {
            setDraft(item.text, in: id, for: owner)
            if let files = item.files { attach(files, to: id, for: owner) }
            return nil
        }
        // A late launch correction can follow the exact record of the first message.
        guard item.nonceEcho != true else { return nil }
        outbox.append(item)
        if let files = item.files {
            if sent == nil { sent = [:] }
            sent?[item.nonce] = SentFiles(id: id, files: files)
        }
        return item
    }

    /// Only explicit edits, including a withdrawal, may combine with an existing draft.
    mutating func returnText(_ text: String, in id: SessionID, for recipient: DraftRecipient?, composing: Bool) {
        guard !text.isEmpty else { return }
        if composing {
            if returned == nil { returned = [:] }
            returned?[id, default: []].append(ReturnedDraft(text: text, recipient: recipient))
            return
        }
        let existing = drafts[id] ?? ""
        let combined = existing.isEmpty || existing == text ? text : text + "\n" + existing
        setDraft(combined, in: id, for: mergedRecipient(recipient, in: id))
    }

    private func mergedRecipient(_ recipient: DraftRecipient?, in id: SessionID) -> DraftRecipient? {
        guard let previous = recipients?[id] else { return recipient }
        guard var owner = recipient else { return previous }
        if previous.isUncertain == true { owner.isUncertain = true }
        if owner.request == nil { owner.request = previous.request }
        if previous.agent != owner.agent || previous.key != owner.key || previous.mixed == true || previous.afterClear != owner.afterClear {
            owner.mixed = true
        }
        return owner
    }

    mutating func moveReopened(from old: SessionID, to id: SessionID, oldKey: String,
                               key: String, busy: Bool, at time: Int64) -> [OutgoingItem] {
        var moved: [OutgoingItem] = []
        func matches(_ owner: DraftRecipient?) -> Bool {
            owner?.agent == .claude && owner?.key == oldKey && owner?.mixed != true
        }
        if var owner = recipients?[old], matches(owner) {
            owner.key = key
            if old == id {
                recipients?[id] = owner
            } else {
                let text = drafts.removeValue(forKey: old) ?? ""
                var item = OutgoingItem.unsent(text, in: id, for: owner, at: time)
                item.files = attached?.removeValue(forKey: old)
                recipients?[old] = nil
                if let row = keepUnsent(item, busy: busy) { moved.append(row) }
            }
        }
        if let deferred = returned?[old] {
            returned?[old]?.removeAll { matches($0.recipient) }
            for draft in deferred where matches(draft.recipient) {
                guard var owner = draft.recipient else { continue }
                owner.key = key
                if old == id {
                    returned?[id, default: []].append(ReturnedDraft(text: draft.text, recipient: owner))
                } else {
                    let item = OutgoingItem.unsent(draft.text, in: id, for: owner, at: time)
                    if let row = keepUnsent(item, busy: busy) { moved.append(row) }
                }
            }
        }
        for i in outbox.indices where outbox[i].id == old && matches(outbox[i].recipient)
            && outbox[i].isLaunch != true && !outbox[i].isUncertain {
            if outbox[i].attemptedAt != nil {
                guard case .failed = outbox[i].delivery else { continue }
            }
            outbox[i].id = id
            outbox[i].key = key
            outbox[i].replayKey = nil
            let nonce = outbox[i].nonce
            if sent?[nonce]?.id == old {
                sent?[nonce]?.id = id
                sentRecipients?[nonce]?.key = key
            }
            moved.append(outbox[i])
        }
        return moved
    }

    mutating func finishComposition(in id: SessionID) {
        for value in (returned?.removeValue(forKey: id) ?? []).reversed() {
            returnText(value.text, in: id, for: value.recipient, composing: false)
        }
        if drafts[id] == nil, !hasFiles(id) { recipients?[id] = nil }
    }
}

struct SavedFeed: Codable {
    var gen: String
    var cursor: String?
    /// Older phones kept a cursor even when they dropped part of its window.
    var checkedCursor: Bool? = true
    var items: [FeedItem]
    var hasMore: Bool
    var turn: Turn
    var crew: CrewState?
    var recipient: DraftRecipient?
    /// Absent in feeds saved by phones that dropped the picture sizes.
    var hasPictureData: Bool? = true
}

struct InboxCache: Codable {
    static let maxBytes = 20_000_000
    static let maxSessions = 12
    static let maxItems = 80

    var address: String
    var sessions: [SessionCard] = []
    var usage: [Usage] = []
    var inboxAt: Date?
    /// The newest old conversations.
    var history: [PastChat]?
    var abilities: Set<String>?
    var macBuild: MacBuild?
    var look: MacLook?
    var feeds: [SessionID: SavedFeed] = [:]
    var commands: [SessionID: CommandList]?
    /// This Mac takes files. Known before it has answered again.
    var takesFiles: Bool?

    var recent: [SessionID] {
        sessions.sorted { ($0.lastAt ?? $0.stateAt) > ($1.lastAt ?? $1.stateAt) }
            .prefix(Self.maxSessions).map(\.id)
    }

    mutating func trim() {
        let keep = Set(recent)
        feeds = feeds.filter { keep.contains($0.key) }
        for card in sessions where feeds[card.id] != nil {
            if let owner = feeds[card.id]?.recipient, !card.owns(owner) { feeds[card.id] = nil }
            else {
                // Older feeds took their identity from the card saved alongside them.
                feeds[card.id]?.recipient = DraftRecipient(card)
            }
        }
        commands = commands?.filter { keep.contains($0.key) }
        for id in feeds.keys where (feeds[id]?.items.count ?? 0) > Self.maxItems {
            let items = Array((feeds[id]?.items ?? []).suffix(Self.maxItems))
            feeds[id]?.items = items
            feeds[id]?.hasMore = true
            feeds[id]?.cursor = nil
        }
    }

    func encoded() throws -> Data {
        var encoder = InboxEncoder()
        return try encoder.encode(self)
    }
}

/// Keep the same JSON object on disk. Only the arrays of recorded items are
/// expensive, and the cursor, crew and inbox can all change without them.
struct InboxEncoder {
    private struct Header: Encodable {
        let address: String
        let sessions: [SessionCard]
        let usage: [Usage]
        let inboxAt: Date?
        let history: [PastChat]?
        let abilities: Set<String>?
        let macBuild: MacBuild?
        let look: MacLook?
        let commands: [SessionID: CommandList]?
        let takesFiles: Bool?
    }

    private struct Feed: Encodable {
        let gen: String
        var cursor: String?
        let checkedCursor: Bool?
        var hasMore: Bool
        let turn: Turn
        let crew: CrewState?
        let recipient: DraftRecipient?
        let hasPictureData: Bool?
    }

    private typealias Tail = (items: [FeedItem], rows: [Data])
    private var tails: [SessionID: Tail] = [:]
    private(set) var encodedTails = 0

    mutating func encode(_ snapshot: InboxCache) throws -> Data {
        var cache = snapshot
        cache.trim()
        let json = JSONEncoder()
        var data = try json.encode(Header(address: cache.address, sessions: cache.sessions, usage: cache.usage,
                                          inboxAt: cache.inboxAt, history: cache.history, abilities: cache.abilities,
                                          macBuild: cache.macBuild, look: cache.look, commands: cache.commands, takesFiles: cache.takesFiles))
        data.removeLast()
        data.append(contentsOf: #","feeds":{"#.utf8)
        var first = true
        var kept: [SessionID: Tail] = [:]
        // Spend the remaining bytes on the newest sessions first.
        for id in cache.recent {
            guard let feed = cache.feeds[id] else { continue }
            var header = Feed(gen: feed.gen, cursor: feed.cursor, checkedCursor: feed.checkedCursor, hasMore: feed.hasMore, turn: feed.turn,
                              crew: feed.crew, recipient: feed.recipient, hasPictureData: feed.hasPictureData)
            let key = try json.encode(id)
            var fields = try json.encode(header)
            let items = #","items":["#.utf8
            // Colon, optional comma, the removed brace and four closing brackets.
            let room = InboxCache.maxBytes - data.count - key.count - fields.count - items.count - (first ? 4 : 5)
            let rows: [Data]
            if let tail = tails[id], tail.items == feed.items { rows = tail.rows }
            else {
                rows = try feed.items.map { try json.encode($0) }
                encodedTails += 1
            }
            kept[id] = (feed.items, rows)
            var size = 0, start = rows.endIndex
            for index in rows.indices.reversed() {
                let next = size + rows[index].count + (start == rows.endIndex ? 0 : 1)
                guard next <= room else { break }
                size = next
                start = index
            }
            if room < 0 || !rows.isEmpty && size == 0 { break }
            if start > 0 {
                header.hasMore = true
                header.cursor = nil
                fields = try json.encode(header)
            }
            if !first { data.append(contentsOf: ",".utf8) }
            first = false
            data.append(key)
            data.append(contentsOf: ":".utf8)
            fields.removeLast()
            data.append(fields)
            data.append(contentsOf: items)
            for index in start..<rows.endIndex {
                if index != start { data.append(contentsOf: ",".utf8) }
                data.append(rows[index])
            }
            data.append(contentsOf: "]}".utf8)
            if start > 0 { break }
        }
        tails = kept
        data.append(contentsOf: "}}".utf8)
        guard data.count <= InboxCache.maxBytes else { throw LinkIssue.storage }
        return data
    }
}

@MainActor protocol CoreDisk: AnyObject {
    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void)
    /// Preparation can overlap the inbox read. Only the final callback publishes the trimmed cache.
    func load(prepare: @escaping @MainActor (PhoneRecord) -> Void, _ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void)
    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void)
    func withdraw(_ record: PhoneRecord) -> Bool
    func cache(_ snapshot: InboxCache)
    func finishJournal()
    func flush()
    /// Only for a user who forgets the Mac.
    func erase() throws
    /// Something was saved here, readable or not. When nobody can tell, it counts as there.
    var hasRecord: Bool { get }
    /// Where the chosen files lie. Goes with everything else in `erase`.
    var files: URL { get }
    func cleanFiles(keeping names: Set<String>)
    func reserveFile(_ name: String) -> Bool
}

extension CoreDisk {
    func load(prepare: @escaping @MainActor (PhoneRecord) -> Void, _ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        load { saved, cache in
            var cache = cache
            cache?.trim()
            receive(saved, cache)
        }
    }

    func finishJournal() { flush() }
    var hasRecord: Bool { false }
    var files: URL { URL.temporaryDirectory.appending(path: "files", directoryHint: .isDirectory) }
    func cleanFiles(keeping names: Set<String>) {}
    func reserveFile(_ name: String) -> Bool { true }
}

/// Only the handoff is locked. Encoding and writing run together on the history queue.
private final class CacheWriter: @unchecked Sendable {
    private let handoff = OSAllocatedUnfairLock(initialState: (running: false, next: InboxCache?.none))
    private var encoder = InboxEncoder()

    func submit(_ snapshot: InboxCache, on queue: DispatchQueue, write: @escaping (Data) throws -> Void) {
        let start = handoff.withLock { state in
            state.next = snapshot
            guard !state.running else { return false }
            state.running = true
            return true
        }
        guard start else { return }
        queue.async { [self] in
            while let value = take() { try? write(encoder.encode(value)) }
        }
    }

    private func take() -> InboxCache? {
        handoff.withLock { state in
            guard let value = state.next else { state.running = false; return nil }
            state.next = nil
            return value
        }
    }
}

@MainActor final class ProtectedDisk: CoreDisk {
    private let directory: URL
    var files: URL { directory.appending(path: "files", directoryHint: .isDirectory) }
    private let journal = DispatchQueue(label: "HerdrLink.outbox", qos: .userInitiated)
    private let history = DispatchQueue(label: "HerdrLink.cache", qos: .utility)
    private var writer = CacheWriter()
    private let writingCache: ((Data) -> Void)?
    private let listingFiles: (URL) -> [String]
    private let sweep = OSAllocatedUnfairLock(initialState: (known: Set<String>?.none, removing: String?.none))
    private var foundRecord: Bool?

    init(directory: URL = URL.applicationSupportDirectory.appending(path: "HerdrLink2", directoryHint: .isDirectory),
         writingCache: ((Data) -> Void)? = nil,
         listingFiles: @escaping (URL) -> [String] = { (try? FileManager.default.contentsOfDirectory(atPath: $0.path)) ?? [] }) {
        self.directory = directory
        self.writingCache = writingCache
        self.listingFiles = listingFiles
    }

    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        load(prepare: { _ in }, receive)
    }

    func load(prepare: @escaping @MainActor (PhoneRecord) -> Void, _ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        journal.async { [weak self, directory, history] in
            let decoder = JSONDecoder()
            let phone = directory.appending(path: "phone")
            let record = try? decoder.decode(PhoneRecord.self, from: Data(contentsOf: phone))
            let found = record != nil || Self.mayExist(phone)
            if let record, record.embeddedID != nil {
                DispatchQueue.main.async { prepare(record) }
            }
            // A demo can end before the last real snapshot has finished.
            history.sync {}
            let cacheURL = directory.appending(path: "inbox")
            var snapshot: InboxCache?
            if let address = record?.address,
               let bytes = try? cacheURL.resourceValues(forKeys: [.fileSizeKey]).fileSize,
               bytes <= InboxCache.maxBytes,
               var cache = try? decoder.decode(InboxCache.self, from: Data(contentsOf: cacheURL)),
               cache.address == address {
                cache.trim()
                snapshot = cache
            }
            DispatchQueue.main.async { [weak self, snapshot] in
                self?.foundRecord = found
                receive(record, snapshot)
                self?.foundRecord = nil
            }
        }
    }

    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void) {
        journal.async { [directory] in
            do {
                try Self.write(JSONEncoder().encode(record), to: "phone", in: directory)
                DispatchQueue.main.async { completion(true) }
            } catch {
                DispatchQueue.main.async { completion(false) }
            }
        }
    }

    func cache(_ snapshot: InboxCache) {
        writer.submit(snapshot, on: history) { [directory, writingCache] bytes in
            writingCache?(bytes)
            try Self.write(bytes, to: "inbox", in: directory)
        }
    }

    // File names are unique. Reserve a new one before creating its folder,
    // even if a directory listing is already on its way.
    func reserveFile(_ name: String) -> Bool {
        sweep.withLock { state in
            guard state.removing != name else { return false }
            state.known?.insert(name)
            return true
        }
    }

    func cleanFiles(keeping names: Set<String>) {
        sweep.withLock { $0.known = names }
        history.async { [files, sweep, listingFiles] in
            for name in listingFiles(files) {
                let remove = sweep.withLock { state in
                    guard state.known?.contains(name) == false else { return false }
                    state.removing = name
                    return true
                }
                if remove { try? FileManager.default.removeItem(at: files.appending(path: name)) }
            }
            sweep.withLock { $0 = (nil, nil) }
        }
    }

    // cancelQueued is synchronous. Serialize this one commit behind all prior
    // saves so an older snapshot cannot resurrect an acknowledged withdrawal.
    func withdraw(_ record: PhoneRecord) -> Bool {
        journal.sync { [directory] in
            do {
                try Self.write(JSONEncoder().encode(record), to: "phone", in: directory)
                return true
            } catch { return false }
        }
    }

    nonisolated private static func write(_ bytes: Data, to name: String, in root: URL) throws {
        let protection = FileProtectionType.completeUntilFirstUserAuthentication
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                attributes: [.protectionKey: protection])
        var flags = URLResourceValues()
        flags.isExcludedFromBackup = true
        var folder = root
        try folder.setResourceValues(flags)
        var url = root.appending(path: name)
        try bytes.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        try FileManager.default.setAttributes([.protectionKey: protection], ofItemAtPath: url.path)
        try url.setResourceValues(flags)
    }

    func finishJournal() {
        var task = UIBackgroundTaskIdentifier.invalid
        @MainActor func done() {
            guard task != .invalid else { return }
            UIApplication.shared.endBackgroundTask(task)
            task = .invalid
        }
        task = UIApplication.shared.beginBackgroundTask { MainActor.assumeIsolated { done() } }
        journal.async { DispatchQueue.main.async { done() } }
    }

    func flush() {
        journal.sync {}
        history.sync {}
    }

    func erase() throws {
        flush()
        writer = CacheWriter()
        if FileManager.default.fileExists(atPath: directory.path) {
            try FileManager.default.removeItem(at: directory)
        }
    }

    var hasRecord: Bool { foundRecord ?? Self.mayExist(directory.appending(path: "phone")) }

    /// False only when the system says that there is nothing. A question that failed is no answer.
    nonisolated static func mayExist(_ url: URL) -> Bool {
        var info = stat()
        return lstat(url.path, &info) == 0 || errno != ENOENT && errno != ENOTDIR
    }
}

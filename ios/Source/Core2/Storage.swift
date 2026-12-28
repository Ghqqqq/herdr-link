import Foundation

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
    var title: String?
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
    /// Sent before the text. Without a token one is still on its way to the Mac.
    var files: [Attachment]?

    var isUncertain: Bool { delivery == .unknown || nonceEcho == true || duplicateRisk == true }

    var recipient: DraftRecipient {
        var owner = DraftRecipient(agent: agent, key: key, title: title)
        if isUncertain { owner.isUncertain = true }
        return owner
    }

    var message: PhoneMessage {
        PhoneMessage(type: "send", id: id, nonce: nonce, text: text, mode: mode, madeAt: madeAt,
                     key: replayKey ?? key, agent: agent, sure: sure, close: close, mac: mac, files: files?.compactMap(\.token))
    }

    var local: FeedItem {
        FeedItem(id: "local-" + nonce, kind: .user, at: madeAt, text: text, nonce: nonce, delivery: delivery,
                 mayDuplicate: delivery == .unknown || duplicateRisk == true, deliveryMessage: deliveryMessage,
                 deliveryCode: deliveryCode, refusal: refusal, isCommand: isCommand == true, afterStop: afterStop == true,
                 sentAt: deliveredAt ?? attemptedAt)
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
        return joined
    }

    /// Its files for another try. The Mac keeps its word for a file only when it
    /// refused the message before anything was written.
    var filesAgain: [Attachment]? {
        let isUnused = attemptedAt == nil || !isUncertain && ["draft", "unavailable", "prompt_pending", "changed", "busy"].contains(deliveryCode ?? "")
        return isUnused ? files : files?.map(\.withoutToken)
    }

    var active: Bool { isLaunch != true && (delivery == .queued || delivery == .sending) }

    var expiresAt: Int64? {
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
    var ref: SessionID?
    var path: String?
    var referenceAgent: AgentKind?
    var referenceKey: String?
    var text: String?
    var madeAt: Int64
    var session: SessionID?
    var created = false
    // Explicit pending/created differs from a legacy early delivered reply.
    var awaitingSubmission: Bool?
    var overdue: Bool?
    /// What the user saw when the order was given. Nil for a shell and for older records.
    var access: LaunchAccess?
    /// Name of the old conversation that it goes on with.
    var title: String?

    var warnAt: Int64? { overdue == true ? nil : madeAt + 24 * 60 * 60 * 1000 }
}

struct LaunchIssue: Identifiable, Codable, Equatable {
    let id: String // nonce
    let kind: AgentKind
    let ref: SessionID?
    let text: String?
    let delivery: Delivery
    var access: LaunchAccess?
    var title: String?
}

struct AnswerIntent: Codable {
    let id: SessionID
    let prompt: String
    let text: String?
    var recipient: DraftRecipient?
}

struct DraftRecipient: Codable, Equatable {
    var agent: AgentKind?
    var key: String?
    var title: String?
    var mixed: Bool?
    // An unconfirmed answer or message can return to a draft before its
    // session disappears. Keep the warning across composition and relaunch.
    var isUncertain: Bool?
    // The request that the text was begun for. Without it the text is a message.
    var request: Prompt.ID?

    init(agent: AgentKind?, key: String?, title: String? = nil) {
        self.agent = agent
        self.key = key
        self.title = title
    }

    init(_ card: SessionCard?) {
        self.init(agent: card?.agent, key: card?.key, title: card?.title)
    }
}

/// Settled workers that the user took out of the list of one conversation. They
/// are not deleted anywhere. One that works again is an ordinary worker again.
struct ClearedCrew: Codable, Equatable {
    struct Mark: Codable, Equatable {
        var round: Int
        var endedAt: Int64?
        var isDone: Bool
    }

    /// Conversations that are remembered, the latest ones.
    static let most = 40
    var workers: [String: Mark] = [:]
    var at: Int64

    func hides(_ worker: Worker) -> Bool {
        guard worker.isSettled, let mark = workers[worker.id] else { return false }
        return mark.round == worker.round && mark.endedAt == worker.endedAt
    }

    /// Marks of workers that are gone or work again are not kept.
    mutating func add(_ settled: [Worker], of crew: CrewState, at now: Int64) {
        workers = workers.filter { id, _ in crew.workers.contains { $0.id == id && hides($0) } }
        for worker in settled where worker.isSettled { workers[worker.id] = Mark(round: worker.round, endedAt: worker.endedAt, isDone: worker.state == .done) }
        at = now
    }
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
    var drafts: [SessionID: String] = [:]
    var outbox: [OutgoingItem] = []
    var read: [SessionID: String] = [:]
    var launches: [String: LaunchIntent]?
    var answers: [String: AnswerIntent]?
    var answered: [SessionID: Set<String>]?
    var launchIssues: [LaunchIssue]?
    var textEchoes: [SessionID: [String: Int64]]?
    var recipients: [SessionID: DraftRecipient]?
    var returned: [SessionID: [ReturnedDraft]]?
    var taskDraft: String?
    /// By the key of the conversation, so that a new one in the same terminal starts with everybody.
    var cleared: [String: ClearedCrew]?
    /// Files of the drafts, and by nonce those of messages that have left.
    var attached: [SessionID: [Attachment]]?
    var sent: [String: SentFiles]?

    func hasFiles(_ id: SessionID) -> Bool { attached?[id]?.isEmpty == false }

    mutating func attach(_ files: [Attachment], to id: SessionID) {
        guard !files.isEmpty else { return }
        attached = (attached ?? [:]).merging([id: files]) { $0 + $1 }
    }

    /// Apply only a bridge-confirmed provisional → permanent binding. Update
    /// deferred returns too, so unmarking text cannot bring the old key back.
    mutating func resolveRecipients(_ cards: [SessionCard], preparing: Set<String>) -> Bool {
        var bindings: [SessionID: SessionCard] = [:]
        for card in cards where card.was != nil && card.canReceiveDraft { bindings[card.id] = card }
        guard !bindings.isEmpty else { return false }
        var changed = false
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
            guard let card = bindings[answer.id], let owner = answer.recipient,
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

    mutating func returnText(_ text: String, in id: SessionID, for recipient: DraftRecipient?, composing: Bool) {
        guard !text.isEmpty else { return }
        if composing {
            if returned == nil { returned = [:] }
            returned?[id, default: []].append(ReturnedDraft(text: text, recipient: recipient))
            return
        }
        let existing = drafts[id] ?? ""
        var owner = recipient ?? recipients?[id]
        if !existing.isEmpty, recipients?[id]?.isUncertain == true { owner?.isUncertain = true }
        if owner?.request == nil, !existing.isEmpty { owner?.request = recipients?[id]?.request }
        if let previous = recipients?[id], let next = owner, !existing.isEmpty,
           previous.agent != next.agent || previous.key != next.key || previous.mixed == true {
            // Mixed text requires a fresh explicit choice, whichever pane is current.
            owner?.mixed = true
        }
        let combined = existing.isEmpty || existing == text ? text : text + "\n" + existing
        setDraft(combined, in: id, for: owner)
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
    var cursor: String
    var items: [FeedItem]
    var hasMore: Bool
    var turn: Turn
    var crew: CrewState?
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
        commands = commands?.filter { keep.contains($0.key) }
        for id in feeds.keys where (feeds[id]?.items.count ?? 0) > Self.maxItems {
            let items = Array((feeds[id]?.items ?? []).suffix(Self.maxItems))
            feeds[id]?.items = items
            feeds[id]?.hasMore = true
        }
    }

    // The limit is measured on actual encoded bytes. Drop the least recent
    // history first, keeping the whole inbox and the newest cursor intact.
    func encoded() throws -> Data {
        var copy = self
        copy.trim()
        let encoder = JSONEncoder()
        let initial = try encoder.encode(copy)
        guard initial.count > Self.maxBytes else { return initial }
        var excess = initial.count - Self.maxBytes
        for id in copy.recent.reversed() where excess > 0 {
            guard var feed = copy.feeds[id] else { continue }
            while excess > 0, !feed.items.isEmpty {
                excess -= try encoder.encode(feed.items.removeFirst()).count
                feed.hasMore = true
            }
            copy.feeds[id] = feed.items.isEmpty ? nil : feed
        }
        let data = try encoder.encode(copy)
        guard data.count <= Self.maxBytes else { throw LinkIssue.storage }
        return data
    }
}

@MainActor protocol CoreDisk: AnyObject {
    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void)
    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void)
    func withdraw(_ record: PhoneRecord) -> Bool
    func cache(_ snapshot: InboxCache)
    func flush()
    /// Only for a user who forgets the Mac.
    func erase() throws
    /// Something was saved here, readable or not. When nobody can tell, it counts as there.
    var hasRecord: Bool { get }
    /// Where the chosen files lie. Goes with everything else in `erase`.
    var files: URL { get }
}

extension CoreDisk {
    var hasRecord: Bool { false }
    var files: URL { URL.temporaryDirectory.appending(path: "files", directoryHint: .isDirectory) }
}

@MainActor final class ProtectedDisk: CoreDisk {
    private let directory: URL
    var files: URL { directory.appending(path: "files", directoryHint: .isDirectory) }
    private let journal = DispatchQueue(label: "HerdrLink.outbox", qos: .userInitiated)
    private let history = DispatchQueue(label: "HerdrLink.cache", qos: .utility)

    init(directory: URL = URL.applicationSupportDirectory.appending(path: "HerdrLink2", directoryHint: .isDirectory)) {
        self.directory = directory
    }

    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        journal.async { [directory] in
            let decoder = JSONDecoder()
            let record = try? decoder.decode(PhoneRecord.self, from: Data(contentsOf: directory.appending(path: "phone")))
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
            DispatchQueue.main.async { [snapshot] in receive(record, snapshot) }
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
        history.async { [directory] in
            try? Self.write(snapshot.encoded(), to: "inbox", in: directory)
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

    func flush() {
        journal.sync {}
        history.sync {}
    }

    func erase() throws {
        flush()
        if FileManager.default.fileExists(atPath: directory.path) {
            try FileManager.default.removeItem(at: directory)
        }
    }

    var hasRecord: Bool { Self.mayExist(directory.appending(path: "phone")) }

    /// False only when the system says that there is nothing. A question that failed is no answer.
    nonisolated static func mayExist(_ url: URL) -> Bool {
        var info = stat()
        return lstat(url.path, &info) == 0 || errno != ENOENT && errno != ENOTDIR
    }
}

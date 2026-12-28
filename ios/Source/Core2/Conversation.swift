import Foundation
import Observation

@MainActor @Observable final class Conversation {
    let id: SessionID
    private(set) var items: [FeedItem] = []
    private(set) var turn: Turn = .idle
    private(set) var live: [String] = []
    private(set) var isStale = true
    private(set) var isGone = false
    private(set) var hasMore = false
    private(set) var unavailable: Unavailable?
    private(set) var crew: CrewState?
    private(set) var draftTarget: DraftTarget = .shell
    /// The agent the draft was written for, also carried by .otherAgent.
    private(set) var draftAgent: AgentKind?
    var isComposing = false {
        didSet {
            guard isComposing != oldValue else { return }
            if isComposing { store?.beginComposition(in: id) }
            else { store?.finishComposition(in: id) }
        }
    }
    var draft: String {
        didSet { if !clearingDraft && draft != oldValue { store?.saveDraft(draft, for: id) } }
    }

    @ObservationIgnored private var clearingDraft = false
    @ObservationIgnored private weak var store: AppStore?
    @ObservationIgnored private var gen: String?
    @ObservationIgnored private var cursor: String?
    @ObservationIgnored private var page: (nonce: String, resume: CheckedContinuation<Void, Never>, timer: LinkTimer)?
    @ObservationIgnored private var details: [String: (item: String, resume: CheckedContinuation<ItemDetail, Error>, timer: LinkTimer)] = [:]
    @ObservationIgnored private var pictures: [String: (resume: CheckedContinuation<Data, Error>, timer: LinkTimer)] = [:]
    @ObservationIgnored private var workerDetails: [String: (worker: String, resume: CheckedContinuation<WorkerDetail, Error>, timer: LinkTimer)] = [:]
    @ObservationIgnored private var receivedCrew = false
    @ObservationIgnored private var retired = false
    @ObservationIgnored private var trimmed = false

    init(id: SessionID, store: AppStore, draft: String, feed: SavedFeed?, locals: [OutgoingItem]) {
        self.id = id
        self.store = store
        self.draft = ""
        restore(draft: draft, feed: feed, locals: locals)
    }

    func restore(draft: String, feed: SavedFeed?, locals: [OutgoingItem]) {
        clearingDraft = true
        self.draft = draft
        clearingDraft = false
        refreshTarget()
        items = []
        crew = feed?.crew
        receivedCrew = false
        isStale = true
        if let feed {
            gen = feed.gen
            cursor = feed.cursor
            items = feed.items
            hasMore = feed.hasMore
            turn = feed.turn
        }
        for item in locals {
            if item.echoID != nil, let index = items.firstIndex(where: item.matches) {
                items[index] = item.joined(to: items[index])
            }
            else { items.insert(item.local, at: (items.lastIndex { !$0.follows(item.local) } ?? -1) + 1) }
        }
        settle()
    }

    var request: FeedRequest { FeedRequest(id: id, gen: gen, cursor: cursor) }
    var loading: Bool { isStale || page != nil || !details.isEmpty || !workerDetails.isEmpty }

    var saved: SavedFeed? {
        guard let gen, let cursor else { return nil }
        let recent = items.lazy.filter { !$0.isLocal }.suffix(InboxCache.maxItems + 1)
        return SavedFeed(gen: gen, cursor: cursor, items: recent.suffix(InboxCache.maxItems).map(\.withoutOutcome),
                         hasMore: hasMore || recent.count > InboxCache.maxItems, turn: turn, crew: crew)
    }

    func open() { store?.open(self) }
    func close() { store?.close(self) }
    func confirmPresence(_ present: Bool) { isGone = !present }

    func refreshTarget() {
        let agent = draft.isEmpty && store?.files(in: id).isEmpty != false ? nil : store?.draftAgent(in: id)
        if draftAgent != agent { draftAgent = agent }
        let target = store?.draftTarget(in: id) ?? .shell
        if draftTarget != target { draftTarget = target }
    }

    @discardableResult func adoptDraft() -> Bool {
        guard !isComposing, !draft.isEmpty || store?.files(in: id).isEmpty == false else { return false }
        return store?.adoptDraft(in: id) ?? false
    }

    @discardableResult func send(_ mode: SendMode) -> Bool {
        let files = store?.files(in: id) ?? []
        guard let store, !isComposing, !draft.isEmpty || !files.isEmpty, store.draftTarget(in: id) == .same else { return false }
        var item = OutgoingItem(id: id, text: draft, mode: mode, madeAt: store.clock.now.linkMilliseconds)
        if !files.isEmpty {
            item.files = files
            if draft.allSatisfy(\.isWhitespace) { item.text = "" }
        }
        store.enqueue(item)
        return true
    }

    /// The same, but it stays on the phone until `store.stopped` says that the turn has ended. Returns its nonce.
    func sendAfterStop() -> String? {
        guard let store, !isComposing, !draft.isEmpty, store.draftTarget(in: id) == .same else { return nil }
        var item = OutgoingItem(id: id, text: draft, mode: .submit, madeAt: store.clock.now.linkMilliseconds)
        item.afterStop = true
        store.enqueue(item)
        return item.nonce
    }

    func setStoredDraft(_ value: String) {
        clearingDraft = true
        if draft != value { draft = value }
        clearingDraft = false
        refreshTarget()
    }

    func clearDraft() { setStoredDraft("") }

    @discardableResult func withdraw(_ nonce: String, toDraft: Bool) -> Bool {
        store?.cancel(nonce, in: id, toDraft: toDraft) ?? false
    }

    func cancelQueued(_ nonce: String) -> Bool { withdraw(nonce, toDraft: false) }

    enum Recovery { case retry, retarget, draftOnly }

    func recovery(_ nonce: String) -> Recovery? {
        guard items.contains(where: { $0.nonce == nonce && $0.delivery != nil }) else { return nil }
        return store?.recovery(nonce, in: id)
    }

    @discardableResult func retry(_ nonce: String) -> Bool {
        store?.retry(nonce, in: id) ?? false
    }

    /// Goes on in a way that the refusal has named.
    @discardableResult func retry(_ nonce: String, by way: SendWay) -> Bool {
        store?.retry(nonce, in: id, by: way) ?? false
    }

    /// Pass the exact card the user confirmed, so a second replacement cannot
    /// inherit that confirmation.
    @discardableResult func retarget(_ nonce: String, to card: SessionCard) -> Bool {
        store?.retry(nonce, in: id, target: card) ?? false
    }

    @discardableResult func putBack(_ nonce: String) -> Bool {
        store?.recoverText(nonce, in: id, putBack: true) ?? false
    }

    @discardableResult func discard(_ nonce: String) -> Bool {
        store?.recoverText(nonce, in: id, putBack: false) ?? false
    }

    func returnText(_ text: String) {
        store?.returnText(text, in: id)
    }

    func update(_ item: OutgoingItem) {
        defer { if retired { trimHistory() } }
        if item.echoID != nil, let index = items.firstIndex(where: item.matches) {
            items[index] = item.joined(to: items[index])
            return
        }
        if let index = localIndex(item.nonce) { items[index] = item.local }
        else { Self.insert(item, before: store?.laterLocals(than: item) ?? [], into: &items) }
    }

    // A provisional echo can disappear on a feed reset or a rejection. Put
    // the original message ahead of later sends that are still visible.
    private static func insert(_ item: OutgoingItem, before later: Set<String>, into rows: inout [FeedItem]) {
        if !later.isEmpty, let index = rows.firstIndex(where: {
            $0.isLocal && later.contains($0.nonce ?? "")
        }) {
            rows.insert(item.local, at: index)
        } else {
            rows.append(item.local)
        }
    }

    /// Not every message has a record that the phone can recognise. Once the
    /// conversation has gone on without one, it stands where it was sent and
    /// no longer below everything that came after it.
    private func settle() {
        guard items.contains(where: { $0.isLocal && $0.delivery == .delivered && !$0.isCommand }) else { return }
        var rows = items
        let recorded = rows.filter { !$0.isLocal }
        guard let newest = recorded.compactMap(\.at).max() else { return }
        let asked = recorded.lazy.filter { $0.kind == .user }.compactMap(\.at).max() ?? 0
        let late = rows.filter { row in
            guard row.isLocal, row.delivery == .delivered, !row.isCommand, let at = row.sentAt ?? row.at else { return false }
            // While Claude works a message can wait to be read. A later one that was read ends that,
            // and so does time: a turn can go on for hours without a word of the user in sight.
            return (turn == .idle ? newest : asked) >= at + Self.patience || newest >= at + Self.longest
        }
        guard !late.isEmpty else { return }
        let names = Set(late.map(\.id))
        rows.removeAll { names.contains($0.id) }
        for row in late {
            let place = rows.lastIndex { other in
                names.contains(other.id) || !other.isLocal && other.at.map { $0 <= row.sentAt ?? row.at ?? 0 } == true
            }
            rows.insert(row, at: (place ?? -1) + 1)
        }
        if rows != items { items = rows }
    }

    // The clocks of the phone and the Mac need not agree to the second.
    private static let patience: Int64 = 60_000
    /// Longer than one step of a turn takes. After it whatever was waiting has been read.
    private static let longest: Int64 = 12 * 60_000

    private func localIndex(_ nonce: String) -> Int? {
        items.lastIndex { $0.isLocal && $0.nonce == nonce }
    }

    func removeLocal(_ nonce: String) {
        if let index = localIndex(nonce) { items.remove(at: index) }
        if let index = items.firstIndex(where: { $0.recorded && $0.nonce == nonce }) {
            items[index] = items[index].withoutOutcome
        }
    }

    func loadOlder() async {
        guard let store, store.canRequest(id), let gen, hasMore, page == nil,
              let first = items.first(where: { !$0.isLocal }) else { return }
        let nonce = UUID().uuidString
        await withCheckedContinuation { resume in
            let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
            page = (nonce, resume, timer)
            store.write(PhoneMessage(type: "feed.before", id: id, gen: gen, limit: 60, before: first.id, nonce: nonce))
        }
    }

    func detail(_ item: FeedItem) async throws -> ItemDetail {
        guard let store, store.canRequest(id) else { throw LinkIssue.disconnected }
        guard let gen, item.delivery == nil, item.more == true,
              items.contains(where: { $0.id == item.id }) else { throw LinkIssue.unavailable }
        let nonce = UUID().uuidString
        return try await withCheckedThrowingContinuation { resume in
            let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
            details[nonce] = (item.id, resume, timer)
            store.write(PhoneMessage(type: "feed.detail", id: id, gen: gen, item: item.id, nonce: nonce))
        }
    }

    /// One picture of an item, as a JPEG.
    func picture(_ item: FeedItem.ID, _ number: Int, _ size: PictureSize) async throws -> Data {
        guard let store, store.canRequest(id) else { throw LinkIssue.disconnected }
        guard let gen, items.first(where: { $0.id == item })?.pictures?.indices.contains(number) == true else { throw LinkIssue.unavailable }
        var message = PhoneMessage(type: "feed.picture", id: id, gen: gen, item: item, size: size)
        message.n = number
        return try await picture(message, store)
    }

    /// One that a reply names by its path. Throws a `WebFileProblem` when the Mac says why it cannot.
    func picture(at path: String, _ size: PictureSize) async throws -> Data {
        guard let store, store.canRequest(id) else { throw LinkIssue.disconnected }
        return try await picture(PhoneMessage(type: "feed.picture", id: id, size: size, path: path), store)
    }

    private func picture(_ message: PhoneMessage, _ store: AppStore) async throws -> Data {
        let nonce = UUID().uuidString
        var message = message
        message.nonce = nonce
        return try await withCheckedThrowingContinuation { resume in
            let timer = store.clock.after(25) { [weak self] in self?.reject(nonce, issue: .timeout) }
            pictures[nonce] = (resume, timer)
            if !store.write(message) { reject(nonce, issue: .disconnected) }
        }
    }

    func workerDetail(_ id: String) async throws -> WorkerDetail {
        guard let store, store.canRequest(self.id) else { throw LinkIssue.disconnected }
        guard !id.isEmpty, unavailable == nil,
              crew?.workers.contains(where: { $0.id == id }) == true ||
              items.contains(where: { $0.kind == .worker && $0.worker?.id == id }) else {
            throw LinkIssue.unavailable
        }
        let nonce = UUID().uuidString
        return try await withCheckedThrowingContinuation { resume in
            let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
            workerDetails[nonce] = (id, resume, timer)
            store.write(PhoneMessage(type: "crew.detail", id: self.id, worker: id, nonce: nonce))
        }
    }

    private func finishPage() {
        page?.resume.resume()
        page = nil
    }

    func reject(_ nonce: String, issue: LinkIssue) {
        if page?.nonce == nonce { finishPage() }
        details.removeValue(forKey: nonce)?.resume.resume(throwing: issue)
        workerDetails.removeValue(forKey: nonce)?.resume.resume(throwing: issue)
        pictures.removeValue(forKey: nonce)?.resume.resume(throwing: issue)
        store?.peekIfIdle()
    }

    private func finishRequests(_ issue: LinkIssue) {
        finishPage()
        for request in details.values { request.resume.resume(throwing: issue) }
        details.removeAll()
        for request in workerDetails.values { request.resume.resume(throwing: issue) }
        workerDetails.removeAll()
        for request in pictures.values { request.resume.resume(throwing: issue) }
        pictures.removeAll()
    }

    func suspend() {
        isStale = true
        receivedCrew = false
        live = []
        finishRequests(.disconnected)
    }

    func retire() {
        suspend()
        retired = true
        trimHistory()
    }

    private func trimHistory() {
        guard items.count > 200 else { return }
        var tail = Array(items.suffix(200))
        // Keep a paging anchor even when the outbox alone fills the window.
        if tail.allSatisfy(\.isLocal), let anchor = items.last(where: { !$0.isLocal }) {
            tail[0] = anchor
        }
        if items.lazy.filter({ !$0.isLocal }).count > tail.lazy.filter({ !$0.isLocal }).count { hasMore = true }
        items = tail
        trimmed = true
    }

    func resume(locals: @autoclosure () -> [OutgoingItem]) {
        retired = false
        guard trimmed else { return }
        trimmed = false
        let visible = Set(items.compactMap { $0.delivery == nil ? nil : $0.nonce })
        for item in locals() where !visible.contains(item.nonce) && !items.contains(where: item.matches) {
            update(item)
        }
        settle()
    }

    func invalidate() {
        suspend()
        store = nil
        isComposing = false
        draftTarget = .shell
        draftAgent = nil
        crew = nil
        items = []
        draft = ""
        gen = nil
        cursor = nil
        turn = .idle
        hasMore = false
        unavailable = nil
    }

    func receive(_ event: HostMessage) {
        guard event.id == id else { return }
        switch event.type {
        case "feed.snapshot", "feed.delta", "feed.peek":
            guard let nextGen = event.gen, let nextCursor = event.cursor,
                  let batch = event.items, let turn = event.turn else { return }
            let snapshot = event.type != "feed.delta"
            if snapshot {
                guard let more = event.hasMore else { return }
                finishRequests(.outdated)
                hasMore = more
                live = []
            } else if nextGen != gen { return }
            // Crew may precede the first snapshot. A peek cannot confirm
            // cached workers, and a live response from an older Mac must
            // not make last connection's crew look current.
            if (isStale && !receivedCrew && event.type != "feed.peek") ||
                (gen != nil && gen != nextGen && !(isStale && receivedCrew)) {
                crew = nil
                receivedCrew = false
            }
            merge(batch, snapshot: snapshot, sameGeneration: nextGen == gen)
            gen = nextGen
            cursor = nextCursor
            self.turn = turn
            settle()
            if turn == .idle { live = [] }
            unavailable = nil
            isStale = event.type == "feed.peek"
            store?.cache(self)
        case "feed.page":
            guard let page, event.nonce == page.nonce, event.gen == gen,
                  let batch = event.items, let more = event.hasMore else { return }
            var seen = Set(items.map(\.id))
            let older = batch.filter { seen.insert($0.id).inserted }
            merge(older, snapshot: false, sameGeneration: true, prepend: true)
            settle()
            hasMore = more
            finishPage()
            store?.cache(self)
        case "feed.detail":
            guard let nonce = event.nonce, let request = details[nonce],
                  event.gen == gen, event.item == request.item,
                  let body = event.body, body.utf8.count <= 256 * 1024,
                  let diff = event.diff, let truncated = event.truncated else { return }
            details[nonce] = nil
            request.resume.resume(returning: ItemDetail(body: body, diff: diff, truncated: truncated))
        case "feed.picture":
            guard let nonce = event.nonce, let request = pictures[nonce] else { return }
            if let reason = event.fileReason {
                pictures[nonce] = nil
                return request.resume.resume(throwing: WebFileProblem(rawValue: reason) ?? .failed)
            }
            guard let text = event.jpeg, text.utf8.count <= 1600 * 1024, let data = Data(base64Encoded: text), !data.isEmpty else {
                return reject(nonce, issue: .unavailable)
            }
            pictures[nonce] = nil
            request.resume.resume(returning: data)
        case "feed.none":
            guard let reason = event.reason else { return }
            finishRequests(.unavailable)
            unavailable = reason
            isStale = false
            turn = .idle
            live = []
            hasMore = false
            crew = nil
            receivedCrew = false
            store?.cache(self)
        case "crew":
            guard let workers = event.workers, let store else { return }
            let next = CrewState(run: event.run, workers: workers, confirmedAt: store.clock.now)
            updateCrew(next)
            store.cache(self)
        case "crew.detail":
            guard let nonce = event.nonce, let request = workerDetails[nonce],
                  event.worker == request.worker else { return }
            guard let log = event.log, log.count <= 120, log.allSatisfy({ $0.text.count <= 600 }) else {
                reject(nonce, issue: .unavailable)
                return
            }
            workerDetails[nonce] = nil
            request.resume.resume(returning: WorkerDetail(log: log, report: event.report))
        case "live":
            if turn == .working, let lines = event.lines { live = Array(lines.prefix(3)) }
        default: break
        }
    }

    private func updateCrew(_ next: CrewState) {
        // A routine activity update can arrive while a detail is in flight.
        // Only a removed or replaced worker, round or run invalidates it.
        for (nonce, request) in workerDetails {
            let previous = crew?.workers.first { $0.id == request.worker }
            let current = next.workers.first { $0.id == request.worker }
            if crew?.run?.startedAt != next.run?.startedAt ||
                previous?.startedAt != current?.startedAt || previous?.round != current?.round ||
                previous?.roundAt != current?.roundAt {
                workerDetails[nonce] = nil
                request.resume.resume(throwing: LinkIssue.outdated)
            }
        }
        crew = next
        receivedCrew = true
    }

    // Apply a whole batch before publishing it. A repeated upsert of an old
    // user item must never consume a second, identical local message.
    private func merge(_ batch: [FeedItem], snapshot: Bool, sameGeneration: Bool, prepend: Bool = false) {
        let known = sameGeneration ? Set(items.filter { !$0.isLocal }.map(\.id)) : []
        var merged = snapshot ? items.filter(\.isLocal) : items
        var indices: [String: Int] = [:]
        for (index, row) in merged.enumerated() where !row.isLocal { indices[row.id] = index }
        var insertion = (merged.lastIndex { !$0.isLocal } ?? -1) + 1
        var older: [FeedItem] = []
        var echoed = false
        for var row in batch {
            let match = row.kind == .user && (row.nonce != nil || !known.contains(row.id)) ?
                store?.echo(row, in: id, older: prepend) : nil
            if match != nil { echoed = true }
            // The record of the Mac does not name a message with files. The phone knows it by its words.
            if row.kind == .user, row.nonce == nil { row.nonce = store?.sentNonce(row, in: id) }
            if let index = indices[row.id] {
                merged[index] = row
                if let match, let local = merged.firstIndex(where: { $0.isLocal && $0.nonce == match }) {
                    merged.remove(at: local)
                    for (key, value) in indices where value > local { indices[key] = value - 1 }
                    if local < insertion { insertion -= 1 }
                }
                continue
            }
            if let match, let index = merged.firstIndex(where: { $0.isLocal && $0.nonce == match }) {
                // One that had left the end comes to where the Mac has it, behind what is recorded already.
                let hasLeft = merged[(index + 1)...].contains { !$0.isLocal }
                if !snapshot && !prepend && !hasLeft {
                    merged[index] = row
                    indices[row.id] = index
                    insertion = max(insertion, index + 1)
                    continue
                }
                merged.remove(at: index)
                for (key, value) in indices where value > index { indices[key] = value - 1 }
                if index < insertion { insertion -= 1 }
            }
            if prepend { older.append(row); continue }
            // What came after a command stands below it.
            while insertion < merged.count, row.follows(merged[insertion]) { insertion += 1 }
            indices[row.id] = insertion
            merged.insert(row, at: insertion)
            insertion += 1
        }
        if prepend { merged.insert(contentsOf: older, at: 0) }
        if let store {
            for item in store.matchedItems(in: id) {
                if let index = merged.firstIndex(where: item.matches) {
                    merged[index] = item.joined(to: merged[index])
                } else if !merged.contains(where: { $0.isLocal && $0.nonce == item.nonce }) {
                    Self.insert(item, before: store.laterLocals(than: item), into: &merged)
                }
            }
        }
        items = merged
        if retired { trimHistory() }
        if echoed { store?.didEcho(in: id) }
    }

    deinit {
        page?.resume.resume()
        for request in details.values { request.resume.resume(throwing: LinkIssue.disconnected) }
        for request in workerDetails.values { request.resume.resume(throwing: LinkIssue.disconnected) }
    }
}

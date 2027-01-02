import Foundation
import Observation

@MainActor @Observable final class Conversation {
    #if DEBUG
    nonisolated static let decodes = ThreadCounts()
    @ObservationIgnored var visits = 0
    @ObservationIgnored var knownVisits = 0
    var indexCapacity: Int { positions.capacity }
    @ObservationIgnored var rebuildDeltas = false
    #endif
    let id: SessionID
    /// Only the version is observed. Keeping a second copy of the array in
    /// the screen would make every append copy the whole conversation.
    @ObservationIgnored private var content: [FeedItem] = []
    @ObservationIgnored private var positions: [String: Int] = [:]
    @ObservationIgnored private var users = 0
    @ObservationIgnored private var recordedEnd = 0
    @ObservationIgnored private var delivered: [FeedItem] = []
    @ObservationIgnored private var stamps: [(newest: Int64?, asked: Int64?)] = []
    @ObservationIgnored private var settled: (ids: Set<String>, through: Int64)?
    @ObservationIgnored private(set) var changedFrom: Int?
    private(set) var revision = 0
    // Output can change without changing a single field of the row.
    private var detailSnapshot = 0
    @ObservationIgnored private var detailUpdates: [String: Int] = [:]
    subscript(detail id: String) -> Int {
        access(keyPath: \.[detail: id])
        return max(detailSnapshot, detailUpdates[id] ?? 0)
    }
    /// What waits for the end of the turn does not count: nobody has read it, and this turn is not about it.
    var hasUser: Bool { _ = revision; return users > 0 }

    private(set) var items: [FeedItem] {
        get { _ = revision; return content }
        set {
            content = newValue
            positions.removeAll(keepingCapacity: true)
            positions.reserveCapacity(content.count)
            users = 0
            recordedEnd = 0
            delivered.removeAll(keepingCapacity: true)
            lazy var firstSend = store?.firstSend(in: id)
            markOpenings(from: 0)
            for (index, row) in content.enumerated() {
                if !row.isLocal { positions[row.id] = index; recordedEnd = index + 1 }
                if row.isSaid { users += 1 }
                if row.delivery == .queued {
                    let message = row.nonce != nil && row.nonce == waiting?.item.nonce ? "正在读取照片…" : row.nonce == firstSend ? nil : Self.behind
                    if row.deliveryMessage != message { content[index].deliveryMessage = message }
                }
                if row.isLocal, row.delivery == .delivered { delivered.append(row) }
            }
            settled = nil
            stamps.removeAll(keepingCapacity: true)
            noteTimes(from: 0)
            changedFrom = nil
            revision += 1
        }
    }
    private(set) var turn: Turn = .idle
    private(set) var live: [String] = []
    /// The list that the assistant is working on. Its row in the feed can lie far above, or not be here at all.
    private(set) var liveSteps: [FeedItem.Step] = []
    /// Between two runs, until a command is over. The live line goes on.
    private(set) var liveWaits = false
    private(set) var isStale = true
    private(set) var isGone = false
    private var moreAvailable = false
    var hasMore: Bool { unavailable == nil && moreAvailable }
    var canJumpToQuestion: Bool { hasUser || hasMore }
    private(set) var unavailable: Unavailable?
    private(set) var crew: CrewState?
    private(set) var draftTarget: DraftTarget = .shell
    /// The agent the draft was written for, also carried by .otherAgent.
    private(set) var draftAgent: AgentKind?
    var isComposing = false {
        didSet {
            guard isComposing != oldValue else { return }
            if isComposing { cancelPreparation("内容有改动，已取消发送") }
            if isComposing { store?.beginComposition(in: id) }
            else { store?.finishComposition(in: id) }
        }
    }
    var draft: String {
        didSet {
            guard draft != oldValue else { return }
            cancelPreparation("内容有改动，已取消发送")
            if !clearingDraft { store?.saveDraft(draft, for: id) }
        }
    }

    @ObservationIgnored private var clearingDraft = false
    private var waiting: (item: OutgoingItem, selection: Set<String>)?
    var isPreparing: Bool { waiting != nil }
    @ObservationIgnored private weak var store: AppStore?
    private var gen: String?
    @ObservationIgnored private var needsPictures = false
    @ObservationIgnored private var cursor: String?
    @ObservationIgnored private var recipient: DraftRecipient?
    @ObservationIgnored private var newGeneration = false
    @ObservationIgnored private var page: (nonce: String, readers: [UUID: CheckedContinuation<Bool, Never>], timer: LinkTimer)?
    @ObservationIgnored private var details: [String: (item: String, resume: CheckedContinuation<ItemDetail, Error>, timer: LinkTimer)] = [:]
    @ObservationIgnored private var pictures: [String: (resume: CheckedContinuation<Data, Error>, timer: LinkTimer)] = [:]
    @ObservationIgnored private var workerDetails: [String: (worker: String, previous: WorkerDetail?, resume: CheckedContinuation<WorkerDetail, Error>, timer: LinkTimer)] = [:]
    /// Questions with one answer that only the asker reads, by nonce.
    @ObservationIgnored private var questions: [String: (asked: PhoneMessage, answer: String, resume: CheckedContinuation<HostMessage, Error>, timer: LinkTimer)] = [:]
    /// The newest item of the record each time when a turn had ended. A message that is written then begins the next one.
    @ObservationIgnored private var rests: Set<String> = []
    @ObservationIgnored private var receivedCrew = false
    @ObservationIgnored private var retired = false
    @ObservationIgnored private var trimmed = false
    @ObservationIgnored private var checkingReturn = false
    @ObservationIgnored private(set) var newsOnReturn: Int?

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
        var rows: [FeedItem] = []
        needsPictures = feed != nil && feed?.hasPictureData != true
        recipient = feed?.recipient ?? store?.feedRecipient(in: id)
        crew = feed?.crew
        receivedCrew = false
        isStale = true
        if let feed {
            gen = feed.gen
            cursor = feed.hasMore && feed.checkedCursor != true ? nil : feed.cursor
            rows = feed.items
            moreAvailable = feed.hasMore
            turn = feed.turn
            rests = []
            if turn == .idle, let last = rows.last?.id { rests.insert(last) }
        }
        for item in locals where store?.shows(item) != false {
            if item.echoID != nil, store?.matchesFeed(item) != false, let index = rows.firstIndex(where: item.matches) {
                rows[index] = item.joined(to: rows[index])
            }
            else { rows.insert(item.local, at: (rows.lastIndex { !$0.follows(item.local) } ?? -1) + 1) }
        }
        items = rows
        settle()
    }

    var request: FeedRequest { needsPictures || cursor == nil ? FeedRequest(id: id) : FeedRequest(id: id, gen: gen, cursor: cursor) }
    var canAskPictures: Bool { store?.abilities.contains("feed.picture") == true || store?.isDemo == true }

    /// A historical notice belongs to this Mac even after another has come to the front.
    var usageMac: AppStore? {
        guard let store, store.readsUsage || !store.usage.isEmpty || store.card(id)?.agent == .claude else { return nil }
        return store
    }
    var loading: Bool { isStale || page != nil || !details.isEmpty || !workerDetails.isEmpty || !questions.isEmpty }
    var expectsLargeReply: Bool { loading || !pictures.isEmpty }

    var saved: SavedFeed? {
        guard let gen else { return nil }
        let recent = items.lazy.filter { !$0.isLocal }.suffix(InboxCache.maxItems + 1)
        let shortened = recent.count > InboxCache.maxItems
        return SavedFeed(gen: gen, cursor: shortened ? nil : cursor, items: recent.suffix(InboxCache.maxItems).map(\.withoutOutcome),
                         hasMore: moreAvailable || shortened, turn: turn, crew: crew, recipient: recipient,
                         hasPictureData: needsPictures ? nil : true)
    }

    func open() { store?.open(self) }
    func close() { store?.close(self) }
    func confirmPresence(_ present: Bool) { isGone = !present }

    /// A pane can get another conversation without going away. Return true when it needs a new subscription.
    func bindFeed(to card: SessionCard, previous: @autoclosure () -> SessionCard?, locals: @autoclosure () -> [OutgoingItem],
                  afterClear: Bool = false) -> Bool {
        defer {
            recipient = DraftRecipient(card)
            newGeneration = false
        }
        guard let recipient else {
            if reconcileLaunch() { store?.didEcho(in: id) }
            return false
        }
        guard !card.owns(recipient) else { return false }
        if !afterClear { cancelPreparation("会话变了，已取消发送") }
        finishRequests(.outdated)
        crew = nil
        receivedCrew = false
        quiet()
        // The bridge can send the new snapshot before its updated inbox.
        let ahead = newGeneration && !isStale && card.feed == .ready && card.lastItem != previous()?.lastItem &&
            items.last(where: { !$0.isLocal }).map { $0.id == card.lastItem && (card.lastAt == nil || $0.at == card.lastAt) } == true
        items = ahead ? items.filter { !$0.isLocal } : []
        for item in locals() { update(item) }
        if let waiting { update(waiting.item) }
        guard !ahead else { return false }
        gen = nil
        needsPictures = false
        cursor = nil
        moreAvailable = false
        turn = .idle
        unavailable = nil
        isStale = true
        trimmed = false
        return true
    }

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

    nonisolated static let behind = "等上一条发出"

    struct SendCheck {
        enum Action { case message, fill, interrupt, later, answer }
        let action: Action
        let card: SessionCard
        let text: String
        let files: Set<String>
    }

    var sendCheck: SendCheck?
    @ObservationIgnored private var confirmed: SendCheck.Action?

    func accepts(_ action: SendCheck.Action) -> Bool {
        guard let store, store.uncertainDraft(in: id) else { return true }
        if confirmed == action { confirmed = nil; return true }
        guard let card = store.card(id) else { return false }
        sendCheck = SendCheck(action: action, card: card, text: draft, files: selection(store))
        return false
    }

    private func selection(_ store: AppStore) -> Set<String> {
        Set(store.files(in: id).map(\.id) + (store.desk.reading[id] ?? []).map(\.id))
    }

    // Confirmation covers only the tap, and only what was shown.
    func confirm(_ check: SendCheck, perform: () -> Void) -> Bool {
        guard let store, let card = store.card(id), card.id == check.card.id, !isComposing, draft == check.text,
              store.draftTarget(in: id) == .same,
              store.uncertainDraft(in: id), selection(store) == check.files,
              card.agent == check.card.agent, card.key == check.card.key, card.prompt == check.card.prompt,
              check.action != .interrupt && check.action != .later || card.stateAt == check.card.stateAt else { return false }
        confirmed = check.action
        sendCheck = nil
        defer { confirmed = nil }
        perform()
        return true
    }

    @discardableResult func send(_ mode: SendMode) -> Bool {
        send(mode, afterStop: false) != nil
    }

    /// The same, but it stays on the phone until `store.stopped` says that the turn has ended. Returns its nonce.
    func sendAfterStop() -> String? {
        send(.submit, afterStop: true)
    }

    var hasRefusedFile: Bool {
        guard let store else { return false }
        return store.files(in: id).contains { store.desk.problems[$0.id] != nil }
    }

    /// Not before the running turn has ended. The Mac waits for that, not the phone.
    @discardableResult func sendLater() -> Bool {
        send(.submit, afterStop: false, later: true) != nil
    }

    private func send(_ mode: SendMode, afterStop: Bool, later: Bool = false) -> String? {
        if !afterStop { store?.snags?.button([id, mode.rawValue].hashValue) }
        guard let store, waiting == nil, !isComposing, store.draftTarget(in: id) == .same else { return nil }
        let files = store.files(in: id), reading = store.desk.reading[id] ?? []
        if afterStop, hasRefusedFile || FileRules.issue(files) != nil { return nil }
        let card = store.card(id)
        if mode == .submit, FileRules.inlineIssue(files, text: draft, limit: afterStop || later ? card?.nextMessageLimit : card?.messageLimit) != nil { return nil }
        guard !draft.isEmpty || !files.isEmpty || !reading.isEmpty,
              accepts(afterStop ? .interrupt : later ? .later : mode == .fill ? .fill : .message) else { return nil }
        var item = OutgoingItem(id: id, text: draft, mode: mode, madeAt: store.clock.now.linkMilliseconds)
        if store.uncertainDraft(in: id) { item.duplicateRisk = true }
        if afterStop { item.afterStop = true }
        if later { item.later = true }
        store.desk.clearNote(id)
        if reading.isEmpty { enqueue(item, files, store) }
        else {
            // The draft still owns the files. Only the row is waiting, never the outbox.
            store.beginSend(item)
            waiting = (item, selection(store))
            update(item)
        }
        return item.nonce
    }

    private func enqueue(_ value: OutgoingItem, _ files: [Attachment], _ store: AppStore) {
        var item = value
        if !files.isEmpty {
            item.files = files
            if item.text.allSatisfy(\.isWhitespace) { item.text = "" }
        }
        store.enqueue(item)
    }

    func cancelPreparation(_ note: String? = nil) {
        guard let waiting else { return }
        self.waiting = nil
        store?.snags?.cancel(waiting.item.nonce)
        removeLocal(waiting.item.nonce)
        if let note { store?.desk.say(note, in: id) }
    }

    func finishedReading() {
        guard let waiting, let store else { return }
        let files = store.files(in: id)
        // A failed or cancelled read leaves the words and any other pictures in the editor.
        guard Set(files.map(\.id)) == waiting.selection, draft == waiting.item.text, !isComposing,
              store.draftTarget(in: id) == .same, !store.uncertainDraft(in: id) || waiting.item.duplicateRisk == true else {
            return cancelPreparation("内容或会话变了，已取消发送")
        }
        let card = store.card(id), next = waiting.item.afterStop == true || waiting.item.later == true
        if waiting.item.mode == .submit, FileRules.inlineIssue(files, text: draft, limit: next ? card?.nextMessageLimit : card?.messageLimit) != nil {
            return cancelPreparation()
        }
        self.waiting = nil
        enqueue(waiting.item, files, store)
    }

    func stoppedWhileReading(_ nonce: String, problem: String?) -> Bool {
        guard waiting?.item.nonce == nonce, waiting?.item.afterStop == true else { return false }
        waiting?.item.afterStop = nil
        if let problem { waiting?.item.delivery = .failed(problem) }
        return true
    }

    func setStoredDraft(_ value: String) {
        clearingDraft = true
        if draft != value { draft = value }
        clearingDraft = false
        refreshTarget()
    }

    func clearDraft() { setStoredDraft("") }

    @discardableResult func withdraw(_ nonce: String, toDraft: Bool) -> Bool {
        if waiting?.item.nonce == nonce { cancelPreparation(); return true }
        return store?.cancel(nonce, in: id, toDraft: toDraft) ?? false
    }

    func cancelQueued(_ nonce: String) -> Bool { withdraw(nonce, toDraft: false) }

    /// Takes a message back that waits for the end of the turn, into the draft or to send it at once.
    /// The Mac may have to agree.
    func recall(_ nonce: String, now: Bool, done: @escaping (RecallEnd) -> Void = { _ in }) {
        if waiting?.item.nonce == nonce {
            if now { waiting?.item.later = nil; if let waiting { update(waiting.item) } } else { cancelPreparation() }
            return done(.back)
        }
        store?.recall(nonce, in: id, now: now, done: done)
    }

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
    @discardableResult func retarget(_ nonce: String, to card: SessionCard, confirmed: Bool = false) -> Bool {
        store?.retry(nonce, in: id, target: card, confirmed: confirmed) ?? false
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
        store?.snags?.delivery(item)
        guard store?.shows(item) != false else { return removeLocal(item.nonce) }
        defer { if retired { trimHistory() } }
        if item.echoID != nil, store?.matchesFeed(item) != false, let index = items.firstIndex(where: item.matches) {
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

    /// Only needed while a delivered message has no echo. A replacement
    /// can move either clock backwards, so keep the times of the prefix.
    private func noteTimes(from first: Int) {
        guard !delivered.isEmpty else { return }
        stamps.removeLast(stamps.count - first)
        var time = stamps.last ?? (newest: nil, asked: nil)
        for row in content[first...] {
            if !row.isLocal, let at = row.at {
                time.newest = max(time.newest ?? at, at)
                if row.kind == .user { time.asked = max(time.asked ?? at, at) }
                if let settled, at <= settled.through { self.settled = nil }
            } else if row.isLocal, settled?.ids.contains(row.id) == true {
                // After a page moved a record, an already settled message
                // can be in the tail that the new item just went before.
                settled = nil
            }
            stamps.append(time)
        }
    }

    /// Not every message has a record that the phone can recognise. Once the
    /// conversation has gone on without one, it stands where it was sent and
    /// no longer below everything that came after it.
    private func settle() {
        guard let time = stamps.last, let newest = time.newest else { return }
        let asked = time.asked ?? 0
        let late = delivered.filter { row in
            guard let at = row.place else { return false }
            // It waits for the end of the turn, however long that takes. Only a later message that was read ends that.
            if row.into == .queue { return !row.isCommand && turn == .idle && asked >= at + Self.patience }
            // No record ever names a command. It can have lost its place to a page that came, or to a trimmed history.
            if row.isCommand { return newest >= at }
            // While Claude works a message can wait to be read. A later one that was read ends that,
            // and so does time: a turn can go on for hours without a word of the user in sight.
            return (turn == .idle ? newest : asked) >= at + Self.patience || newest >= at + Self.longest
        }
        guard !late.isEmpty else { return }
        let names = Set(late.map(\.id))
        if settled?.ids == names { return }
        #if DEBUG
        visits += items.count
        #endif
        var rows = items
        rows.removeAll { names.contains($0.id) }
        for var row in late {
            // It went by without the record naming it.
            if row.into == .queue { row.into = .terminal }
            let place = rows.lastIndex { other in
                names.contains(other.id) || !other.isLocal && !other.follows(row) && other.at.map { $0 <= row.place ?? 0 } == true
            }
            rows.insert(row, at: (place ?? -1) + 1)
        }
        if rows != items { items = rows }
        if let through = late.compactMap(\.place).max() { settled = (names, through) }
    }

    /// The end of a turn, for `opens`. When it goes on although nobody has written, it was none.
    private func noteRest() {
        guard recordedEnd > 0 else { return }
        let last = content[recordedEnd - 1].id
        if turn == .working {
            if recordedEnd == content.count { rests.remove(last) }
        } else if rests.insert(last).inserted, markOpenings(from: recordedEnd) {
            changedFrom = recordedEnd
            revision += 1
        }
    }

    /// Tells the messages without a record whether they begin a turn. False: nothing is different.
    @discardableResult private func markOpenings(from start: Int) -> Bool {
        var last = content[..<start].last { !$0.isLocal }?.id, isNew = false
        for index in start..<content.count {
            guard content[index].isLocal else { last = content[index].id; continue }
            let opens = content[index].kind == .user && last.map(rests.contains) != false
            if content[index].opens != opens { content[index].opens = opens; isNew = true }
        }
        return isNew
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

    /// False: the Mac has more, and it did not come.
    @discardableResult func loadOlder() async -> Bool {
        guard let store, let gen, cursor != nil, hasMore, let first = items.first(where: { !$0.isLocal }) else { return true }
        guard store.canRequest(id), !Task.isCancelled else { return false }
        let reader = UUID()
        return await withTaskCancellationHandler {
            await withCheckedContinuation { resume in
                // The shortcut may meet a page already requested by scrolling.
                if page != nil { page?.readers[reader] = resume; return }
                let nonce = reader.uuidString
                let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
                page = (nonce, [reader: resume], timer)
                store.write(PhoneMessage(type: "feed.before", id: id, gen: gen, limit: 60, before: first.id, nonce: nonce))
            }
        } onCancel: {
            Task { @MainActor [weak self] in
                guard let self, let resume = self.page?.readers.removeValue(forKey: reader) else { return }
                if self.page?.readers.isEmpty == true { self.page = nil; self.store?.peekIfIdle() }
                resume.resume(returning: false)
            }
        }
    }

    enum QuestionPlace { case found, limit, missing, failed, cancelled }

    func findQuestion() async -> QuestionPlace {
        let generation = gen
        for _ in 0..<5 where !hasUser && hasMore {
            guard !Task.isCancelled else { return .cancelled }
            let before = items.first(where: { !$0.isLocal })?.id
            let came = await loadOlder()
            guard !Task.isCancelled, generation == gen, !retired else { return .cancelled }
            guard came else { return .failed }
            if hasMore, !hasUser, before == items.first(where: { !$0.isLocal })?.id { return .failed }
        }
        return hasUser ? .found : hasMore ? .limit : .missing
    }

    func command(_ item: FeedItem) async throws -> String {
        guard item.tool == .run, let text = item.command ?? item.sub else { throw LinkIssue.unavailable }
        if !text.isEmpty { return text }
        guard item.command == "" else { throw LinkIssue.unavailable }
        let result = try await detail(item, command: true)
        guard !result.diff, !result.truncated, !result.body.isEmpty else { throw LinkIssue.unavailable }
        return result.body
    }

    func detail(_ item: FeedItem, command: Bool = false) async throws -> ItemDetail {
        guard let store, store.canRequest(id) else { throw LinkIssue.disconnected }
        guard let gen, item.delivery == nil, command ? item.command == "" : item.more == true,
              positions[item.id] != nil else { throw LinkIssue.unavailable }
        let key = command ? "@command/" + item.id : item.id
        let nonce = UUID().uuidString
        return try await withCheckedThrowingContinuation { resume in
            let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
            details[nonce] = (key, resume, timer)
            store.write(PhoneMessage(type: "feed.detail", id: id, gen: gen, item: key, nonce: nonce))
        }
    }

    var canAsk: Bool { store?.canRequest(id) == true && gen != nil && unavailable == nil }
    func offers(_ feature: String) -> Bool { store?.abilities.contains(feature) == true }

    /// Sends one question about this record and waits for its answer, see `Finding`. One that nobody waits for any more is forgotten.
    func ask(_ message: PhoneMessage, answer: String) async throws -> HostMessage {
        guard let store, canAsk else { throw LinkIssue.disconnected }
        try Task.checkCancellation()
        let nonce = UUID().uuidString
        var message = message
        (message.id, message.gen, message.nonce) = (id, gen, nonce)
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { resume in
                let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
                questions[nonce] = (message, answer, resume, timer)
                if !store.write(message) { reject(nonce, issue: .disconnected) }
            }
        } onCancel: {
            Task { @MainActor [weak self] in
                guard let question = self?.questions.removeValue(forKey: nonce) else { return }
                question.resume.resume(throwing: CancellationError())
                self?.store?.peekIfIdle()
            }
        }
    }

    /// Says something about this record that has no answer.
    func tell(_ message: PhoneMessage) {
        guard let store, canAsk else { return }
        var message = message
        (message.id, message.gen, message.nonce) = (id, gen, UUID().uuidString)
        store.write(message)
    }

    /// One picture of an item, as a JPEG.
    func picture(_ item: FeedItem.ID, _ number: Int, _ size: PictureSize) async throws -> Data {
        guard let store, store.canRequest(id) else { throw LinkIssue.disconnected }
        guard canAskPictures, let gen, let index = positions[item],
              content[index].pictures?.indices.contains(number) == true else { throw LinkIssue.unavailable }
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

    func workerDetail(_ id: String, since previous: WorkerDetail? = nil) async throws -> WorkerDetail {
        guard let store, store.canRequest(self.id) else { throw LinkIssue.disconnected }
        guard !id.isEmpty, unavailable == nil,
              crew?.workers.contains(where: { $0.id == id }) == true ||
              items.contains(where: { $0.kind == .worker && $0.worker?.id == id }) else {
            throw LinkIssue.unavailable
        }
        let nonce = UUID().uuidString
        return try await withCheckedThrowingContinuation { resume in
            let timer = store.clock.after(12) { [weak self] in self?.reject(nonce, issue: .timeout) }
            let held = offers("crew.detail.rev") ? previous : nil
            workerDetails[nonce] = (id, held, resume, timer)
            store.write(PhoneMessage(type: "crew.detail", id: self.id, worker: id, logRev: held?.logRev, nonce: nonce))
        }
    }

    private func finishPage(_ hasCome: Bool = false) {
        guard let current = page else { return }
        page = nil
        for reader in current.readers.values { reader.resume(returning: hasCome) }
    }

    func reject(_ nonce: String, issue: LinkIssue, code: String? = nil) {
        if page?.nonce == nonce { finishPage() }
        // These know a way on when the record is another one now.
        questions.removeValue(forKey: nonce)?.resume.resume(throwing: code == "gone" ? .outdated : issue)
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
        let open = questions.values
        questions.removeAll()
        for question in open { question.resume.resume(throwing: issue) }
    }

    private func quiet() {
        live = []
        liveSteps = []
        liveWaits = false
    }

    func suspend() {
        isStale = true
        receivedCrew = false
        quiet()
        finishRequests(.disconnected)
    }

    func retire() {
        suspend()
        retired = true
        checkingReturn = true
        newsOnReturn = nil
        trimHistory()
    }

    private func trimHistory() {
        guard items.count > 200 else { return }
        var tail = Array(items.suffix(200))
        // Keep a paging anchor even when the outbox alone fills the window.
        if tail.allSatisfy(\.isLocal), let anchor = items.last(where: { !$0.isLocal }) {
            tail[0] = anchor
        }
        if positions.count > tail.lazy.filter({ !$0.isLocal }).count {
            // A completion for a discarded tool would look like a new item.
            moreAvailable = true
            cursor = nil
        }
        positions.removeAll()
        stamps.removeAll()
        items = tail
        trimmed = true
    }

    func resume(locals: @autoclosure () -> [OutgoingItem]) {
        retired = false
        guard trimmed else { return }
        trimmed = false
        let visible = Set(items.compactMap { $0.delivery == nil ? nil : $0.nonce })
        for item in locals() where !visible.contains(item.nonce) && (store?.matchesFeed(item) == false || !items.contains(where: item.matches)) {
            update(item)
        }
        settle()
    }

    func invalidate() {
        suspend()
        store = nil
        waiting = nil
        isComposing = false
        draftTarget = .shell
        draftAgent = nil
        crew = nil
        items = []
        draft = ""
        gen = nil
        needsPictures = false
        cursor = nil
        turn = .idle
        moreAvailable = false
        unavailable = nil
    }

    func receive(_ event: HostMessage, awaitingReplay: Bool = false) {
        guard event.id == id else { return }
        if let nonce = event.nonce, let question = questions[nonce] {
            guard event.type == question.answer, event.gen == gen, event.item == question.asked.item else { return }
            questions[nonce] = nil
            question.resume.resume(returning: event)
            store?.peekIfIdle()
            return
        }
        switch event.type {
        case "feed.snapshot", "feed.delta", "feed.peek":
            guard let nextGen = event.gen, let nextCursor = event.cursor,
                  let batch = event.items, let turn = event.turn else { return }
            let snapshot = event.type != "feed.delta"
            if snapshot {
                guard let more = event.hasMore else { return }
                needsPictures = false
                newGeneration = event.type == "feed.snapshot" && gen != nil && nextGen != gen
                finishRequests(.outdated)
                moreAvailable = more
                quiet()
            } else if needsPictures || cursor == nil || nextGen != gen { return }
            // A peek can bring the news before the next opening. Extra history
            // above a known row and updates to tools leave the reader in place.
            if checkingReturn {
                let first = snapshot ? (batch.lastIndex { positions[$0.id] != nil } ?? -1) + 1 : 0
                if batch[first...].contains(where: {
                    ($0.kind == .assistant || $0.kind == .question || $0.kind == .user) && positions[$0.id] == nil
                }) {
                    newsOnReturn = revision + 1
                }
                checkingReturn = (retired || awaitingReplay) && newsOnReturn == nil
            }
            // Crew may precede the first snapshot. A peek cannot confirm
            // cached workers, and a live response from an older Mac must
            // not make last connection's crew look current.
            if (isStale && !receivedCrew && event.type != "feed.peek") ||
                (gen != nil && gen != nextGen && !(isStale && receivedCrew)) {
                crew = nil
                receivedCrew = false
            }
            cursor = nextCursor
            if nextGen != gen { rests = [] }
            if snapshot {
                detailUpdates.removeAll()
                detailSnapshot = revision + 1
            } else {
                for row in batch where row.more == true && positions[row.id] != nil {
                    withMutation(keyPath: \.[detail: row.id]) { detailUpdates[row.id] = revision + 1 }
                }
            }
            merge(batch, snapshot: snapshot, sameGeneration: nextGen == gen)
            gen = nextGen
            self.turn = turn
            settle()
            if turn == .idle, !liveWaits { quiet() }
            noteRest()
            unavailable = nil
            isStale = awaitingReplay || event.type == "feed.peek"
            if !isStale { store?.snags?.rows(self, count: content.count) }
            store?.cache(self)
        case "feed.page":
            guard let page, event.nonce == page.nonce, event.gen == gen, store?.subscribed(self) == true,
                  let batch = event.items, let more = event.hasMore else { return }
            var seen: Set<String> = []
            let older = batch.filter { seen.insert($0.id).inserted }
            if let cursor = event.cursor { self.cursor = cursor }
            moreAvailable = more
            merge(older, snapshot: false, sameGeneration: true, prepend: true)
            settle()
            finishPage(true)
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
            guard let text = event.jpeg, text.utf8.count <= 1600 * 1024 else {
                return reject(nonce, issue: .unavailable)
            }
            Task { [weak self] in
                let data = await Task.detached(priority: .userInitiated) {
                    #if DEBUG
                    Conversation.decodes.record()
                    #endif
                    return Data(base64Encoded: text)
                }.value
                guard let request = self?.pictures.removeValue(forKey: nonce) else { return }
                if let data, !data.isEmpty { request.resume.resume(returning: data) }
                else { request.resume.resume(throwing: LinkIssue.unavailable) }
            }
        case "feed.none":
            guard let reason = event.reason else { return }
            checkingReturn = false
            newGeneration = false
            finishRequests(.unavailable)
            unavailable = reason
            isStale = false
            turn = .idle
            quiet()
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
            if event.unchanged == true {
                guard let previous = request.previous, let logRev = previous.logRev, event.logRev == logRev else {
                    reject(nonce, issue: .unavailable)
                    return
                }
                workerDetails[nonce] = nil
                request.resume.resume(returning: previous)
                return
            }
            guard let log = event.log, log.count <= 120, log.allSatisfy({ $0.text.count <= 600 }) else {
                reject(nonce, issue: .unavailable)
                return
            }
            workerDetails[nonce] = nil
            request.resume.resume(returning: WorkerDetail(log: log, report: event.report, logRev: event.logRev))
        case "live":
            guard let lines = event.lines, turn == .working || event.waits == true || liveWaits else { return }
            live = Array(lines.prefix(3))
            liveSteps = event.steps ?? []
            liveWaits = event.waits == true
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

    @discardableResult func reconcileLaunch() -> Bool {
        guard !moreAvailable, let first = items.first(where: { !$0.isLocal && $0.kind == .user }),
              let nonce = store?.launchEcho(first, in: id) else { return false }
        removeLocal(nonce)
        return true
    }

    // Ordinary upserts do not change the order of the record. Echoes,
    // snapshots and older pages still go through the complete reconciliation.
    private func upsert(_ batch: [FeedItem]) -> Bool {
        #if DEBUG
        if rebuildDeltas { return false }
        #endif
        guard !retired else { return false }
        let locals = content.count - positions.count
        if batch.contains(where: { $0.kind == .user || positions[$0.id].map { content[$0].kind == .user } == true }),
           locals > 0 || store?.matchedItems(in: id).isEmpty == false { return false }
        var insertion = recordedEnd
        var first = content.count
        for var row in batch {
            #if DEBUG
            visits += 1
            #endif
            if row.kind == .user {
                if row.nonce == nil { row.nonce = store?.sentNonce(row, in: id) }
            }
            if row.isSaid { users += 1 }
            if let index = positions[row.id] {
                if content[index].isSaid { users -= 1 }
                if let settled, let at = content[index].at, at <= settled.through { self.settled = nil }
                content[index] = row
                first = min(first, index)
            } else {
                while insertion < content.count, row.follows(content[insertion]) { insertion += 1 }
                positions[row.id] = insertion
                first = min(first, insertion)
                content.insert(row, at: insertion)
                insertion += 1
            }
        }
        if !batch.isEmpty {
            recordedEnd = insertion
            if locals > 0 { markOpenings(from: insertion) }
            noteTimes(from: first)
            changedFrom = first
            revision += 1
        }
        return true
    }

    // Apply a whole batch before publishing it. A repeated upsert of an old
    // user item must never consume a second, identical local message.
    private func merge(_ batch: [FeedItem], snapshot: Bool, sameGeneration: Bool, prepend: Bool = false) {
        let moved = prepend ? [:] : store?.correctPictures(batch, in: id) ?? [:]
        if !snapshot, !prepend, moved.isEmpty, upsert(batch) { return }
        #if DEBUG
        visits += items.count
        #endif
        // An older page checks positions below before it can match an echo.
        let known: Set<String> = sameGeneration && !prepend ? Set(items.compactMap { row in
            #if DEBUG
            knownVisits += 1
            #endif
            return row.isLocal ? nil : row.id
        }) : []
        var merged = snapshot ? items.filter(\.isLocal) : items
        for (old, nonce) in moved where !snapshot {
            guard let index = positions[old], merged[index].nonce == nonce else { continue }
            merged[index] = merged[index].withoutOutcome
            merged[index].nonce = nil
        }
        if prepend {
            // A delta may have brought a newer value at the end before
            // the page brings its place. Move it without echoing it twice.
            let moves = Set(batch.map(\.id))
            merged.removeAll { !$0.isLocal && moves.contains($0.id) }
        }
        var indices: [String: Int] = [:]
        for (index, row) in merged.enumerated() where !row.isLocal { indices[row.id] = index }
        var insertion = (merged.lastIndex { !$0.isLocal } ?? -1) + 1
        var older: [FeedItem] = []
        var echoed = !moved.isEmpty
        var firstUser = !moreAvailable && (snapshot || prepend || !items.contains { !$0.isLocal && $0.kind == .user })
        for var row in batch {
            if prepend, let index = positions[row.id] {
                older.append(items[index])
                if items[index].kind == .user { firstUser = false }
                continue
            }
            var match: String?
            if row.kind == .user {
                if firstUser { match = store?.launchEcho(row, in: id); firstUser = false }
                if match == nil, row.nonce != nil || !known.contains(row.id) {
                    match = store?.echo(row, in: id, older: prepend)
                }
            }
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
        if prepend && firstUser && reconcileLaunch() { echoed = true }
        if retired { trimHistory() }
        if echoed { store?.didEcho(in: id) }
    }

    deinit {
        if let page { for reader in page.readers.values { reader.resume(returning: false) } }
        for request in details.values { request.resume.resume(throwing: LinkIssue.disconnected) }
        for request in workerDetails.values { request.resume.resume(throwing: LinkIssue.disconnected) }
        for question in questions.values { question.resume.resume(throwing: LinkIssue.disconnected) }
    }
}

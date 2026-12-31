import Foundation
import Observation
import SwiftUI

@MainActor @Observable final class AppStore {
    enum Link: Equatable {
        case none, connecting, online(Route), waiting(since: Date), refused(String)
    }

    struct Route: Equatable {
        var kind: Kind
        var rtt: Int
        enum Kind: String { case direct, relay, unknown }
    }

    private(set) var link: Link = .none
    /// The same without the measured delay, for everything that is drawn. The delay changes with
    /// every heartbeat, and a menu whose screen is drawn anew under the finger loses the tap.
    private(set) var steadyLink: Link = .none
    private(set) var waitingReason: String?
    private(set) var pairedAddress: String?
    // A reader of one session need not follow the others.
    @ObservationIgnored private var cardsByID: [SessionID: SessionCard] = [:]
    private subscript(session id: SessionID) -> SessionCard? {
        get { access(keyPath: \.[session: id]); return cardsByID[id] }
        set { withMutation(keyPath: \.[session: id]) { cardsByID[id] = newValue } }
    }
    private(set) var sessions: [SessionCard] = [] {
        didSet {
            var removed = Set(cardsByID.keys)
            for card in sessions {
                removed.remove(card.id)
                if cardsByID[card.id] != card { self[session: card.id] = card }
            }
            for id in removed { self[session: id] = nil }
        }
    }
    private(set) var drafts: Set<SessionID> = []
    private(set) var pairing = UUID()
    /// As the Mac calls itself, and as the user calls it here.
    private(set) var host: String?
    private(set) var name: String?
    private(set) var leftovers: [Leftover] = []
    private(set) var stuck: [SessionID: Stuck] = [:]
    /// The same one by one, also of sessions that are gone. The answer to a notice says so itself.
    private(set) var lost: [SessionID: [LostSend]] = [:]
    /// What Herdr does not give any more, as the Mac says it.
    private(set) var herdrLoss: HerdrLoss?
    var taskDraft: String = "" {
        didSet {
            guard taskDraft != (record.taskDraft ?? "") else { return }
            record.taskDraft = taskDraft.isEmpty ? nil : taskDraft
            if taskDraft.isEmpty { taskPlan = nil; record.taskID = nil } else { record.nameTask() }
            conversations[Self.legacyTask]?.setStoredDraft(taskDraft)
            scheduleDraftSave()
        }
    }
    /// What it is meant for, and the texts that wait beside it. See `TaskPlan`.
    var taskPlan: TaskPlan? {
        didSet {
            guard taskPlan != record.taskPlan else { return }
            record.taskPlan = taskPlan
            scheduleDraftSave()
        }
    }
    private(set) var otherTasks: [TaskDraft] = []
    /// The text in the panel with its name.
    var task: TaskDraft? { record.task }
    /// Folders of old conversations. True: said on this connection, so their names are still good.
    private(set) var recentFolders: [RecentFolder] = []
    private(set) var knowsFolders = false { didSet { if !knowsFolders { browsed = [] } } }
    /// Found by walking there, since the refs count. The Mac's own list has only folders with a conversation.
    @ObservationIgnored private var browsed: [RecentFolder] = []
    private static let legacyTask = "new task"
    @ObservationIgnored private var draftTimer: LinkTimer?
    @ObservationIgnored private var readTimer: LinkTimer?
    @ObservationIgnored private var orphanedIDs = Set<SessionID>()
    private(set) var usage: [Usage] = []
    @ObservationIgnored private var usageReset: LinkTimer?
    private(set) var hasInbox = false
    private(set) var inboxAt: Date? {
        didSet { if (oldValue == nil) != (inboxAt == nil) { hasInbox = inboxAt != nil } }
    }
    private(set) var isDemo = false
    private(set) var isRestoring = true
    private(set) var storageIssue: String?
    private(set) var launchIssues: [LaunchIssue] = []
    private(set) var restoredStarts: [String: LaunchIntent] = [:]
    /// What the Mac can do. What it said last counts while it is away.
    private(set) var abilities: Set<String> = []
    private var receivedWelcome = false
    private(set) var macBuild: MacBuild?
    var hasHistory: Bool { abilities.contains("history") }
    /// It looks for unsent text in the editor before it closes one of several.
    var closesSeveral: Bool { isDemo || abilities.contains("close.clean") }
    var readsUsage: Bool { abilities.contains("usage.refresh") }
    /// Its settings, and what new sessions start with.
    private(set) var look: MacLook?
    @ObservationIgnored private var calls: [String: (answer: (HostMessage?) -> Void, timer: LinkTimer, picture: Bool)] = [:]
    /// Changes of a session. Without a timer one waits for the end of the turn.
    @ObservationIgnored private var engineCalls: [String: (id: SessionID, heard: (HostMessage?) -> Void, timer: LinkTimer?)] = [:]
    /// How pages of the Mac get here. Asked for with every connection, so that a
    /// tap on a link never has to wait for it.
    private(set) var webLease: WebLease? { didSet { if webLease != nil { desk.advance() } } }
    /// Nil until the Mac has said what it can do.
    private(set) var hasWeb: Bool?
    /// Other names of the Mac. They stay while it is away.
    private(set) var webHosts: [String] = []
    /// Ports of the Mac where something is listening, while a page is open.
    private(set) var webPorts: Set<Int> = []
    /// The Mac has named them, also when there are none.
    private(set) var knowsWebPorts = false
    @ObservationIgnored var webChanged: (() -> Void)?
    private(set) var cleared: [String: ClearedCrew] = [:]
    /// What the assistants can be told by name. The last ones are kept, so that they are there at once.
    private(set) var commandLists: [SessionID: CommandList] = [:]
    /// Nil until the Mac has said whether it can list them.
    private(set) var hasCommands: Bool?
    /// Asked for once in an opening of a session, and again when another assistant is there.
    @ObservationIgnored private var askedCommands: (id: SessionID, agent: AgentKind)?
    /// What the user had said when a turn was stopped, until the next message has its answer.
    private struct Interruption {
        let nonce: String
        let agent: AgentKind
        var key: String?
        let turnAt: Int64
        let prompt: String
        let text: String
        var confirmed = false
    }
    @ObservationIgnored private var interrupted: [SessionID: Interruption] = [:]
    private var read: [SessionID: String] = [:]
    @ObservationIgnored private var firstCutoff: [String: Int64] = [:]
    @ObservationIgnored private(set) var clockOffset: Int64 = 0
    /// A stale inbox hides the buttons. Keep only the identity of the wait.
    @ObservationIgnored private var waitingFor: [SessionID: String] = [:]
    /// Files of the drafts, and by nonce those of messages that have left.
    private(set) var chosen: [SessionID: [Attachment]] = [:]
    private(set) var sentFiles: [String: SentFiles] = [:]
    /// How many files each draft has. Changes only with the number, for the list of sessions.
    private(set) var draftFiles: [SessionID: Int] = [:]
    @ObservationIgnored private var sentExpiry: Int64?
    /// Nil until the Mac has said whether it takes files, now or the last time.
    private(set) var hasFiles: Bool?
    @ObservationIgnored private(set) lazy var desk = FileDesk(store: self)
    @ObservationIgnored private var stay: UIBackgroundTaskIdentifier?
    @ObservationIgnored var reopened: ((SessionID, SessionID) -> Void)?
    var focus: SessionID? {
        didSet {
            guard focus != record.focus else { return }
            if focus != nil { record.reopenedFocus = nil }
            if let old = record.focus, focus != nil || card(old) != nil {
                record.reopenedFocus = nil
                for nonce in (record.launches ?? [:]).keys where record.launches?[nonce]?.reopen == old {
                    record.launches?[nonce]?.followReopen = false
                }
            }
            record.focus = focus
            persist()
        }
    }

    let phone: PhoneSettings
    @ObservationIgnored weak var snags: Snags?
    // Unlike the other abilities this one must come from the current socket.
    @ObservationIgnored private(set) var offersSnags = false
    let node: NodeOwner
    private(set) var usingWay: ConnectionWay? { didSet { if usingWay != oldValue { tendNode() } } }
    private(set) var attemptingWay: ConnectionWay = .external
    var fallingBack: Bool { usingWay == .external && phone.connectionWay == .builtIn }
    @ObservationIgnored private var preferOld = false
    @ObservationIgnored private var tryGranted = false
    @ObservationIgnored private var refusedID: String?
    @ObservationIgnored private var nodeDeadline: Date?
    private let externalAvailable: () -> Bool
    private let makeEmbedded: @MainActor (PrivateMac, UInt64) -> LiveSocket
    let clock: LinkClock
    /// Stands before the id of every session of this Mac, on the phone alone. Empty for the first one.
    let scope: String
    /// The record on the phone was read, or there is none.
    @ObservationIgnored var restored: (() -> Void)?
    @ObservationIgnored private var shrink: LinkTimer?
    /// The system stops the app in a moment.
    func part() {
        connection.part()
        tendNode()
    }

    /// Something runs here, or somebody waits for the user.
    var isBusy: Bool { hasOutgoing || sessions.contains { $0.state == .working || $0.state == .needsYou || ($0.crew?.running ?? 0) > 0 || ($0.background ?? 0) > 0 } }
    /// A message is on its way. The record itself is not observed.
    private(set) var hasOutgoing = false
    /// The Mac cannot see its own terminals now. What it says about them is old.
    var isUnsure: Bool { connection.isUnsure }
    @ObservationIgnored private var isTended = true
    @ObservationIgnored private var wantsLook = false
    @ObservationIgnored private var asksLook = false

    /// See `Connection.lingers`.
    @ObservationIgnored var lingers: () -> TimeInterval? = { 3 }
    /// Something that was there has ended: a pairing or the demo.
    @ObservationIgnored var ended: (() -> Void)?
    private let disk: CoreDisk
    private let connection: Connection
    private let factory: (PrivateMac) -> LiveSocket
    @ObservationIgnored private var demo: DemoHost?
    @ObservationIgnored private var conversations: [SessionID: Conversation] = [:]
    @ObservationIgnored private var terminals: [SessionID: TerminalLink] = [:]
    @ObservationIgnored private var feed: Conversation?
    @ObservationIgnored private var subscribedID: SessionID?
    @ObservationIgnored private var interruptedFeed: FeedRequest?
    @ObservationIgnored private var feedTimer: LinkTimer?
    @ObservationIgnored private var feedPaused = false
    @ObservationIgnored private var surface: TerminalLink?
    @ObservationIgnored private var terminalView = 0
    @ObservationIgnored private var record = PhoneRecord(address: "")
    @ObservationIgnored private var cache = InboxCache(address: "")
    @ObservationIgnored private var cacheTimer: LinkTimer?
    @ObservationIgnored private var lastCache: Date?
    @ObservationIgnored private var peekPending = false
    @ObservationIgnored private var peekTimer: LinkTimer?
    @ObservationIgnored private var lastPeek: Date?
    @ObservationIgnored private var peekRequests: [SessionID: String] = [:]
    @ObservationIgnored private var expiration: LinkTimer?
    @ObservationIgnored private var incarnation = UUID()
    @ObservationIgnored private var inFlight: [SessionID: String] = [:]
    @ObservationIgnored private var queriedSends = Set<String>()
    /// Who asked for a waiting message back, by the name of the message.
    @ObservationIgnored private var recalls: [String: (RecallEnd) -> Void] = [:]
    @ObservationIgnored private var preparing = Set<String>()
    /// Being written to the disk before it goes out, for the first time or once more. The Mac cannot
    /// know these yet, so nobody may ask it what has become of them.
    @ObservationIgnored private var storing = Set<String>()
    @ObservationIgnored private var awaitingResult: [String: LinkTimer] = [:]
    // Polls belong to a connection. The limit on an action survives it.
    @ObservationIgnored private var actionDeadlines: [String: LinkTimer] = [:]
    @ObservationIgnored private var actions: [String: Pending] = [:]
    @ObservationIgnored private var launchHandles: [String: Pending] = [:]
    @ObservationIgnored private var preparingLaunch = Set<String>()
    @ObservationIgnored private var checkingLaunch = Set<String>()
    /// Orders of this connection that nobody has asked about yet: an answer to one of them is about the order itself.
    @ObservationIgnored private var freshOrders = Set<String>()
    /// Another one after every break.
    var line: UUID { incarnation }
    @ObservationIgnored private var backoff: [String: Int] = [:]
    @ObservationIgnored private var writeVersion = 0
    @ObservationIgnored private var journalDirty = false
    /// Sessions that are being closed. Queued messages for them wait: when the
    /// session is gone they are leftovers, otherwise they go on.
    @ObservationIgnored private var closes: [String: (id: SessionID, timer: LinkTimer?)] = [:]
    @ObservationIgnored private var webRequest: String?
    @ObservationIgnored private var webTimer: LinkTimer?
    @ObservationIgnored private var watchesWeb = false
    @ObservationIgnored private var webFiles: [String: (answer: (Result<WebFile, WebFileProblem>) -> Void, timer: LinkTimer)] = [:]
    @ObservationIgnored private var pendingPair: PrivateMac?

    init(clock: LinkClock? = nil, path: LinkPath? = nil, disk: CoreDisk? = nil,
         phone: PhoneSettings? = nil, driver: NodeDriver? = nil, scope: String = "",
         externalAvailable: @escaping () -> Bool = {
             if case .ready = PhoneNetwork.now { return true }
             return false
         },
         makeEmbedded: @escaping @MainActor (PrivateMac, UInt64) -> LiveSocket = { EmbeddedSocket($0, owner: $1) },
         jitter: @escaping () -> Double = { Double.random(in: -1.5...1.5) },
         factory: ((PrivateMac) -> LiveSocket)? = nil) {
        let clock = clock ?? SystemLinkClock()
        self.clock = clock
        self.scope = scope
        _ = Self.sweep
        self.phone = phone ?? PhoneSettings()
        self.externalAvailable = factory != nil && driver == nil ? { true } : externalAvailable
        self.makeEmbedded = makeEmbedded
        // Fixtures and rehearsals with an injected transport never start a real node.
        node = NodeOwner(clock: clock, driver: driver ?? (factory == nil ? NativeNode() : DisabledNode()))
        self.disk = disk ?? ProtectedDisk()
        self.factory = factory ?? { PrivateSocket($0) }
        let path = path ?? SystemLinkPath()
        connection = Connection(clock: clock, path: path, jitter: jitter)
        (path as? SystemLinkPath)?.availability = { [weak self] in self?.snags?.path($0) }
        connection.interrupted = { [weak self] issue in
            if let self, self.hasFreshInbox { self.snags?.lost(self, reason: issue) }
        }
        connection.hello = { [weak self] in
            guard let self, self.wantsFeed else { return nil }
            return self.subscribeFeed()
        }
        connection.returningFeed = { [weak self] in
            guard let self, self.feedPaused else { return nil }
            return self.subscribeFeed()
        }
        connection.changed = { [weak self] link in
            guard let self else { return }
            let reason = self.connection.waitingForHerdr ? "Mac 上的 Herdr 没有回应，正在重试" : nil
            if self.waitingReason != reason { self.waitingReason = reason }
            self.link = link
            var steady = link
            if case .online(var route) = link { route.rtt = 0; steady = .online(route) }
            if self.steadyLink != steady { self.steadyLink = steady }
        }
        connection.established = { [weak self] in self?.established() }
        connection.connected = { [weak self] in self?.connected() }
        connection.disconnected = { [weak self] in self?.disconnected() }
        connection.received = { [weak self] event in self?.receive(event) }
        connection.hasFreshInbox = { [weak self] in self?.hasFreshInbox == true }
        connection.carries = { [weak self] in self?.carriesFiles == true }
        connection.expectsLargeReply = { [weak self] in
            guard let self else { return false }
            return (self.feed?.id == self.subscribedID && self.feed?.expectsLargeReply == true) || self.calls.values.contains(where: \.picture)
        }
        connection.lingers = { [weak self] in self.map { $0.lingers() } ?? 3 }
        connection.pathChanged = { [weak self] in
            // Let the pong decide whether the external line needs replacing.
            self?.preferOld = self?.usingWay == .external
            self?.nodeDeadline = nil
            self?.node.pathChanged()
        }
        connection.handshakeLimit = { [weak self] in
            guard let self, self.attemptingWay == .builtIn, let end = self.nodeDeadline else { return 12 }
            return max(0, end.timeIntervalSince(self.clock.now))
        }
        connection.lost = { [weak self] status in self?.lostWay(status) ?? false }
        self.phone.follow(self) { [weak self] in self?.selectWay() }
        node.changed = { [weak self] in self?.nodeChanged() }
        node.approved = { [weak self] in self?.preferOld = false }
        node.remember = { [weak self] id in
            guard let self, self.pairedAddress != nil, !self.isDemo else { return }
            self.record.embeddedID = id
            self.persist()
        }
        restore()
    }

    private func restore() {
        isRestoring = true
        let token = incarnation
        disk.load(prepare: { [weak self] saved in
            // Only the approved node can warm up. Hello still needs the restored feed and cursor.
            guard let self, self.incarnation == token, self.isRestoring, self.prefersNode,
                  let grant = saved.embeddedID, let mac = PrivateMac(saved.address),
                  self.pendingPair == nil || self.pendingPair == mac else { return }
            self.node.start(grant: grant)
        }) { [weak self] saved, cached in
            guard let self, self.incarnation == token else { return }
            if !self.prefersNode { self.node.stop() }
            let requested = self.pendingPair
            self.pendingPair = nil
            guard var saved, let mac = PrivateMac(saved.address),
                  requested == nil || requested == mac else {
                // The phone may only have been locked, or somebody's words are broken. Nothing is written over them.
                self.isRestoring = false
                self.isUnread = saved.flatMap { PrivateMac($0.address) } == nil && self.disk.hasRecord
                if let requested { self.pair(requested) }
                self.restored?()
                return
            }
            self.isUnread = false
            // Written while it was still being read.
            var isJoined = saved.trimNoticeReceipts(now: self.clock.now)
            if let early = self.record.taskDraft, !early.isEmpty, early != saved.taskDraft {
                saved.taskDraft = [saved.taskDraft, early].compactMap { $0 }.joined(separator: "\n")
                isJoined = true
            }
            let oldTask = saved.drafts.removeValue(forKey: Self.legacyTask)
            saved.recipients?[Self.legacyTask] = nil
            for id in (saved.recipients ?? [:]).keys where saved.drafts[id] == nil && saved.returned?[id] == nil && !saved.hasFiles(id) {
                saved.recipients?[id] = nil
            }
            if let oldTask, !oldTask.isEmpty, saved.taskDraft != oldTask {
                saved.taskDraft = [oldTask, saved.taskDraft].compactMap { $0 }.joined(separator: "\n")
            }
            saved.nameTask()
            let composing = Array((saved.returned ?? [:]).keys)
            for id in composing { saved.finishComposition(in: id) }
            // An old unbound or shell-bound row cannot authorize a new write.
            // An attempted send can still be settled via its original nonce.
            var isolated = false
            for index in saved.outbox.indices {
                let item = saved.outbox[index]
                guard item.active, item.agent == nil || item.agent == .shell else { continue }
                if item.attemptedAt == nil {
                    saved.outbox[index].delivery = .failed("无法确认原来的助手，请核对后再发送")
                } else {
                    saved.outbox[index].delivery = .unknown
                    saved.outbox[index].checkingOutcome = true
                }
                isolated = true
            }
            // Nobody waits for the end of that turn any more.
            for index in saved.outbox.indices where saved.outbox[index].afterStop == true && saved.outbox[index].active {
                saved.outbox[index].afterStop = nil
                let reason = "还没等到打断的结果，这一条没有发出去"
                saved.outbox[index].delivery = .failed(reason)
                saved.finishClear(saved.outbox[index].nonce, failure: reason)
                isolated = true
            }
            saved.lostLaunchRecipients()
            self.record = saved
            self.restoredStarts = (saved.launches ?? [:]).filter { !$0.value.created && $0.value.overdue != true }
            self.noteOutgoing()
            self.updateTaskDraft()
            for nonce in (saved.answers ?? [:]).keys {
                self.actions[nonce] = Pending()
                self.watchAction(nonce)
            }
            self.drafts = Set(saved.drafts.compactMap { $0.value.isEmpty ? nil : $0.key })
            self.launchIssues = saved.launchIssues ?? []
            self.cleared = saved.cleared ?? [:]
            self.pairedAddress = saved.address
            self.host = saved.host
            self.name = saved.name
            self.read = saved.read
            if let cached, cached.address == saved.address {
                self.cache = cached
                self.sessions = cached.sessions
                if saved.sentRecipients == nil, let sent = saved.sent {
                    self.record.sentRecipients = sent.compactMapValues { file in
                        file.row == nil ? nil : self.feedRecipient(in: file.id)
                    }
                    isolated = true
                }
                self.bindRecipients()
                self.noteFirstSightings()
                self.showUsage(cached.usage)
                self.abilities = cached.abilities ?? []
                self.macBuild = cached.macBuild ?? (cached.abilities == nil ? nil : .legacy)
                self.look = cached.look
                self.inboxAt = cached.inboxAt
                self.commandLists = cached.commands ?? [:]
                self.hasFiles = cached.takesFiles
            } else {
                self.cache = InboxCache(address: saved.address)
            }
            self.restoreLaunches()
            self.reconcileCache()
            self.refreshStuck()
            if self.cleanFiles() { isolated = true }
            for (id, chat) in self.conversations {
                chat.restore(draft: self.storedDraft(id), feed: self.cache.feeds[id],
                             locals: self.record.outbox.filter { $0.id == id })
            }
            self.focus = saved.focus
            if let id = saved.focus {
                let current = self.conversation(id)
                if self.sessions.first(where: { $0.id == id })?.agent != .shell { self.feed = current }
            }
            self.expireMessages()
            if oldTask != nil || !composing.isEmpty || isolated || isJoined { self.persist() }
            self.isRestoring = false
            self.restored?()
            // The shelf can have set aside a duplicate while the record was being read.
            guard self.incarnation == token, !self.isResting else { return }
            self.connect(mac)
        }
    }

    func pair(_ address: String) throws {
        guard let mac = PrivateMac(address) else { throw LinkIssue.address }
        if isRestoring { pendingPair = mac; return }
        if isDemo {
            reset()
            pendingPair = mac
            restore()
        } else {
            pair(mac)
        }
    }

    private func pair(_ mac: PrivateMac) {
        if pairedAddress != mac.address {
            guard !isUnread else { storageIssue = LinkIssue.storage.localizedDescription; return }
            reset()
            do { try disk.erase() }
            catch { storageIssue = "无法清除之前的本地数据，请检查手机存储后重试"; return }
            pairedAddress = mac.address
            record = PhoneRecord(address: mac.address)
            noteOutgoing()
            record.web = UUID()
            cache = InboxCache(address: mac.address)
            persist()
        }
        connect(mac)
    }

    private func connect(_ mac: PrivateMac) {
        preferOld = false
        tryGranted = false
        refusedID = nil
        nodeDeadline = nil
        if prefersNode { node.start(grant: record.embeddedID) }
        connection.start(monitor: true) { [weak self] in self?.makeSocket(mac) }
    }

    private var prefersNode: Bool { phone.connectionWay == .builtIn && node.available && !isDemo }

    private func selectWay() {
        guard !isDemo, !isResting, let address = pairedAddress, let mac = PrivateMac(address) else { return }
        if prefersNode, usingWay == .external, record.embeddedID == nil {
            // Keep the authenticated primary in place for enrollment.
            node.start(grant: nil)
            tendNode()
            return
        }
        connection.stop()
        if !prefersNode { node.stop() }
        connect(mac)
    }

    // A refusal forgets the grant. Only the same identity may check whether the Mac now allows it.
    private var checkingGrant: Bool { refusedID != nil && node.identity == refusedID }

    private func makeSocket(_ mac: PrivateMac) -> LiveSocket? {
        defer { tendNode() }
        if prefersNode, !preferOld { node.wake() }
        let waiting = record.embeddedID != nil && node.state == .starting
        if prefersNode, !preferOld, node.usable || tryGranted || waiting || checkingGrant {
            attemptingWay = .builtIn
            if nodeDeadline == nil { nodeDeadline = clock.now.addingTimeInterval(8) }
            guard let owner = node.owner, node.identity != nil else { return nil }
            return scoped(makeEmbedded(mac, owner))
        }
        nodeDeadline = nil
        attemptingWay = .external
        // A previous embedded preference can survive an external-only update.
        // Gate automatic fallback even when this binary has no native module.
        guard phone.connectionWay == .external || externalAvailable() else { return nil }
        return scoped(factory(mac))
    }

    private func scoped(_ socket: LiveSocket) -> LiveSocket { scope.isEmpty ? socket : ScopedSocket(socket, scope: scope) }

    private func established() {
        guard !isDemo else { return }
        nodeDeadline = nil
        refusedID = nil
        usingWay = attemptingWay
        if attemptingWay == .builtIn, let id = node.identity {
            tryGranted = false
            if !node.usable { node.accept(id) }
        }
    }

    private func lostWay(_ status: Int?) -> Bool {
        nodeDeadline = nil
        guard prefersNode else { return false }
        if attemptingWay == .builtIn {
            tryGranted = false
            if status == 403 {
                refusedID = node.identity
                node.refused()
            }
            preferOld = externalAvailable()
            return preferOld
        }
        // Failure of both paths uses Connection's existing retry backoff.
        preferOld = false
        return node.usable || node.sleeping && node.state == .ready
    }

    private func nodeChanged() {
        guard prefersNode, pairedAddress != nil else { return }
        tryGranted = false
        if node.usable || checkingGrant {
            guard usingWay != .builtIn, !preferOld else { return }
        } else {
            guard attemptingWay == .builtIn else { return }
        }
        connection.restart()
    }

    func confirmNode(_ candidate: NodeOwner.Confirmation) {
        guard prefersNode, usingWay == .external else { return }
        if node.sleeping, candidate == node.candidate {
            node.wake { [weak self] in self?.confirmNode(candidate) }
            return
        }
        node.confirm(candidate) { [weak self] in self?.write($0) == true }
    }

    func tryNode() {
        guard prefersNode, node.identity != nil, let address = pairedAddress, let mac = PrivateMac(address) else { return }
        if node.sleeping {
            node.wake { [weak self] in self?.tryNode() }
            return
        }
        preferOld = false
        tryGranted = true
        nodeDeadline = nil
        connection.start(monitor: true) { [weak self] in self?.makeSocket(mac) }
    }

    func forget() {
        guard !isUnread else { return }
        reset()
        do { try disk.erase() }
        catch { storageIssue = "无法清除本地数据，请解锁手机后重试" }
    }

    /// Empty: as the Mac calls itself.
    func rename(to name: String) {
        let name = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(40))
        guard pairedAddress != nil, !isDemo else { return }
        self.name = name.isEmpty ? nil : name
        record.name = self.name
        persist()
    }

    /// The first of its names on the local network, without the ending.
    private func noteHost(_ hosts: [String]) {
        guard let found = hosts.first(where: { $0.hasSuffix(".local") }).map({ String($0.dropLast(6).prefix(63)) }), !found.isEmpty, found != host else { return }
        host = found
        record.host = found
        persist()
    }

    private func reset() {
        pairing = UUID()
        if pairedAddress != nil || isDemo { ended?() }
        host = nil
        name = nil
        draftTimer = nil
        readTimer = nil
        journalDirty = false
        orphanedIDs.removeAll()
        leftovers = []
        stuck = [:]
        lost = [:]
        herdrLoss = nil
        recalls = [:]
        incarnation = UUID()
        connection.stop()
        snags?.forgotten(self)
        node.stop()
        attemptingWay = .external
        nodeDeadline = nil
        for pending in actions.values { pending.settle(.unknown) }
        actions.removeAll()
        actionDeadlines.removeAll()
        launchHandles.removeAll()
        restoredStarts.removeAll()
        closes.removeAll()
        launchIssues = []
        abilities = []
        macBuild = nil
        look = nil
        preparingLaunch.removeAll()
        backoff.removeAll()
        awaitingResult.removeAll()
        for chat in conversations.values { chat.invalidate() }
        for terminal in terminals.values { terminal.invalidate() }
        conversations.removeAll()
        terminals.removeAll()
        feed = nil
        surface = nil
        expiration = nil
        sentExpiry = nil
        cacheTimer = nil
        lastCache = nil
        lastPeek = nil
        demo = nil
        isDemo = false
        isRestoring = false
        pendingPair = nil
        pairedAddress = nil
        record = PhoneRecord(address: "")
        noteOutgoing()
        updateTaskDraft()
        recentFolders = []
        knowsFolders = false
        cache = InboxCache(address: "")
        focus = nil
        sessions = []
        drafts = []
        showUsage([])
        inboxAt = nil
        hasReceivedInbox = false
        read = [:]
        firstCutoff = [:]
        clockOffset = 0
        waitingFor = [:]
        storageIssue = nil
        cleared = [:]
        webHosts = []
        commandLists = [:]
        interrupted = [:]
        hasFiles = nil
        desk.reset()
        publishFiles()
        endCommands()
        endWeb()
    }

    func startDemo(latency: Duration, state: DemoState = .normal) {
        if !isDemo { flush() }
        reset()
        isDemo = true
        let host = DemoHost(clock: clock, latency: latency, state: state)
        demo = host
        if state == .full {
            record.setDraft("再检查一下上次构建的日志，特别是离线测试。", in: "term_slow",
                            for: DraftRecipient(agent: .agy, key: "demo-term_slow", title: "复查历史构建"))
            publishDraft("term_slow")
        }
        connection.start(monitor: false) { host.makeSocket() }
    }

    func endDemo() {
        guard isDemo else { return }
        reset()
        restore()
    }

    func simulateDemoDisconnect() { demo?.disconnect() }
    func simulateDemoStale(_ stale: Bool = true) { demo?.setStale(stale) }

    @ObservationIgnored private var inboxRequest: String?
    var refreshed: Bool { hasFreshInbox && inboxRequest == nil }
    var linkWait: Connection.Wait? { connection.visibleWait }
    var isDialing: Bool { connection.isDialing }

    func refresh() {
        // The refusal guide can ask again before the last dial has answered.
        guard !connection.isDialing else { return }
        if isConnected, hasWeb != nil, abilities.contains("inbox.refresh") {
            let nonce = UUID().uuidString
            inboxRequest = nonce
            if write(PhoneMessage(type: "inbox.refresh", nonce: nonce)) { return }
        }
        // The refusal guide must not undo the fallback selected by lostWay.
        preferOld = preferOld && checkingGrant && externalAvailable()
        nodeDeadline = nil
        node.retryIfNeeded()
        connection.restart()
    }

    /// There is a record that could not be read. Its folder is closed until it can.
    private(set) var isUnread = false
    @ObservationIgnored private var rereads = 0

    /// Which Mac it is, or is going to be once its folder was looked at.
    var goal: String? { pairedAddress ?? pendingPair?.address }

    /// Something of the user is only here: words, files, or an order that nobody has confirmed.
    var holdsWords: Bool {
        !taskDraft.isEmpty || !otherTasks.isEmpty || !drafts.isEmpty || !launchIssues.isEmpty || !leftovers.isEmpty || !record.outbox.isEmpty
            || record.launches?.isEmpty == false || record.answers?.isEmpty == false || record.returned?.isEmpty == false || record.attached?.isEmpty == false
    }

    /// The same Mac was paired twice. Only marks without a conversation key use the folder's prefix.
    func keepDetails(of other: AppStore, newer: Bool) -> Bool {
        guard !isUnread, !other.isUnread, let pairedAddress, pairedAddress == other.pairedAddress else { return false }
        guard other.name != nil || !other.read.isEmpty || other.record.unmarkedKeys?.isEmpty == false else { return true }
        if let label = other.name, !label.isEmpty, newer || name?.isEmpty != false {
            record.name = label
            name = label
        }
        for (key, mark) in other.read {
            let here = key.hasPrefix("conversation ") ? key : scope + key.dropFirst(other.scope.count)
            if record.read[here]?.isEmpty != false || newer && !mark.isEmpty { record.read[here] = mark }
        }
        if let known = other.record.unmarkedKeys {
            record.unmarkedKeys = (record.unmarkedKeys ?? []).union(known)
        }
        read = record.read
        // Keep the source on any failure and retry the merged copy with the next journal save.
        journalDirty = true
        return commit(record)
    }

    /// In one step on disk. True: there it is, and nothing is in between.
    @discardableResult func changeTasks(_ change: (inout PhoneRecord) -> Void) -> Bool {
        var next = record
        change(&next)
        guard commit(next) else { return false }
        updateTaskDraft()
        return true
    }

    /// Nil: the common place, see `PhoneRecord.web`.
    var web: UUID? { record.web }

    @ObservationIgnored private(set) var isResting = false

    /// Known, but it stays quiet, whatever changes on the phone. Nothing of it is touched.
    func rest() {
        isResting = true
        connection.stop()
        node.stop()
    }

    func scene(_ phase: ScenePhase) {
        if phase == .background {
            if feedTimer == nil, !feedPaused { feedTimer = clock.after(3) { [weak self] in self?.pauseFeed() } }
        } else { feedTimer = nil }
        guard phase != .inactive else { return connection.scene(phase) }
        if phase == .active, isUnread, rereads < 2, pairedAddress == nil, !isRestoring, !isDemo { rereads += 1; restore() }
        if phase == .active { isTended = true; node.foreground(true) }
        connection.scene(phase)
        // Its node has to hear of another network for as long as the line stays.
        if phase == .background { tendNode() }
        stayForFiles(phase)
        // A terminal has the size of the phone on the Mac. Not for as long as nobody looks at it.
        if phase == .background, shrink == nil { shrink = clock.after(25) { [weak self] in self?.surface?.detach(release: true) } }
        if phase == .active { shrink = nil }
        if phase == .background { flush() }
        if phase == .active, journalDirty { persist() }
        if phase == .active { expireMessages() }
    }

    private func pauseFeed() {
        feedTimer = nil
        feedPaused = true
        let previous = subscribedID
        subscribedID = nil
        interruptedFeed = nil
        // The reader stays here, including any history above the last two hundred rows.
        feed?.suspend()
        if let previous { connection.closeFeed(previous) }
    }

    private var wantsFeed: Bool { !feedPaused || connection.isInFront || connection.isComing }

    private func subscribeFeed() -> FeedRequest? {
        feedPaused = false
        subscribedID = feed?.id
        interruptedFeed = nil
        return feed?.request
    }

    func conversation(_ id: SessionID) -> Conversation {
        if let current = conversations[id] { return current }
        let chat = makeConversation(id)
        conversations[id] = chat
        return chat
    }

    private func makeConversation(_ id: SessionID) -> Conversation {
        Conversation(id: id, store: self, draft: storedDraft(id), feed: cache.feeds[id],
                     locals: record.outbox.filter { $0.id == id })
    }

    func feedRecipient(in id: SessionID) -> DraftRecipient? {
        cache.sessions.first { $0.id == id }.map { DraftRecipient($0) }
    }

    /// Unresolved work still needs its recovery buttons after a replacement.
    func shows(_ item: OutgoingItem) -> Bool {
        guard item.delivery == .delivered, let current = card(item.id), current.canReceiveDraft else { return true }
        return current.owns(item.recipient)
    }

    func matchesFeed(_ item: OutgoingItem) -> Bool { card(item.id)?.owns(item.recipient) != false }

    func terminal(_ id: SessionID) -> TerminalLink {
        if let current = terminals[id] { return current }
        let terminal = TerminalLink(id: id, store: self)
        terminals[id] = terminal
        return terminal
    }

    private func noteFirstSightings() {
        var loading: [String: Int64] = [:]
        var changed = false
        var remembered = false
        func remember(_ key: String) {
            guard record.unmarkedKeys?.contains(key) != true else { return }
            if record.unmarkedKeys == nil { record.unmarkedKeys = [] }
            record.unmarkedKeys?.insert(key)
            remembered = true
        }
        for card in sessions {
            let key = card.readKey(card.key)
            guard record.read[key] == nil else { continue }
            // Take over a provisional key, or a mark from before the phone knew about keys.
            let old = card.readKey(card.was)
            if card.key != nil, let mark = record.read.removeValue(forKey: old) ?? record.read.removeValue(forKey: card.id) {
                if card.was != nil { remember(old) }
                record.read[key] = mark
                changed = true
                continue
            }
            let cutoff = firstCutoff[key] ?? firstCutoff[old] ?? inboxAt?.linkMilliseconds
            // The screen can arrive before the Mac has read the record. Only a ready feed can be empty.
            guard card.feed == .ready || card.lastItem != nil else {
                if card.canReceiveDraft, card.key != nil { remember(key) }
                loading[key] = cutoff ?? cache.inboxAt?.linkMilliseconds ?? clock.now.linkMilliseconds
                continue
            }
            let isNews = cutoff.map { at in
                card.lastAt.map { $0 + clockOffset > at } ?? !connection.isInFront
            } ?? false
            record.read[key] = isNews ? "" : card.lastItem ?? ""
            changed = true
        }
        firstCutoff = loading
        if changed { read = record.read }
        if changed || remembered { persist() }
    }

    func markRead(_ id: SessionID, following: Bool = false) {
        guard let card = card(id), let last = card.lastItem else { return }
        let key = card.readKey(card.key)
        guard let mark = read[key], mark != last else { return }
        read[key] = last
        record.read = read
        // Live output can advance several times a second. Any other save takes the latest mark too.
        if !following || storageIssue != nil { persist() }
        else if !isDemo, readTimer == nil {
            readTimer = clock.after(20) { [weak self] in self?.persist() }
        }
    }

    #if DEBUG
    @ObservationIgnored var unreadComparisons = 0
    #endif
    func isUnread(_ id: SessionID) -> Bool {
        guard let card = sessions.first(where: {
            #if DEBUG
            unreadComparisons += 1
            #endif
            return $0.id == id
        }) else { return false }
        return isUnread(card)
    }

    func isUnread(_ card: SessionCard) -> Bool {
        guard let last = card.lastItem, let marker = read[card.readKey(card.key)] else { return false }
        return marker != last
    }

    private func dated(_ card: SessionCard) -> SessionCard {
        var card = card
        card.localStart = nil
        guard card.state == .needsYou || card.state == .working else { return card }
        var start = card.stateAt + clockOffset
        if card.state == .needsYou, let previous = cardsByID[card.id], previous.state == .needsYou,
           card.owns(DraftRecipient(previous)), let question = card.prompt,
           let wait = previous.prompt?.waitKey ?? waitingFor[card.id] {
            if previous.prompt.map({ question.sameWait(as: $0) }) ?? (question.waitKey == wait) {
                start = previous.began
            } else if card.stateAt <= previous.stateAt {
                // An older Mac dates a whole succession of questions from the first one.
                start = clock.now.linkMilliseconds
            }
        }
        if start != card.stateAt { card.localStart = start }
        return card
    }

    var accepts: Bool { connection.writable }
    var canAnswer: Bool { accepts && hasFreshInbox }
    private(set) var hasFreshInbox = false
    /// First live list of this pairing since launch. A reconnect does not start the inbox over.
    @ObservationIgnored private(set) var hasReceivedInbox = false
    var isOnline: Bool { accepts }
    /// Also behind other apps, see `Connection.delivers`.
    var delivers: Bool { connection.delivers }
    var isConnected: Bool { connection.isConnected }
    func lingersChanged() {
        guard !connection.isInFront else { return }
        connection.lingersChanged()
        tendNode()
    }

    /// Behind other apps the node only works for a line that goes over it, or is about to.
    private func tendNode() {
        node.idle(usingWay == .external || !connection.isInFront && !connection.isKept && usingWay == nil && attemptingWay == .external)
        let isNeeded = connection.isInFront || (connection.isKept || connection.hasNotice) && (usingWay ?? attemptingWay) == .builtIn
        guard isNeeded != isTended else { return }
        isTended = isNeeded
        node.foreground(isNeeded)
    }
    /// It answers, or it may answer soon.
    var isWithinReach: Bool {
        switch link {
        case .online, .connecting, .waiting: return pairedAddress != nil
        case .none, .refused: return false
        }
    }
    func canRequest(_ id: SessionID) -> Bool { isOnline && feed?.id == id }
    func subscribed(_ chat: Conversation) -> Bool { feed === chat && subscribedID == chat.id }
    @discardableResult func write(_ message: PhoneMessage) -> Bool { connection.send(message) }

    func open(_ chat: Conversation) {
        focus = chat.id
        peekRequests[chat.id] = nil
        guard feed !== chat else { return }
        snags?.open(chat)
        feed?.retire()
        feed = chat
        chat.resume(locals: record.outbox.filter { $0.id == chat.id })
        syncFeed()
        askedCommands = nil
        askCommands()
    }

    func close(_ chat: Conversation) {
        guard feed === chat else { return }
        snags?.close(chat)
        feed = nil
        chat.retire()
        syncFeed()
        peekIfIdle()
    }

    // Navigation can change while hello is on the wire or while the old
    // connection is being probed after returning to the foreground.
    private func syncFeed(reopen: Bool = false) {
        guard delivers else {
            // Even when the pane changed owners we still need the wire id to close it.
            if let subscribedID, reopen || subscribedID != feed?.id, interruptedFeed == nil {
                interruptedFeed = conversations[subscribedID]?.request
            }
            return
        }
        guard wantsFeed, reopen || interruptedFeed != nil || subscribedID != feed?.id else { return }
        let replay = interruptedFeed
        let previous = subscribedID
        if var request = subscribeFeed() {
            if let replay, replay.id == request.id, replay.gen == request.gen { request = replay }
            write(request.opening)
        } else if let previous {
            write(PhoneMessage(type: "feed.close", id: previous))
        }
    }

    func open(_ terminal: TerminalLink) {
        if surface !== terminal { surface?.detach(release: true) }
        surface = terminal
        terminal.attach()
    }

    func owns(_ terminal: TerminalLink) -> Bool { surface === terminal }

    func nextTerminalView() -> Int {
        terminalView += 1
        return terminalView
    }

    func close(_ terminal: TerminalLink) {
        guard surface === terminal else { return }
        surface = nil
        terminal.detach(release: true)
        peekIfIdle()
    }

    private func connected() {
        guard delivers else { return }
        if canAnswer { snags?.fresh(self) }
        snags?.schedule()
        syncFeed()
        askCommands()
        askForLook()
        openWeb()
        surface?.attach()
        expireMessages()
        let pending = Set(actions.keys).union((record.launches ?? [:]).keys)
        queryOutcomes(pending.filter { awaitingResult[$0] == nil && !preparingLaunch.contains($0) && !storing.contains($0) }.sorted())
        let uncertain = record.outbox.filter {
            $0.delivery == .unknown && $0.checkingOutcome == true && awaitingResult[$0.nonce] == nil
        }
        queryOutcomes(uncertain.map(\.nonce))
        for nonce in Array(inFlight.values) where awaitingResult[nonce] == nil && !storing.contains(nonce) {
            queryOutcomes([nonce])
        }
        for id in Set(record.outbox.filter(\.active).map(\.id)) { pump(id) }
        for item in record.outbox where (item.isHeld || item.recall != nil) && !preparing.contains(item.nonce) { askHeld(item.nonce) }
        desk.advance()
        peekIfIdle()
    }

    private func queryOutcomes(_ outstanding: [String]) {
        for offset in stride(from: 0, to: outstanding.count, by: 128) {
            let batch = Array(outstanding.dropFirst(offset).prefix(128))
            for nonce in batch {
                freshOrders.remove(nonce)
                if record.launches?[nonce]?.created == true { checkingLaunch.insert(nonce) }
                // The question can be lost just like the send. Only an answer belongs on disk.
                if inFlight.values.contains(nonce) { queriedSends.insert(nonce) }
                scheduleCheck(nonce)
            }
            write(PhoneMessage(type: "outcome", nonces: batch))
        }
    }

    private func disconnected() {
        offersSnags = false
        receivedWelcome = false
        snags?.disconnected(self)
        hasFreshInbox = false
        knowsFolders = false
        inboxRequest = nil
        record.lostLaunchRecipients()
        nodeDeadline = nil
        usingWay = nil
        node.detached()
        incarnation = UUID()
        subscribedID = nil
        peekPending = false
        peekTimer = nil
        peekRequests.removeAll()
        for index in record.outbox.indices where preparing.contains(record.outbox[index].nonce) {
            record.outbox[index].delivery = .queued
            record.outbox[index].attemptedAt = nil
        }
        preparing.removeAll()
        storing.removeAll()
        inFlight.removeAll()
        queriedSends.removeAll()
        awaitingResult.removeAll()
        preparingLaunch.removeAll()
        checkingLaunch.removeAll()
        freshOrders.removeAll()
        for nonce in Array(calls.keys) { finishCall(nonce, nil) }
        for nonce in Array(engineCalls.keys) { endEngine(nonce, nil) }
        feed?.suspend()
        surface?.detach(release: false)
        endCommands()
        endWeb()
        desk.cut()
        filesMoved()
    }

    private func receive(_ event: HostMessage) {
        switch event.type {
        case "inbox":
            if event.stale == true {
                // The list is old. That Herdr cannot give it any more is not.
                if let loss = event.health?.herdr, herdrLoss != loss { herdrLoss = loss }
                if hasFreshInbox { snags?.lost(self, reason: .unavailable) }
                hasFreshInbox = false
                // A fallback list can fill an empty screen, but cannot confirm
                // a read mark, remove a pane, or refresh the cache timestamp.
                var seen = Set<SessionID>()
                let cards = sessions.isEmpty ? (event.sessions ?? []) : sessions
                sessions = cards.filter { !$0.id.isEmpty && seen.insert($0.id).inserted }.map {
                    var card = $0
                    card.prompt = nil
                    card.menu = nil
                    card.screen = nil
                    card.page = nil
                    return card
                }
                bindRecipients(stale: true)
                for chat in conversations.values { chat.refreshTarget() }
                if cache.sessions.contains(where: { $0.prompt != nil }) {
                    for index in cache.sessions.indices { cache.sessions[index].prompt = nil }
                    scheduleCache(soon: true)
                }
                return
            }
            guard let cards = event.sessions, let usage = event.usage else { return }
            if let nonce = event.nonce, nonce == inboxRequest { inboxRequest = nil }
            let previous = Set(sessions.map(\.id))
            var seen = Set<String>()
            let hadRecord = feed.flatMap { card($0.id) }?.feed == .ready
            let fresh = cards.filter { !$0.id.isEmpty && seen.insert($0.id).inserted }.map(dated)
            if sessions != fresh {
                sessions = fresh
                waitingFor = cardsByID.compactMapValues { $0.state == .needsYou ? $0.prompt?.waitKey : nil }
                followCleared()
            }
            for id in peekRequests.keys {
                guard let owner = feedRecipient(in: id), card(id)?.owns(owner) == true else {
                    peekRequests[id] = nil
                    continue
                }
            }
            for (id, stop) in interrupted {
                guard let current = card(id), current.agent == stop.agent,
                      current.key == stop.key || current.replaces(stop.key, for: stop.agent),
                      current.state != .needsYou, current.state != .working || current.stateAt == stop.turnAt else {
                    interrupted[id] = nil
                    continue
                }
                interrupted[id]?.key = current.key
            }
            // A launch result can arrive before its first card. Only classify
            // recipients that actually existed at the time of this snapshot.
            orphanedIDs = previous.union(seen).union(record.drafts.keys).union(conversations.keys)
            orphanedIDs.formUnion(record.outbox.map(\.id))
            orphanedIDs.formUnion((record.attached ?? [:]).keys)
            orphanedIDs.formUnion((record.answers ?? [:]).values.map(\.id))
            orphanedIDs.subtract(sessions.filter(\.canReceiveDraft).map(\.id))
            bindRecipients()
            let successors = observeClears()
            var reopen = false
            for current in sessions {
                guard let chat = conversations[current.id] else { continue }
                if chat.bindFeed(to: current, previous: cache.sessions.first { $0.id == current.id },
                                 locals: record.outbox.filter { $0.id == current.id }, afterClear: successors.contains(current.id)), feed === chat {
                    reopen = true
                }
            }
            if record.reopenedFocus != nil { followReopenedFocus() }
            refreshLeftovers()
            closes = closes.filter { seen.contains($0.value.id) }
            for (id, chat) in conversations where previous.contains(id) || seen.contains(id) {
                chat.confirmPresence(seen.contains(id))
                chat.refreshTarget()
            }
            noteFirstSightings()
            showUsage(usage)
            inboxAt = clock.now
            if !hasFreshInbox {
                hasFreshInbox = true
                hasReceivedInbox = true
                if accepts { snags?.fresh(self) }
            }
            if hasOutgoing {
                for item in record.outbox where item.active && item.files != nil && item.attemptedAt == nil {
                    _ = returnOversized(item)
                }
            }
            for id in successors { pump(id) }
            if herdrLoss != event.health?.herdr { herdrLoss = event.health?.herdr }
            followHeld()
            followQueue()
            let changed = cache.inboxAt == nil || cache.sessions != sessions || cache.usage != usage
            let questions = cache.sessions.lazy.filter { $0.prompt != nil }
            let promptChanged = changed && (questions.contains { cardsByID[$0.id]?.prompt != $0.prompt }
                || questions.count != sessions.lazy.filter { $0.prompt != nil }.count)
            cache.sessions = sessions
            cache.usage = usage
            cache.inboxAt = inboxAt
            cache.trim()
            // A feed change saves its own tail. Only fill gaps here, e.g. a session
            // that came back into the most recent twelve.
            for id in cache.recent where cache.feeds[id] == nil {
                if let current = conversations[id]?.saved { cache.feeds[id] = current }
            }
            if changed { scheduleCache(soon: promptChanged) }
            askCommands()
            // The Mac stops looking once it has said that there is no record. Codex
            // writes one with its first message, and then somebody has to ask again.
            if reopen || (!hadRecord && feed?.unavailable != nil && feed.flatMap { card($0.id) }?.feed == .ready) {
                syncFeed(reopen: true)
            }
            peekPending = true
            peekIfIdle()
        case "feed.peek":
            guard let id = event.id, let nonce = event.nonce, peekRequests[id] == nonce,
                  id != feed?.id, cache.recent.contains(id),
                  let items = event.items, items.count <= 40 else { return }
            peekRequests[id] = nil
            // Reuse the snapshot and echo rules. An unopened session only needs
            // its bounded cache entry, not a permanently retained conversation.
            let chat = conversations[id] ?? makeConversation(id)
            chat.receive(event)
        case "feed.snapshot", "feed.delta", "feed.page", "feed.detail", "feed.picture", "feed.found", "feed.around", "feed.none", "live", "crew", "crew.detail":
            if feedPaused {
                // A last delta can carry a send's echo. It cannot confirm that the feed is live.
                if event.type == "feed.delta" { feed?.receive(event, awaitingReplay: true) }
                return
            }
            // Keep the old stream in order until we can ask again. One more
            // delta may already be on the wire behind the pong, ahead of the replay.
            if let interruptedFeed {
                if event.type == "feed.delta", event.id == interruptedFeed.id, event.gen == interruptedFeed.gen {
                    conversations[interruptedFeed.id]?.receive(event, awaitingReplay: true)
                }
                return
            }
            if event.type == "feed.none", connection.waitingForHerdr {
                // Reopen with the same cursor on recovery in case the worker
                // dropped the subscription while the pane was unavailable.
                if event.id == subscribedID { subscribedID = nil }
                return
            }
            feed?.receive(event)
            if event.type == "crew", let feed, event.id == feed.id, event.workers != nil, let crew = feed.crew {
                reconcileCleared(crew, in: feed.id)
            }
            peekIfIdle()
        case "result":
            if snags?.reply(event, from: self) == true { return }
            if event.late == true { dropped(event); return }
            result(event)
            peekIfIdle()
        case "history", "folders", "folders.list", "engine", "look.picture", "usage": finishCall(event.nonce, event)
        case "look":
            // Without a nonce nobody asked: it was changed on the Mac.
            if event.nonce == nil { keepLook(event) } else { finishCall(event.nonce, event) }
        case "error":
            if snags?.reply(event, from: self) == true { return }
            guard let nonce = event.nonce, !finishCall(nonce, event) else { return }
            if event.code == "busy", isOutstanding(nonce) {
                // A busy ledger read can only be repeated as a read, even on the next connection.
                if queriedSends.contains(nonce), let index = record.outbox.firstIndex(where: { $0.nonce == nonce && $0.active }),
                   record.outbox[index].checkingOutcome != true {
                    record.outbox[index].checkingOutcome = true
                    persist()
                }
                scheduleCheck(nonce, busy: true)
                return
            }
            feed?.reject(nonce, issue: .unavailable, code: event.code)
        case "term.ready", "term.frame", "term.history", "term.closed", "term.echo":
            surface?.receive(event)
        case "commands": receivedCommands(event)
        case "file.ready", "file.done", "file.error": desk.receive(event)
        case "node.allowed", "node.error":
            if usingWay == .external { node.answer(event) }
        case "welcome":
            let couldWait = keepsForLater
            let build = event.build ?? .legacy
            if macBuild != build { macBuild = build }
            cache.macBuild = event.build
            clockOffset = event.serverAt.flatMap { (1...253_402_300_799_999).contains($0) ? clock.now.linkMilliseconds - $0 : nil } ?? 0
            offersSnags = event.features?.contains("trouble.put") == true
            snags?.schedule()
            node.welcome(offersPermission: usingWay == .external && event.features?.contains("node.allow") == true)
            greetCommands(event)
            greetFiles(event)
            hasWeb = event.features?.contains("web") == true
            openWeb()
            desk.advance()
            greet(Set(event.features ?? []))
            receivedWelcome = true
            // An inbox can bring the connection up before its welcome.
            if hasFreshInbox, !couldWait, keepsForLater {
                for item in record.outbox where item.active && item.later == true && !preparing.contains(item.nonce) {
                    if item.isHeld { askHeld(item.nonce) } else { pump(item.id) }
                }
            }
        case "web.ready", "web.error", "web.ports", "web.file.ready", "web.file.error": receivedWeb(event)
        default: break
        }
    }

    func saveDraft(_ text: String, for id: SessionID) {
        if id == Self.legacyTask { taskDraft = text; return }
        updateDraft(text, for: id)
        scheduleDraftSave()
    }

    private func updateDraft(_ text: String, for id: SessionID) {
        let owner = record.recipients?[id] ?? record.draftOwner(card(id))
        record.setDraft(text, in: id, for: owner)
        // A marked range may temporarily replace the entire document.
        if text.isEmpty, conversations[id]?.isComposing == true { record.recipients?[id] = owner }
        publishDraft(id)
    }

    private func publishDraft(_ id: SessionID) {
        let text = storedDraft(id)
        conversations[id]?.setStoredDraft(text)
        // A Set mutation would invalidate the inbox even on a duplicate insert.
        if text.isEmpty && record.returned?[id]?.isEmpty != false {
            if drafts.contains(id) { drafts.remove(id) }
        } else if !drafts.contains(id) {
            drafts.insert(id)
        }
        if orphanedIDs.contains(id) { refreshLeftovers() }
    }

    private func scheduleDraftSave() {
        guard !isDemo, draftTimer == nil else { return }
        draftTimer = clock.after(0.4) { [weak self] in self?.persist() }
    }

    private func noteOutgoing() {
        let now = record.outbox.contains(where: \.active)
        if hasOutgoing != now { hasOutgoing = now }
    }

    private func persist(_ completion: @escaping @MainActor (Bool) -> Void = { _ in }) {
        draftTimer = nil
        readTimer = nil
        refreshLeftovers()
        noteOutgoing()
        guard !isDemo else { completion(true); return }
        guard pairedAddress != nil else { completion(false); return }
        let token = incarnation
        writeVersion += 1
        let version = writeVersion
        // A background flush can precede the callback, even for a failed withdrawal.
        journalDirty = true
        disk.save(record) { [weak self] success in
            guard let self, self.incarnation == token else { return }
            if version == self.writeVersion {
                self.journalDirty = !success
                let issue = success ? nil : LinkIssue.storage.localizedDescription
                if self.storageIssue != issue { self.storageIssue = issue }
            }
            completion(success)
        }
    }

    func cache(_ chat: Conversation) {
        guard cache.recent.contains(chat.id) else { return }
        let previous = cache.feeds[chat.id]?.gen
        cache.feeds[chat.id] = chat.saved
        scheduleCache(soon: previous != cache.feeds[chat.id]?.gen)
    }

    // Coalesce inbox changes during the cooldown. A peek has no timeout or
    // retry of its own because the Mac can omit any or all of the answers.
    func peekIfIdle() {
        guard peekPending, peekTimer == nil, connection.isInFront, delivers, feed?.loading != true,
              surface == nil, actions.isEmpty, inFlight.isEmpty,
              !record.outbox.contains(where: \.active) else { return }
        if let lastPeek {
            let remaining = 10 - clock.now.timeIntervalSince(lastPeek)
            if remaining > 0 {
                peekTimer = clock.after(remaining) { [weak self] in
                    self?.peekTimer = nil
                    self?.peekIfIdle()
                }
                return
            }
        }
        peekPending = false
        let ids = cache.recent.filter { id in
            guard id != feed?.id, let card = sessions.first(where: { $0.id == id }),
                  card.agent != .shell, card.feed == .ready, let newest = card.lastItem else { return false }
            return cache.feeds[id]?.items.last?.id != newest
        }.prefix(8)
        guard !ids.isEmpty else { return }
        let nonce = UUID().uuidString
        peekRequests = Dictionary(uniqueKeysWithValues: ids.map { ($0, nonce) })
        lastPeek = clock.now
        write(PhoneMessage(type: "feed.peek", ids: Array(ids), limit: 30, nonce: nonce))
    }

    private func scheduleCache(soon: Bool = false) {
        guard !isDemo else { return }
        // Don't leave an obsolete generation or a withdrawn prompt on disk.
        if soon, lastCache != nil {
            lastCache = nil
            cacheTimer = nil
        }
        guard cacheTimer == nil else { return }
        let interval: TimeInterval = 20
        let remaining = lastCache.map { interval - clock.now.timeIntervalSince($0) } ?? 0
        cacheTimer = clock.after(min(interval, max(0.25, remaining))) { [weak self] in self?.saveCache() }
    }

    private func saveCache() {
        cacheTimer = nil
        lastCache = clock.now
        disk.cache(cache)
    }

    private func flush() {
        guard !isDemo, pairedAddress != nil else { return }
        if draftTimer != nil || readTimer != nil || journalDirty { persist() }
        if cacheTimer != nil { saveCache() }
        disk.finishJournal()
    }
}

// MARK: - Ordered, durable sends

extension AppStore {
    private static let clears: [AgentKind: Set<String>] = [
        .claude: ["/clear", "/new"], .codex: ["/clear", "/new"], .agy: ["/clear", "/new"]
    ]

    private func beginsConversation(_ item: OutgoingItem, for agent: AgentKind) -> Bool {
        guard item.mode == .submit, item.files == nil, item.mac?.do != .join,
              Self.clears[agent]?.contains(item.text) == true else { return false }
        guard hasCommands != false, let list = commandLists[item.id], list.agent == agent else { return true }
        // Only Codex lists its /new. To the other two it is another name for /clear.
        let name = agent == .codex ? item.text : "/clear"
        return list.items.contains { $0.name == name && !$0.asks }
    }

    private func stopClear(_ nonce: String, reason: String, code: String? = nil) {
        guard let clear = record.pendingClears?.first(where: { $0.nonce == nonce }) else { return }
        for item in record.finishClear(nonce, failure: reason, code: code) { conversations[item.id]?.update(item) }
        conversations[clear.id]?.cancelPreparation(reason)
        conversations[clear.id]?.refreshTarget()
    }

    /// Only a live inbox can establish the destination. An early card must
    /// survive a restart while we wait for the command's own final receipt.
    private func observeClears() -> Set<SessionID> {
        guard let pending = record.pendingClears, !pending.isEmpty else { return [] }
        var seen = Set<SessionID>(), successors = Set<SessionID>()
        var changed = false
        for var clear in pending where seen.insert(clear.id).inserted {
            let id = clear.id
            func refuse() {
                stopClear(clear.nonce, reason: "终端中的助手或会话已变化，未发送。", code: "changed")
                changed = true
            }
            guard let current = card(id), current.canReceiveDraft, current.agent == clear.from.agent else {
                refuse()
                continue
            }
            let issued = clear.deadline != nil || !preparing.contains(clear.nonce) &&
                record.outbox.contains { $0.nonce == clear.nonce && $0.attemptedAt != nil }
            // The first card after a gap can still show the old conversation.
            if !hasFreshInbox, issued, clear.successor == nil, clear.needsFreshCard != true,
               let index = record.pendingClears?.firstIndex(where: { $0.nonce == clear.nonce }) {
                clear.needsFreshCard = true
                record.pendingClears?[index] = clear
                changed = true
            }
            let owner = clear.successor ?? clear.from
            if current.key == owner.key { continue }
            func known(_ key: String?) -> Bool {
                guard let key else { return false }
                let mark = current.readKey(key)
                return record.read[mark] != nil || record.unmarkedKeys?.contains(mark) == true
            }
            // A provisional page can also lead back to a conversation on the Mac.
            if known(current.key) { refuse(); continue }
            if current.replaces(owner.key, for: owner.agent) {
                if clear.successor != nil { clear.successor = DraftRecipient(current) }
                else { clear.from = DraftRecipient(current) }
            } else {
                guard issued, clear.successor == nil, !known(current.was) else {
                    refuse()
                    continue
                }
                if current.key == nil || clear.needsFreshCard == true {
                    guard current.state == .idle, current.feed == .ready, current.lastItem == nil,
                          current.lastAt == nil, current.preview == nil, current.prompt == nil, current.end == nil,
                          current.turn != .working, current.activity == nil, !current.isPage else {
                        if current.key != nil { refuse() }
                        continue
                    }
                }
                clear.successor = DraftRecipient(current)
                successors.insert(id)
                // A photo may still be loading when the new card arrives.
                if desk.reading[id] != nil {
                    var binding = current
                    binding.was = clear.from.key
                    desk.resolveRecipients([binding])
                }
            }
            guard let index = record.pendingClears?.firstIndex(where: { $0.nonce == clear.nonce }) else { continue }
            record.pendingClears?[index] = clear
            if clear.deadline != nil, clear.successor != nil { record.finishClear(clear.nonce) }
            changed = true
        }
        if changed { persist(); scheduleExpiry() }
        return successors
    }

    func beginSend(_ item: OutgoingItem) {
        guard let snags else { return }
        let target = card(item.id)
        snags.begin(item.nonce, agent: target?.agent ?? item.agent, terminal: target?.fallback != nil || target?.agent == .shell)
    }

    func enqueue(_ value: OutgoingItem, clearDraft: Bool = true) {
        beginSend(value)
        var item = value
        let card = sessions.first { $0.id == item.id }
        item.agent = card?.agent
        item.key = card?.key
        item.title = card?.title
        // Whoever writes on is done with the page that an earlier command has opened.
        if card?.isPage == true, item.mode == .submit, item.sure != true, item.mac == nil { item.close = true }
        if item.files == nil, let list = commands(in: item.id), let name = item.text.split(whereSeparator: \.isWhitespace).first,
           list.contains(where: { $0.name == name }) { item.isCommand = true }
        if !(item.text.isEmpty && item.files != nil), let issue = InputRule.issue(item.text, submit: true) {
            item.delivery = .failed(issue)
        } else if let opening = record.launches?.values.first(where: { $0.reopen == item.id }),
                  card?.agent != .claude || card?.key != opening.referenceKey {
            item.delivery = .failed("正在重新打开对话，请稍后再发送")
        } else if !isDemo && pairedAddress == nil {
            item.delivery = .failed("请先连接 Mac")
        } else if card?.canReceiveDraft != true {
            item.delivery = .failed("找不到原来的会话，请核对后再发送")
        } else if let problem = item.files?.compactMap({ desk.problems[$0.id] }).first {
            // The Mac may already have refused the file while it was still in the draft.
            item.delivery = .failed(problem.words)
        }
        takeFiles(of: item, fromDraft: clearDraft)
        if clearDraft {
            if record.recipients?[item.id]?.isUncertain == true { item.duplicateRisk = true }
            updateDraft("", for: item.id)
        }
        if item.active, let card {
            if let parent = record.pendingClears?.last(where: { $0.id == item.id }) {
                item.afterClear = parent.nonce
                item.key = nil
            }
            if beginsConversation(item, for: card.agent) {
                if record.pendingClears == nil { record.pendingClears = [] }
                record.pendingClears?.append(PendingClear(id: item.id, nonce: item.nonce, from: DraftRecipient(card)))
                item.isCommand = true
            }
        }
        place(item)
        conversation(item.id).update(item)
        // An upload stays wanted throughout the move from draft to outbox.
        if item.files != nil { publishFiles() }
        if item.active, item.afterStop != true, canStartSend(in: item.id) {
            pump(item.id)
            // It waits for files, its own or those of the one before. That has to be on the disk.
            if inFlight[item.id] == nil { persist() }
        } else {
            persist()
        }
        scheduleExpiry()
    }

    /// `isBack`: the Mac had it and has let go of it, without having written anything.
    func cancel(_ nonce: String, in id: SessionID, toDraft: Bool, isBack: Bool = false) -> Bool {
        guard let index = record.outbox.firstIndex(where: { $0.id == id && $0.nonce == nonce }),
              (record.outbox[index].delivery == .queued && record.outbox[index].attemptedAt == nil)
                || preparing.contains(nonce) || isBack else { return false }
        if preparing.remove(nonce) != nil { inFlight[id] = nil }
        var next = record
        var item = next.outbox.remove(at: index)
        if let parent = item.afterClear { item.key = next.pendingClears?.first { $0.nonce == parent }?.from.key }
        next.leaveQueue(nonce, in: id)
        let wasClear = next.pendingClears?.contains { $0.nonce == nonce } == true
        let stopped = next.finishClear(nonce, failure: "已取消发送")
        if toDraft {
            next.returnText(item.text, in: id, for: item.recipient, composing: conversations[id]?.isComposing == true)
            next.returnFiles(of: item)
        } else { next.sent?[nonce] = nil }
        let committed = commit(next)
        if committed {
            if wasClear { conversations[id]?.cancelPreparation("已取消发送") }
            snags?.cancel(nonce)
            conversations[id]?.removeLocal(nonce)
            for row in stopped { conversations[id]?.update(row) }
            publishFiles()
            if !toDraft { throwAway(item.files) }
            if toDraft { publishDraft(id) }
        } else {
            let reason = "无法保存撤回操作，已暂停发送。请检查手机存储"
            item.delivery = .failed(reason)
            item.attemptedAt = nil
            item.recall = nil
            record.outbox[index] = item
            conversations[id]?.update(item)
            stopClear(nonce, reason: reason)
            storageIssue = LinkIssue.storage.localizedDescription
            persist()
        }
        scheduleExpiry()
        pump(id)
        peekIfIdle()
        return committed
    }

    func recovery(_ nonce: String, in id: SessionID) -> Conversation.Recovery? {
        guard let item = record.outbox.first(where: { $0.id == id && $0.nonce == nonce }),
              record.launches?[nonce] == nil, item.recall == nil else { return nil }
        switch item.delivery {
        case .failed, .unknown: break
        default: return nil
        }
        guard item.later != true || keepsForLater, item.draftRequest == nil,
              let card = card(id), card.canReceiveDraft, card.agent == item.agent,
              item.nonceEcho != true, item.needsAdoption != true else { return .draftOnly }
        if card.key != item.key { return card.key == nil ? .draftOnly : .retarget }
        // A changed reply can precede the replacement inbox. Don't offer a
        // blind retry against the card the Mac just rejected.
        return item.deliveryCode == "changed" && item.replayKey == nil ? .draftOnly : .retry
    }

    func retry(_ nonce: String, in id: SessionID, target: SessionCard? = nil, by way: SendWay? = nil, confirmed: Bool = false) -> Bool {
        guard let index = record.outbox.firstIndex(where: { $0.id == id && $0.nonce == nonce }),
              let card = sessions.first(where: { $0.id == id }) else { return false }
        switch recovery(nonce, in: id) {
        case .retry: guard target == nil else { return false }
        case .retarget:
            guard let target, target.id == id, target.agent == card.agent, target.key == card.key,
                  !record.outbox[index].isUncertain || confirmed else { return false }
        case .draftOnly, nil: return false
        }
        let refusal = record.outbox[index].refusal
        if let way {
            guard case .failed = record.outbox[index].delivery,
                  refusal?.ways(record.outbox[index].deliveryCode).contains(way) == true else { return false }
        }
        let old = record.outbox.remove(at: index)
        stopChecking(nonce)
        conversations[id]?.removeLocal(nonce)
        let clear = old.restoredDraft == true && conversations[id]?.draft == old.text
        if clear { conversations[id]?.clearDraft() }
        var item = OutgoingItem(id: id, text: old.text, mode: old.mode, madeAt: clock.now.linkMilliseconds)
        if old.isUncertain { item.duplicateRisk = true }
        // Only “现在发” changes when it goes. A Mac that cannot wait would send it into the running turn.
        item.later = old.later
        if let files = old.filesAgain {
            item.files = files
            record.sent?[old.nonce] = nil
            desk.again(files.map(\.id))
        }
        switch way {
        case .sure: item.sure = true
        case .close: item.close = true
        case .join: item.mac = MacText(text: refusal?.draft ?? "", do: .join)
        case .aside:
            // Here before it is gone there, and on disk together with the message.
            let text = refusal?.draft ?? ""
            item.mac = MacText(text: text, do: .aside)
            if clear { updateDraft("", for: id) }
            mergeDraft(text, in: id, for: DraftRecipient(card))
            enqueue(item, clearDraft: false)
            return true
        case nil: break
        }
        enqueue(item, clearDraft: clear)
        return true
    }

    func recoverText(_ nonce: String, in id: SessionID, putBack: Bool) -> Bool {
        guard recovery(nonce, in: id) != nil,
              let index = record.outbox.firstIndex(where: { $0.id == id && $0.nonce == nonce }),
              !putBack || record.outbox[index].nonceEcho != true else { return false }
        let item = record.outbox.remove(at: index)
        stopChecking(nonce)
        let chat = conversation(id)
        chat.removeLocal(nonce)
        if putBack {
            record.returnFiles(of: item)
            mergeDraft(item.text, in: id, for: item.recipient)
        } else {
            record.sent?[nonce] = nil
            throwAway(item.files)
        }
        publishFiles()
        persist()
        scheduleExpiry()
        return true
    }

    private func holdsFirstMessage(in id: SessionID) -> Bool {
        record.launches?.values.contains { $0.session == id && $0.awaitingSubmission == true && $0.overdue != true } == true
    }

    /// Words of the user that have not reached this session for certain.
    func holdsMessage(in id: SessionID) -> Bool {
        holdsFirstMessage(in: id) || record.answers?.values.contains { $0.id == id } == true
            || record.outbox.contains { $0.id == id && ($0.delivery != .delivered || $0.isQueued || $0.recall != nil) && $0.nonceEcho != true }
    }

    func firstSend(in id: SessionID) -> String? {
        if holdsFirstMessage(in: id) { return nil }
        return record.outbox.first { $0.id == id && $0.active && !$0.isHeld }?.nonce
    }

    private func canStartSend(in id: SessionID) -> Bool {
        delivers && inFlight[id] == nil && !closes.values.contains { $0.id == id } && !holdsFirstMessage(in: id)
            && record.launches?.values.contains { $0.reopen == id && $0.overdue != true } != true
    }

    private func inlineIssue(_ item: OutgoingItem) -> String? {
        guard let files = item.files, item.mode == .submit, item.close != true, item.mac == nil, item.sure != true,
              let card = card(item.id), card.owns(item.recipient) else { return nil }
        let limit = item.later == true || item.afterStop == true ? card.nextMessageLimit : card.messageLimit
        return FileRules.inlineIssue(files, text: item.text, limit: limit)
    }

    /// A terminal can give way to a direct connection while the files are on their way.
    private func returnOversized(_ item: OutgoingItem) -> Bool {
        guard item.attemptedAt == nil, let file = item.files?.first, let issue = inlineIssue(item) else { return false }
        let id = item.id
        if canAddToDraft(id), storedDraft(id).isEmpty, files(in: id).isEmpty {
            _ = cancel(item.nonce, in: id, toDraft: true)
        } else {
            // Keep it separately recoverable if the person has started another draft.
            stopWaiting(for: file.id, because: issue)
        }
        return true
    }

    private func pump(_ id: SessionID) {
        guard canStartSend(in: id),
              let index = record.outbox.firstIndex(where: { $0.id == id && $0.active && !$0.isHeld }), record.outbox[index].afterStop != true else { return }
        var item = record.outbox[index]
        guard item.afterClear == nil, item.later != true || keepsForLater else { return }
        if let expiry = item.expiresAt, expiry <= clock.now.linkMilliseconds { expireMessages(); return }
        if returnOversized(item) { return }

        // It keeps its place until the Mac has all of its files.
        if item.attemptedAt == nil, item.files?.contains(where: { !$0.isThere(clock.now.linkMilliseconds) }) == true { desk.advance(); return }

        // Reserve one slot per terminal. On disk, "sending" also means the
        // phone might have crashed between the write and its acknowledgement.
        let nonce = item.nonce
        inFlight[id] = nonce
        let previouslySent = item.attemptedAt != nil
        if previouslySent && item.checkingOutcome == true {
            queryOutcomes([nonce])
            return
        }
        if !previouslySent {
            preparing.insert(nonce)
            item.attemptedAt = clock.now.linkMilliseconds
            // A past item cannot match a later attempt. Keep only IDs that
            // could still match a current or future message in this session.
            if let matches = record.textEchoes?[id] {
                let oldest = record.outbox.lazy.filter { $0.id == id && $0.echoID == nil && $0.isLaunch != true }
                    .compactMap(\.attemptedAt).min() ?? clock.now.linkMilliseconds
                record.textEchoes?[id] = matches.filter { $0.value >= oldest }
            }
        }
        item.delivery = .sending
        record.outbox[index] = item
        storing.insert(nonce)
        persist { [weak self] success in
            self?.storing.remove(nonce)
            guard let self, self.inFlight[id] == nonce,
                  let current = self.record.outbox.firstIndex(where: { $0.nonce == nonce }) else { return }
            self.preparing.remove(nonce)
            guard success else {
                self.inFlight[id] = nil
                let failure: Delivery = previouslySent ? .unknown : .failed(LinkIssue.storage.localizedDescription)
                self.record.outbox[current].delivery = failure
                self.conversations[id]?.update(self.record.outbox[current])
                self.stopClear(nonce, reason: LinkIssue.storage.localizedDescription)
                self.persist()
                self.scheduleExpiry()
                self.pump(id)
                self.peekIfIdle()
                return
            }
            guard self.delivers, item.later != true || self.keepsForLater else {
                self.inFlight[id] = nil
                if !previouslySent {
                    self.record.outbox[current].delivery = .queued
                    self.record.outbox[current].attemptedAt = nil
                    self.persist()
                }
                return
            }
            if let expiry = item.expiresAt, expiry <= self.clock.now.linkMilliseconds {
                self.expireMessages()
                return
            }
            if !previouslySent, self.record.outbox[current].key != item.key || self.inlineIssue(item) != nil {
                // The binding or route changed while the journal save was in flight.
                self.record.outbox[current].attemptedAt = nil
                self.record.outbox[current].delivery = .queued
                self.inFlight[id] = nil
                self.pump(id)
                return
            }
            self.conversations[id]?.update(item)
            self.scheduleCheck(nonce)
            self.connection.send(item.message, ping: true)
            if item.later == true { self.handOver(nonce, in: id) }
        }
    }

    private func scheduleExpiry() {
        expiration = nil
        let send = record.outbox.lazy.compactMap(\.expiresAt).min()
        let launch = record.launches?.values.compactMap(\.warnAt).min()
        let clear = record.pendingClears?.compactMap(\.deadline).min()
        guard let next = [send, launch, clear, sentExpiry].compactMap({ $0 }).min() else { return }
        let delay = Double(next - clock.now.linkMilliseconds) / 1000
        expiration = clock.after(max(0, delay)) { [weak self] in self?.expireMessages() }
    }

    private func expireMessages() {
        let now = clock.now.linkMilliseconds
        var expired = Set<SessionID>()
        var verify: [String] = []
        for clear in record.pendingClears ?? [] where (clear.deadline ?? .max) <= now {
            record.finishClear(clear.nonce)
            expired.insert(clear.id)
        }
        // This warning changes presentation only. Keep the intent even if
        // the phone was asleep for a day and the Mac can still resolve it.
        let overdue = (record.launches ?? [:]).filter { ($0.value.warnAt ?? .max) <= now }
        for (nonce, launch) in overdue {
            record.launches?[nonce]?.overdue = true
            if restoredStarts[nonce] != nil { restoredStarts[nonce] = nil }
            snags?.finish(nonce, unknown: true)
            actions[nonce]?.launchOverdue()
            if let index = record.outbox.firstIndex(where: { $0.nonce == nonce }) {
                record.outbox[index].delivery = .unknown
                record.outbox[index].deliveryMessage = "第一条消息尚未确认，重试可能会重复发送"
                let item = record.outbox[index]
                conversations[item.id]?.update(item)
                expired.insert(item.id)
            } else {
                reportLaunch(launch, nonce: nonce, delivery: .unknown)
            }
        }
        for index in record.outbox.indices.reversed() {
            var item = record.outbox[index]
            guard let expiry = item.expiresAt, expiry <= now else { continue }
            expired.insert(item.id)
            if item.delivery == .delivered {
                removeDelivery(at: index)
                conversations[item.id]?.removeLocal(item.nonce)
                continue
            }
            let attempted = item.attemptedAt != nil && !preparing.contains(item.nonce)
            if attempted {
                item.delivery = .unknown
                item.deliveryMessage = "12 小时内未收到确认，消息可能已送达。重试前请核对 Mac 上的记录"
                item.checkingOutcome = true
                if item.nonceEcho != true { item.echoID = nil }
            } else {
                item.delivery = .failed("消息已等待 12 小时，已停止发送。请先核对 Mac 上的记录再重试")
                item.attemptedAt = nil
            }
            record.outbox[index] = item
            conversations[item.id]?.update(item)
            stopClear(item.nonce, reason: "消息已等待 12 小时，已停止发送。请先核对 Mac 上的记录再重试")
            if inFlight[item.id] == item.nonce { inFlight[item.id] = nil }
            preparing.remove(item.nonce)
            stopChecking(item.nonce)
            if attempted { verify.append(item.nonce) }
        }
        let filesDue = sentExpiry.map { $0 <= now } ?? false
        if filesDue { trimSentFiles() }
        if !expired.isEmpty || !overdue.isEmpty || filesDue { persist() }
        scheduleExpiry()
        if delivers { queryOutcomes(verify) }
        for id in expired { pump(id) }
        if !expired.isEmpty { peekIfIdle() }
    }

    private func reconcileCache() {
        var changed = false
        for (id, feed) in cache.feeds {
            // Ordinary text-only echoes may have settled an earlier, identical message.
            for item in feed.items where item.kind == .user && item.nonce != nil {
                if echo(item, in: id) != nil { changed = true }
            }
            if !feed.hasMore, let first = feed.items.first(where: { $0.kind == .user }),
               launchEcho(first, in: id) != nil { changed = true }
        }
        if changed { persist() }
    }

    // Only the comparison uses normalized text. Keep the recorded Markdown,
    // indentation, and exact bytes of a possible resend intact.
    private func comparableText(_ text: String) -> String {
        let lines = text.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: false)
        var trimmed = lines.map { segment in
            var line = segment
            while line.last?.isWhitespace == true { line.removeLast() }
            return line
        }
        while trimmed.last?.isEmpty == true { trimmed.removeLast() }
        return trimmed.joined(separator: "\n")
    }

    /// An older page can hold the record of a message that has long been delivered. It never decides about one under way.
    func echo(_ row: FeedItem, in id: SessionID, older: Bool = false) -> String? {
        if row.nonce == nil {
            if let index = record.outbox.firstIndex(where: { $0.id == id && $0.echoID == row.id && matchesFeed($0) }) {
                let matched = record.outbox[index]
                if matched.awaitsRecord { removeDelivery(at: index) }
                return matched.nonce
            }
            if record.textEchoes?[id]?[row.id] != nil { return nil }
        }
        guard let index = record.outbox.firstIndex(where: { item in
            guard item.id == id, !preparing.contains(item.nonce), let sent = item.attemptedAt else { return false }
            if let nonce = row.nonce { return nonce == item.nonce }
            if case .failed = item.delivery, !item.awaitsRecord { return false }
            guard item.isLaunch != true, item.echoID == nil, item.delivery != .unknown, !item.needsName, matchesFeed(item),
                  !older || item.awaitsRecord else { return false }
            guard let at = row.at, at >= sent, let text = row.text else { return false }
            let said = item.files == nil ? text : FileMarks.words(text)
            return said == item.text || comparableText(said) == comparableText(item.text)
        }) else { return nil }
        return matchEcho(row, at: index)
    }

    /// Only the first recorded user item can stand for a launch after the bridge lost its nonce labels.
    func launchEcho(_ row: FeedItem, in id: SessionID) -> String? {
        guard row.nonce == nil, row.more != true, let text = row.text, let at = row.at,
              record.textEchoes?[id]?[row.id] == nil, let current = card(id) else { return nil }
        let matches = record.outbox.indices.filter { index in
            let item = record.outbox[index]
            return item.id == id && item.isLaunch == true && item.launchConfirmed == true &&
                item.delivery == .delivered && item.echoID == nil && current.owns(item.recipient) &&
                at >= item.madeAt && comparableText(text) == comparableText(item.text)
        }
        guard matches.count == 1, let index = matches.first else { return nil }
        return matchEcho(row, at: index)
    }

    private func matchEcho(_ row: FeedItem, at index: Int) -> String {
        let item = record.outbox[index], id = item.id
        noteRow(row, of: item)
        noteLanding(row, of: item)
        // The next turn has taken it, whether or not its card is here yet.
        if item.isQueued, let card = card(id), card.owns(item.recipient) {
            record.queues?[id, default: QueueStep(owner: DraftRecipient(card), end: card.end)].head = item.nonce
        }
        // After a bridge restart even a previously labelled row can return
        // without its nonce. Never spend that row on another identical send.
        if let at = row.at {
            if record.textEchoes == nil { record.textEchoes = [:] }
            record.textEchoes?[id, default: [:]][row.id] = at
        }
        // The feed controls presentation. Only a final result releases the
        // session's send slot, even when we already know the exact nonce.
        if item.awaitsRecord {
            removeDelivery(at: index)
        } else {
            record.outbox[index].echoID = row.id
            // It was read. Nothing can take it back any more.
            if item.recall != nil { record.outbox[index].recall = nil; recalls.removeValue(forKey: item.nonce)?(.gone) }
            if row.nonce != nil { record.outbox[index].nonceEcho = true }
            if row.nonce != nil && item.active { record.outbox[index].checkingOutcome = true }
        }
        return item.nonce
    }

    func matchedItems(in id: SessionID) -> [OutgoingItem] {
        record.outbox.filter { $0.id == id && $0.echoID != nil && matchesFeed($0) }
    }

    func laterLocals(than item: OutgoingItem) -> Set<String> {
        guard let index = record.outbox.firstIndex(where: { $0.nonce == item.nonce }) else { return [] }
        return Set(record.outbox[(index + 1)...].lazy.filter { $0.id == item.id }.map(\.nonce))
    }

    func didEcho(in id: SessionID) {
        persist()
        scheduleExpiry()
    }

    // The timer is installed before writing. Even a synchronous reply can
    // cancel or replace it without a stale timeout resurrecting the action.
    private func isOutstanding(_ nonce: String) -> Bool {
        if actions[nonce] != nil || record.launches?[nonce] != nil || inFlight.values.contains(nonce) { return true }
        return record.outbox.contains { $0.nonce == nonce && ($0.checkingOutcome == true || $0.recall != nil) }
    }

    private func stopChecking(_ nonce: String) {
        queriedSends.remove(nonce)
        awaitingResult[nonce] = nil
        actionDeadlines[nonce] = nil
        backoff[nonce] = nil
    }

    private func scheduleCheck(_ nonce: String, busy: Bool = false, after delay: TimeInterval? = nil) {
        let step = backoff[nonce] ?? 0
        awaitingResult[nonce] = clock.after(delay ?? Double(1 << step)) { [weak self] in
            guard let self else { return }
            self.awaitingResult[nonce] = nil
            guard self.delivers || self.connection.noticeReady(nonce), self.isOutstanding(nonce) else { return }
            self.backoff[nonce] = min(3, step + 1)
            if self.record.outbox.contains(where: { $0.nonce == nonce && ($0.isHeld || $0.recall != nil) }) { return self.askHeld(nonce) }
            if busy, let item = self.record.outbox.first(where: { $0.nonce == nonce }),
               item.active, item.checkingOutcome != true, self.inFlight[item.id] == nonce {
                if let expiry = item.expiresAt, expiry <= self.clock.now.linkMilliseconds {
                    self.expireMessages()
                    return
                }
                self.scheduleCheck(nonce)
                self.connection.send(item.message, ping: true)
            } else {
                self.queryOutcomes([nonce])
            }
        }
    }

    // A correction belongs to a finished send. A later one may own the slot now.
    private func dropped(_ event: HostMessage) {
        let restored = event.status == "unknown" && event.code == "restored"
        guard restored || event.status == "rejected" && event.code == "dropped", let id = event.id, let nonce = event.nonce,
              let index = record.outbox.firstIndex(where: { $0.id == id && $0.nonce == nonce }) else { return }
        var item = record.outbox[index]
        guard item.isLaunch != true, !restored || item.agent == .agy,
              item.delivery == .delivered || item.deliveryCode == (restored ? "dropped" : "restored"), item.echoID == nil,
              item.nonceEcho != true, record.sent?[nonce]?.row == nil else { return }
        // It was wanted back, and nobody will read it.
        if item.recall != nil { return finishRecall(at: index, restored ? "unknown" : "delivered") }
        beginSend(item)
        let reason = restored ? "消息又回到了队列，重发前请先核对" : "打断时它还在排队，没有被读到"
        item.delivery = restored ? .unknown : .failed(reason)
        item.deliveryMessage = reason
        item.deliveryCode = event.code
        item.duplicateRisk = nil
        record.outbox[index] = item
        conversations[id]?.update(item)
        stopClear(nonce, reason: reason, code: event.code)
        persist()
        scheduleExpiry()
    }

    // Until the echo, a late refusal can return every file to the editor.
    // After it, keep the copies that can be opened from the recorded message.
    private func removeDelivery(at index: Int) {
        let item = record.outbox.remove(at: index)
        if item.recall != nil { stopChecking(item.nonce); recalls.removeValue(forKey: item.nonce)?(.gone) }
        guard let files = item.files else { return }
        let recorded = record.sent?[item.nonce]?.row != nil
        throwAway(files.filter { file in
            if file.isPicture { return false }
            if recorded, case .open = file.preview(at: place(of: file)) { return false }
            return true
        })
        trimSentFiles()
    }

    private func result(_ event: HostMessage) {
        if finishCall(event.nonce, event) { return }
        guard let nonce = event.nonce, let status = event.status else { return }
        if let index = record.outbox.firstIndex(where: { $0.recall?.nonce == nonce }) { return finishRecall(at: index, status, event.code) }
        if let launch = record.launches?[nonce] {
            receiveLaunch(event, nonce: nonce, intent: launch)
            return
        }
        let index = record.outbox.firstIndex { item in
            guard item.nonce == nonce, item.isLaunch != true, item.attemptedAt != nil else { return false }
            let lateReply = item.isNoticeReply == true && item.delivery == .unknown && (status == "delivered" || status == "rejected")
            return item.active || item.checkingOutcome == true || lateReply
        }
        if let index, let id = event.id, id != record.outbox[index].id { return }
        // Nothing was written, and it was wanted back: that is the answer, whichever word comes first.
        if let index, status == "rejected", record.outbox[index].recall != nil { return finishRecall(at: index, "delivered") }
        if status == "pending" {
            guard isOutstanding(nonce) else { return }
            if let index {
                var changed = record.outbox[index].checkingOutcome != true
                if changed { record.outbox[index].checkingOutcome = true }
                if record.outbox[index].isHeld, record.outbox[index].kept != true {
                    record.outbox[index].kept = true
                    conversations[record.outbox[index].id]?.update(record.outbox[index])
                    changed = true
                }
                if event.code == "waiting", record.outbox[index].delivery == .sending,
                   let message = event.message, !message.isEmpty, record.outbox[index].deliveryMessage != message {
                    record.outbox[index].deliveryCode = event.code
                    record.outbox[index].deliveryMessage = message
                    let item = record.outbox[index]
                    conversations[item.id]?.update(item)
                    changed = true
                }
                if changed { persist() }
                // It says when the turn is over. Nobody has to ask for that every few seconds.
                if record.outbox[index].isHeld, turnRuns(in: record.outbox[index].id) { return stopChecking(nonce) }
            }
            scheduleCheck(nonce)
            return
        }
        let pendingState: Pending.State
        let delivery: Delivery
        switch status {
        case "delivered":
            pendingState = .done
            delivery = .delivered
        case "rejected":
            let reason = rejection(event)
            pendingState = .rejected(reason)
            delivery = .failed(reason)
        case "unknown":
            pendingState = .unknown
            delivery = .unknown
        default: return
        }
        if let answer = record.answers?[nonce] {
            guard event.id == nil || event.id == answer.id else { return }
            // After a cold start the Mac may already have aged this nonce out of its ledger.
            let forgotten = answer.noticeReply != nil && status == "rejected" && event.code == "gone"
            finishAnswer(nonce, state: forgotten ? .unknown : pendingState, result: event)
            return
        }
        if let pending = actions.removeValue(forKey: nonce) {
            snags?.finish(nonce, unknown: pendingState == .unknown)
            stopChecking(nonce)
            if let id = interrupted.first(where: { $0.value.nonce == nonce })?.key {
                if status == "delivered", event.id == nil || event.id == id { interrupted[id]?.confirmed = true }
                else { interrupted[id] = nil }
            }
            pending.settle(pendingState, id: event.id, code: event.code)
            endClose(nonce, isDone: pendingState == .done)
            return
        }
        guard let index else { return }
        settleSend(at: index, delivery: delivery, result: event)
    }

    private func settleSend(at index: Int, delivery: Delivery, result event: HostMessage) {
        var item = record.outbox[index]
        let id = item.id, nonce = item.nonce
        if inFlight[id] == nonce { inFlight[id] = nil }
        stopChecking(nonce)
        preparing.remove(nonce)
        item.checkingOutcome = nil
        // A missing ledger record after expiry cannot prove non-delivery.
        item.delivery = item.delivery == .unknown && event.code == "gone" ? .unknown : delivery
        if case .failed(let reason) = item.delivery { item.deliveryMessage = reason }
        else { item.deliveryMessage = event.message }
        item.deliveryCode = event.code
        item.refusal = event.status == "rejected" ? Refusal(screen: event.screen, draft: event.draft, canClose: event.canClose, readOnly: event.draftReadOnly) : nil
        if event.status == "unknown", let draft = event.draft { item.refusal = Refusal(draft: draft, readOnly: true) }
        if item.isNoticeReply == true {
            let outcome: NoticeOutcome
            switch item.delivery {
            case .delivered: outcome = .delivered
            case .failed: outcome = .refused
            default:
                outcome = .unknown
                // A local timeout still needs a ledger read. An explicit unknown has already had its answer.
                if event.status == nil { item.checkingOutcome = true }
            }
            record.rememberNotice(nonce, outcome, now: clock.now)
        }
        if item.delivery == .delivered {
            item.deliveredAt = clock.now.linkMilliseconds
            // An older Mac says nothing about it, and then neither does the phone.
            item.into = event.into.flatMap(Landing.init(rawValue:)) ?? (abilities.contains("send.next") ? .terminal : nil)
            if record.landed?[id]?.nonce == nonce { record.landed?[id]?.into = item.into }
            (item.kept, item.hasBegun) = (nil, nil)
            // The same words from the Mac were not this one.
            if item.needsName, item.nonceEcho != true { item.echoID = nil }
        }
        if let start = record.pendingClears?.firstIndex(where: { $0.nonce == nonce }) {
            if let at = item.deliveredAt, item.delivery == .delivered {
                if record.pendingClears?[start].successor != nil { record.finishClear(nonce) }
                else { record.pendingClears?[start].deadline = at + 10_000 }
            } else {
                stopClear(nonce, reason: item.deliveryMessage ?? "不确定有没有送达，先看一眼终端", code: event.code)
            }
            conversations[id]?.refreshTarget()
        } else if item.isNoticeReply != true, goPast(item, at: index) { return }
        snags?.delivery(item)
        let rows = conversations[id]?.items ?? cache.feeds[id]?.items ?? []
        if item.awaitsRecord, item.delivery == .delivered || item.nonceEcho == true,
           item.echoID != nil, matchesFeed(item), rows.contains(where: item.matches) {
            removeDelivery(at: index)
            conversations[id]?.removeLocal(nonce)
        } else {
            if item.delivery != .delivered && item.nonceEcho != true { item.echoID = nil }
            record.outbox[index] = item
            conversations[id]?.update(item)
            joinQueue(nonce)
            // The receipt of the message is no answer to the wish to have it back.
            if item.recall != nil { scheduleCheck(nonce) }
        }
        persist()
        scheduleExpiry()
        pump(id)
        filesMoved()
    }

    private func rejection(_ event: HostMessage) -> String {
        if let message = event.message, !message.isEmpty { return message }
        if event.code == "draft" { return "Mac 上的输入框里还有没发出的文字" }
        return "Mac 拒绝了这次操作，请检查会话"
    }
}

// MARK: - Single-attempt actions

extension AppStore {
    private func restoreLaunches() {
        // Earlier records only persisted the row after creation. Recover its
        // nonce for outcome queries without ever rebuilding a launch request.
        for item in record.outbox where item.isLaunch == true && item.delivery == .delivered &&
            item.launchConfirmed != true && record.launches?[item.nonce] == nil {
            if record.launches == nil { record.launches = [:] }
            let kind = item.agent ?? sessions.first { $0.id == item.id }?.agent ?? .codex
            record.launches?[item.nonce] = LaunchIntent(kind: kind, text: item.text, madeAt: item.madeAt,
                                                       session: item.id, created: true)
        }
    }

    private func finishLaunch(_ nonce: String) {
        if restoredStarts[nonce] != nil { restoredStarts[nonce] = nil }
        stopChecking(nonce)
        checkingLaunch.remove(nonce)
        actions[nonce] = nil
        launchHandles[nonce] = nil
        record.launches?[nonce] = nil
    }

    @discardableResult func dismissLaunchIssue(_ nonce: String, toDraft: Bool = false) -> Bool {
        guard let issue = launchIssues.first(where: { $0.id == nonce }) else { return false }
        var next = record
        next.launchIssues?.removeAll { $0.id == nonce }
        if toDraft { next.takeUpTask(TaskDraft(id: issue.draft ?? issue.id, text: issue.text ?? "", plan: issue.plan)) }
        guard commit(next) else { return false }
        launchIssues = record.launchIssues ?? []
        updateTaskDraft()
        return true
    }

    @discardableResult func recoverLaunchIssue(_ nonce: String) -> Bool {
        dismissLaunchIssue(nonce, toDraft: true)
    }

    private func updateTaskDraft() {
        let value = record.taskDraft ?? "", plan = record.taskPlan
        if taskDraft != value { taskDraft = value }
        if taskPlan != plan { taskPlan = plan }
        if otherTasks != record.otherTasks ?? [] { otherTasks = record.otherTasks ?? [] }
        conversations[Self.legacyTask]?.setStoredDraft(value)
    }

    private func restoreTask(_ text: String?, _ plan: TaskPlan?) {
        // What was refused at once has never left the panel.
        guard let text, !text.isEmpty, text != taskDraft else { return }
        record.giveBackTask(TaskDraft(text: text, plan: plan))
        updateTaskDraft()
        persist()
    }

    private func reportLaunch(_ intent: LaunchIntent, nonce: String, delivery: Delivery) {
        let issue = LaunchIssue(id: nonce, kind: intent.kind, ref: intent.ref, text: intent.text, delivery: delivery, access: intent.access, title: intent.title, plan: intent.plan, draft: intent.draft)
        launchIssues.removeAll { $0.id == nonce }
        launchIssues.append(issue)
        record.launchIssues = launchIssues
    }

    private func receiveLaunch(_ event: HostMessage, nonce: String, intent: LaunchIntent) {
        guard let status = event.status, ["pending", "delivered", "unknown", "rejected"].contains(status) else { return }
        guard intent.session == nil || event.id == nil || event.id == intent.session else { return }
        if let old = intent.reopen, status == "delivered" {
            guard let id = event.id, !id.isEmpty, let oldKey = intent.referenceKey else { return }
            // The receipt binds a new recipient even if it arrives before its first inbox,
            // or after another conversation has already occupied that terminal.
            let key = event.key ?? oldKey
            let moving = record.moveReopened(from: old, to: id, oldKey: oldKey, key: key,
                                             busy: editorBusy(id), at: intent.madeAt)
            if old != id {
                for item in moving {
                    conversations[old]?.removeLocal(item.nonce)
                    conversations[id]?.update(item)
                }
                publishDraft(old)
                publishDraft(id)
                publishFiles()
                refreshLeftovers()
            }
            let stillHere = focus == old || feed?.id == old || intent.followReopen == true && focus == nil
            if id != old && stillHere {
                record.reopenedFocus = ReopenedFocus(old: old, id: id, key: event.key)
                followReopenedFocus()
            }
        }
        // A changed reference creates no session. Any id in the rejection
        // belongs to the reference, never to a new conversation.
        let moved = event.code == "changed" || (event.code == "folder_gone" && (intent.folderKey ?? intent.folder) != nil)
            || (event.code == "gone" && intent.folder != nil && freshOrders.contains(nonce))
        if status == "rejected", moved, !intent.created, intent.reopen == nil {
            snags?.finish(nonce)
            let handle = actions[nonce]
            handle?.resumeLaunch()
            if let folder = intent.folder {
                // One that is not there is not offered again, and an unknown name means that all of them are old.
                recentFolders.removeAll { $0.ref == folder && event.code == "folder_gone" }
                if event.code == "gone" { knowsFolders = false }
            }
            handle?.settle(.rejected(rejection(event)), code: intent.folder == nil ? "changed" : event.code)
            let stillOwned = intent.overdue != true || launchIssues.contains { $0.id == nonce }
            launchIssues.removeAll { $0.id == nonce }
            record.launchIssues = launchIssues
            finishLaunch(nonce)
            if stillOwned {
                record.giveBackTask(TaskDraft(id: intent.draft ?? nonce, text: intent.text ?? "", plan: intent.plan))
                updateTaskDraft()
            }
            persist()
            scheduleExpiry()
            return
        }
        var launch = intent
        if let id = event.id, !id.isEmpty, status != "pending" || event.created == true { launch.session = id }
        if launch.session != nil, restoredStarts[nonce] != nil { restoredStarts[nonce] = nil }
        let handle = actions[nonce] ?? launchHandles[nonce]
        let queried = checkingLaunch.remove(nonce) != nil
        if launch.created && launch.awaitingSubmission != true && status == "delivered" &&
            event.code != "not_sent" && !queried {
            return // A repeated creation acknowledgement is not a final submission result.
        }
        if launch.overdue == true {
            if status != "pending" { handle?.resumeLaunch() }
            if status != "pending" || launch.session != nil {
                launchIssues.removeAll { $0.id == nonce }
                record.launchIssues = launchIssues
            }
        }
        let delivery: Delivery
        if status == "pending" {
            if event.created == true, let id = launch.session, launch.text != nil {
                launch.created = true
                launch.awaitingSubmission = true
                // The Pending handle represents session creation for the
                // router. The row and durable intent track first submission.
                handle?.resumeLaunch()
                handle?.settle(.done, id: id)
                actions[nonce] = nil
                launchHandles[nonce] = handle
            }
            delivery = launch.overdue == true ? .unknown : .sending
        } else if status == "delivered", launch.session != nil || launch.text == nil {
            handle?.settle(.done, id: launch.session, code: event.code)
            actions[nonce] = nil
            launchHandles[nonce] = handle
            delivery = .delivered
        } else if status == "rejected" && !(event.code == "gone" && (launch.created || launch.overdue == true)) {
            // The answer to a question: the Mac does not know the order, or its answer to it was lost.
            // Nothing was created, and nobody gives the order again by itself.
            let isUnheard = event.code == "gone" && launch.folder != nil
            let reason = isUnheard ? "任务没有开始，请再试一次。" : rejection(event)
            handle?.settle(.rejected(reason), id: launch.session, code: isUnheard ? nil : event.code)
            delivery = .failed(reason)
        } else {
            // The Mac may no longer retain the nonce. Recreating a launch
            // here could execute the first prompt twice.
            handle?.settle(.unknown, id: launch.session)
            delivery = .unknown
        }

        if status != "pending" { snags?.finish(nonce, unknown: delivery == .unknown) }
        if let id = launch.session, let text = launch.text {
            let chat = conversation(id)
            let index = record.outbox.firstIndex { $0.nonce == nonce }
            let echo = chat.items.first { $0.kind == .user && $0.nonce == nonce && !$0.isLocal }
            let draft = delivery == .delivered && event.code == "not_sent"
            if draft || (echo != nil && delivery == .delivered) {
                let original = index.map { record.outbox.remove(at: $0) }
                chat.removeLocal(nonce)
                if draft {
                    finishLaunch(nonce)
                    let current = launch.needsAdoption == true ? nil : card(id)
                    var owner = original?.recipient ?? (current?.agent == launch.kind ? DraftRecipient(current) :
                        DraftRecipient(agent: launch.kind, key: nil, title: current?.title))
                    if original == nil && launch.needsAdoption == true { owner.mixed = true }
                    else if original?.awaitingRecipient == true || (original == nil && current == nil) { owner.awaitingFirstCard = true }
                    var item = OutgoingItem.unsent(text, in: id, for: owner, nonce: nonce, at: launch.madeAt)
                    item.isLaunch = true
                    if echo != nil { item.nonceEcho = true }
                    keepUnsent(item)
                    handle?.returnedToDraft()
                    persist()
                    scheduleExpiry()
                    pump(id)
                    return
                }
            } else {
                let recipient = launch.needsAdoption == true ? nil : sessions.first { $0.id == id && $0.agent == launch.kind && $0.canReceiveDraft }
                var item = index.map { record.outbox[$0] } ??
                    OutgoingItem(id: id, nonce: nonce, text: text, mode: .submit, madeAt: launch.madeAt,
                                 attemptedAt: launch.madeAt, isLaunch: true, agent: launch.kind, key: recipient?.key,
                                 awaitingRecipient: recipient == nil && launch.needsAdoption != true ? true : nil,
                                 needsAdoption: launch.needsAdoption,
                                 title: card(id)?.title)
                item.delivery = delivery
                item.deliveryMessage = event.message
                item.deliveryCode = event.code
                if let echo {
                    item.echoID = echo.id
                    item.nonceEcho = true
                }
                if delivery == .delivered {
                    item.deliveredAt = clock.now.linkMilliseconds
                    item.launchConfirmed = launch.created
                }
                if let index { record.outbox[index] = item }
                else { record.outbox.append(item) }
                chat.update(item)
                if item.launchConfirmed == true { chat.reconcileLaunch() }
            }
        } else if status != "pending" && (delivery == .unknown || status == "rejected") {
            reportLaunch(launch, nonce: nonce, delivery: delivery)
        }

        if status == "pending" {
            record.launches?[nonce] = launch
            scheduleCheck(nonce)
        } else if delivery == .delivered && launch.text != nil && !launch.created {
            // Creation can be acknowledged before agent readiness. The worker
            // may send a correction, or the original socket may be gone.
            launch.created = true
            record.launches?[nonce] = launch
            scheduleCheck(nonce, after: 35)
        } else {
            finishLaunch(nonce)
        }
        persist()
        scheduleExpiry()
        if status != "pending", let id = launch.session { pump(id) }
        if status != "pending", let old = intent.reopen, old != launch.session { pump(old) }
    }

    func launch(_ kind: AgentKind, like ref: SessionID?, text: String? = nil, access: LaunchAccess? = nil) -> Pending {
        let reference = ref.flatMap { card($0) }
        return launch(kind, like: ref, path: reference?.path, folderKey: reference?.folderKey, text: text, access: access)
    }

    /// Pass the folder shown when choosing the reference. A newer inbox may
    /// already have changed it before the tap reaches the store.
    func launch(_ kind: AgentKind, like ref: SessionID?, path: String?, folderKey: String? = nil, text: String? = nil, access: LaunchAccess? = nil,
                engine: EngineChoice = EngineChoice(), plan: TaskPlan? = nil) -> Pending {
        if let text, let issue = kind == .shell ? "请在终端中确认要执行的命令" : InputRule.issue(text, submit: true) {
            restoreTask(text, plan)
            let pending = Pending()
            pending.settle(.rejected(issue))
            return pending
        }
        let reference = ref.flatMap { card($0) }
        guard reference?.id == ref, reference?.path == path, reference?.folderKey == folderKey else {
            restoreTask(text, plan)
            let pending = Pending()
            pending.settle(.rejected(Self.referenceChanged), code: "changed")
            return pending
        }
        return perform(PhoneMessage(type: "launch", text: text, kind: kind, ref: ref, path: path, folderKey: folderKey,
                                    model: engine.model, effort: engine.effort, access: kind == .shell ? nil : access),
                       reference: reference, plan: plan)
    }

    /// Where nobody is now. `plan`: how it is called, for as long as there is no session.
    func launch(_ kind: AgentKind, in folder: RecentFolder, text: String? = nil, access: LaunchAccess? = nil,
                engine: EngineChoice = EngineChoice(), plan: TaskPlan? = nil) -> Pending {
        let pending = Pending()
        if let text, let issue = kind == .shell ? "请在终端中确认要执行的命令" : InputRule.issue(text, submit: true) {
            pending.settle(.rejected(issue))
            return pending
        }
        guard isFolderKnown(folder.ref) else {
            pending.settle(.rejected(Self.referenceChanged), code: "gone")
            return pending
        }
        return perform(PhoneMessage(type: "launch", text: text, kind: kind, folder: folder.ref,
                                    model: engine.model, effort: engine.effort, access: kind == .shell ? nil : access), plan: plan)
    }

    private func isFolderKnown(_ ref: String) -> Bool { knowsFolders && recentFolders.contains { $0.ref == ref } }

    /// Asks for them. False: no answer, and those from before stay without counting.
    /// `path`: one that was found by browsing. Nobody has worked there yet, so the list has it only when we ask.
    @discardableResult func loadFolders(keeping path: String? = nil) async -> Bool {
        guard accepts, abilities.contains("launch.folders"), var list = await ask(PhoneMessage(type: "folders"))?.folders else { return false }
        if let path, browsesFolders, !path.hasPrefix("…"), path != "~", !list.contains(where: { $0.path == path }),
           let spot = await ask(PhoneMessage(type: "folders.list", path: path), for: 7)?.walk?.here { list.append(RecentFolder(spot)) }
        // Somebody can have walked on while this list was on its way.
        list += browsed.filter { one in !list.contains { $0.path == one.path } }
        if recentFolders != list { recentFolders = list }
        if !knowsFolders { knowsFolders = true }
        return true
    }

    /// The folders of the Mac can be walked through.
    var browsesFolders: Bool { abilities.contains("folders.browse") && abilities.contains("launch.folders") }

    /// From now on it counts like one from before.
    func found(_ spot: FolderSpot) {
        let folder = RecentFolder(spot)
        if let index = recentFolders.firstIndex(where: { $0.path == folder.path }) { recentFolders[index].ref = folder.ref } else { recentFolders.append(folder) }
        if !knowsFolders { knowsFolders = true }
        browsed.removeAll { $0.path == folder.path }
        browsed.append(folder)
    }

    private func followReopenedFocus() {
        // The waiting tab can still have a shell card when the receipt arrives.
        guard let move = record.reopenedFocus, let shown = card(move.id),
              shown.agent == .claude, move.key == nil || shown.key == move.key else { return }
        record.reopenedFocus = nil
        open(conversation(move.id))
        reopened?(move.old, move.id)
    }

    func reopen(_ card: SessionCard) -> Pending {
        guard offersReopen(card) else {
            let pending = Pending()
            pending.settle(.rejected("现在不能重新打开这个对话，请再看一眼"))
            return pending
        }
        let local = card.id.hasPrefix(scope) ? String(card.id.dropFirst(scope.count)) : card.id
        return perform(PhoneMessage(type: "launch", turnAt: card.stateAt, kind: .claude, reopen: local,
                                    key: card.key, agent: .claude), reference: card, title: card.title)
    }

    /// At rest, and still the window that was shown. The Mac looks again.
    func offersReopen(_ card: SessionCard) -> Bool {
        abilities.contains("reopen") && canReopen(card) && record.launches?.values.contains { $0.reopen == card.id } != true
    }

    private func canReopen(_ shown: SessionCard) -> Bool {
        guard hasFreshInbox, let current = card(shown.id), shown.agent == .claude, shown.fallback == .reopen,
              shown.key != nil, current.agent == .claude, current.key == shown.key,
              current.stateAt == shown.stateAt, current.fallback == .reopen else { return false }
        return (current.state == .idle || current.state == .done) && current.turn != .working
            && current.prompt == nil && current.menu != true && current.page == nil
            && (current.background ?? 0) == 0 && (current.crew?.running ?? 0) == 0 && (current.crew?.waiting ?? 0) == 0
    }

    private static let referenceChanged = "刚才选的目录或会话变了，请重新选择"

    private func matchesReference(_ launch: LaunchIntent) -> Bool {
        if let old = launch.reopen {
            guard abilities.contains("reopen"), let current = card(old), canReopen(current) else { return false }
            return launch.referenceKey == current.key && launch.turnAt == current.stateAt
        }
        // Without a connection that is the reason, not the folder.
        if let folder = launch.folder { return !isOnline || isFolderKnown(folder) }
        guard let ref = launch.ref else { return true }
        guard let current = card(ref), current.path == launch.path, current.folderKey == launch.folderKey,
              current.agent == launch.referenceAgent else { return false }
        return launch.referenceKey == nil || current.key == launch.referenceKey
    }

    func rename(_ id: SessionID, to title: String, recipient: DraftRecipient? = nil) -> Pending {
        var request = PhoneMessage(type: "rename", id: id, title: title)
        if abilities.contains("history.recall") {
            let owner = recipient ?? DraftRecipient(card(id))
            guard let agent = owner.agent, let key = owner.key else {
                let pending = Pending()
                pending.settle(.rejected(Self.referenceChanged))
                return pending
            }
            request.agent = agent
            request.key = key
        }
        return perform(request)
    }

    func answer(_ prompt: Prompt, in id: SessionID, with answer: Answer, notice handoff: (NoticeResponse, NoticeInbox)? = nil) -> Pending {
        let notice = handoff?.0
        let nonce = notice?.nonce ?? UUID().uuidString
        let pending = Pending()
        func refuse(_ reason: String) -> Pending {
            if let notice {
                _ = keepNotice(notice, outcome: .refused)
            } else if let text = answer.words, !text.isEmpty {
                pending.returnedAnswer(text)
                if record.drafts[id] != text {
                    var owner = DraftRecipient(card(id))
                    owner.request = prompt.id
                    keepUnsent(.unsent(text, in: id, for: owner, nonce: nonce, at: clock.now.linkMilliseconds))
                    persist()
                }
            }
            pending.settle(.rejected(reason))
            return pending
        }
        guard notice.map(canActOnNotice) ?? canAnswer else { return refuse(waitingReason ?? "尚未连接 Mac，请在恢复后重试") }
        let changed = "问题已更新，请重新核对后回答"
        guard current(prompt, in: id) else { return refuse(changed) }
        guard record.answered?[id]?.contains(prompt.id) != true else {
            return refuse("已经回答过这个问题，请核对 Mac 上的状态")
        }
        var message = PhoneMessage(type: "answer", id: id, nonce: nonce, prompt: prompt.id, fp: prompt.fp)
        switch answer {
        case .option(let option):
            guard prompt.options.contains(where: { $0.id == option }) || prompt.kind == .menu && (option == "esc" || prompt.flip?.contains(option) == true) else { return refuse(changed) }
            message.option = option
        case .options(let ids), .both(let ids, _):
            let tickable = Set(prompt.options.compactMap { $0.checked == nil ? nil : $0.id })
            guard prompt.multi == true, Set(ids).count == ids.count, ids.allSatisfy(tickable.contains),
                  !ids.isEmpty || answer.words != nil || card(id)?.takesEveryTick == true else {
                return refuse("请核对可勾选的选项后再提交")
            }
            message.options = ids
        case .text: break
        }
        if let text = answer.words {
            guard prompt.freeText else { return refuse(changed) }
            guard conversations[id]?.isComposing != true, draftTarget(in: id) == .same else { return refuse(changed) }
            if let issue = InputRule.issue(text, submit: true) { return refuse(issue) }
            message.text = text
        }
        guard message.encoded() != nil else { return refuse("内容过长，请缩短后重试") }
        if let (notice, inbox) = handoff {
            return submitNotice(notice, inbox: inbox, message: message, pending: pending)
        }
        // Reserve before yielding to disk or the socket. A restart only
        // queries this nonce, even if the process stopped before the write.
        if record.answers == nil { record.answers = [:] }
        if record.answered == nil { record.answered = [:] }
        record.answers?[nonce] = AnswerIntent(id: id, prompt: prompt.id, text: message.text, recipient: DraftRecipient(card(id)))
        // The Mac alone knows whether a list is still open after a choice.
        if prompt.kind != .menu { record.answered?[id, default: []].insert(prompt.id) }
        actions[nonce] = pending
        snags?.begin(nonce, action: .answer, agent: card(id)?.agent)
        if let text = message.text, record.drafts[id] == text {
            updateDraft("", for: id)
        }
        watchAction(nonce)
        storing.insert(nonce)
        persist { [weak self] success in
            self?.storing.remove(nonce)
            guard let self, let intent = self.record.answers?[nonce] else { return }
            guard success, self.canAnswer, self.current(prompt, in: id),
                  intent.recipient?.agent == self.card(id)?.agent, intent.recipient?.key == self.card(id)?.key else {
                self.record.answered?[id]?.remove(prompt.id)
                self.finishAnswer(nonce, state: .rejected(success ? changed : LinkIssue.storage.localizedDescription))
                return
            }
            self.connection.send(message, ping: true)
        }
        return pending
    }

    private func current(_ prompt: Prompt, in id: SessionID) -> Bool {
        guard !prompt.id.isEmpty, !prompt.fp.isEmpty,
              let card = sessions.first(where: { $0.id == id }), card.state == .needsYou || card.isPage,
              card.agent != .shell, card.prompt == prompt || card.list == prompt else { return false }
        let ids = prompt.options.map(\.id)
        return !ids.contains("") && Set(ids).count == ids.count
    }

    private func finishAnswer(_ nonce: String, state: Pending.State, result: HostMessage? = nil, unsent: NoticeOutcome? = nil) {
        guard let answer = record.answers?.removeValue(forKey: nonce) else { return }
        snags?.finish(nonce, unknown: state == .unknown)
        let handle = actions.removeValue(forKey: nonce)
        stopChecking(nonce)
        // Rejected means that nothing was written, so the same request may be
        // answered again. Delivered and unknown stay consumed.
        if case .rejected = state, answer.noticeReply != true { record.answered?[answer.id]?.remove(answer.prompt) }
        if answer.noticeReply == true, unsent == nil, let text = answer.text {
            let sent = answer.madeAt ?? (record.noticeReceipts?[nonce]?.at ?? clock.now).linkMilliseconds
            let item = OutgoingItem(id: answer.id, nonce: nonce, text: text, mode: .submit, madeAt: sent,
                                    attemptedAt: sent, delivery: .sending, isNoticeReply: true,
                                    agent: answer.recipient?.agent, key: answer.recipient?.key)
            let index = record.outbox.firstIndex { $0.id == item.id && $0.madeAt > sent } ?? record.outbox.endIndex
            record.outbox.insert(item, at: index)
            let rows = conversations[item.id]?.items ?? cache.feeds[item.id]?.items ?? []
            // The feed can arrive before the result, while only the single-write intent exists.
            if let row = rows.first(where: { !$0.isLocal && $0.kind == .user && $0.nonce == nonce }) {
                _ = matchEcho(row, at: index)
            } else if state == .done, matchesFeed(item),
                      let row = rows.first(where: { !$0.isLocal && $0.kind == .user && $0.nonce == nil &&
                          ($0.at ?? .min) >= sent && record.textEchoes?[item.id]?[$0.id] == nil &&
                          $0.text.map(comparableText) == comparableText(text) }) {
                _ = matchEcho(row, at: index)
            }
            let delivery: Delivery
            switch state {
            case .done: delivery = .delivered
            case .rejected(let reason): delivery = .failed(reason)
            case .unknown, .sending: delivery = .unknown
            }
            settleSend(at: index, delivery: delivery, result: result ?? HostMessage(type: "result"))
            handle?.settle(state, id: item.id)
            peekIfIdle()
            return
        }
        if answer.noticeReply != nil {
            let outcome: NoticeOutcome
            switch state {
            case .done: outcome = .delivered
            case .rejected: outcome = .refused
            case .unknown, .sending: outcome = .unknown
            }
            record.rememberNotice(nonce, unsent ?? outcome, now: clock.now)
        }
        if state != .done, let text = answer.text {
            handle?.returnedAnswer(text)
            var owner = answer.recipient ?? DraftRecipient(nil)
            owner.request = answer.noticeReply == true ? nil : answer.prompt
            if state == .unknown { owner.isUncertain = true }
            var item = OutgoingItem.unsent(text, in: answer.id, for: owner, nonce: nonce,
                                           at: answer.madeAt ?? clock.now.linkMilliseconds)
            if answer.noticeReply != nil { item.isNoticeReply = true }
            if case .rejected(let reason) = state { item.delivery = .failed(reason) }
            keepUnsent(item)
        }
        handle?.settle(state, id: answer.id)
        persist()
        peekIfIdle()
    }

    func stop(_ card: SessionCard) -> Pending {
        guard isOnline, let current = self.card(card.id), current.agent != .shell,
              current.agent == card.agent, current.stateAt == card.stateAt,
              current.key == card.key || current.replaces(card.key, for: card.agent),
              current.canStopTurn, card.canStopTurn
        else { return refuseStop() }
        return perform(PhoneMessage(type: "stop", id: card.id, turnAt: card.stateAt), reference: current)
    }

    func stop(_ id: SessionID) -> Pending {
        guard let current = card(id) else { return refuseStop() }
        return stop(current)
    }

    private func refuseStop() -> Pending {
        let pending = Pending()
        pending.settle(.rejected(waitingReason ?? (isOnline ? "当前任务已改变，请重新核对" : "尚未连接 Mac，请在恢复后重试")))
        return pending
    }

    private func perform(_ command: PhoneMessage, reference: SessionCard? = nil, title: String? = nil, plan: TaskPlan? = nil) -> Pending {
        let pending = Pending()
        guard isOnline else {
            if command.type == "launch" { restoreTask(command.text, plan) }
            pending.settle(.rejected(waitingReason ?? "尚未连接 Mac，请在恢复后重试"))
            return pending
        }
        let nonce = UUID().uuidString
        var request = command
        request.nonce = nonce
        pending.nonce = nonce
        guard request.encoded() != nil else {
            if command.type == "launch" { restoreTask(command.text, plan) }
            pending.settle(.rejected("内容过长，请缩短后重试"))
            return pending
        }
        actions[nonce] = pending
        if let action = Snag.Stage(rawValue: command.type), [.stop, .close, .launch].contains(action) {
            snags?.begin(nonce, action: action, agent: command.kind ?? command.agent ?? reference?.agent)
        }
        if command.type == "launch", let kind = command.kind {
            let old = command.reopen == nil ? nil : reference?.id
            let launch = LaunchIntent(kind: kind, reopen: old, turnAt: command.turnAt,
                                      followReopen: old.map { $0 == focus }, ref: command.ref, path: command.path, folderKey: command.folderKey,
                                      referenceAgent: reference?.agent, referenceKey: reference?.key,
                                      text: command.text, madeAt: clock.now.linkMilliseconds, access: command.access, title: title,
                                      folder: command.folder, plan: plan ?? (command.text == taskDraft ? taskPlan : nil),
                                      draft: command.text == taskDraft ? record.taskID : nil)
            if record.launches == nil { record.launches = [:] }
            record.launches?[nonce] = launch
            if launch.text == taskDraft {
                record.taskDraft = nil
                record.taskPlan = nil
                record.taskID = nil
                updateTaskDraft()
            }
            preparingLaunch.insert(nonce)
            scheduleExpiry()
            persist { [weak self] success in
                guard let self, self.preparingLaunch.remove(nonce) != nil else { return }
                let matches = self.matchesReference(launch)
                if success && matches && self.isOnline {
                    self.scheduleCheck(nonce)
                    self.freshOrders.insert(nonce)
                    if self.connection.send(request, ping: true) { return }
                }
                // No launch entered the socket. A later connection must not
                // look up this nonce or adopt text from another pairing.
                guard self.record.launches?[nonce] != nil else { return }
                self.snags?.finish(nonce)
                self.finishLaunch(nonce)
                let reason: String
                if !success {
                    reason = LinkIssue.storage.localizedDescription
                    // The issue owns the failed text until explicit recovery.
                    self.reportLaunch(launch, nonce: nonce, delivery: .failed(reason))
                } else {
                    reason = matches ? (self.waitingReason ?? "尚未连接 Mac，请在恢复后重试") : Self.referenceChanged
                    self.record.giveBackTask(TaskDraft(id: launch.draft ?? nonce, text: launch.text ?? "", plan: launch.plan))
                    self.updateTaskDraft()
                }
                pending.settle(.rejected(reason), code: success && !matches ? launch.folder == nil ? "changed" : "gone" : nil)
                self.persist()
                self.scheduleExpiry()
                if let old { self.pump(old) }
            }
            return pending
        }
        if command.type == "close", let id = command.id { closes[nonce] = (id, nil) }
        if command.type == "stop", let reference {
            interrupted[reference.id] = nil
            if inFlight[reference.id] == nil, let row = lastSaid(in: reference.id), row.more != true, let text = row.text {
                interrupted[reference.id] = Interruption(nonce: nonce, agent: reference.agent, key: reference.key,
                                                        turnAt: reference.stateAt, prompt: row.id, text: text)
            }
        }
        watchAction(nonce)
        connection.send(request, ping: true)
        return pending
    }

    /// Ends the session on the Mac. `card` is the one the user confirmed on, and
    /// `working` says whether the user was told that running work ends with it.
    /// Sent once. After a reconnect only its outcome is asked for.
    /// `clean`: not when something unsent stands in the editor on the Mac.
    func close(_ card: SessionCard, working: Bool, clean: Bool = false) -> Pending {
        func refuse(_ reason: String, _ code: String? = nil) -> Pending {
            let pending = Pending()
            pending.settle(.rejected(reason), code: code)
            return pending
        }
        guard isOnline else { return refuse(waitingReason ?? "尚未连接 Mac，请在恢复后重试") }
        guard let current = self.card(card.id) else { return refuse("这个会话已经不在了", "gone") }
        guard current.unsupportedAgent != true, current.goesOn(with: card) else { return refuse("这个会话刚刚变了，请再看一眼", "changed") }
        guard working || !current.isBusy else { return refuse("它刚刚又开始工作了，没有关闭", "busy") }
        guard (current.background ?? 0) == (card.background ?? 0) else { return refuse("后台任务刚刚变了，请再看一眼", "changed") }
        guard !closes.values.contains(where: { $0.id == card.id }) else { return refuse("已经在关闭了", "busy") }
        return perform(PhoneMessage(type: "close", id: card.id, key: current.key, working: working, clean: clean ? true : nil, agent: card.agent))
    }

    private func endClose(_ nonce: String, isDone: Bool) {
        guard let id = closes[nonce]?.id else { return }
        guard isDone else {
            closes[nonce] = nil
            pump(id)
            return
        }
        // The list without it follows. Should it stay, its messages may go on.
        closes[nonce]?.timer = clock.after(10) { [weak self] in
            guard let self, self.closes.removeValue(forKey: nonce) != nil else { return }
            self.pump(id)
        }
    }

    private func watchAction(_ nonce: String) {
        actionDeadlines[nonce] = clock.after(15) { [weak self] in
            if self?.record.answers?[nonce] != nil {
                self?.finishAnswer(nonce, state: .unknown)
                return
            }
            self?.snags?.finish(nonce, unknown: true)
            self?.actions.removeValue(forKey: nonce)?.settle(.unknown)
            if let id = self?.interrupted.first(where: { $0.value.nonce == nonce })?.key { self?.interrupted[id] = nil }
            self?.stopChecking(nonce)
            self?.endClose(nonce, isDone: false)
            self?.peekIfIdle()
        }
    }
}

// MARK: - Questions, old conversations and settings of the Mac

extension AppStore {
    private func greet(_ features: Set<String>) {
        if abilities != features { abilities = features }
        if !features.contains("history") { cache.history = nil }
        if !features.contains("look") { look = nil }
        cache.abilities = features
        cache.look = look
        scheduleCache()
        wantsLook = features.contains("look")
        if isOnline { askForLook() }
    }

    /// Asks once. Nil when no answer came, an `error` or a refusal when the Mac did not want to.
    func ask(_ question: PhoneMessage, for limit: TimeInterval = 12) async -> HostMessage? {
        let nonce = UUID().uuidString
        var question = question
        question.nonce = nonce
        if question.type == "history.list" { snags?.begin(nonce, action: .history, agent: question.agent) }
        return await withCheckedContinuation { next in
            // Antigravity itself takes up to eight seconds to say what it has.
            let timer = clock.after(limit) { [weak self] in self?.finishCall(nonce, nil) }
            calls[nonce] = ({ next.resume(returning: $0) }, timer, question.type == "look.picture")
            if !write(question) { finishCall(nonce, nil) }
        }
    }

    /// Each window expires on its own, even if no further inbox arrives.
    private func showUsage(_ readings: [Usage]) {
        let now = clock.now.linkMilliseconds
        let current = readings.map { $0.current(at: now) }
        guard usage != current else { return }
        usage = current
        let next = current.flatMap { [$0.week == nil ? nil : $0.weekAt, $0.fiveHour == nil ? nil : $0.fiveHourAt] }
            .compactMap { $0 }.min()
        usageReset = next.map { at in
            clock.after(Double(at - now) / 1000) { [weak self] in
                guard let self else { return }
                self.showUsage(self.usage)
            }
        }
    }

    /// The Mac reads what is left from the assistants themselves. False: it could not, the old values stay.
    func refreshUsage() async -> Bool {
        guard readsUsage, let answer = await ask(PhoneMessage(type: "usage.refresh"), for: 18), answer.code == nil, let fresh = answer.usage else { return false }
        showUsage(fresh)
        return true
    }

    @discardableResult private func finishCall(_ nonce: String?, _ answer: HostMessage?) -> Bool {
        guard let nonce, let call = calls.removeValue(forKey: nonce) else { return endEngine(nonce, answer) }
        call.timer.cancel()
        snags?.finish(nonce, unknown: answer == nil || answer?.status == "unknown")
        call.answer(answer)
        return true
    }

    /// Another model or effort for a session that runs. `heard` gets the answer, and after
    /// `queued` also how it ended. Nil: none came. What the Mac says stands in the card.
    func setEngine(_ choice: EngineChoice, for card: SessionCard, heard: @escaping (HostMessage?) -> Void) {
        let nonce = UUID().uuidString
        snags?.begin(nonce, action: .engine, agent: card.agent)
        // The Mac goes through a menu of the assistant, step by step.
        engineCalls[nonce] = (card.id, heard, clock.after(30) { [weak self] in self?.endEngine(nonce, nil) })
        if !write(PhoneMessage(type: "engine.set", id: card.id, nonce: nonce, model: choice.model, effort: choice.effort, key: card.key, agent: card.agent)) {
            endEngine(nonce, nil)
        }
    }

    func noteEngine(_ engine: SessionEngine?, of id: SessionID) {
        guard let engine, let index = sessions.firstIndex(where: { $0.id == id }), sessions[index].engine != engine else { return }
        sessions[index].engine = engine
    }

    @discardableResult private func endEngine(_ nonce: String?, _ answer: HostMessage?) -> Bool {
        guard let nonce, let call = engineCalls.removeValue(forKey: nonce) else { return false }
        call.timer?.cancel()
        snags?.finish(nonce, unknown: answer == nil || answer?.status == "unknown")
        noteEngine(answer?.engine, of: call.id)
        if answer?.status == "queued" { engineCalls[nonce] = (call.id, call.heard, nil) }
        // A lost connection says nothing about one that waits. The next list does.
        if answer != nil || call.timer != nil { call.heard(answer) }
        return true
    }

    /// The first page as it was last seen.
    var keptHistory: [PastChat] { cache.history ?? [] }

    func keepHistory(_ chats: [PastChat]) {
        guard cache.history != chats else { return }
        cache.history = chats
        scheduleCache()
    }

    func history(_ query: String, _ agent: AgentKind?, after: String?) async -> HostMessage? {
        await ask(PhoneMessage(type: "history.list", limit: 40, query: String(query.prefix(200)), after: after, agent: agent))
    }

    /// Goes on with an old conversation. When it is open on the Mac nothing starts, and its session is named.
    func resume(_ chat: PastChat, access: LaunchAccess) -> Pending {
        perform(PhoneMessage(type: "launch", kind: chat.agent, resume: chat.ref, access: access), title: chat.title)
    }

    /// What a new session starts with may have changed on the Mac while nobody could ask.
    private func askForLook() {
        guard wantsLook, isOnline, !asksLook else { return }
        asksLook = true
        Task {
            await askLook()
            asksLook = false
        }
    }

    func askLook() async {
        guard abilities.contains("look") else { return }
        let answer = await ask(PhoneMessage(type: "look.get"))
        if answer != nil { wantsLook = false }
        keepLook(answer)
    }

    func setLook(_ key: String, _ value: String) async -> HostMessage? {
        let answer = await ask(PhoneMessage(type: "look.set", value: value, key: key))
        keepLook(answer)
        return answer
    }

    /// The wallpaper itself. An answer without `jpeg`: the phone has it already.
    func picture(_ id: String, stamp: String?) async -> HostMessage? {
        guard abilities.contains("look.picture") else { return nil }
        return await ask(PhoneMessage(type: "look.picture", id: id, stamp: stamp))
    }

    private func keepLook(_ answer: HostMessage?) {
        guard let next = answer?.look, look != next else { return }
        look = next
        cache.look = next
        scheduleCache()
    }
}

// MARK: - Workers that were taken out of the list

extension AppStore {
    /// Without a key nothing is known about the conversation but its terminal.
    private func crewKey(_ card: SessionCard) -> String { card.key ?? "terminal " + card.id }

    private func clearedCrew(_ card: SessionCard) -> ClearedCrew? {
        // The same conversation may have got its final key meanwhile.
        cleared[crewKey(card)] ?? card.was.flatMap { cleared[$0] }
    }

    /// A new round also restores the worker in the inbox, even if there
    /// was no intervening snapshot that showed it running.
    private func reconcileCleared(_ crew: CrewState, in id: SessionID) {
        guard let card = card(id), var next = clearedCrew(card) else { return }
        let before = next.workers.count
        next.reconcile(crew)
        guard next.workers.count != before else { return }
        if let was = card.was { cleared[was] = nil }
        cleared[crewKey(card)] = next.workers.isEmpty ? nil : next
        record.cleared = cleared
        persist()
    }

    /// A hidden failure that begins anew leaves the count of the Mac. When it fails again that is news, also in a
    /// conversation that is not open here.
    private func followCleared() {
        var changed = false
        for card in sessions {
            guard let counts = card.crew, var one = clearedCrew(card), one.hiddenFailures > counts.failed else { continue }
            one.failed = counts.failed
            cleared[cleared[crewKey(card)] != nil ? crewKey(card) : card.was ?? crewKey(card)] = one
            changed = true
        }
        if changed { record.cleared = cleared; persist() }
    }

    /// Everybody that belongs into the list. The workers themselves stay in
    /// `Conversation.crew`, for their pages.
    func listed(_ crew: CrewState?, in id: SessionID) -> CrewState? {
        guard var crew, let card = card(id), let cleared = clearedCrew(card) else { return crew }
        crew.workers.removeAll(where: cleared.hides)
        return crew
    }

    /// `crew`: everybody, with those that are hidden already. `only`: a single
    /// worker. Never one that is running or waits.
    func clear(_ crew: CrewState, in id: SessionID, only worker: Worker.ID? = nil) {
        guard let card = card(id) else { return }
        let settled = crew.settled.filter { worker == nil || $0.id == worker }
        guard !settled.isEmpty else { return }
        let now = clock.now.linkMilliseconds
        var next = clearedCrew(card) ?? ClearedCrew(at: now)
        next.add(settled, of: crew, at: now)
        if let was = card.was { cleared[was] = nil }
        cleared[crewKey(card)] = next
        while cleared.count > ClearedCrew.most, let oldest = cleared.min(by: { $0.value.at < $1.value.at })?.key { cleared[oldest] = nil }
        record.cleared = cleared
        persist()
    }

    func restoreCrew(in id: SessionID) {
        guard let card = card(id), clearedCrew(card) != nil else { return }
        if let was = card.was { cleared[was] = nil }
        cleared[crewKey(card)] = nil
        record.cleared = cleared
        persist()
    }

    /// For the small herd in the inbox, which only knows numbers. What runs and
    /// what waits stays as the Mac has counted it.
    func withoutCleared(_ card: SessionCard) -> SessionCard {
        guard let counts = card.crew, let cleared = clearedCrew(card) else { return card }
        var card = card
        card.crew?.done = max(0, counts.done - cleared.workers.values.filter { $0.outcome == .done }.count)
        card.crew?.failed = max(0, counts.failed - cleared.hiddenFailures)
        // The roster of the open conversation knows it exactly.
        if counts.failed > 0, hasConfirmedInbox, let feed, feed.id == card.id, subscribed(feed), !feed.isStale,
           let crew = feed.crew, crew.running.count == counts.running, crew.waiting.count == counts.waiting,
           crew.workers.filter({ $0.state == .done }).count == counts.done {
            let failed = crew.workers.filter { $0.state == .failed }
            if failed.count == counts.failed { card.crew?.failed = failed.filter { !cleared.hides($0) }.count }
        }
        return card
    }
}

// MARK: - After this turn

extension AppStore {
    /// This Mac can keep a message until the running turn has ended.
    var keepsForLater: Bool { receivedWelcome && abilities.contains("send.next") }

    /// These begin another conversation. What is written after them belongs to that one, so they cannot wait.
    static func startsOver(_ text: String) -> Bool { clears.values.contains { $0.contains(text.trimmingCharacters(in: .whitespacesAndNewlines)) } }

    /// What waits for the end of the turn stands behind everything that does not. The queue of the assistant comes first.
    private func place(_ item: OutgoingItem) {
        let next = item.waits && item.active ? nil : record.outbox.firstIndex { $0.id == item.id && (item.waits ? $0.later == true && $0.active : $0.waits) }
        record.outbox.insert(item, at: next ?? record.outbox.endIndex)
    }

    /// The assistant has put it into its queue, behind everything that it has confirmed before. Only what the Mac
    /// keeps itself comes later.
    private func joinQueue(_ nonce: String) {
        guard let index = record.outbox.firstIndex(where: { $0.nonce == nonce && $0.isQueued }) else { return }
        let item = record.outbox[index], id = item.id
        let isFirst = !record.outbox.contains { $0.id == id && $0.isQueued && $0.nonce != nonce }
        if let card = card(id), card.owns(item.recipient),
           record.queues?[id]?.owner.map(card.owns) != true || isFirst && record.queues?[id]?.head == nil {
            record.queues = (record.queues ?? [:]).merging([id: QueueStep(owner: DraftRecipient(card), end: card.end)]) { $1 }
        }
        guard record.outbox[(index + 1)...].contains(where: { $0.id == id && !($0.later == true && $0.active) }) else { return }
        record.outbox.remove(at: index)
        conversations[id]?.removeLocal(nonce)
        place(item)
        conversations[id]?.update(item)
    }

    /// The Mac has it, or will be asked under the same name. The next message need not wait for it.
    private func handOver(_ nonce: String, in id: SessionID) {
        guard inFlight[id] == nonce, let index = record.outbox.firstIndex(where: { $0.nonce == nonce && $0.isHeld }) else { return }
        record.outbox[index].checkingOutcome = true
        // How long it waits says nothing about the way to the Mac.
        snags?.cancel(nonce)
        inFlight[id] = nil
        conversations[id]?.update(record.outbox[index])
        pump(id)
    }

    /// The same message under the same name: the Mac takes it up again, or says what became of it. One that is wanted
    /// back is not asked for itself. In the queue of the assistant it counts as delivered, whatever became of it there.
    private func askHeld(_ nonce: String) {
        guard delivers, let index = record.outbox.firstIndex(where: { $0.nonce == nonce && ($0.isHeld || $0.recall != nil) }) else { return }
        guard keepsForLater || record.outbox[index].recall != nil else { return }
        if record.outbox[index].isHeld { record.outbox[index].checkingOutcome = true }
        scheduleCheck(nonce)
        if let recall = record.outbox[index].recall { connection.send(PhoneMessage(type: "send.cancel", nonce: recall.nonce, target: nonce)) }
        else { connection.send(record.outbox[index].message, ping: true) }
    }

    /// The end of the turn comes with the inbox as well. The word about the message may have been lost.
    private func followHeld() {
        guard keepsForLater else { return }
        for item in record.outbox where item.isHeld && awaitingResult[item.nonce] == nil && !preparing.contains(item.nonce) && !turnRuns(in: item.id) {
            scheduleCheck(item.nonce)
        }
    }

    private func turnRuns(in id: SessionID) -> Bool {
        guard let card = card(id) else { return false }
        return card.state == .needsYou || card.turn == .working || card.turn == nil && card.state == .working
    }

    /// The assistant gives back what lies in its queue.
    var recallsQueued: Bool { abilities.contains("send.recall") }

    /// With the next turn the first message of the queue has begun. The others stand behind that one now.
    private func followQueue() {
        let before = record.queues
        for id in Set(record.outbox.filter(\.isQueued).map(\.id)).union((before ?? [:]).keys) {
            guard let card = card(id) else { record.queues?[id] = nil; continue }
            let queued = record.outbox.filter { $0.id == id && $0.isQueued && card.owns($0.recipient) }.map(\.nonce)
            let owner = DraftRecipient(card)
            if before?[id]?.owner.map(card.owns) != true { record.queues?[id] = nil }
            var step = record.queues?[id] ?? QueueStep(owner: owner, end: card.end)
            step.owner?.key = card.key
            if card.turn == .working {
                if step.hasRested || card.end != nil && card.end != step.end {
                    // Its record can have been faster than the card. Then nobody else has begun.
                    if let head = step.head ?? queued.first, queued.contains(head), let index = record.outbox.firstIndex(where: { $0.nonce == head }) {
                        record.outbox[index].hasBegun = true
                        conversations[id]?.update(record.outbox[index])
                    }
                    step = QueueStep(owner: owner, end: card.end)
                }
            } else if card.state == .done || card.state == .idle {
                step.hasRested = true
                step.head = step.head ?? queued.first
            } else { continue }
            let isOver = step.head == nil && queued.isEmpty
            record.queues = (record.queues ?? [:]).merging([id: step]) { $1 }
            if isOver { record.queues?[id] = nil }
        }
        if record.queues != before { persist() }
    }

    func recall(_ nonce: String, in id: SessionID, now: Bool, done: @escaping (RecallEnd) -> Void) {
        guard let index = record.outbox.firstIndex(where: { $0.id == id && $0.nonce == nonce && ($0.later == true && $0.active || $0.isQueued && recallsQueued) }) else { return done(.gone) }
        guard record.outbox[index].wait != nil, !preparing.contains(nonce) else {
            // It has not left the phone.
            guard now else { return done(cancel(nonce, in: id, toDraft: true) ? .back : .gone) }
            sendNow(at: index)
            return done(.back)
        }
        // One question, however often it is tapped.
        guard record.outbox[index].recall == nil else { return }
        // On the disk before the Mac hears of it. It can let go of the message while this app ends, and from then on
        // only the phone has the words.
        var next = record
        next.outbox[index].recall = Recall(now: now)
        guard commit(next) else { return done(.unsaved) }
        recalls[nonce] = done
        conversations[id]?.update(record.outbox[index])
        scheduleExpiry()
        askHeld(nonce)
    }

    private func finishRecall(at index: Int, _ status: String, _ code: String? = nil) {
        let item = record.outbox[index], now = item.recall?.now == true
        // Still under way: the same question goes out again after a while.
        guard status == "delivered" || status == "rejected" || status == "unknown" else { return }
        stopChecking(item.nonce)
        let done = recalls.removeValue(forKey: item.nonce)
        guard status == "delivered" else {
            record.outbox[index].recall = nil
            let end: RecallEnd
            switch (status, item.wait) {
            case ("unknown", .queued), ("unknown", .begun):
                // It may be read or not. It never goes out again by itself.
                end = .unsure
                record.outbox[index].delivery = .unknown
                record.outbox[index].deliveryCode = OutgoingItem.unsureRecall
                record.outbox[index].deliveryMessage = "不确定有没有撤回，它可能还会被读到"
            case ("unknown", _): end = .unsure
            case _ where code == "offline": end = .offline
            // It can still lie there. Only a turn that takes it says otherwise.
            case (_, .queued): end = .refused
            default: end = item.delivery == .unknown ? .unsure : .gone
            }
            conversations[item.id]?.update(record.outbox[index])
            persist()
            scheduleExpiry()
            // Of one that the Mac keeps itself the next question is what became of it.
            if item.isHeld { askHeld(item.nonce) }
            done?(end)
            return
        }
        // After a new start nobody listens any more, and the words come back all the same.
        var isBack = true
        if now { sendNow(at: index) } else { isBack = cancel(item.nonce, in: item.id, toDraft: true, isBack: true) }
        done?(isBack ? .back : .gone)
    }

    /// An ordinary message from now on. The Mac knows the old name as taken back.
    private func sendNow(at index: Int) {
        let item = record.outbox.remove(at: index), id = item.id
        if preparing.remove(item.nonce) != nil { inFlight[id] = nil }
        record.leaveQueue(item.nonce, in: id)
        stopChecking(item.nonce)
        conversations[id]?.removeLocal(item.nonce)
        var next = OutgoingItem(id: id, text: item.text, mode: item.mode, madeAt: clock.now.linkMilliseconds)
        (next.agent, next.key, next.title) = (item.agent, item.key, item.title)
        // Behind a “/clear” that has not gone out yet it has no recipient of its own.
        next.afterClear = item.afterClear
        (next.close, next.isCommand, next.duplicateRisk) = (item.close, item.isCommand, item.duplicateRisk)
        if let files = item.filesAgain {
            next.files = files
            if let sent = record.sent?.removeValue(forKey: item.nonce) { record.sent?[next.nonce] = SentFiles(id: sent.id, files: files) }
            publishFiles()
            desk.again(files.map(\.id))
        }
        beginSend(next)
        place(next)
        conversations[id]?.update(next)
        persist()
        scheduleExpiry()
        pump(id)
    }

    /// The line under the newest message stays as it is when the outbox lets go of it, and after a new start.
    private func noteLanding(_ row: FeedItem, of item: OutgoingItem) {
        guard (record.landed?[item.id]?.at ?? .min) <= row.at ?? .max else { return }
        if record.landed == nil { record.landed = [:] }
        record.landed?[item.id] = Landed(nonce: item.nonce, row: row.nonce == nil ? nil : row.id, at: row.at, into: item.into)
        if let all = record.landed, all.count > Landed.most, let oldest = all.min(by: { ($0.value.at ?? 0) < ($1.value.at ?? 0) }) { record.landed?[oldest.key] = nil }
    }

    func landing(of nonce: String?, in id: SessionID) -> Landing? {
        guard let last = record.landed?[id], last.nonce == nonce else { return nil }
        return last.into
    }
}

// MARK: - Stop first, then send

extension AppStore {
    /// The turn has ended, and the message goes. Or it has not, and the message says so and stays.
    func stopped(_ nonce: String, in id: SessionID, problem: String?) {
        if conversations[id]?.stoppedWhileReading(nonce, problem: problem) == true { return }
        guard let index = record.outbox.firstIndex(where: { $0.nonce == nonce && $0.id == id && $0.afterStop == true && $0.active }) else { return }
        record.outbox[index].afterStop = nil
        if let problem {
            record.outbox[index].delivery = .failed(problem)
            stopClear(nonce, reason: problem)
        }
        conversations[id]?.update(record.outbox[index])
        persist()
        scheduleExpiry()
        pump(id)
    }

    /// Claude puts the text of a turn that was stopped early back into its editor. It stands in the
    /// conversation already, so the message goes past it: at once, one time, and it is no draft here.
    private func goPast(_ item: OutgoingItem, at index: Int) -> Bool {
        guard let stop = interrupted.removeValue(forKey: item.id), !item.isUncertain, stop.confirmed, stop.agent == item.agent, stop.key == item.key,
              let row = lastSaid(in: item.id), row.id == stop.prompt, row.text == stop.text,
              item.mac == nil, let draft = item.refusal?.draft,
              item.refusal?.ways(item.deliveryCode).contains(.aside) == true,
              SaidText.isBack(draft, of: stop.text) else { return false }
        // In its place, so that what was written later stays behind it.
        var again = item
        again.nonce = UUID().uuidString
        snags?.replace(item.nonce, with: again.nonce)
        again.delivery = .queued
        (again.attemptedAt, again.echoID, again.nonceEcho) = (nil, nil, nil)
        (again.refusal, again.deliveryCode, again.deliveryMessage, again.replayKey) = (nil, nil, nil, nil)
        (again.sure, again.close, again.later) = (nil, nil, nil)
        again.mac = MacText(text: draft, do: .aside)
        if let files = record.sent?.removeValue(forKey: item.nonce) {
            record.sent?[again.nonce] = files
            publishFiles()
        }
        record.outbox[index] = again
        conversations[item.id]?.removeLocal(item.nonce)
        conversations[item.id]?.update(again)
        persist()
        scheduleExpiry()
        pump(item.id)
        return true
    }

    /// The last message of the user that is in the record of the assistant.
    private func lastSaid(in id: SessionID) -> FeedItem? {
        (conversations[id]?.items ?? cache.feeds[id]?.items ?? []).last { $0.kind == .user && !$0.isLocal }
    }
}

/// Whether the editor on the Mac holds what the user has said before. Pure, tested.
enum SaidText {
    /// A line can wrap on the screen. A prefix or different spacing may be another draft.
    static func isBack(_ draft: String, of said: String) -> Bool {
        guard !draft.allSatisfy(\.isWhitespace) else { return false }
        return draft == said || draft.replacingOccurrences(of: "\n", with: " ") == said ||
            draft.replacingOccurrences(of: "\n", with: "") == said
    }
}

// MARK: - Commands of the assistant

extension AppStore {
    /// Nil: there is nothing to choose from, and typing “/” is ordinary text.
    func commands(in id: SessionID) -> [Command]? {
        guard hasCommands != false, let list = commandLists[id], list.agent == card(id)?.agent, !list.items.isEmpty else { return nil }
        return list.items
    }

    private func greetCommands(_ event: HostMessage) {
        hasCommands = event.features?.contains("commands") == true
        askCommands()
    }

    private func endCommands() {
        hasCommands = nil
        askedCommands = nil
    }

    private func askCommands() {
        guard hasCommands == true, isOnline, let id = feed?.id, let card = card(id), card.canReceiveDraft,
              askedCommands.map({ $0 != (id, card.agent) }) ?? true else { return }
        askedCommands = (id, card.agent)
        write(PhoneMessage(type: "commands.list", id: id, nonce: UUID().uuidString))
    }

    private func receivedCommands(_ event: HostMessage) {
        guard let id = event.id, let asked = askedCommands, asked.id == id, asked.agent == card(id)?.agent, let items = event.commands else { return }
        var seen = Set<String>()
        let names = items.filter { item in
            guard let first = item.name.first, "/$".contains(first), item.name.count > 1, !item.name.contains(where: \.isWhitespace) else { return false }
            return seen.insert(item.name).inserted
        }
        let list = CommandList(agent: asked.agent, rev: event.commandsRev ?? "", items: names)
        guard commandLists[id] != list else { return }
        commandLists[id] = list
        cache.commands = commandLists
        cache.trim()
        scheduleCache()
    }
}

// MARK: - Web pages of the Mac

struct WebLease: Equatable, Sendable {
    var address: String
    var port: UInt16
    var ticket: String
    var route: TunnelRoute = .external
}

/// Files that the Mac serves for one page. The path is ready for an address.
struct WebFile: Equatable, Sendable {
    var token: String
    var path: String
    var name: String
}

enum WebFileProblem: String, Error { case missing, kind, outside, access, failed, lost }

extension AppStore {
    /// One lease for each connection. Asked for once more when there was no answer.
    func openWeb() {
        guard hasWeb == true, !isDemo, pairedAddress != nil, webLease == nil, webRequest == nil, connection.isInFront || carriesFiles else { return }
        let nonce = UUID().uuidString
        webRequest = nonce
        webTimer = clock.after(12) { [weak self] in
            guard let self, self.webRequest == nonce else { return }
            self.webRequest = nil
            self.desk.missedLease(timedOut: true)
            self.webChanged?()
        }
        guard write(PhoneMessage(type: "web.open", nonce: nonce)) else {
            if webRequest == nonce {
                webRequest = nil
                webTimer = nil
                desk.missedLease(timedOut: false)
            }
            return
        }
        if watchesWeb { write(PhoneMessage(type: "web.watch", on: true)) }
    }

    /// While a page is open the Mac says where something is listening.
    func watchWeb(_ on: Bool) {
        guard watchesWeb != on else { return }
        watchesWeb = on
        if !on { webPorts = []; knowsWebPorts = false }
        if webLease != nil || webRequest != nil { write(PhoneMessage(type: "web.watch", on: on)) }
    }

    func webFile(_ path: String, in id: SessionID) async -> Result<WebFile, WebFileProblem> {
        // The Mac ends the connection when a message has not the right form.
        guard path.utf8.count <= 4096, !path.contains(where: { $0.isNewline || $0 == "\0" }), id.hasPrefix(scope + "term_") else { return .failure(.kind) }
        guard webLease != nil else { return .failure(.lost) }
        let nonce = UUID().uuidString
        return await withCheckedContinuation { next in
            let timer = clock.after(8) { [weak self] in self?.answerWebFile(nonce, .failure(.failed)) }
            webFiles[nonce] = ({ next.resume(returning: $0) }, timer)
            if !write(PhoneMessage(type: "web.file", id: id, nonce: nonce, path: path)) { answerWebFile(nonce, .failure(.lost)) }
        }
    }

    private func answerWebFile(_ nonce: String?, _ result: Result<WebFile, WebFileProblem>) {
        guard let nonce, let waiting = webFiles.removeValue(forKey: nonce) else { return }
        waiting.timer.cancel()
        waiting.answer(result)
    }

    /// The lease went with its connection.
    private func endWeb() {
        webRequest = nil
        webTimer = nil
        hasWeb = nil
        webPorts = []
        knowsWebPorts = false
        for nonce in Array(webFiles.keys) { answerWebFile(nonce, .failure(.lost)) }
        guard webLease != nil else { return }
        webLease = nil
        webChanged?()
    }

    private func receivedWeb(_ event: HostMessage) {
        switch event.type {
        case "web.ready":
            guard let nonce = webRequest, nonce == event.nonce, let address = pairedAddress else { return }
            webRequest = nil
            webTimer = nil
            defer {
                if webLease == nil { desk.missedLease(timedOut: false) }
                webChanged?()
            }
            if let port = event.port, (1024...65535).contains(port), let ticket = event.ticket, Self.isKey(ticket, 48) {
                guard let route = connection.tunnelRoute else { return }
                switch (usingWay, route) {
                case (.builtIn, .builtIn), (.external, .external): break
                default: return
                }
                webLease = WebLease(address: address, port: UInt16(port), ticket: ticket, route: route)
                webHosts = (event.hosts ?? []).prefix(32).filter { !$0.isEmpty && $0.utf8.count <= 253 }
                noteHost(webHosts)
            }
        case "web.error":
            guard let nonce = webRequest, nonce == event.nonce else { return }
            webRequest = nil
            webTimer = nil
            desk.missedLease(timedOut: false)
            webChanged?()
        case "web.ports":
            guard watchesWeb, let ports = event.ports else { return }
            knowsWebPorts = true
            webPorts = Set(ports.prefix(64).filter { (1024...65535).contains($0) })
            webChanged?()
        case "web.file.ready":
            guard let token = event.token, Self.isKey(token, 32), let path = event.path, path.hasPrefix("/"), !path.hasPrefix("//"),
                  URL(string: "http://localhost:1024" + path)?.host == "localhost" else { answerWebFile(event.nonce, .failure(.failed)); return }
            answerWebFile(event.nonce, .success(WebFile(token: token, path: path, name: event.name ?? "")))
        case "web.file.error":
            answerWebFile(event.nonce, .failure(event.fileReason.flatMap(WebFileProblem.init(rawValue:)) ?? .failed))
        default: break
        }
    }

    private static func isKey(_ text: String, _ count: Int) -> Bool {
        text.utf8.count == count && text.allSatisfy { $0.isASCII && $0.isHexDigit }
    }
}

// MARK: - Draft ownership and recovery

extension AppStore {
    func card(_ id: SessionID) -> SessionCard? { self[session: id] }

    private func storedDraft(_ id: SessionID) -> String {
        id == Self.legacyTask ? taskDraft : record.drafts[id] ?? ""
    }

    // Only pre-upgrade drafts can lack an owner. Pin them to the first
    // known agent, including one in the cold-start cache.
    private func bindRecipients(stale: Bool = false) {
        if !stale { desk.resolveRecipients(sessions) }
        var changed = !stale && record.resolveRecipients(sessions, preparing: preparing)
        if !stale, let echoes = record.textEchoes {
            for id in echoes.keys {
                guard let previous = feedRecipient(in: id), let current = card(id), !current.owns(previous) else { continue }
                record.textEchoes?[id] = nil
                changed = true
            }
        }
        for (id, text) in record.drafts where !text.isEmpty && record.recipients?[id] == nil {
            guard let current = card(id), current.canReceiveDraft else { continue }
            record.setDraft(text, in: id, for: DraftRecipient(current))
            changed = true
        }
        if changed { persist() }
    }

    func draftAgent(in id: SessionID) -> AgentKind? { record.recipients?[id]?.agent }

    func uncertainDraft(in id: SessionID) -> Bool { record.recipients?[id]?.isUncertain == true }

    func draftTarget(in id: SessionID) -> DraftTarget {
        guard let current = card(id), current.canReceiveDraft else { return .shell }
        guard let recipient = record.recipients?[id] else { return .same }
        if let agent = recipient.agent, agent != current.agent { return .otherAgent(agent) }
        if recipient.afterClear != nil, recipient.mixed != true,
           let next = record.pendingClears?.first(where: { $0.id == id })?.successor, current.owns(next) { return .same }
        guard recipient.agent != nil, recipient.key == current.key, recipient.mixed != true else { return .newConversation }
        return .same
    }

    func adoptDraft(in id: SessionID) -> Bool {
        let text = record.drafts[id] ?? ""
        guard !text.isEmpty || record.hasFiles(id), let current = card(id) else { return false }
        switch draftTarget(in: id) {
        case .otherAgent, .newConversation:
            var owner = DraftRecipient(current)
            owner.isUncertain = record.recipients?[id]?.isUncertain
            record.setDraft(text, in: id, for: owner)
            publishDraft(id)
            persist()
            return true
        case .same, .shell: return false
        }
    }

    private func editorBusy(_ id: SessionID) -> Bool {
        desk.reading[id] != nil || conversations[id]?.isComposing == true || conversations[id]?.isPreparing == true
    }

    private func keepUnsent(_ item: OutgoingItem) {
        if let row = record.keepUnsent(item, busy: editorBusy(item.id)) {
            conversations[item.id]?.update(row)
        } else { publishDraft(item.id) }
    }

    private func mergeDraft(_ text: String, in id: SessionID, for recipient: DraftRecipient?) {
        record.returnText(text, in: id, for: recipient, composing: conversations[id]?.isComposing == true)
        publishDraft(id)
    }

    func returnText(_ text: String, in id: SessionID) {
        guard !text.isEmpty else { return }
        mergeDraft(text, in: id, for: record.recipients?[id] ?? DraftRecipient(card(id)))
        persist()
    }

    /// The request that a draft was begun for. Kept with it, also through a new start.
    func draftRequest(in id: SessionID) -> Prompt.ID? { record.recipients?[id]?.request }

    func bindDraft(in id: SessionID, to request: Prompt.ID?) {
        guard id != Self.legacyTask, draftRequest(in: id) != request else { return }
        if record.recipients == nil { record.recipients = [:] }
        record.recipients?[id, default: DraftRecipient(card(id))].request = request
        scheduleDraftSave()
    }

    func beginComposition(in id: SessionID) {
        // Some editors publish their first text only after unmarking it.
        guard id != Self.legacyTask, record.recipients?[id] == nil else { return }
        if record.recipients == nil { record.recipients = [:] }
        let owner = record.draftOwner(card(id))
        record.recipients?[id] = owner
    }

    func finishComposition(in id: SessionID) {
        guard record.returned?[id] != nil else {
            if record.drafts[id] == nil, !record.hasFiles(id) { record.recipients?[id] = nil }
            conversations[id]?.refreshTarget()
            return
        }
        record.finishComposition(in: id)
        publishDraft(id)
        persist()
    }

    // User-initiated transfers publish only after the entire replacement
    // journal has reached disk on the same queue as ordinary writes.
    private func commit(_ next: PhoneRecord) -> Bool {
        writeVersion += 1
        guard isDemo || (pairedAddress != nil && disk.withdraw(next)) else {
            storageIssue = LinkIssue.storage.localizedDescription
            return false
        }
        draftTimer = nil
        readTimer = nil
        journalDirty = false
        storageIssue = nil
        record = next
        refreshLeftovers()
        noteOutgoing()
        return true
    }

    private func recoverable(_ item: OutgoingItem) -> Bool {
        guard record.launches?[item.nonce] == nil else { return false }
        switch item.delivery {
        case .failed, .unknown: return true
        case .queued: return item.attemptedAt == nil
        case .sending, .delivered: return false
        }
    }

    /// The same for sessions that are still open. The message stands in its conversation, and the
    /// inbox says so. One that the Mac has recorded did arrive, whatever became of its receipt.
    private func refreshStuck() {
        var next: [SessionID: Stuck] = [:], lost: [SessionID: [LostSend]] = [:]
        for item in record.outbox where item.nonceEcho != true && item.recall == nil && recoverable(item) {
            let isGone = orphanedIDs.contains(item.id)
            guard isGone || item.delivery != .queued else { continue }
            // The notice action says itself what became of its words, except when they were thrown away after that.
            let isTold = item.isNoticeReply == true && item.deliveredAt == nil
            // One that could not be taken back for certain did arrive.
            if !isTold, item.deliveryCode != OutgoingItem.unsureRecall {
                lost[item.id, default: []].append(LostSend(nonce: item.nonce, text: item.text, title: item.title, isUncertain: item.delivery == .unknown))
            }
            guard !isGone else { continue }
            var stuck = next[item.id] ?? Stuck(first: item.nonce)
            if item.delivery == .unknown { stuck.uncertain += 1 } else { stuck.failed += 1 }
            next[item.id] = stuck
        }
        if stuck != next { stuck = next }
        if self.lost != lost { self.lost = lost }
    }

    private func refreshLeftovers() {
        refreshStuck()
        if orphanedIDs.isEmpty {
            if !leftovers.isEmpty { leftovers = [] }
            return
        }
        let items = record.outbox.filter { orphanedIDs.contains($0.id) && recoverable($0) }
        let grouped = Dictionary(grouping: items, by: \.id)
        let next: [Leftover] = orphanedIDs.sorted().compactMap { id in
            let pending = record.returned?[id] ?? []
            var texts = (grouped[id] ?? []).map(\.text) + pending.map(\.text)
            if let draft = record.drafts[id], !draft.isEmpty { texts.append(draft) }
            let files = (grouped[id] ?? []).flatMap { $0.files ?? [] } + (record.attached?[id] ?? [])
            texts.removeAll(where: \.isEmpty)
            guard !texts.isEmpty || !files.isEmpty else { return nil }
            let owner = record.recipients?[id] ?? grouped[id]?.first?.recipient ?? pending.first?.recipient
            let uncertain = grouped[id]?.contains(where: \.isUncertain) == true ||
                record.recipients?[id]?.isUncertain == true || pending.contains { $0.recipient?.isUncertain == true }
            return Leftover(id: id, title: owner?.title ?? card(id)?.title ?? id,
                            agent: owner?.agent ?? .shell, texts: texts, isUncertain: uncertain, files: files.count)
        }
        if leftovers != next { leftovers = next }
    }

    @discardableResult func discardLeftover(_ id: SessionID) -> Bool { resolveLeftover(id, to: nil) }
    // Compatibility for the original inbox. New callers pass the card shown in the menu.
    @discardableResult func moveLeftover(_ id: SessionID, to target: SessionID) -> Bool {
        guard let current = card(target) else { return false }
        return moveLeftover(id, to: current)
    }

    @discardableResult func moveLeftover(_ id: SessionID, to target: SessionCard) -> Bool {
        guard target.canReceiveDraft, let current = card(target.id),
              target.agent == current.agent, target.key == current.key else { return false }
        return resolveLeftover(id, to: target.id)
    }

    @discardableResult func moveLeftover(_ shown: Leftover, to target: SessionCard) -> Bool {
        guard leftovers.contains(shown) else { return false }
        return moveLeftover(shown.id, to: target)
    }

    func canAddToDraft(_ id: SessionID) -> Bool {
        !isRestoring && draftTarget(in: id) == .same && !uncertainDraft(in: id) && draftRequest(in: id) == nil && !editorBusy(id)
    }

    private func resolveLeftover(_ id: SessionID, to target: SessionID?) -> Bool {
        guard let entry = leftovers.first(where: { $0.id == id }), conversations[id]?.isComposing != true,
              card(id)?.canReceiveDraft != true else { return false }
        var next = record
        if let target {
            guard !entry.isUncertain, canAddToDraft(target) else { return false }
            let owner = next.recipients?[target] ?? next.draftOwner(card(target))
            // An explicit append keeps even two identical paragraphs.
            let parts = [next.drafts[target]].compactMap { $0 } + entry.texts
            next.setDraft(parts.joined(separator: "\n"), in: target, for: owner)
            next.moveFiles(of: record.outbox.filter { $0.id == id && recoverable($0) }, from: id, to: target, for: owner)
        }
        let files = target == nil ? (record.attached?[id] ?? []) + record.outbox.filter { $0.id == id && recoverable($0) }.flatMap { $0.files ?? [] } : []
        next.attached?[id] = nil
        next.setDraft("", in: id, for: nil)
        next.returned?[id] = nil
        let removed = record.outbox.filter { $0.id == id && recoverable($0) }
        next.outbox.removeAll { $0.id == id && recoverable($0) }
        guard commit(next) else { return false }
        for item in removed {
            stopChecking(item.nonce)
            conversations[id]?.removeLocal(item.nonce)
        }
        throwAway(files)
        publishFiles()
        publishDraft(id)
        if let target { publishDraft(target) }
        scheduleExpiry()
        return true
    }
}

// MARK: - Files of drafts and messages

extension AppStore {
    func files(in id: SessionID) -> [Attachment] { chosen[id] ?? [] }

    func place(of file: Attachment) -> URL { disk.files.appending(path: file.id + "/" + file.name) }

    /// False: there was no room for it. `source` is a copy that nobody else needs.
    func attach(_ file: Attachment, from source: URL, to id: SessionID, for recipient: DraftRecipient? = nil) -> Bool {
        guard !isRestoring, isDemo || pairedAddress != nil, disk.reserveFile(file.id) else { return false }
        let goal = place(of: file)
        do {
            try FileManager.default.createDirectory(at: goal.deletingLastPathComponent(), withIntermediateDirectories: true,
                                                    attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
            try FileManager.default.moveItem(at: source, to: goal)
        } catch { return false }
        var owner = recipient ?? DraftRecipient(card(id))
        if card(id)?.owns(owner) == true {
            owner.afterClear = record.draftOwner(card(id)).afterClear
            // The card can arrive between choosing a photo and reading it.
            if let nonce = owner.afterClear, let draft = record.recipients?[id], draft.afterClear == nonce { owner = draft }
        }
        record.attach([file], to: id, for: owner)
        if let files = record.attached?[id] { record.attached?[id] = desk.ordered(files, in: id) }
        publishFiles()
        conversations[id]?.refreshTarget()
        persist()
        return true
    }

    func detach(_ file: Attachment.ID, from id: SessionID) {
        guard let old = record.attached?[id]?.first(where: { $0.id == file }) else { return }
        record.attached?[id]?.removeAll { $0.id == file }
        if !record.hasFiles(id), record.drafts[id] == nil { record.recipients?[id] = nil }
        throwAway([old])
        publishFiles()
        persist()
    }

    /// What the Mac still has to get, messages first.
    var filesToBring: [Attachment] {
        let now = clock.now.linkMilliseconds
        let sending = record.outbox.filter { $0.active && $0.attemptedAt == nil && inlineIssue($0) == nil }.flatMap { $0.files ?? [] }
        // Behind other apps only what was sent.
        let drafts = connection.isInFront ? (record.attached ?? [:]).flatMap { id, files -> [Attachment] in
            guard let limit = card(id)?.messageLimit else { return files }
            // Until the whole selection has been read we cannot know whether it fits.
            guard desk.reading[id] == nil, FileRules.inlineIssue(files, text: storedDraft(id), limit: limit) == nil else { return [] }
            return files
        } : []
        // Renew an expired token only when the draft becomes a message.
        return sending.filter { !$0.isThere(now) } + drafts.filter { $0.token == nil }
    }

    /// Nobody has taken it away. What has begun may end, also behind other apps.
    func isWanted(_ file: Attachment.ID) -> Bool {
        filesToBring.contains { $0.id == file } || (record.attached ?? [:]).values.contains { $0.contains { $0.id == file && $0.token == nil } }
    }

    func brought(_ file: Attachment.ID, as token: String) {
        func note(_ files: inout [Attachment]?) {
            guard let index = files?.firstIndex(where: { $0.id == file }) else { return }
            files?[index].token = token
            files?[index].tokenAt = clock.now.linkMilliseconds
        }
        for id in (record.attached ?? [:]).keys { note(&record.attached![id]) }
        for index in record.outbox.indices where record.outbox[index].attemptedAt == nil { note(&record.outbox[index].files) }
        publishFiles()
        persist()
        for id in Set(record.outbox.filter { $0.active && $0.files?.contains { $0.id == file } == true }.map(\.id)) { pump(id) }
        filesMoved()
    }

    /// A message whose file does not get to the Mac stops waiting for it.
    func stopWaiting(for file: Attachment.ID, because reason: String) {
        guard let index = record.outbox.firstIndex(where: { $0.active && $0.attemptedAt == nil && $0.files?.contains { $0.id == file } == true }) else { return }
        record.outbox[index].delivery = .failed(reason)
        let item = record.outbox[index]
        conversations[item.id]?.update(item)
        persist()
        pump(item.id)
        filesMoved()
    }

    /// The nonce of a message that the record of the Mac shows without one.
    func sentNonce(_ row: FeedItem, in id: SessionID) -> String? {
        if let last = record.landed?[id], last.row == row.id, last.at == row.at { return last.nonce }
        return record.sent?.first { nonce, sent in
            guard sent.id == id, sent.row == row.id, sent.rowAt == row.at else { return false }
            guard let owner = record.sentRecipients?[nonce] else { return false }
            return card(id)?.owns(owner) == true
        }?.key
    }

    /// What went out with a message. Once the window goes on with another
    /// conversation, a message there can carry the same label.
    func files(of item: FeedItem, in id: SessionID) -> SentFiles? {
        guard let nonce = item.nonce, let sent = sentFiles[nonce], sent.id == id else { return nil }
        guard let owner = record.sentRecipients?[nonce], let card = card(id) else { return sent }
        return card.owns(owner) ? sent : nil
    }

    // A delta can withdraw a guessed label and name the right row, in either order.
    func correctPictures(_ batch: [FeedItem], in id: SessionID) -> [String: String] {
        guard record.sent?.isEmpty == false else { return [:] }
        var moved: [String: String] = [:]
        for row in batch where row.kind == .user {
            guard let nonce = row.nonce, let sent = record.sent?[nonce], sent.id == id, let old = sent.row,
                  let owner = record.sentRecipients?[nonce], card(id)?.owns(owner) == true,
                  old != row.id || sent.rowAt != row.at else { continue }
            moved[old] = nonce
            record.sent?[nonce]?.row = row.id
            record.sent?[nonce]?.rowAt = row.at
            if let at = row.at { record.textEchoes?[id, default: [:]][row.id] = at }
        }
        if !moved.isEmpty { publishFiles() }
        return moved
    }

    private func noteRow(_ row: FeedItem, of item: OutgoingItem) {
        guard record.sent?[item.nonce] != nil else { return }
        record.sent?[item.nonce]?.row = row.id
        record.sent?[item.nonce]?.rowAt = row.at
        if record.sentRecipients == nil { record.sentRecipients = [:] }
        record.sentRecipients?[item.nonce] = item.recipient
        publishFiles()
    }

    private func takeFiles(of item: OutgoingItem, fromDraft: Bool) {
        guard let files = item.files else { return }
        record.sent = (record.sent ?? [:]).merging([item.nonce: SentFiles(id: item.id, files: files)]) { $1 }
        if fromDraft, record.attached?[item.id]?.map(\.id) == files.map(\.id) { record.attached?[item.id] = nil }
    }

    private func publishFiles() {
        let now = (record.attached ?? [:]).filter { !$0.value.isEmpty }, sent = record.sent ?? [:]
        let changed = Set(now.keys).symmetricDifference(chosen.keys)
        if chosen != now { chosen = now }
        let counts = now.mapValues(\.count)
        if draftFiles != counts { draftFiles = counts }
        if sentFiles != sent { sentFiles = sent }
        for id in changed { conversations[id]?.refreshTarget() }
        desk.advance()
    }

    private func throwAway(_ files: [Attachment]?) {
        for file in files ?? [] { try? FileManager.default.removeItem(at: place(of: file).deletingLastPathComponent()) }
    }

    /// Copies that were on their way when the app ended. Once: later they may be those of another Mac.
    private static let sweep: Void = {
        let start = Date()
        DispatchQueue.global(qos: .utility).async {
            let folder = URL.temporaryDirectory.appending(path: "chosen")
            let files = try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.creationDateKey])
            for file in files ?? [] {
                guard let made = try? file.resourceValues(forKeys: [.creationDateKey]).creationDate, made < start else { continue }
                try? FileManager.default.removeItem(at: file)
            }
        }
    }()

    private func trimSentFiles() {
        let trim = record.trimSentFiles(at: clock.now.linkMilliseconds)
        sentExpiry = trim.next
        guard !trim.removed.isEmpty else { return }
        throwAway(trim.removed)
        publishFiles()
    }

    /// Only the initial sweep looks for folders no draft or message knows.
    private func cleanFiles() -> Bool {
        let now = clock.now.linkMilliseconds
        for id in (record.attached ?? [:]).keys { record.attached?[id]?.removeAll { $0.at < now - FileRules.days } }
        let trim = record.trimSentFiles(at: now)
        sentExpiry = trim.next
        let known = (record.attached ?? [:]).values.flatMap { $0 } + (record.sent ?? [:]).values.flatMap(\.files) + record.outbox.flatMap { $0.files ?? [] }
        disk.cleanFiles(keeping: Set(known.map(\.id)))
        publishFiles()
        return !trim.removed.isEmpty
    }

    private func greetFiles(_ event: HostMessage) {
        let features = event.features ?? []
        // The bytes come over the tunnel of the web pages. The demo needs none.
        let takes = features.contains("files") && (isDemo || features.contains("web"))
        if hasFiles != takes { hasFiles = takes }
        guard cache.takesFiles != takes else { return }
        cache.takesFiles = takes
        scheduleCache()
    }

    /// Only an assistant can take files.
    func takesFiles(_ card: SessionCard?) -> Bool { hasFiles == true && card?.canReceiveDraft == true }

    // MARK: Locked right after sending

    fileprivate var carriesFiles: Bool { record.outbox.contains { $0.active && $0.files != nil } || desk.isBusy }

    /// The system gives the app a little time for what has begun.
    private func stayForFiles(_ phase: ScenePhase) {
        if phase == .active { leave() }
        guard phase == .background, stay == nil, link.isOnline, carriesFiles else { return }
        stay = UIApplication.shared.beginBackgroundTask { [weak self] in self?.leave() }
    }

    private func leave() {
        guard let old = stay else { return }
        stay = nil
        UIApplication.shared.endBackgroundTask(old)
    }

    private func filesMoved() {
        guard stay != nil, !carriesFiles else { return }
        if !connection.isKept { connection.scene(.background) }
        leave()
    }
}

private extension AppStore.Link {
    var isOnline: Bool { if case .online = self { return true } else { return false } }
}

private extension PhoneRecord {
    /// It was taken back. Whoever stood behind it goes with the next turn.
    mutating func leaveQueue(_ nonce: String, in id: SessionID) {
        guard queues?[id]?.head == nonce else { return }
        let owner = queues?[id]?.owner
        let next = outbox.first { $0.id == id && $0.isQueued && $0.nonce != nonce && $0.agent == owner?.agent && $0.key == owner?.key }?.nonce
        if next == nil { queues?[id] = nil } else { queues?[id]?.head = next }
    }

    /// A message that comes back brings its files, also when it has no words.
    mutating func returnFiles(of item: OutgoingItem) {
        guard let files = item.filesAgain else { return }
        attach(files, to: item.id, for: item.recipient)
        sent?[item.nonce] = nil
    }

    mutating func moveFiles(of items: [OutgoingItem], from id: SessionID, to target: SessionID, for recipient: DraftRecipient) {
        let files = items.flatMap { $0.filesAgain ?? [] } + (attached?[id] ?? [])
        guard !files.isEmpty else { return }
        attach(files, to: target, for: recipient)
        for item in items { sent?[item.nonce] = nil }
    }
}


// MARK: - One authenticated notification response

extension AppStore {
    var noticeOwner: UUID? { record.noticeOwner }
    func alreadyAnswered(_ prompt: Prompt, in id: SessionID) -> Bool { record.answered?[id]?.contains(prompt.id) == true }

    func ownerForNotice() -> UUID? {
        if let owner = noticeOwner { return owner }
        var next = record
        next.noticeOwner = UUID()
        return commit(next) ? next.noticeOwner : nil
    }

    func borrowNotice(_ response: NoticeResponse, until: Date? = nil) {
        connection.borrowNotice(response.nonce, type: response.target.end == nil ? "answer" : "send", until: until)
        tendNode()
    }

    func endNotice(_ nonce: String) {
        connection.endNotice(nonce)
        tendNode()
    }

    func noticeReady(_ response: NoticeResponse) -> Bool {
        response.ticket.mac == noticeOwner && hasFreshInbox && connection.noticeReady(response.nonce)
    }

    func canActOnNotice(_ response: NoticeResponse) -> Bool {
        noticeReady(response) || (canAnswer && noticeOwner == response.ticket.mac)
    }

    func noticeOutcome(_ response: NoticeResponse) -> NoticeOutcome? {
        if record.answers?[response.nonce]?.noticeReply != nil { return .waiting }
        return record.noticeReceipts?[response.nonce]?.outcome
    }

    func keepNotice(_ response: NoticeResponse, outcome: NoticeOutcome) -> NoticeOutcome {
        if let old = noticeOutcome(response) { return old }
        guard response.ticket.mac == noticeOwner else { return .changed }
        var next = record
        let id = response.target.session
        var row: OutgoingItem?
        if let text = response.words {
            var owner = response.target.owner
            if outcome == .unknown { owner.isUncertain = true }
            var item = OutgoingItem.unsent(text, in: id, for: owner, nonce: response.nonce, at: clock.now.linkMilliseconds)
            item.isNoticeReply = true
            row = next.keepUnsent(item, busy: editorBusy(id))
        }
        next.rememberNotice(response.nonce, outcome, now: clock.now)
        guard commit(next) else { return .storage }
        if let row { conversations[id]?.update(row) }
        else { publishDraft(id) }
        return outcome
    }

    func replyToNotice(_ response: NoticeResponse, inbox: NoticeInbox) -> Pending {
        let pending = Pending()
        guard let text = response.words, InputRule.issue(text, submit: true) == nil,
              firstSend(in: response.target.session) == nil, !holdsFirstMessage(in: response.target.session) else {
            _ = keepNotice(response, outcome: .refused)
            pending.settle(.rejected("没有送到"))
            return pending
        }
        let message = PhoneMessage(type: "send", id: response.target.session, nonce: response.nonce, text: text, mode: .submit,
                                   madeAt: clock.now.linkMilliseconds, key: response.target.key, agent: response.target.agent)
        return submitNotice(response, inbox: inbox, message: message, pending: pending)
    }

    // Ordinary submit on the wire. As with an answer, a restart may only ask for the outcome.
    private func submitNotice(_ response: NoticeResponse, inbox: NoticeInbox, message: PhoneMessage, pending: Pending) -> Pending {
        let target = response.target, id = target.session, nonce = response.nonce
        guard noticeOutcome(response) == nil, canActOnNotice(response), let current = card(id),
              current.agent == target.agent, current.key == target.key, current.canReceiveDraft, message.encoded() != nil else {
            _ = keepNotice(response, outcome: .changed)
            pending.settle(.rejected("会话已经变了"))
            return pending
        }
        var next = record
        next.rememberNotice(response.nonce, .waiting, now: clock.now)
        if next.answers == nil { next.answers = [:] }
        next.answers?[nonce] = AnswerIntent(id: id, prompt: target.prompt ?? "", text: message.text,
                                            recipient: target.owner, noticeReply: target.end != nil, madeAt: message.madeAt)
        if let prompt = target.prompt {
            if next.answered == nil { next.answered = [:] }
            next.answered?[id, default: []].insert(prompt)
        }
        guard commit(next) else {
            pending.settle(.rejected(LinkIssue.storage.localizedDescription))
            return pending
        }
        actions[nonce] = pending
        watchAction(nonce)
        scheduleCheck(nonce)
        if !inbox.handOff(response) {
            finishAnswer(nonce, state: .rejected(LinkIssue.storage.localizedDescription), unsent: .storage)
        } else if !(connection.isInFront ? connection.send(message) : connection.writeNotice(message)) {
            finishAnswer(nonce, state: .rejected("没有送到"), unsent: .offline)
        }
        return pending
    }

    func checkNotice(_ nonce: String) {
        if record.answers?[nonce] != nil, awaitingResult[nonce] == nil { queryOutcomes([nonce]) }
    }

    func expireNotice(_ response: NoticeResponse) {
        if record.answers?[response.nonce] != nil { finishAnswer(response.nonce, state: .unknown) }
    }
}

import SwiftUI
import UserNotifications

/// What is said on the lock screen. Pure, tested.
struct Notice: Equatable, Identifiable {
    var id: SessionID
    var title: String
    var place: String?
    var text: String
    /// Said instead of everything else when the phone hides what notices contain.
    var isEnd = false
    var buttons: [NoticeButton] = []
    var target: NoticeTarget?
    var mac: UUID?
    var event: NoticeEvent?
    var isReport = false

    var requestID: String { isReport ? "reason." + id : id }
    var supersededReport: String? { isReport ? nil : "reason." + id }
}

/// Just the identity of a notice, also for one without buttons. No question or answer text.
struct NoticeEvent: Codable, Equatable {
    var isEnd: Bool
    var mac: UUID?
    var agent: AgentKind?
    var key: String?
    var at: Int64?
    var prompt: String?
    var fp: String?
    var end: String?

    func matches(_ card: SessionCard) -> Bool {
        guard let mark = Herald.Mark(card), mark.isEnd == isEnd else { return false }
        if let agent, card.agent != agent || card.key != key { return false }
        if isEnd {
            if let end, let current = card.end { return end == current }
        } else if let fp {
            // Even a confirmed wait can briefly be without its words.
            guard let current = card.prompt else { return true }
            return current.fp == fp && (prompt == nil || current.id == prompt)
        }
        return at == nil || at == card.stateAt
    }
}

/// Where notices go. Replaced in tests.
@MainActor protocol NoticeBoard: AnyObject {
    var opened: ((SessionID) -> Void)? { get set }
    /// The system asks the user, once.
    func ask() async
    /// The user has said no to the system. Nothing would appear.
    func isDenied() async -> Bool
    func post(_ notice: Notice)
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void)
    func remove(_ ids: [SessionID])
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void)
}

extension NoticeBoard {
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void) { done() }
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void) { receive([:]) }
}

/// Says that somebody waits, while the user is somewhere else. It comes from the app itself,
/// so it comes only as long as `Awake` keeps it running.
@MainActor final class Herald {
    enum Choice: String, CaseIterable {
        case waiting, all, none
        var name: String {
            switch self {
            case .waiting: return "有事等我"
            case .all: return "等我，和做完"
            case .none: return "不通知"
            }
        }
    }

    /// Something that is over at once is no news: somebody answered on the Mac, or a rule did.
    static let patience: TimeInterval = 2

    /// What a session asks for, or that it has finished.
    struct Mark: Equatable {
        var isEnd: Bool
        var at: Int64
        var prompt: Prompt?
        var end: String?

        init?(_ card: SessionCard) {
            guard card.menu != true else { return nil }
            switch card.state {
            case .needsYou: (isEnd, prompt) = (false, card.prompt)
            case .done: isEnd = true
            case .idle:
                guard card.end != nil || card.outcome != nil else { return nil }
                isEnd = true
            case .working, .stopped, .shell: return nil
            }
            if isEnd { end = card.end }
            at = card.stateAt
        }

        /// The Mac reads a question from the screen, and for a moment it can be without its words.
        func isSame(as other: Mark) -> Bool {
            guard isEnd == other.isEnd else { return false }
            if let end, let known = other.end { return end == known }
            if let prompt, let known = other.prompt { return prompt.sameWait(as: known) }
            return at == other.at
        }
    }

    private let board: NoticeBoard
    private let clock: LinkClock
    var choice: () -> Choice = { .waiting }
    /// The latest list, also when no view is drawn.
    private var cards: [SessionID: SessionCard] = [:]
    /// What the user has seen, or was told.
    private var told: [SessionID: Mark] = [:]
    /// A restart can show an idle window before the Mac has read its last end again.
    private var ends: [SessionID: (owner: DraftRecipient, end: String)] = [:]
    private var stops: [SessionID: (card: SessionCard, request: Pending)] = [:]
    private var pending: [SessionID: LinkTimer] = [:]
    private var isAway = false
    /// Independent of the baseline for the next time the app goes away.
    private var delivered: [SessionID: NoticeEvent] = [:]
    private var readWhileRestoring: [(SessionID, SessionCard?)]? = []
    private var dueWhileRestoring: Set<SessionID> = []
    var restored: (() -> Void)?

    init(board: NoticeBoard? = nil, clock: LinkClock? = nil) {
        self.board = board ?? SystemBoard()
        self.clock = clock ?? SystemLinkClock()
        self.board.restore { [weak self] events in
            guard let self else { return }
            self.delivered.merge(events) { posted, _ in posted }
            let seen = self.readWhileRestoring ?? []
            self.readWhileRestoring = nil
            for (id, card) in seen where self.delivered[id] == events[id] { self.read(id, seeing: card) }
            if !events.isEmpty { self.restored?() }
            for id in self.dueWhileRestoring { self.say(id) }
            self.dueWhileRestoring = []
        }
    }

    var opened: ((SessionID) -> Void)? { get { board.opened } set { board.opened = newValue } }
    var before: (SessionCard) -> [Trail.Step] = { _ in [] }
    var canOffer: (SessionCard) -> Bool = { _ in true }
    func offering(_ card: SessionCard, _ choice: Choice) -> Notice? {
        Self.notice(card, choice, before: before(card), canOffer: canOffer(card))
    }

    var owner: (SessionID) -> UUID? = { _ in nil }
    var forgotten: (SessionID, UUID?) -> Bool = { _, _ in false }
    var answered: (SessionCard) -> Bool = { _ in false }
    var acted: ((NoticeResponse, @escaping () -> Void) -> Void)? {
        didSet { (board as? SystemBoard)?.acted = acted }
    }
    var isInFront: () -> Bool = { false }
    var showReason: ((String) -> Void)? {
        didSet { (board as? SystemBoard)?.showReason = showReason }
    }
    func report(_ response: NoticeResponse, _ outcome: NoticeOutcome, done: @escaping () -> Void) {
        guard let words = outcome.words else { return board.dismiss(response.ticket, done: done) }
        if isInFront(), let showReason {
            showReason(words)
            return board.dismiss(response.ticket, done: done)
        }
        board.dismiss(response.ticket) { [self] in
            if isInFront(), let showReason { showReason(words); return done() }
            let notice = Notice(id: response.target.session, title: response.title, place: response.place, text: words, isEnd: response.target.end != nil, isReport: true)
            if let system = board as? SystemBoard { system.post(notice, done: done) }
            else { board.post(notice); done() }
        }
    }

    func ask() async { if choice() != .none { await board.ask() } }
    func isDenied() async -> Bool { choice() != .none ? await board.isDenied() : false }

    func stopping(_ card: SessionCard, request: Pending) {
        stops[card.id] = (card, request)
    }

    /// Whatever stands there now was in sight.
    func leave(_ sessions: [SessionCard]) {
        guard !isAway else { return }
        isAway = true
        cards = Dictionary(sessions.map { ($0.id, $0) }) { first, _ in first }
        told = cards.compactMapValues(Mark.init)
        for card in sessions { remember(card) }
    }

    func comeBack() {
        isAway = false
        pending = [:]
        dueWhileRestoring = []
        told = [:]
        ends = [:]
    }

    func read(_ id: SessionID, seeing card: SessionCard? = nil) {
        if readWhileRestoring != nil, delivered[id] == nil {
            readWhileRestoring?.append((id, card))
            return
        }
        (board as? SystemBoard)?.readReport(id)
        if let card, let event = delivered[id] {
            guard event.matches(card), event.fp == nil || card.prompt != nil else { return }
        }
        withdraw(id)
    }

    private func withdraw(_ id: SessionID) {
        if delivered.removeValue(forKey: id) != nil { board.remove([id]) }
    }

    private func remember(_ card: SessionCard) {
        if let end = card.end { ends[card.id] = (DraftRecipient(card), end) }
    }

    /// `isSure`: its Mac sees it now. What a Mac only remembers is no news.
    func follow(_ sessions: [SessionCard], isSure: (SessionID) -> Bool = { _ in true }) {
        let before = cards
        cards = Dictionary(sessions.compactMap { card in (isSure(card.id) ? card : before[card.id]).map { (card.id, $0) } }) { first, _ in first }
        for (id, event) in delivered {
            if forgotten(id, event.mac) { withdraw(id); continue }
            guard isSure(id) else { continue }
            guard let card = cards[id], event.matches(card), event.isEnd || !answered(card) else { withdraw(id); continue }
            // A placeholder or an old notification with no ticket can now follow this exact event.
            if event.fp == nil && card.prompt != nil { delivered[id]?.fp = card.prompt?.fp }
            if event.isEnd && event.end == nil { delivered[id]?.end = card.end }
        }
        var stoppedHere = Set<SessionID>()
        for (id, stop) in stops where cards[id] == nil || isSure(id) {
            guard let card = cards[id], card.owns(DraftRecipient(stop.card)) else { stops[id] = nil; continue }
            if Actions.isSameTurn(stop.card, card) { continue }
            stops[id] = nil
            if case .rejected = stop.request.state { continue }
            if card.outcome == .stopped { stoppedHere.insert(id) }
        }
        guard isAway else { return }
        for id in before.keys where cards[id] == nil { drop(id) }
        for (id, card) in cards {
            guard isSure(id) else {
                // Start the grace period again only if the next confirmed list still says so.
                if pending[id] != nil { drop(id) }
                continue
            }
            guard let mark = Mark(card) else { drop(id); continue }
            let same = before[id].map { card.owns(DraftRecipient($0)) } == true
            let previous = ends[id].flatMap { card.owns($0.owner) ? $0.end : nil }
            // The screen can be back before the record that identifies its end.
            if mark.isEnd, previous != nil, mark.end == nil, before[id]?.state != .working {
                drop(id)
                continue
            }
            let onlyBackgroundEnded = mark.isEnd && mark.end == nil && before[id]?.hasRemainingWork == true
                && before[id]?.turn != .working && !card.hasRemainingWork
            if same, let old = told[id], mark.isSame(as: old) || old.isEnd && onlyBackgroundEnded {
                told[id]?.at = mark.at
                if let prompt = mark.prompt { told[id]?.prompt = prompt }
                if mark.end != nil {
                    told[id]?.end = mark.end
                    if pending[id] == nil { remember(card) }
                }
                continue
            }
            // Two short turns can both finish during the grace period.
            if same, pending[id] != nil, let last = told[id]?.end, let next = mark.end,
               last != next, let prior = before[id] {
                drop(id)
                post(prior)
            } else { drop(id) }
            told[id] = mark
            if delivered[id]?.matches(card) == true { remember(card); continue }
            if mark.isEnd {
                // A newly discovered conversation can have been finished for days.
                guard same, !onlyBackgroundEnded, !stoppedHere.contains(id), previous == nil || previous != mark.end else {
                    remember(card)
                    continue
                }
            }
            pending[id] = clock.after(Self.patience) { [weak self] in self?.say(id) }
        }
    }

    private func drop(_ id: SessionID) {
        pending[id] = nil
        dueWhileRestoring.remove(id)
        told[id] = nil
    }

    private func say(_ id: SessionID) {
        // Even a slow first read of the notification center must precede a second posting.
        if readWhileRestoring != nil { dueWhileRestoring.insert(id); return }
        pending[id] = nil
        // `told` has followed every change of the same question. Another one would have dropped this.
        guard isAway, told[id] != nil, let card = cards[id], delivered[id]?.matches(card) != true else { return }
        post(card)
    }

    private func post(_ card: SessionCard) {
        remember(card)
        guard var notice = offering(card, choice()) else { return }
        notice.mac = owner(card.id)
        notice.event = NoticeEvent(isEnd: notice.isEnd, mac: notice.mac, agent: card.agent, key: card.key, at: card.stateAt,
                                   prompt: notice.target?.prompt, fp: card.prompt?.fp, end: notice.isEnd ? card.end : nil)
        delivered[card.id] = notice.event
        board.post(notice)
    }

    nonisolated static func notice(_ card: SessionCard, _ choice: Choice, before: [Trail.Step] = [], canOffer: Bool = true) -> Notice? {
        guard card.menu != true else { return nil }
        let title = RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title
        switch (card.state, choice) {
        case (.needsYou, .waiting), (.needsYou, .all):
            let words = card.prompt.map { Ask($0, agent: card.agent).summary } ?? ""
            let notice = Notice(id: card.id, title: title, place: card.mac, text: words.isEmpty ? "在等你" : "等你：" + String(words.prefix(160)))
            return canOffer ? notice.offered(on: card, before: before) : notice
        case (.done, .all), (.idle, .all):
            guard card.state == .done || card.end != nil || card.outcome != nil else { return nil }
            var text = card.outcome != nil ? Words.state(card) : card.hasRemainingWork ? "回复了" : "做完了"
            if let count = card.background, count > 0 { text += "，" + Words.background(count) }
            if let crew = card.crew, crew.running > 0 || crew.waiting > 0 { text += "，" + Words.crew(crew) }
            if card.outcome == nil, let preview = card.preview { text += "：" + String(RowText.flat(preview).prefix(160)) }
            return Notice(id: card.id, title: title, place: card.mac, text: text, isEnd: true).offered(on: card, before: before)
        default: return nil
        }
    }
}

private extension SessionCard {
    var hasRemainingWork: Bool { (background ?? 0) > 0 || (crew?.running ?? 0) > 0 || (crew?.waiting ?? 0) > 0 }
}

@MainActor final class SystemBoard: NSObject, NoticeBoard, UNUserNotificationCenterDelegate {
    var opened: ((SessionID) -> Void)?
    var showReason: ((String) -> Void)?
    var acted: ((NoticeResponse, @escaping () -> Void) -> Void)?
    private var center: UNUserNotificationCenter { .current() }
    private var posted: [SessionID: String] = [:]
    private var reports: Set<SessionID> = []
    private var tail: Task<Void, Never>?
    private var categories: [String: UNNotificationCategory] = [:]

    override init() {
        super.init()
        guard NSClassFromString("XCTestCase") == nil else { return }
        center.delegate = self
    }

    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void) {
        guard NSClassFromString("XCTestCase") == nil else { return receive([:]) }
        queue { [self] in
            for kind in await center.notificationCategories() { categories[kind.identifier] = kind }
            let pending = await center.pendingNotificationRequests()
            let delivered = await center.deliveredNotifications()
            var events: [SessionID: NoticeEvent] = [:]
            for request in delivered.map(\.request) + pending {
                let content = request.content
                if let id = content.userInfo["session"] as? String, request.identifier == "reason." + id { reports.insert(id) }
                if let event = Self.event(request) { events[request.identifier] = event }
                guard let data = content.userInfo["ticket"] as? Data,
                      let ticket = try? PropertyListDecoder().decode(NoticeTicket.self, from: data),
                      content.categoryIdentifier == "notice." + ticket.nonce else { continue }
                if let data = content.userInfo["buttons"] as? Data,
                   let buttons = try? PropertyListDecoder().decode([NoticeButton].self, from: data) {
                    categories[content.categoryIdentifier] = Self.kind(content.categoryIdentifier, end: ticket.target.end != nil, buttons: buttons)
                }
            }
            await register()
            receive(events)
        }
    }

    /// Older installations stored an identity only on notices with buttons.
    static func event(_ request: UNNotificationRequest) -> NoticeEvent? {
        let content = request.content
        guard content.userInfo["session"] as? String == request.identifier else { return nil }
        if let data = content.userInfo["event"] as? Data,
           let event = try? PropertyListDecoder().decode(NoticeEvent.self, from: data) { return event }
        if let data = content.userInfo["ticket"] as? Data,
           let ticket = try? PropertyListDecoder().decode(NoticeTicket.self, from: data), ticket.matches(request) {
            let target = ticket.target
            return NoticeEvent(isEnd: target.end != nil, mac: ticket.mac, agent: target.agent, key: target.key,
                               prompt: target.prompt, fp: target.fp, end: target.end)
        }
        guard ["wait", "end"].contains(content.categoryIdentifier) else { return nil }
        return NoticeEvent(isEnd: content.categoryIdentifier == "end")
    }

    /// Center registration replaces the entire set. Serialize registration, addition and removal,
    /// including the initial read of categories left by the previous process.
    private func queue(_ work: @escaping @MainActor () async -> Void) {
        let previous = tail
        tail = Task { await previous?.value; await work() }
    }

    static func kind(_ id: String, end: Bool, buttons: [NoticeButton]) -> UNNotificationCategory {
        UNNotificationCategory(identifier: id, actions: buttons.map(\.action), intentIdentifiers: [],
                               hiddenPreviewsBodyPlaceholder: end ? "有会话结束了" : "有会话在等你", options: [])
    }

    // An immediate request moves from pending to delivered. Read pending first so it cannot
    // disappear between the two snapshots. Registration also retains the request about to be added.
    private func register(_ adding: UNNotificationCategory? = nil) async {
        let pending = await center.pendingNotificationRequests()
        let delivered = await center.deliveredNotifications()
        let used = Set((pending + delivered.map(\.request)).map { $0.content.categoryIdentifier })
        let keep = used.union(posted.values)
        if adding != nil { NoticeInbox.local.prune(keeping: keep, now: Date()) }
        categories = Self.registered(categories, keeping: keep, adding: adding)
        center.setNotificationCategories(Set(categories.values))
    }

    static func registered(_ old: [String: UNNotificationCategory], keeping ids: Set<String>,
                           adding: UNNotificationCategory? = nil) -> [String: UNNotificationCategory] {
        var result = old.filter { ids.contains($0.key) }
        for end in [false, true] {
            let key = end ? "end" : "wait"
            result[key] = kind(key, end: end, buttons: [])
        }
        if let adding { result[adding.identifier] = adding }
        return result
    }

    func ask() async { _ = try? await center.requestAuthorization(options: [.alert, .sound]) }
    func isDenied() async -> Bool { await center.notificationSettings().authorizationStatus == .denied }

    func post(_ notice: Notice) { post(notice, done: {}) }

    func post(_ notice: Notice, done: @escaping () -> Void) {
        queue { [self] in
            let content = UNMutableNotificationContent()
            content.title = notice.title
            if let place = notice.place { content.subtitle = place }
            content.body = notice.text
            content.sound = .default
            content.threadIdentifier = notice.id
            content.categoryIdentifier = notice.isEnd ? "end" : "wait"
            var info: [AnyHashable: Any] = ["session": notice.id]
            if let event = notice.event { info["event"] = try? PropertyListEncoder().encode(event) }
            content.userInfo = info
            if let old = notice.supersededReport {
                posted[notice.id] = content.categoryIdentifier
                reports.remove(notice.id)
                center.removeDeliveredNotifications(withIdentifiers: [old])
            } else { reports.insert(notice.id) }
            if let target = notice.target, let mac = notice.mac {
                let ticket = NoticeTicket(mac: mac, target: target)
                if let data = try? PropertyListEncoder().encode(ticket), let buttons = try? PropertyListEncoder().encode(notice.buttons),
                   (try? NoticeInbox.local.issue(ticket.nonce)) != nil {
                    content.categoryIdentifier = "notice." + ticket.nonce
                    content.userInfo["ticket"] = data
                    content.userInfo["buttons"] = buttons
                    posted[notice.id] = content.categoryIdentifier
                    await register(Self.kind(content.categoryIdentifier, end: notice.isEnd, buttons: notice.buttons))
                    if !(await center.notificationCategories()).contains(where: { $0.identifier == content.categoryIdentifier }) {
                        content.categoryIdentifier = notice.isEnd ? "end" : "wait"
                        content.userInfo = info
                        posted[notice.id] = content.categoryIdentifier
                        _ = try? NoticeInbox.local.consume(ticket.nonce)
                    }
                }
            }
            try? await center.add(UNNotificationRequest(identifier: notice.requestID, content: content, trigger: nil))
            done()
        }
    }

    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void) {
        queue { [self] in
            let kind = "notice." + ticket.nonce, id = ticket.target.session
            if (await center.pendingNotificationRequests()).contains(where: ticket.matches) {
                center.removePendingNotificationRequests(withIdentifiers: [id])
            }
            if (await center.deliveredNotifications()).contains(where: { ticket.matches($0.request) }) {
                center.removeDeliveredNotifications(withIdentifiers: [id])
            }
            if posted[id] == kind { posted[id] = nil }
            await register()
            done()
        }
    }

    func readReport(_ id: SessionID) {
        if reports.remove(id) != nil { remove(["reason." + id]) }
    }

    func remove(_ ids: [SessionID]) {
        queue { [self] in
            for id in ids { posted[id] = nil }
            center.removePendingNotificationRequests(withIdentifiers: ids)
            center.removeDeliveredNotifications(withIdentifiers: ids)
            await register()
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler done: @escaping () -> Void) {
        let request = response.notification.request, content = request.content
        let id = content.userInfo["session"] as? String
        let button = response.actionIdentifier
        let words = (response as? UNTextInputNotificationResponse)?.userText
        Task { @MainActor in
            if button == UNNotificationDismissActionIdentifier { return done() }
            if button == UNNotificationDefaultActionIdentifier {
                if let id { opened?(id) }
            } else if let data = content.userInfo["ticket"] as? Data, let ticket = try? PropertyListDecoder().decode(NoticeTicket.self, from: data),
                      ticket.target.session == id, request.identifier == id, content.categoryIdentifier == "notice." + ticket.nonce, let acted {
                return acted(NoticeResponse(ticket: ticket, button: button, words: words, title: content.title,
                                            place: content.subtitle.isEmpty ? nil : content.subtitle), done)
            }
            done()
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler show: @escaping (UNNotificationPresentationOptions) -> Void) {
        let request = notification.request
        guard let id = request.content.userInfo["session"] as? String, request.identifier == "reason." + id else { return show([]) }
        let words = request.content.body
        // The user can open the app between posting the report and its delivery.
        Task { @MainActor in showReason?(words); show([]) }
    }
}

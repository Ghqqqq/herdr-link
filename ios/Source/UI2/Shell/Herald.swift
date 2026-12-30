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
    var isReport = false

    var requestID: String { isReport ? "reason." + id : id }
    var supersededReport: String? { isReport ? nil : "reason." + id }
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
    func clear()
}

extension NoticeBoard {
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void) { done() }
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

    init(board: NoticeBoard? = nil, clock: LinkClock? = nil) {
        self.board = board ?? SystemBoard()
        self.clock = clock ?? SystemLinkClock()
    }

    var opened: ((SessionID) -> Void)? { get { board.opened } set { board.opened = newValue } }
    var before: (SessionCard) -> [Trail.Step] = { _ in [] }
    var canOffer: (SessionCard) -> Bool = { _ in true }
    func offering(_ card: SessionCard, _ choice: Choice) -> Notice? {
        Self.notice(card, choice, before: before(card), canOffer: canOffer(card))
    }

    var owner: (SessionID) -> UUID? = { _ in nil }
    var endedQuestion: ((NoticeTicket) -> Bool)? {
        didSet { (board as? SystemBoard)?.endedQuestion = endedQuestion }
    }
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
        told = [:]
        ends = [:]
        board.clear()
    }

    private func remember(_ card: SessionCard) {
        if let end = card.end { ends[card.id] = (DraftRecipient(card), end) }
    }

    /// `isSure`: its Mac sees it now. What a Mac only remembers is no news.
    func follow(_ sessions: [SessionCard], isSure: (SessionID) -> Bool = { _ in true }) {
        let before = cards
        cards = Dictionary(sessions.compactMap { card in (isSure(card.id) ? card : before[card.id]).map { (card.id, $0) } }) { first, _ in first }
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
            if same, let old = told[id], mark.isSame(as: old) {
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
                pending[id] = nil
                post(prior)
            } else { drop(id) }
            told[id] = mark
            if mark.isEnd {
                // A newly discovered conversation can have been finished for days.
                guard same, !stoppedHere.contains(id), previous == nil || previous != mark.end else {
                    remember(card)
                    continue
                }
            }
            pending[id] = clock.after(Self.patience) { [weak self] in self?.say(id) }
        }
    }

    private func drop(_ id: SessionID) {
        pending[id] = nil
        if told.removeValue(forKey: id) != nil { board.remove([id]) }
    }

    private func say(_ id: SessionID) {
        pending[id] = nil
        // `told` has followed every change of the same question. Another one would have dropped this.
        guard isAway, told[id] != nil, let card = cards[id] else { return }
        post(card)
    }

    private func post(_ card: SessionCard) {
        remember(card)
        guard var notice = offering(card, choice()) else { return }
        if notice.target != nil { notice.mac = owner(card.id) }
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
            if card.outcome != nil { return Notice(id: card.id, title: title, place: card.mac, text: Words.state(card), isEnd: true).offered(on: card, before: before) }
            return Notice(id: card.id, title: title, place: card.mac, text: card.preview.map { "做完了：" + String(RowText.flat($0).prefix(160)) } ?? "做完了", isEnd: true).offered(on: card, before: before)
        default: return nil
        }
    }
}

@MainActor final class SystemBoard: NSObject, NoticeBoard, UNUserNotificationCenterDelegate {
    var opened: ((SessionID) -> Void)?
    var showReason: ((String) -> Void)?
    var acted: ((NoticeResponse, @escaping () -> Void) -> Void)?
    var endedQuestion: ((NoticeTicket) -> Bool)?
    private var restored: [SessionID: NoticeTicket] = [:]
    private var center: UNUserNotificationCenter { .current() }
    private var posted: [SessionID: String] = [:]
    private var tail: Task<Void, Never>?
    private var categories: [String: UNNotificationCategory] = [:]

    override init() {
        super.init()
        guard NSClassFromString("XCTestCase") == nil else { return }
        center.delegate = self
        queue { [self] in
            for kind in await center.notificationCategories() { categories[kind.identifier] = kind }
            let pending = await center.pendingNotificationRequests()
            let delivered = await center.deliveredNotifications()
            for request in pending + delivered.map(\.request) {
                let content = request.content
                guard let data = content.userInfo["ticket"] as? Data,
                      let ticket = try? PropertyListDecoder().decode(NoticeTicket.self, from: data),
                      content.categoryIdentifier == "notice." + ticket.nonce else { continue }
                if let data = content.userInfo["buttons"] as? Data,
                   let buttons = try? PropertyListDecoder().decode([NoticeButton].self, from: data) {
                    categories[content.categoryIdentifier] = Self.kind(content.categoryIdentifier, end: ticket.target.end != nil, buttons: buttons)
                }
                if ticket.target.prompt != nil { restored[request.identifier] = ticket }
            }
            await register()
            followRestored()
        }
    }

    // On a cold action launch no scene has seen these cards. A confirmed answer on the Mac
    // still withdraws its old notification, including when the new inbox is empty.
    private func followRestored() {
        withObservationTracking {
            for (id, ticket) in restored where endedQuestion?(ticket) == true {
                restored[id] = nil
                queue { [self] in
                    guard posted[id] == nil else { return }
                    center.removePendingNotificationRequests(withIdentifiers: [id])
                    center.removeDeliveredNotifications(withIdentifiers: [id])
                    await register()
                }
            }
        } onChange: { [weak self] in Task { @MainActor in self?.followRestored() } }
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
            content.userInfo = ["session": notice.id]
            if let old = notice.supersededReport {
                restored[notice.id] = nil
                posted[notice.id] = content.categoryIdentifier
                center.removeDeliveredNotifications(withIdentifiers: [old])
            }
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
                        content.userInfo = ["session": notice.id]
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
            if restored[id] == ticket { restored[id] = nil }
            await register()
            done()
        }
    }

    func remove(_ ids: [SessionID]) {
        queue { [self] in
            for id in ids { posted[id] = nil; restored[id] = nil }
            center.removePendingNotificationRequests(withIdentifiers: ids)
            center.removeDeliveredNotifications(withIdentifiers: ids)
            await register()
        }
    }

    func clear() {
        queue { [self] in
            posted = [:]
            restored = [:]
            center.removeAllPendingNotificationRequests()
            center.removeAllDeliveredNotifications()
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

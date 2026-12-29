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
}

/// Where notices go. Replaced in tests.
@MainActor protocol NoticeBoard: AnyObject {
    var opened: ((SessionID) -> Void)? { get set }
    /// The system asks the user, once.
    func ask() async
    /// The user has said no to the system. Nothing would appear.
    func isDenied() async -> Bool
    func post(_ notice: Notice)
    func remove(_ ids: [SessionID])
    func clear()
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
        if let notice = Self.notice(card, choice()) { board.post(notice) }
    }

    nonisolated static func notice(_ card: SessionCard, _ choice: Choice) -> Notice? {
        guard card.menu != true else { return nil }
        let title = RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title
        switch (card.state, choice) {
        case (.needsYou, .waiting), (.needsYou, .all):
            let words = card.prompt.map { Ask($0, agent: card.agent).summary } ?? ""
            return Notice(id: card.id, title: title, place: card.mac, text: words.isEmpty ? "在等你" : "等你：" + String(words.prefix(160)))
        case (.done, .all), (.idle, .all):
            guard card.state == .done || card.end != nil || card.outcome != nil else { return nil }
            if card.outcome != nil { return Notice(id: card.id, title: title, place: card.mac, text: Words.state(card), isEnd: true) }
            return Notice(id: card.id, title: title, place: card.mac, text: card.preview.map { "做完了：" + String(RowText.flat($0).prefix(160)) } ?? "做完了", isEnd: true)
        default: return nil
        }
    }
}

@MainActor private final class SystemBoard: NSObject, NoticeBoard, UNUserNotificationCenterDelegate {
    var opened: ((SessionID) -> Void)?
    private var center: UNUserNotificationCenter { .current() }

    override init() {
        super.init()
        // In unit tests there is no app that could be notified.
        guard NSClassFromString("XCTestCase") == nil else { return }
        center.delegate = self
        center.setNotificationCategories([Self.kind(false, "有会话在等你"), Self.kind(true, "有会话结束了")])
    }

    /// The words for a phone that hides what notices contain. The name of a session is hidden as well.
    private static func kind(_ isEnd: Bool, _ words: String) -> UNNotificationCategory {
        UNNotificationCategory(identifier: isEnd ? "end" : "wait", actions: [], intentIdentifiers: [], hiddenPreviewsBodyPlaceholder: words, options: [])
    }

    func ask() async { _ = try? await center.requestAuthorization(options: [.alert, .sound]) }
    func isDenied() async -> Bool { await center.notificationSettings().authorizationStatus == .denied }

    func post(_ notice: Notice) {
        let content = UNMutableNotificationContent()
        content.title = notice.title
        if let place = notice.place { content.subtitle = place }
        content.body = notice.text
        content.sound = .default
        content.threadIdentifier = notice.id
        content.categoryIdentifier = notice.isEnd ? "end" : "wait"
        content.userInfo = ["session": notice.id]
        center.add(UNNotificationRequest(identifier: notice.id, content: content, trigger: nil))
    }

    func remove(_ ids: [SessionID]) {
        center.removePendingNotificationRequests(withIdentifiers: ids)
        center.removeDeliveredNotifications(withIdentifiers: ids)
    }

    func clear() {
        center.removeAllPendingNotificationRequests()
        center.removeAllDeliveredNotifications()
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler done: @escaping () -> Void) {
        let id = response.notification.request.content.userInfo["session"] as? String
        Task { @MainActor in
            if let id { self.opened?(id) }
            done()
        }
    }

    /// The app is in front and says it itself.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler show: @escaping (UNNotificationPresentationOptions) -> Void) { show([]) }
}

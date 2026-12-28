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
        var prompt: String?

        init?(_ card: SessionCard) {
            switch card.state {
            case .needsYou: (isEnd, prompt) = (false, card.prompt?.fp)
            case .done: isEnd = true
            case .working, .idle, .stopped, .shell: return nil
            }
            at = card.stateAt
        }

        /// The Mac reads a question from the screen, and for a moment it can be without its words.
        func isSame(as other: Mark) -> Bool {
            guard isEnd == other.isEnd else { return false }
            if let prompt, let known = other.prompt { return prompt == known }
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
    private var pending: [SessionID: LinkTimer] = [:]
    private var isAway = false

    init(board: NoticeBoard? = nil, clock: LinkClock? = nil) {
        self.board = board ?? SystemBoard()
        self.clock = clock ?? SystemLinkClock()
    }

    var opened: ((SessionID) -> Void)? { get { board.opened } set { board.opened = newValue } }
    func ask() async { if choice() != .none { await board.ask() } }
    func isDenied() async -> Bool { choice() != .none ? await board.isDenied() : false }

    /// Whatever stands there now was in sight.
    func leave(_ sessions: [SessionCard]) {
        guard !isAway else { return }
        isAway = true
        cards = Dictionary(sessions.map { ($0.id, $0) }) { first, _ in first }
        told = cards.compactMapValues(Mark.init)
    }

    func comeBack() {
        isAway = false
        pending = [:]
        told = [:]
        board.clear()
    }

    /// `isSure`: its Mac sees it now. What a Mac only remembers is no news.
    func follow(_ sessions: [SessionCard], isSure: (SessionID) -> Bool = { _ in true }) {
        let before = cards
        cards = Dictionary(sessions.compactMap { card in (isSure(card.id) ? card : before[card.id]).map { (card.id, $0) } }) { first, _ in first }
        guard isAway else { return }
        for id in before.keys where cards[id] == nil { drop(id) }
        for (id, card) in cards {
            guard let mark = Mark(card) else { drop(id); continue }
            if let old = told[id], mark.isSame(as: old) {
                told[id]?.at = mark.at
                if let prompt = mark.prompt { told[id]?.prompt = prompt }
                continue
            }
            // What was said before is no longer true.
            drop(id)
            told[id] = mark
            // Nobody has seen it work, so nobody waits for its end.
            guard !mark.isEnd || before[id] != nil else { continue }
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
        guard isAway, told[id] != nil, let card = cards[id], let notice = Self.notice(card, choice()) else { return }
        board.post(notice)
    }

    nonisolated static func notice(_ card: SessionCard, _ choice: Choice) -> Notice? {
        let title = RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title
        switch (card.state, choice) {
        case (.needsYou, .waiting), (.needsYou, .all):
            let words = card.prompt.map { Ask($0, agent: card.agent).summary } ?? ""
            return Notice(id: card.id, title: title, place: card.mac, text: words.isEmpty ? "在等你" : "等你：" + String(words.prefix(160)))
        case (.done, .all):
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
        center.setNotificationCategories([Self.kind(false, "有会话在等你"), Self.kind(true, "有会话做完了")])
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

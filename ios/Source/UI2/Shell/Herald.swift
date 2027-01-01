import SwiftUI
import UserNotifications

/// What is said on the lock screen. Pure, tested.
struct Notice: Equatable, Identifiable {
    /// How it comes: with a sound, on the screen without one, or only into the list.
    enum Voice { case sound, still, quiet }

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
    /// About a message of the user that did not arrive. It stands beside what the session itself asks or says.
    var isSend = false
    var voice = Voice.sound
    /// Good ends lie together, everything else by session.
    var isRoutine = false

    static let send = "send."
    static let placeholder = "在等你"
    var requestID: String { isReport ? "reason." + id : isSend ? Self.send + id : id }
    var supersededReport: String? { isReport || isSend ? nil : "reason." + id }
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
    /// It could wait for its answer.
    var optional: Bool?
    var waitID: String?
    var blocking: Bool?
    /// The messages that a notice is about.
    var sends: [String]?

    func matches(_ card: SessionCard, following: Bool = false) -> Bool {
        guard let mark = Herald.Mark(card), mark.isEnd == isEnd else { return false }
        if let agent, card.agent != agent || card.key != key { return false }
        if blocking != card.blocking { return false }
        if isEnd {
            if let end, let current = card.end { return end == current }
        } else if let fp {
            // Even a confirmed wait can briefly be without its words.
            guard let current = card.prompt else { return true }
            // Now nothing goes on without it. That is another notice.
            if optional == true, current.optional != true { return false }
            if let waitID, let next = current.waitID {
                guard waitID == next else { return false }
                if following { return true }
            }
            return current.fp == fp && (following || prompt == nil || current.id == prompt)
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
    func replace(_ notice: Notice, matching event: NoticeEvent, ifCurrent: @escaping () -> Bool)
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void)
    func remove(_ ids: [SessionID])
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void)
}

extension NoticeBoard {
    func replace(_ notice: Notice, matching event: NoticeEvent, ifCurrent: @escaping () -> Bool) {}
    func dismiss(_ ticket: NoticeTicket, done: @escaping () -> Void) { done() }
    func restore(_ receive: @escaping ([SessionID: NoticeEvent]) -> Void) { receive([:]) }
}

/// Says that somebody waits, while the user is somewhere else. It comes from the app itself,
/// so it comes only as long as `Awake` keeps it running.
@MainActor final class Herald {
    /// What may make a sound. The names of the older choices stay as they were stored.
    enum Choice: String, CaseIterable {
        case trouble, waiting, all, none
        var name: String {
            switch self {
            case .trouble: return "等我或出错"
            case .waiting: return "只在等我时"
            case .all: return "全部"
            case .none: return "关"
            }
        }

        var about: String {
            switch self {
            case .trouble: return "等你回答、出错、消息没发出去时响，其余静静列着。"
            case .waiting: return "只在等你回答时响，可稍后答的静静列着。"
            case .all: return "做完一轮也响。"
            case .none: return "什么都不提。"
            }
        }
    }

    /// Something that is over at once is no news: somebody answered on the Mac, or a rule did.
    static let patience: TimeInterval = 2
    /// What comes within this time of a sound is heard with it.
    static let burst: TimeInterval = 8

    /// What a session asks for, or that it has finished.
    struct Mark: Equatable {
        var isEnd: Bool
        var at: Int64
        var prompt: Prompt?
        var end: String?
        var blocking: Bool?

        init?(_ card: SessionCard) {
            guard card.menu != true else { return nil }
            switch card.state {
            case .needsYou: (isEnd, prompt) = (false, card.prompt)
            case .done: isEnd = true
            case .idle:
                guard card.end != nil || card.outcome != nil else { return nil }
                isEnd = true
            case .working:
                guard card.mainTrouble else { return nil }
                isEnd = true
            case .stopped, .shell: return nil
            }
            if isEnd { end = card.end }
            blocking = card.blocking
            at = card.stateAt
        }

        /// The Mac reads a question from the screen, and for a moment it can be without its words.
        func isSame(as other: Mark) -> Bool {
            guard isEnd == other.isEnd, blocking == other.blocking else { return false }
            if let end, let known = other.end { return end == known }
            if let prompt, let known = other.prompt { return prompt.sameWait(as: known) && (known.optional != true || prompt.optional == true) }
            return at == other.at
        }
    }

    private let board: NoticeBoard
    private let clock: LinkClock
    var choice: () -> Choice = { .trouble }
    /// Ends from before the app was started are no news, whatever the list of yesterday said. By the clock of the phone.
    var startedAt: Int64 = 0
    var clockOffset: (SessionID) -> Int64 = { _ in 0 }
    /// Seen on a list of its Mac since the start, not only on the one that the phone had kept.
    private var seen: Set<SessionID> = []
    private var heardAt: Date?
    /// Messages that did not arrive: all of them now, those that are no news, and what was posted about them.
    /// Nil until the phone has read its own record.
    private var lost: [SessionID: [LostSend]]?
    private var knownLost: Set<String>?
    private var lostTimers: [SessionID: LinkTimer] = [:]
    private var deliveredLost: [SessionID: [String]] = [:]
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
    /// Until registration finishes, Notification Center still has the previous ticket.
    private var filling: [SessionID: NoticeEvent] = [:]
    private var readWhileRestoring: [(SessionID, SessionCard?)]? = []
    private var dueWhileRestoring: Set<SessionID> = []
    var restored: (() -> Void)?

    init(board: NoticeBoard? = nil, clock: LinkClock? = nil) {
        self.board = board ?? SystemBoard()
        self.clock = clock ?? SystemLinkClock()
        self.board.restore { [weak self] events in
            guard let self else { return }
            for (key, event) in events {
                if let sends = event.sends { self.deliveredLost[String(key.dropFirst(Notice.send.count))] = sends }
                else if self.delivered[key] == nil { self.delivered[key] = event }
            }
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
        let title = Self.title(card)
        let isShared = cards.values.contains { $0.id != card.id && Self.title($0) == title }
        return Self.notice(card, choice, before: before(card), canOffer: canOffer(card), isShared: isShared)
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
            showReason(Self.inFront(words, title: response.title))
            return board.dismiss(response.ticket, done: done)
        }
        board.dismiss(response.ticket) { [self] in
            if isInFront(), let showReason { showReason(Self.inFront(words, title: response.title)); return done() }
            let notice = Notice(id: response.target.session, title: response.title, place: response.place, text: words, isEnd: response.target.end != nil, isReport: true)
            post(notice, done: done)
        }
    }

    fileprivate nonisolated static func inFront(_ words: String, title: String) -> String {
        words.replacingOccurrences(of: "点开看看", with: "请回收件箱查看「\(title)」")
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
        heardAt = nil
        knownLost = lost.map { Set($0.values.joined().map(\.nonce)) }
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
        lostTimers = [:]
    }

    func read(_ id: SessionID, seeing card: SessionCard? = nil) {
        if readWhileRestoring != nil, delivered[id] == nil {
            readWhileRestoring?.append((id, card))
            return
        }
        (board as? SystemBoard)?.readReport(id)
        if deliveredLost.removeValue(forKey: id) != nil { board.remove([Notice.send + id]) }
        if let card, let event = filling[id] ?? delivered[id] {
            guard event.matches(card), event.fp == nil || card.prompt != nil else { return }
        }
        withdraw(id)
    }

    private func withdraw(_ id: SessionID) {
        filling[id] = nil
        if delivered.removeValue(forKey: id) != nil { board.remove([id]) }
    }

    private func remember(_ card: SessionCard) {
        if let end = card.end { ends[card.id] = (DraftRecipient(card), end) }
    }

    /// `isSure`: its Mac sees it now. What a Mac only remembers is no news.
    func follow(_ sessions: [SessionCard], isSure: (SessionID) -> Bool = { _ in true }) {
        let before = cards
        cards = Dictionary(sessions.compactMap { card in (isSure(card.id) ? card : before[card.id]).map { (card.id, $0) } }) { first, _ in first }
        for (id, original) in delivered {
            let event = filling[id] ?? original
            if forgotten(id, event.mac) { withdraw(id); continue }
            guard isSure(id) else { filling[id] = nil; continue }
            guard let card = cards[id], event.matches(card, following: true), event.isEnd || !answered(card) else { withdraw(id); continue }
            // Reconnects and cursor moves can change the ticket for the same wait.
            if !event.isEnd, let prompt = card.prompt,
               event.fp != prompt.fp || event.prompt != nil && event.prompt != prompt.id {
                if event.fp != nil || event.at != nil && event.agent != nil { fill(card, replacing: original) }
                else { delivered[id]?.fp = prompt.fp }
            }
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
        let known = seen
        for id in cards.keys where isSure(id) { seen.insert(id) }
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
            if delivered[id]?.matches(card, following: true) == true { remember(card); continue }
            if mark.isEnd {
                // A newly discovered conversation can have been finished for days.
                let at = min(card.stateAt, card.lastAt ?? .max) + clockOffset(id)
                guard same, !onlyBackgroundEnded, !stoppedHere.contains(id), previous == nil || previous != mark.end,
                      known.contains(id) || at >= startedAt else {
                    remember(card)
                    continue
                }
            }
            pending[id] = clock.after(Self.patience) { [weak self] in self?.say(id) }
        }
    }

    /// Only once, and never through the path that makes a sound.
    private func fill(_ card: SessionCard, replacing event: NoticeEvent) {
        guard var notice = offering(card, choice()), notice.text != Notice.placeholder else { return }
        let id = card.id
        var next = event
        next.fp = card.prompt?.fp
        next.waitID = card.prompt?.waitID
        next.prompt = notice.target?.prompt
        next.optional = card.hasOptionalQuestion ? true : nil
        guard next != event else { filling[id] = nil; return }
        filling[id] = next
        notice.event = next
        notice.mac = event.mac
        notice.voice = .quiet
        board.replace(notice, matching: event) { [weak self] in
            guard let self, delivered[id] == event, filling[id] == next else { return false }
            filling[id] = nil
            guard let current = cards[id], current.prompt == card.prompt,
                  !forgotten(id, event.mac), !answered(current), choice() != .none,
                  notice.target == nil || offering(current, choice())?.target == notice.target else { return false }
            // Only advance when the board is ready. A second change can overtake the first.
            delivered[id] = next
            return true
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
        guard isAway, told[id] != nil, let card = cards[id], delivered[id]?.matches(card, following: true) != true else { return }
        post(card)
    }

    private func post(_ card: SessionCard) {
        remember(card)
        guard var notice = offering(card, choice()) else { return }
        notice.mac = owner(card.id)
        notice.event = NoticeEvent(isEnd: notice.isEnd, mac: notice.mac, agent: card.agent, key: card.key, at: card.stateAt,
                                   prompt: notice.target?.prompt, fp: card.prompt?.fp, end: notice.isEnd ? card.end : nil,
                                   optional: card.hasOptionalQuestion ? true : nil, waitID: card.prompt?.waitID, blocking: card.blocking)
        delivered[card.id] = notice.event
        post(notice)
    }

    /// Several at once are one burst: the first is heard, the others only appear.
    private func post(_ notice: Notice, done: (() -> Void)? = nil) {
        var notice = notice
        if notice.isReport, choice() == .waiting || choice() == .none { notice.voice = .quiet }
        if notice.voice == .sound {
            let gap = heardAt.map { clock.now.timeIntervalSince($0) }
            if let gap, (0..<Self.burst).contains(gap) { notice.voice = .still } else { heardAt = clock.now }
        }
        if let done, let system = board as? SystemBoard { system.post(notice, done: done) }
        else { board.post(notice); done?() }
    }

    /// Messages of the user that did not arrive. What had failed before he went away is no news.
    func follow(_ lost: [SessionID: [LostSend]]) {
        self.lost = lost
        for (id, sends) in deliveredLost where lost[id]?.contains(where: { sends.contains($0.nonce) }) != true {
            deliveredLost[id] = nil
            board.remove([Notice.send + id])
        }
        guard isAway else { return }
        let all = Set(lost.values.joined().map(\.nonce))
        guard let known = knownLost else { knownLost = all; return }
        knownLost = known.union(all)
        for (id, sends) in lost {
            let news = sends.map(\.nonce).filter { !known.contains($0) }
            guard !news.isEmpty else { continue }
            // A receipt can be late, and one message can fail right after another.
            lostTimers[id] = clock.after(Self.patience) { [weak self] in self?.sayLost(id, news) }
        }
    }

    private func sayLost(_ id: SessionID, _ news: [String]) {
        lostTimers[id] = nil
        guard isAway, let sends = lost?[id], sends.contains(where: { news.contains($0.nonce) }),
              var notice = Self.notice(sends, in: id, card: cards[id], choice()) else { return }
        notice.mac = owner(id)
        notice.event = NoticeEvent(isEnd: false, mac: notice.mac, agent: cards[id]?.agent, key: cards[id]?.key, sends: sends.map(\.nonce))
        deliveredLost[id] = notice.event?.sends
        post(notice)
    }

    nonisolated static func notice(_ sends: [LostSend], in id: SessionID, card: SessionCard?, _ choice: Choice) -> Notice? {
        guard choice == .trouble || choice == .all, let last = sends.last else { return nil }
        let unsure = sends.filter(\.isUncertain).count, failed = sends.count - unsure
        // What may have arrived is never called lost. With both it is not said whose words these are.
        let words = failed > 0 && unsure > 0 ? "" : RowText.flat(last.text)
        let text = failed > 0 && unsure > 0 ? "\(failed) 条没发出去，\(unsure) 条待核对"
            : sends.count > 1 ? unsure > 0 ? "\(unsure) 条消息待核对" : "\(failed) 条消息没发出去" : unsure > 0 ? "不确定有没有送到" : "没发出去"
        return Notice(id: id, title: card.map(title) ?? last.title ?? "你的消息", place: card?.mac,
                      text: words.isEmpty ? text : text + "：" + String(words.prefix(120)), isSend: true)
    }

    nonisolated private static func title(_ card: SessionCard) -> String {
        RowText.saysNothing(card.title, card.agent) ? Words.agent(card.agent) : card.title
    }

    /// `isShared`: another session has the same name. Then it says which one is meant.
    nonisolated static func notice(_ card: SessionCard, _ choice: Choice, before: [Trail.Step] = [], canOffer: Bool = true, isShared: Bool = false) -> Notice? {
        guard card.menu != true, choice != .none else { return nil }
        let title = title(card)
        let review = card.state == .needsYou && (card.prompt?.kind == .plan || card.prompt?.diff?.isEmpty == false)
        let which = !(isShared || review) || card.folder.isEmpty ? nil : title == Words.agent(card.agent) ? Words.at(card.folder) : Words.place(card)
        let place = which.map { [$0, card.mac].compactMap { $0 }.joined(separator: "，") } ?? card.mac
        switch card.state {
        case .needsYou:
            let words = card.prompt.map { prompt in
                let ask = Ask(prompt, agent: card.agent)
                if prompt.kind == .plan {
                    let subject = RowText.flat(ask.body.isEmpty ? ask.plan : ask.body)
                    return subject.isEmpty ? "查看计划" : "查看计划「\(subject)」"
                }
                if let diff = prompt.diff, !diff.isEmpty {
                    let file = Ask.file(of: diff) ?? RowText.flat(ask.body)
                    return file.isEmpty ? "查看文件改动" : "查看改动：\(file)"
                }
                return ask.summary
            } ?? ""
            let isOptional = card.hasOptionalQuestion
            let blank = card.blocking == nil ? Notice.placeholder : Words.terminalQuestion(card)
            let notice = Notice(id: card.id, title: title, place: place, text: words.isEmpty ? blank : (isOptional ? later : "等你：") + String(words.prefix(160)),
                                voice: isOptional && choice != .all ? .quiet : .sound)
            return canOffer ? notice.offered(on: card, before: before) : notice
        case .done, .idle, .working:
            guard card.state != .working || card.mainTrouble else { return nil }
            guard choice != .waiting, card.state == .done || card.end != nil || card.outcome != nil else { return nil }
            var text = card.outcome != nil ? Words.state(card) : card.hasRemainingWork ? "本轮已回复" : "做完了"
            if let count = card.background, count > 0 { text += "，" + Words.background(count) }
            if let crew = card.crew, crew.running > 0 || crew.waiting > 0 { text += "，" + Words.crew(crew) }
            if card.outcome == nil, let preview = card.preview { text += "：" + String(RowText.answer(preview).prefix(160)) }
            let isTrouble = card.outcome == .failed || card.outcome == .limit
            return Notice(id: card.id, title: title, place: place, text: text, isEnd: true, voice: isTrouble || choice == .all ? .sound : .quiet,
                          isRoutine: card.outcome == nil).offered(on: card, before: before)
        case .stopped, .shell: return nil
        }
    }

    nonisolated static let later = "可稍后答："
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
        guard let id = content.userInfo["session"] as? String else { return nil }
        if request.identifier == Notice.send + id {
            let event = (content.userInfo["event"] as? Data).flatMap { try? PropertyListDecoder().decode(NoticeEvent.self, from: $0) }
            return event?.sends == nil ? nil : event
        }
        guard id == request.identifier else { return nil }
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

    /// Said for one that failed and for one that nobody is sure of.
    static let sendKind = UNNotificationCategory(identifier: "send", actions: [], intentIdentifiers: [], hiddenPreviewsBodyPlaceholder: "有消息可能没送到", options: [])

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
        if let adding {
            let kept = keep.union([adding.identifier])
            await NoticeInbox.local.onDisk { $0.prune(keeping: kept, now: Date()) }
        }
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

    func replace(_ notice: Notice, matching event: NoticeEvent, ifCurrent: @escaping () -> Bool) {
        post(notice, replacing: event, ifCurrent: ifCurrent, done: {})
    }

    static func placeholder(_ request: UNNotificationRequest, for id: SessionID, matching old: NoticeEvent) -> Bool {
        guard request.identifier == id, !old.isEnd, event(request) == old else { return false }
        if request.content.categoryIdentifier == "wait" { return old.fp != nil || request.content.body == Notice.placeholder }
        guard let data = request.content.userInfo["ticket"] as? Data,
              let ticket = try? PropertyListDecoder().decode(NoticeTicket.self, from: data), ticket.matches(request) else { return false }
        return ticket.mac == old.mac && ticket.target.prompt == old.prompt && ticket.target.fp == old.fp
    }

    func post(_ notice: Notice, replacing old: NoticeEvent? = nil, ifCurrent: @escaping () -> Bool = { true }, done: @escaping () -> Void) {
        queue { [self] in
            let content = UNMutableNotificationContent()
            content.title = notice.title
            if let place = notice.place { content.subtitle = place }
            content.body = notice.text
            content.sound = notice.voice == .sound ? .default : nil
            // The list takes it without lighting up the screen.
            content.interruptionLevel = notice.voice == .quiet ? .passive : .active
            content.threadIdentifier = notice.isRoutine ? "ends" : notice.id
            content.categoryIdentifier = notice.isSend ? "send" : notice.isEnd ? "end" : "wait"
            var info: [AnyHashable: Any] = ["session": notice.id]
            if let event = notice.event { info["event"] = try? PropertyListEncoder().encode(event) }
            if old != nil { info["filled"] = true }
            content.userInfo = info
            if old == nil, let report = notice.supersededReport {
                posted[notice.id] = content.categoryIdentifier
                reports.remove(notice.id)
                center.removeDeliveredNotifications(withIdentifiers: [report])
            } else if notice.isReport { reports.insert(notice.id) }
            if notice.isSend { posted[notice.requestID] = "send"; await register(Self.sendKind) }
            var issued: String?
            if let target = notice.target, let mac = notice.mac {
                let ticket = NoticeTicket(mac: mac, target: target)
                if let data = try? PropertyListEncoder().encode(ticket), let buttons = try? PropertyListEncoder().encode(notice.buttons),
                   await NoticeInbox.local.onDisk({ (try? $0.issue(ticket.nonce)) != nil }) {
                    content.categoryIdentifier = "notice." + ticket.nonce
                    content.userInfo["ticket"] = data
                    content.userInfo["buttons"] = buttons
                    await register(Self.kind(content.categoryIdentifier, end: notice.isEnd, buttons: notice.buttons))
                    if !(await center.notificationCategories()).contains(where: { $0.identifier == content.categoryIdentifier }) {
                        content.categoryIdentifier = notice.isEnd ? "end" : "wait"
                        content.userInfo = info
                        _ = await NoticeInbox.local.onDisk { try? $0.consume(ticket.nonce) }
                    } else { issued = ticket.nonce }
                }
            }
            if let old {
                // A swipe in Notification Center need not reach our delegate. Check after registering the buttons.
                let delivered = await center.deliveredNotifications()
                guard ifCurrent(), delivered.contains(where: { Self.placeholder($0.request, for: notice.id, matching: old) }) else {
                    if let issued { _ = await NoticeInbox.local.onDisk { try? $0.consume(issued) }; await register() }
                    return done()
                }
            }
            if notice.supersededReport != nil { posted[notice.id] = content.categoryIdentifier }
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
        if request.content.userInfo["filled"] as? Bool == true { return show([.list]) }
        guard let id = request.content.userInfo["session"] as? String, request.identifier == "reason." + id else { return show([]) }
        let words = Herald.inFront(request.content.body, title: request.content.title)
        // The user can open the app between posting the report and its delivery.
        Task { @MainActor in showReason?(words); show([]) }
    }
}

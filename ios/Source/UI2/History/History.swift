import SwiftUI

/// The list of old conversations: what is looked for, what the Mac has said so
/// far, and the one that is being opened.
@MainActor @Observable final class History {
    private struct Listing {
        var chats: [PastChat] = []
        /// Only panes confirmed with this list can be opened without asking the Mac again.
        var open: [String: DraftRecipient] = [:]
        /// Where the next page begins.
        var after: String?
    }

    enum Phase { case loading, ready, failed }

    /// As many as one page has.
    static let page = 40

    /// The column in which the list is open.
    private(set) var column: Column?
    var query = "" { didSet { if query != oldValue { search() } } }
    var agent: AgentKind? { didSet { if agent != oldValue { search() } } }
    var week: Range<Int64>? { didSet { if week != oldValue { search() } } }
    private(set) var phase = Phase.ready
    /// Counts how often something else was looked for.
    private(set) var searches = 0
    /// Newest first. Until the Mac answers it is what was there the last time.
    private var all = Listing()
    private var found: Listing?
    /// False while `all` is only what was kept.
    @ObservationIgnored private var isFresh = false
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private let macs: Macs
    /// Whose conversations are shown. One list for each Mac.
    private(set) var store: AppStore

    init(store: Macs) {
        macs = store
        self.store = store.front
    }

    /// Looks at another Mac, with the same words and the same assistant.
    func look(at mac: AppStore) {
        guard mac !== store else { return }
        let query = query, agent = agent, week = week
        clear()
        change(to: mac)
        all.chats = mac.keptHistory
        self.query = query
        self.agent = agent
        self.week = week
        // Words and assistant ask by themselves.
        if isPlain { fetch() }
    }

    var chats: [PastChat] { (found ?? all).chats }
    private var isPlain: Bool { agent == nil && week == nil && query.allSatisfy(\.isWhitespace) }

    /// Local Mondays. A week can be an hour shorter or longer when the clock changes.
    nonisolated static func lastWeek(now: Date = Date(), calendar: Calendar = .current) -> Range<Int64>? {
        var calendar = calendar
        calendar.firstWeekday = 2
        guard let end = calendar.dateInterval(of: .weekOfYear, for: now)?.start,
              let start = calendar.date(byAdding: .weekOfYear, value: -1, to: end) else { return nil }
        return start.linkMilliseconds..<end.linkMilliseconds
    }

    /// What was looked for when one was opened. Whoever comes back from it goes on with the same list.
    @ObservationIgnored private var left: (query: String, agent: AgentKind?, week: Range<Int64>?)?

    /// “/resume” alone. The list of the assistant has over a thousand entries on some Macs, ten at a
    /// time and without a search. With a name behind it the Mac can do it. Pure, tested.
    nonisolated static func isAsked(_ text: String) -> Bool { ["/resume", "／resume"].contains(text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) }

    /// What somebody was about to send asks for this list. True: it is open now, for that assistant.
    func opens(for text: String, from card: SessionCard?, in column: Column) -> Bool {
        guard let card, card.canReceiveDraft, Self.isAsked(text) else { return false }
        let mac = macs.of(card.id)
        // With files it is ordinary text.
        guard mac.hasHistory, mac.files(in: card.id).isEmpty else { return false }
        show(in: column, of: mac, only: card.agent)
        return true
    }

    /// `words`: what it looks for at once.
    func show(in column: Column, of mac: AppStore? = nil, looking words: String = "", only kind: AgentKind? = nil) {
        let mac = mac ?? macs.front, before = words.isEmpty && mac === store && (kind == nil || kind == left?.agent) ? left : nil
        left = nil
        clear()
        change(to: mac)
        all.chats = store.keptHistory
        self.column = column
        query = before?.query ?? words
        agent = kind ?? before?.agent
        week = before?.week
        // Not after the pause that waits for more letters.
        fetch()
    }

    func close() {
        task?.cancel()
        column = nil
    }

    /// Nothing of one Mac may be left for the next.
    func forget() {
        column = nil
        clear()
        attempt = nil
        opening = nil
        left = nil
        store = macs.front
    }

    private func change(to mac: AppStore) {
        guard mac !== store else { return }
        attempt = nil
        opening = nil
        store = mac
    }

    private func clear() {
        query = ""
        agent = nil
        week = nil
        task?.cancel()
        all = Listing()
        found = nil
        isFresh = false
        refusal = nil
    }

    // MARK: Pages

    /// What is on the phone already answers at once, then the Mac does.
    private func search() {
        refusal = nil
        searches += 1
        found = isPlain ? nil : Listing(chats: all.chats.filter { week?.contains($0.at) != false && $0.matches(query, agent) }, open: all.open)
        if isPlain, isFresh {
            task?.cancel()
            phase = .ready
        } else { fetch(after: .milliseconds(200)) }
    }

    /// The end of the list is near.
    func more() {
        let list = found ?? all
        if phase == .ready, list.after != nil { fetch(from: list) }
    }

    /// Asked by every row that comes into sight, so that the next page is there before its place.
    func reached(_ chat: PastChat) {
        if chats.suffix(12).contains(where: { $0.ref == chat.ref }) { more() }
    }

    /// The Mac is back, or the user wants another try. It goes on where it stopped.
    func again() {
        guard phase == .failed || !isFresh else { return }
        let list = found ?? all
        fetch(from: list.after == nil ? nil : list)
    }

    private func fetch(from start: Listing? = nil, after pause: Duration = .zero) {
        task?.cancel()
        phase = .loading
        task = Task { [query, agent, week] in
            if pause > .zero { try? await Task.sleep(for: pause) }
            var list = start ?? Listing()
            let enough = max(self.chats.count, list.chats.count + Self.page)
            repeat {
                guard !Task.isCancelled else { return }
                // Older bridges send only the terminal. Never give an old
                // reply the key of a card that arrived while we waited.
                let before = store.sessions
                let answer: HostMessage?
                if let week, store.abilities.contains("history.recall") {
                    answer = await store.ask(PhoneMessage(type: "history.list", limit: Self.page, before: String(week.upperBound),
                                                          query: String(query.prefix(200)), after: list.after, agent: agent))
                } else {
                    answer = await store.history(query, agent, after: list.after)
                }
                guard !Task.isCancelled else { return }
                guard let chats = answer?.chats else {
                    // The Mac does not know this place any more: from the beginning.
                    if start != nil, answer != nil { fetch() } else { phase = .failed }
                    return
                }
                for chat in chats where week?.contains(chat.at) != false && !list.chats.contains(where: { $0.ref == chat.ref }) {
                    list.chats.append(chat)
                    if let id = chat.open {
                        if let key = chat.openKey {
                            list.open[chat.ref] = DraftRecipient(agent: chat.agent, key: key)
                        } else if let card = before.first(where: { $0.id == id && $0.agent == chat.agent }) {
                            list.open[chat.ref] = DraftRecipient(card)
                        }
                    }
                }
                // Newest first, including on a Mac without the upper bound.
                if let week, let last = chats.last, last.at < week.lowerBound { list.after = nil }
                else { list.after = answer?.after }
                // The first time the Mac knows only some of them. The list grows
                // with them, but one that is there already never gets shorter.
                if list.chats.count >= self.chats.count || list.after == nil { take(list) }
            } while list.after != nil && list.chats.count < enough
            phase = .ready
        }
    }

    private func take(_ list: Listing) {
        guard isPlain else { found = list; return }
        all = list
        isFresh = true
        if list.after == nil || list.chats.count >= Self.page { store.keepHistory(Array(list.chats.prefix(Self.page))) }
    }

    // MARK: Going on with one

    /// Why one did not open, and what can be done instead.
    struct Refusal: Equatable {
        enum Way { case again, new, list, sessions }
        var chat: PastChat
        var reason: String
        var way: Way

        /// Pure, tested.
        init(_ chat: PastChat, code: String?, reason: String?) {
            self.chat = chat
            switch code {
            case "folder_gone": (self.reason, way) = ("它的目录已经不在 Mac 上了，不能接着聊", .new)
            // Only its number is gone. The list has just been read again and may well have it.
            case "gone": (self.reason, way) = ("没能确认是原来那个对话，请在列表里重新选", .list)
            case "denied": (self.reason, way) = (FolderBrowser.words(.denied), .again)
            case "waiting": (self.reason, way) = (FolderBrowser.words(.waiting), .again)
            default: (self.reason, way) = reason.map { ($0, .again) } ?? ("没有收到 Mac 的回音。先看看会话列表里有没有它", .sessions)
            }
        }
    }

    /// The one that is on its way.
    private(set) var opening: String?
    /// Which try that is. Another Mac in the list ends it for the list: the inbox tells the rest.
    @ObservationIgnored private var attempt: UUID?
    var refusal: Refusal?

    func open(_ chat: PastChat, app: AppModel) {
        guard opening == nil else { return }
        refusal = nil
        if let id = chat.open, let owner = (found ?? all).open[chat.ref], chats.contains(chat),
           let card = store.sessions.first(where: { $0.id == id && $0.agent == owner.agent }),
           card.key == owner.key || card.replaces(owner.key, for: owner.agent) {
            left = (query, agent, week)
            close()
            app.router.open(id)
            return
        }
        if chat.gone == true { return refuse(chat, "folder_gone", nil) }
        guard store.accepts else { return refuse(chat, "offline", "连上 Mac 后才能接着聊") }
        opening = chat.ref
        let mine = UUID()
        attempt = mine
        let access = app.launches.access(for: chat.agent, on: store), store = store
        Task {
            var chat = chat
            var pending = await app.launches.resume(chat, on: store, access: access, app: app)
            // The Mac has started anew and calls the same conversation otherwise. Nothing has begun yet.
            if pending.code == "gone", attempt == mine, let twin = await renewed(chat), attempt == mine {
                settle(pending)
                opening = twin.ref
                chat = twin
                pending = await app.launches.resume(chat, on: store, access: access, app: app)
            }
            // The Mac was forgotten meanwhile, or the list shows another one.
            guard attempt == mine else { return }
            attempt = nil
            opening = nil
            var reason: String?
            switch pending.state {
            case .done:
                left = (query, self.agent, week)
                return close()
            case .rejected(let said): reason = said
            case .unknown, .sending: break
            }
            Haptic.failure.play()
            // Without the list the inbox says it.
            guard column != nil else { return }
            settle(pending)
            refuse(chat, pending.code, reason)
        }
    }

    /// The list says it itself, the inbox need not.
    private func settle(_ pending: Pending) {
        if let nonce = pending.nonce { store.dismissLaunchIssue(nonce) }
    }

    private func refuse(_ chat: PastChat, _ code: String?, _ reason: String?) {
        let refusal = Refusal(chat, code: code, reason: reason)
        Motion.strip.run { self.refusal = refusal }
        UIAccessibility.post(notification: .announcement, argument: refusal.reason)
    }

    private func renewed(_ chat: PastChat) async -> PastChat? {
        fetch()
        let request = task
        await request?.value
        // There may be more pages, some Macs have over a thousand entries. One that agrees in title,
        // folder, last words and to the millisecond is not on one of them as well.
        guard request?.isCancelled == false, phase == .ready else { return nil }
        let matches = chats.filter { $0.isSame(as: chat) }
        guard matches.count == 1, let match = matches.first, match.ref != chat.ref, match.gone != true else { return nil }
        return match
    }
}

extension Words {
    /// How long ago, as people say it. Pure, tested.
    static func ago(_ at: Int64, now: Date = Date(), calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: Double(at) / 1000)
        let minutes = Int(now.timeIntervalSince(date) / 60)
        if minutes < 1 { return "刚刚" }
        if minutes < 60 { return "\(minutes) 分钟前" }
        if isRecent(at, now: now, calendar: calendar) { return "\(minutes / 60) 小时前" }
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
        if days == 1 { return "昨天" }
        if days < 7 { return "\(days) 天前" }
        let day = stamp(at, now: now, calendar: calendar), year = calendar.component(.year, from: date)
        return year == calendar.component(.year, from: now) ? day : "\(year)年\(day)"
    }
}

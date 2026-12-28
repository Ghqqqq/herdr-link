import SwiftUI

/// The list of old conversations: what is looked for, what the Mac has said so
/// far, and the one that is being opened.
@MainActor @Observable final class History {
    private struct Listing {
        var chats: [PastChat] = []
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
        let query = query, agent = agent
        clear()
        change(to: mac)
        all.chats = mac.keptHistory
        self.query = query
        self.agent = agent
        // Words and assistant ask by themselves.
        if isPlain { fetch() }
    }

    var chats: [PastChat] { (found ?? all).chats }
    private var isPlain: Bool { agent == nil && query.allSatisfy(\.isWhitespace) }

    func show(in column: Column, of mac: AppStore? = nil) {
        clear()
        change(to: mac ?? macs.front)
        all.chats = store.keptHistory
        self.column = column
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
        found = isPlain ? nil : Listing(chats: all.chats.filter { $0.matches(query, agent) })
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
        task = Task { [query, agent] in
            if pause > .zero { try? await Task.sleep(for: pause) }
            var list = start ?? Listing()
            let enough = list.chats.count + Self.page
            repeat {
                guard !Task.isCancelled else { return }
                let answer = await store.history(query, agent, after: list.after)
                guard !Task.isCancelled else { return }
                guard let chats = answer?.chats else {
                    // The Mac does not know this place any more: from the beginning.
                    if start != nil, answer != nil { fetch() } else { phase = .failed }
                    return
                }
                list.chats += chats.filter { new in !list.chats.contains { $0.ref == new.ref } }
                list.after = answer?.after
                // The first time the Mac knows only some of them. The list grows
                // with them, but one that is there already never gets shorter.
                if list.chats.count >= self.chats.count || list.after == nil { take(list) }
            } while list.after != nil && list.chats.count < enough
            take(list)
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
        enum Way { case again, new, sessions }
        var chat: PastChat
        var reason: String
        var way: Way

        /// Pure, tested.
        init(_ chat: PastChat, code: String?, reason: String?) {
            self.chat = chat
            switch code {
            case "folder_gone": (self.reason, way) = ("它的目录已经不在 Mac 上了，不能接着聊", .new)
            case "gone": (self.reason, way) = ("Mac 上已经没有这个对话了", .new)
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
        if let id = chat.open, store.sessions.contains(where: { $0.id == id }) {
            close()
            app.router.open(id)
            return
        }
        if chat.gone == true { return refuse(chat, "folder_gone", nil) }
        guard store.accepts else { return refuse(chat, "offline", "连上 Mac 后才能接着聊") }
        opening = chat.ref
        let mine = UUID()
        attempt = mine
        let access = app.launches.access(for: agent ?? .claude, on: store), store = store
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
            case .done: return close()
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
        await task?.value
        return chats.first { $0.isSame(as: chat) && $0.ref != chat.ref }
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

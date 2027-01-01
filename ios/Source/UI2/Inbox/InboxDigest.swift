import Foundation

/// Groups, order and the one sentence on top of the inbox. Pure, tested.
struct InboxDigest: Equatable {
    /// Rows under one title. A long “最近” is divided by days.
    struct Group: Equatable, Identifiable {
        enum Day: Equatable { case now, recent, yesterday, older }
        var title: String
        /// Written next to the title, only for work that is running.
        var count: Int?
        var day: Day
        var cards: [SessionCard]
        var id: String { title }
    }

    /// From this many on, days help more than one long list.
    static let long = 9

    var waiting: [SessionCard]
    var groups: [Group]
    var unread: Set<SessionID>
    /// Unread results in the order of the rows, including a failed send that moved up.
    var results: [SessionID]
    var title: String
    var subtitle: String
    var isKnown: Bool
    var missing: String?
    /// The title alone says it: nothing runs, nothing waits, nothing is new.
    var isIdle = false
    var remembered: Set<SessionID>

    var working: [SessionCard] { groups.first { $0.day == .now }?.cards ?? [] }
    var recent: [SessionCard] { groups.filter { $0.day != .now }.flatMap(\.cards) }

    /// A request takes about two rows. Measuring the list would move the key as it scrolls.
    var showsResultJump: Bool {
        !results.isEmpty && groups.reduce(waiting.count * 2) { $0 + $1.cards.count } > 8
    }

    func nextResult(after id: SessionID?) -> SessionID? {
        guard let id, !results.isEmpty else { return results.first }
        // A swipe may have just marked that row read. It still has its place in the list.
        let rows = recent
        guard let index = rows.firstIndex(where: { $0.id == id }) else { return results.first }
        return rows[(index + 1)...].first { unread.contains($0.id) }?.id ?? results.first
    }

    static func waitOrder(_ a: SessionCard, _ b: SessionCard) -> Bool { (a.began, a.id) < (b.began, b.id) }

    /// `held` are cards that were just answered and keep their place for a moment.
    /// `known`: the Mac has said at least once what there is.
    /// `stuck`: messages that did not arrive. `open`: what else on the list did not work out, in words.
    init(_ sessions: [SessionCard], unread: Set<SessionID> = [], held: [SessionID: SessionCard] = [:], known: Bool = true,
         stuck: [SessionID: Stuck] = [:], open: String? = nil, partial: Macs.PartialInbox? = nil, now: Date = Date(), calendar: Calendar = .current) {
        let remembered = partial?.remembered ?? []
        self.remembered = remembered
        missing = partial.map { "\($0.total) 台里 \($0.missing) 台连不上" }
        // The longest wait comes first and new requests join at the end, so that
        // no button moves away under a finger.
        waiting = sessions.filter { $0.state == .needsYou || held[$0.id] != nil }.map { held[$0.id] ?? $0 }
            .sorted(by: Self.waitOrder)
        let rest = sessions.filter { $0.state != .needsYou && held[$0.id] == nil }
        let working = rest.filter { $0.state == .working }.sorted { ($0.began, $0.id) < ($1.began, $1.id) }
        let recent = rest.filter { $0.state != .working }.sorted { ($0.lastAt ?? $0.stateAt, $0.id) > ($1.lastAt ?? $1.stateAt, $1.id) }
        let active = remembered.isEmpty ? working.count : working.lazy.filter { !remembered.contains($0.id) }.count
        groups = (working.isEmpty ? [] : [Group(title: "进行中", count: active, day: .now, cards: working)])
            + Self.days(recent, first: Set(stuck.keys), now: now, calendar: calendar)
        self.unread = unread
        results = unread.isEmpty ? [] : groups.filter { $0.day != .now }.flatMap { group in
            group.cards.compactMap { unread.contains($0.id) ? $0.id : nil }
        }

        // The sentence follows the Mac, like the sun does.
        let sessions = partial == nil ? sessions : sessions.filter { !remembered.contains($0.id) }
        // A question that can wait is none of the things that wait for the user.
        let later = sessions.filter(\.hasOptionalQuestion).count
        let asks = sessions.filter { $0.state == .needsYou }.count - later
        let runs = sessions.filter { $0.state == .working || $0.worksMeanwhile }.count
        let questions = later > 0 ? "\(later) 个问题可稍后答" : nil
        let background = sessions.reduce(0) { $0 + ($1.background ?? 0) }
        let tasks = background > 0 ? Words.background(background) : nil
        let otherTasks = background > 0 ? "\(background) 个后台任务" : nil
        let news = remembered.isEmpty ? results.count : results.lazy.filter { !remembered.contains($0) }.count
        let trouble = stuck.isEmpty ? nil : Words.stuck(sessions.compactMap { stuck[$0.id] })
        isKnown = known || partial != nil || !sessions.isEmpty
        if !isKnown {
            title = "正在连接 Mac"
            subtitle = "会话马上就到"
        } else if sessions.isEmpty && partial == nil {
            title = "还没有会话"
            subtitle = "写下第一个任务就开始"
        } else if asks > 0 {
            title = "\(asks) 件事等你"
            // Two of them fit on one line. A second line would push the whole list down.
            let others = [runs > 0 ? "\(runs) 个进行中" : nil, questions ?? trouble ?? otherTasks ?? (news > 0 ? "\(news) 个新结果" : nil)].compactMap { $0 }
            subtitle = others.isEmpty ? "没有别的任务在跑" : "另有 " + others.joined(separator: "，")
        } else if runs > 0 {
            title = "\(runs) 个进行中"
            let others = [questions, news > 0 ? "\(news) 个新结果" : nil, trouble ?? otherTasks].compactMap { $0 }.prefix(2)
            subtitle = others.isEmpty ? "没有事等你" : "另有 " + others.joined(separator: "，")
        } else if let questions {
            title = questions
            let others = [trouble ?? otherTasks, news > 0 ? "\(news) 个新结果" : nil].compactMap { $0 }
            subtitle = others.isEmpty ? "没有任务在跑" : "另有 " + others.joined(separator: "，")
        } else if news > 0 {
            title = "\(news) 个新结果"
            subtitle = trouble.map { "另有 " + $0 } ?? tasks ?? "没有任务在跑"
        } else if let trouble = trouble ?? open {
            title = trouble
            subtitle = tasks ?? "没有任务在跑"
        } else if let tasks {
            title = tasks
            subtitle = "没有事等你"
        } else if sessions.count == 1, let card = sessions.first, card.outcome != nil {
            title = Words.state(card)
            subtitle = "没有任务在跑"
        } else if let partial {
            title = "\(partial.total - partial.missing) 台 Mac 已连接"
            subtitle = ""
        } else {
            isIdle = true
            title = "都忙完了"
            subtitle = "没有任务在跑，也没有事等你"
        }
        if let missing { subtitle = missing }
    }

    /// The last twelve hours count as recent, also after midnight. A session with a message that
    /// did not arrive stands in front of them, however long ago it said something itself.
    private static func days(_ cards: [SessionCard], first: Set<SessionID>, now: Date, calendar: Calendar) -> [Group] {
        guard !cards.isEmpty else { return [] }
        let cards = first.isEmpty ? cards : cards.filter { first.contains($0.id) } + cards.filter { !first.contains($0.id) }
        guard cards.count >= long else { return [Group(title: "最近", day: .recent, cards: cards)] }
        let days = Dictionary(grouping: cards) { card -> Group.Day in
            let at = card.lastAt ?? card.stateAt
            if first.contains(card.id) { return .recent }
            if Words.isRecent(at, now: now, calendar: calendar) { return .recent }
            let yesterday = calendar.date(byAdding: .day, value: -1, to: now) ?? now
            return calendar.isDate(Date(timeIntervalSince1970: Double(at) / 1000), inSameDayAs: yesterday) ? .yesterday : .older
        }
        return [(Group.Day.recent, "最近"), (.yesterday, "昨天"), (.older, "更早")].compactMap { day, title in
            days[day].map { Group(title: title, day: day, cards: $0) }
        }
    }
}

/// One line of the list. A session keeps its identity when its card becomes a
/// row, so the list moves it instead of taking one away and adding another.
struct InboxEntry: Identifiable, Equatable {
    enum Content: Equatable {
        case link
        case problem(Launches.Problem)
        case launch(Launches.Item)
        case leftover(Leftover)
        case request(SessionCard)
        case title(InboxDigest.Group, first: Bool)
        case row(SessionCard, day: InboxDigest.Group.Day, last: Bool)
        case empty
    }
    var id: String
    var content: Content

    static func list(_ digest: InboxDigest, launches: [Launches.Item] = [], problems: [Launches.Problem] = [],
                     leftovers: [Leftover] = []) -> [InboxEntry] {
        var list = [InboxEntry(id: "link", content: .link)]
        list += problems.map { InboxEntry(id: "problem-\($0.id)", content: .problem($0)) }
        list += launches.map { InboxEntry(id: "launch-\($0.id)", content: .launch($0)) }
        list += digest.waiting.map { InboxEntry(id: $0.id, content: .request($0)) }
        // Below the requests: they never move because of it.
        list += leftovers.map { InboxEntry(id: "leftover-\($0.id)", content: .leftover($0)) }
        for group in digest.groups {
            // The title itself does not carry the cards, or it would change with each of them.
            var head = group
            head.cards = []
            list.append(InboxEntry(id: "title-\(group.title)", content: .title(head, first: list.count == 1)))
            list += group.cards.map { InboxEntry(id: $0.id, content: .row($0, day: group.day, last: $0.id == group.cards.last?.id)) }
        }
        if digest.isKnown, digest.waiting.isEmpty, digest.groups.isEmpty, launches.isEmpty { list.append(InboxEntry(id: "empty", content: .empty)) }
        return list
    }
}

/// What a row says. Pure, tested.
struct RowText: Equatable {
    var title: String
    /// What it does, what came out of it, or what was typed and not sent.
    var line: String?
    /// When the ordinary line is already taken by a draft or a background task.
    var preview: String?
    var isDraft = false
    /// Files that wait with the draft, or are all of it.
    var files = 0
    /// State and place.
    var footer: String
    /// “新结果” stands in front of the footer.
    var isNew = false
    /// The same for a message that did not arrive.
    var alert: String?
    var time: String?

    init(_ card: SessionCard, title: String, unread: Bool, draft: String? = nil, files: Int = 0, stuck: Stuck? = nil, day: InboxDigest.Group.Day = .recent,
         now: Date = Date(), calendar: Calendar = .current) {
        let bare = Self.saysNothing(title, card.agent)
        self.title = bare ? Words.agent(card.agent) : title
        let live = card.state == .working
        let draft = draft.map(Self.flat).flatMap { $0.isEmpty ? nil : $0 }
        self.files = files

        // The agent is not written twice.
        let place = bare && card.unsupportedAgent != true ? (card.folder.isEmpty ? "" : Words.at(card.folder)) : Words.place(card)
        alert = stuck.map(Words.stuck)
        if live {
            if card.mainTrouble {
                line = [Words.state(card), card.crew.map(Words.crew), card.background.map(Words.background)].compactMap { $0 }.joined(separator: "，")
            } else if let crew = card.crew, crew.failed > 0 {
                var parts = ["\(crew.failed) 个没做完"]
                if crew.running > 0 { parts.append("\(crew.running) 个在跑") }
                if crew.waiting > 0 { parts.append("\(crew.waiting) 个等主会话") }
                if let count = card.background { parts.append(Words.background(count)) }
                line = parts.joined(separator: "，")
            } else { line = Words.activity(card) }
            footer = [alert ?? (draft == nil && files == 0 ? nil : "有草稿"), place].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: "，")
        } else {
            isNew = unread && alert == nil && card.outcome == nil
            // “终端” is name and state of a shell without a name.
            let state = alert ?? (isNew ? "新结果" : bare && card.agent == .shell && !place.isEmpty ? "" : Words.state(card))
            let outcome = alert != nil && card.outcome != nil ? Words.state(card) : ""
            footer = [state, outcome, place == state ? "" : place].filter { !$0.isEmpty }.joined(separator: "，")
            if card.background != nil {
                line = Words.activity(card)
            } else if draft != nil || files > 0 {
                line = draft
                isDraft = true
            } else if unread || bare {
                // What was read already is not repeated, unless the name says nothing.
                line = Words.activity(card)
            }
            if unread, card.outcome == nil, isDraft || card.background != nil, let result = card.preview {
                let text = Self.answer(result)
                if !text.isEmpty { preview = text }
            }
        }
        line = line.map(Self.flat).flatMap { $0.isEmpty ? nil : $0 }
        if !live {
            let at = card.lastAt ?? card.stateAt
            // Under “昨天” the hour says more than the word again.
            time = day == .yesterday ? Words.clock(Date(timeIntervalSince1970: Double(at) / 1000), calendar: calendar)
                : Words.stamp(at, now: now, calendar: calendar)
        }
    }

    /// The Mac falls back to the name of the agent or of its program.
    static func saysNothing(_ title: String, _ agent: AgentKind) -> Bool {
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let names: Set<String>
        switch agent {
        case .claude: names = ["claude", "claude code"]
        case .codex: names = ["codex", "codex cli"]
        case .agy: names = ["agy", "antigravity"]
        case .shell: names = ["shell", "zsh", "-zsh", "bash", "terminal", "终端"]
        }
        return name.isEmpty || names.contains(name)
    }

    /// The same for what an assistant wrote: formulas are in letters.
    static func answer(_ text: String) -> String { flat(Markdown.spoken(text)) }

    /// One line without the marks of Markdown that make no sense in a list.
    static func flat(_ text: String) -> String {
        var rest = text[...], line = ""
        while !rest.isEmpty {
            let end = rest.firstIndex(where: \.isNewline) ?? rest.endIndex
            line = rest[..<end].trimmingCharacters(in: .whitespaces)
            if !line.isEmpty || end == rest.endIndex { break }
            rest = rest[rest.index(after: end)...]
        }
        if let name = Markdown.draftName(line) { return name }
        for mark in ["**", "`"] { line = line.replacingOccurrences(of: mark, with: "") }
        if let lead = line.range(of: "^(#{1,6}|>|[-*•]) +", options: .regularExpression) { line.removeSubrange(lead) }
        return line
    }
}

/// Size of the sky and of the plain part in which the title stands. Pure, tested.
struct SkyMetrics: Equatable {
    /// Height from the top edge of the window to the first row of the list.
    var height: CGFloat
    /// Plain part, measured from the top edge.
    var plain: CGFloat
    /// Space above the title, inside the safe area.
    var lead: CGFloat
    var showsHerd: Bool

    /// - `text`: measured height of title and subtitle.
    init(single: Bool, size: CGSize, top: CGFloat, text: CGFloat, keyboard: Bool, largest: Bool) {
        lead = top > 30 ? 2 : 10
        plain = top + lead + text + 2
        let nominal: CGFloat = single ? (size.height < 720 ? 148 : 188) : 140
        // In two columns the keyboard leaves little room, and text beyond
        // accessibility2 needs it all.
        showsHerd = !largest && (single || !keyboard)
        height = showsHerd ? max(nominal, plain + 62) : plain + 22
        height = (height / 3).rounded(.up) * 3
    }
}

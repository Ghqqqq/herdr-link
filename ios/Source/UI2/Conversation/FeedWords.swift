import Foundation

/// Sentences of the feed. The bridge names what a tool is, this says what was
/// done. Pure, tested.
enum FeedWords {
    // MARK: Tools

    /// “看了 Search.swift，运行了 3 条命令”. Few things are named, many are counted.
    static func summary(_ tools: [FeedItem]) -> String {
        // Some tools have no name in the record, but what they gave back can be seen.
        if let pictures = onlyPictures(tools) { return pictures == 1 ? "看了一张图" : "看了 \(pictures) 张图" }
        if tools.count == 1, let tool = tools.first { return done(tool) }
        // A tool without a name says nothing next to others that have one.
        let known = tools.filter { ($0.tool ?? .other) != .other }
        let shown = known.isEmpty ? tools : known
        var order: [FeedItem.Tool] = []
        var groups: [FeedItem.Tool: [FeedItem]] = [:]
        for tool in shown {
            let kind = tool.tool ?? .other
            if groups[kind] == nil { order.append(kind) }
            groups[kind, default: []].append(tool)
        }
        var parts = order.map { phrase($0, groups[$0] ?? [], alone: order.count == 1) }
        // The free words of an assistant come last. They are the ones that may be cut.
        if parts.count > 1, let index = order.firstIndex(of: .run), let only = groups[.run], only.count == 1, purpose(only[0]) != nil {
            parts.append(parts.remove(at: index))
        }
        return parts.joined(separator: "，")
    }

    /// How many pictures, when these steps are nothing else.
    static func onlyPictures(_ tools: [FeedItem]) -> Int? {
        guard !tools.isEmpty, tools.allSatisfy({ $0.pictures != nil && ($0.tool ?? .other) == .other && ["", "调用工具"].contains($0.label ?? "") }) else { return nil }
        return tools.reduce(0) { $0 + ($1.pictures?.count ?? 0) }
    }

    private static func phrase(_ kind: FeedItem.Tool, _ tools: [FeedItem], alone: Bool) -> String {
        switch kind {
        case .read:
            let names = unique(tools.compactMap(place).map(\.name)), paths = unique(tools.compactMap(\.sub)).count
            if names.count == paths, !names.isEmpty, tools.allSatisfy({ $0.sub?.isEmpty == false }) {
                if names.count == 1 { return "看了 \(names[0])" }
                if names.count == 2, alone { return "看了 \(names[0]) 和 \(names[1])" }
            }
            return "看了 \(max(paths, paths == 0 ? tools.count : 1)) 个文件"
        case .search: return tools.count == 1 ? done(tools[0]) : "搜索了 \(tools.count) 次"
        case .run:
            if tools.count == 1, tools[0].sub?.isEmpty == false { return done(tools[0]) }
            let programs = unique(tools.compactMap(program))
            if tools.count <= 3, programs.count == tools.count { return "运行了 " + programs.joined(separator: "、") }
            return "运行了 \(tools.count) 条命令"
        case .edit: return "改了 \(tools.count) 个文件"
        case .web: return tools.count == 1 ? done(tools[0]) : "查了 \(tools.count) 个网页"
        case .agent: return "派出了 \(tools.count) 个助手"
        case .other: return "用了 \(tools.count) 次工具"
        }
    }

    /// One step in the past, or in the present while it runs.
    static func done(_ tool: FeedItem) -> String {
        let now = tool.state == .running
        let label = tool.label ?? ""
        switch tool.tool ?? .other {
        case .read:
            guard let name = place(tool)?.name else { return label.isEmpty ? "看了 1 个文件" : label }
            return (now ? "正在看 " : "看了 ") + name
        case .run:
            if let program = program(tool) { return (now ? "正在运行 " : "运行了 ") + program }
            return label.isEmpty ? "运行了 1 条命令" : label
        case .search:
            guard let sub = tool.sub, !sub.isEmpty else { return label.isEmpty || label == "搜索文件" ? "搜索了文件" : label }
            return (now ? "正在搜索 " : "搜索了 ") + sub
        case .web:
            guard let sub = tool.sub, !sub.isEmpty else { return label.isEmpty || label == "查询网页" ? "查了网页" : label }
            if let host = URL(string: sub)?.host() { return (now ? "正在看 " : "看了 ") + (host.hasPrefix("www.") ? String(host.dropFirst(4)) : host) }
            return (now ? "正在网上查 " : "在网上查了 ") + sub
        case .agent: return tool.sub.map { "派出助手：\($0)" } ?? "派出了助手"
        case .edit, .other: return label.isEmpty || label == "调用工具" ? (now ? "正在用工具" : "用了工具") : label
        }
    }

    /// File and folder of a step that is about one file.
    static func place(_ tool: FeedItem) -> PathWords.Parts? {
        guard tool.tool == .read else { return nil }
        if let sub = tool.sub, !sub.isEmpty { return PathWords.parts(sub) }
        guard let label = tool.label, label.hasPrefix("读取 ") else { return nil }
        return PathWords.Parts(name: String(label.dropFirst(3)), folder: "")
    }

    /// “rg” from “运行 rg”, which stands there when nobody said what it is for.
    private static func program(_ tool: FeedItem) -> String? {
        guard tool.tool == .run, let label = tool.label, label.hasPrefix("运行 ") else { return nil }
        return String(label.dropFirst(3))
    }

    /// What the assistant said that a command is for.
    static func purpose(_ tool: FeedItem) -> String? {
        guard tool.tool == .run, program(tool) == nil, let label = tool.label, !label.isEmpty, tool.sub?.isEmpty == false else { return nil }
        return label
    }

    /// Nothing more to see: no command, no file, no output.
    static func isBare(_ tools: [FeedItem]) -> Bool { tools.allSatisfy { ($0.sub ?? "").isEmpty && $0.more != true } }

    static func commandNote(_ item: FeedItem, copy: String) -> String? {
        // The bridge counts Unicode code points, including combining marks.
        let short = item.command == nil && (copy.unicodeScalars.count >= 200 || item.clipped == true ||
            item.label?.contains("已截短") == true || copy.hasSuffix("…"))
        if copy.contains("[已隐藏]") { return short ? "命令已截短，敏感内容已隐藏" : "已复制，敏感内容已隐藏" }
        return short ? "只复制了截短的命令" : nil
    }

    static func failures(_ tools: [FeedItem]) -> String? {
        let refused = tools.filter { $0.state == .cancelled }.count, failed = tools.filter { $0.state == .failed }.count
        // Refused before it began, or stopped on the way: the record does not tell them apart.
        if tools.count == 1 { return failed == 1 ? "失败" : refused == 1 ? "没有完成" : nil }
        guard failed > 0 else { return refused > 0 ? "\(refused) 个没有完成" : nil }
        // How it ended counts, not every try on the way.
        let left = failed - retried(tools).count
        return left > 0 ? "\(left) 个失败" : "重试后都成功"
    }

    // MARK: Changes

    struct Change: Equatable {
        /// File name, or how many files.
        var title: String
        var folder = ""
        /// “新文件”, “3 次”
        var remark: String?
        var added = 0
        var deleted = 0
        /// The title is the name of one file.
        var isFile = false
        var applied = true
        var status: String?
        var failed = false
    }

    static func change(_ items: [FeedItem]) -> Change {
        // Older records can omit the state. A proposal can already include a complete diff.
        let applied = items.filter { $0.state == nil || $0.state == .ok }
        let shown = applied.isEmpty ? items : applied
        let files = shown.flatMap { $0.files ?? [] }
        let paths = unique(files.map(\.path))
        var result = Change(title: "", applied: !applied.isEmpty)
        if result.applied {
            result.added = files.reduce(0) { $0 + $1.add }
            result.deleted = files.reduce(0) { $0 + $1.del }
        }
        if applied.count < items.count {
            let states: [(FeedItem.State, String)] = [(.cancelled, "已取消"), (.running, "等待结果"), (.failed, "没改成")]
            result.status = states.compactMap { state, words -> String? in
                let count = items.filter { $0.state == state }.count
                guard count > 0 else { return nil }
                if items.count > 1 { return "\(count) 次" + words }
                return files.count == 1 && files[0].op == .delete && state != .failed ? "删除" + words : words
            }.joined(separator: "，")
            result.failed = items.contains { $0.state == .failed }
        }
        guard paths.count == 1 else {
            if paths.isEmpty { result.title = shown.first?.label ?? (result.applied ? "改了文件" : "文件改动") }
            else { result.title = (result.applied ? "改了 " : "") + "\(paths.count) 个文件" }
            return result
        }
        let place = PathWords.parts(paths[0])
        result.title = place.name
        result.folder = place.folder
        result.isFile = true
        guard result.applied else { return result }
        if applied.count > 1 { result.remark = "\(applied.count) 次" }
        else {
            switch files[0].op {
            case .create: result.remark = "新文件"
            case .delete: result.remark = "已删除"
            case .move: result.remark = "已移动"
            case .update: break
            }
        }
        return result
    }

    /// Lines that changed, or more files than the line itself can name.
    static func canOpen(_ changes: [FeedItem]) -> Bool {
        changes.count > 1 || changes.contains { $0.more == true || ($0.files?.count ?? 0) > 1 }
    }

    /// With the folder, because two files can have the same name.
    static func spoken(_ change: Change) -> String {
        let counts = change.applied ? "新增 \(change.added) 行，删除 \(change.deleted) 行" : nil
        return [change.title, change.folder.isEmpty ? nil : "在 \(change.folder)", change.remark, counts, change.status].compactMap { $0 }.joined(separator: "，")
    }

    // MARK: Messages

    static let remainder = "其余内容在 Mac 上"

    static func copy(_ text: String, clipped: Bool) -> String {
        clipped ? text + "\n\n（" + remainder + "）" : text
    }

    /// A message that is used again, and what becomes of the first one.
    static func again(hasDraft: Bool, hasFiles: Bool) -> [String] {
        [hasDraft ? "追加到草稿" : "修改后重新发送", hasFiles ? "原来那条不变，附件要重新选" : "原来那条不变"]
    }

    struct Ask: Equatable {
        var pictures: Int
        var text: String
        /// Long enough to be folded.
        var isLong: Bool
    }

    /// Pictures arrive as marks in the text: “[Image #1] …”.
    static func ask(_ text: String) -> Ask {
        var rest = text
        var pictures = 0
        if text.contains("[Image") {
            var result = ""
            var tail = Substring(text)
            while let open = tail.range(of: "[Image"), let close = tail[open.upperBound...].firstIndex(of: "]") {
                let inside = tail[open.upperBound..<close]
                guard inside.hasPrefix(" #") || inside.hasPrefix(":") || inside.isEmpty else {
                    result += tail[...close]
                    tail = tail[tail.index(after: close)...]
                    continue
                }
                if !inside.hasPrefix(":") || pictures == 0 { pictures += 1 }
                result += tail[..<open.lowerBound]
                tail = tail[tail.index(after: close)...]
                if tail.first == " " { tail = tail.dropFirst() }
            }
            rest = result + tail
        }
        rest = rest.trimmingCharacters(in: .whitespacesAndNewlines)
        let lines = rest.utf8.reduce(1) { $0 + ($1 == 10 ? 1 : 0) }
        return Ask(pictures: pictures, text: rest, isLong: lines > 10 || rest.count > 420)
    }

    /// The first heading of a plan is its name.
    static func plan(_ text: String) -> (title: String, body: String) {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        guard let first = lines.firstIndex(where: { !$0.allSatisfy(\.isWhitespace) }), lines[first].hasPrefix("# ") else { return ("计划", text) }
        let title = lines[first].dropFirst(2).trimmingCharacters(in: .whitespaces).filter { $0 != "`" && $0 != "*" }
        let body = lines[(first + 1)...].joined(separator: "\n").trimmingCharacters(in: .newlines)
        guard !title.isEmpty, !body.isEmpty else { return ("计划", text) }
        return (title.hasPrefix("计划") || title.lowercased().hasPrefix("plan") ? title : "计划：" + title, body)
    }

    /// The plan of the record may stand in for the text of a request only when
    /// it is the same text, byte for byte. The Mac sends the plan file itself,
    /// so that is the ordinary case. Only the kind of line end, and blanks at
    /// the end of the text, do not count: in code a blank at the end of a line can. A plan that was read from
    /// the screen is never the same: the request shows what the Mac sent then.
    static func isSamePlan(_ plan: String, _ request: String) -> Bool {
        let whole = planBytes(plan)
        return !whole.isEmpty && whole == planBytes(request)
    }

    private static func planBytes(_ text: String) -> [UInt8] {
        var result: [UInt8] = []
        result.reserveCapacity(text.utf8.count)
        var afterReturn = false
        for byte in text.utf8 {
            defer { afterReturn = byte == 13 }
            switch byte {
            case 10 where afterReturn: break
            case 10, 13: result.append(10)
            default: result.append(byte)
            }
        }
        while let last = result.last, last == 32 || last == 9 || last == 10 { result.removeLast() }
        return result
    }

    /// Time above a message after a pause: “22:41”, “昨天 22:41”, “12月24日 22:41”.
    static func time(_ at: Int64, now: Date = Date(), calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: Double(at) / 1000)
        let day = Words.stamp(at, now: now, calendar: calendar), clock = Words.clock(date, calendar: calendar)
        return day == clock ? clock : day + " " + clock
    }

    // MARK: Sessions without a record

    /// Nothing has been said yet. An assistant writes its record with the first message.
    /// One that is at work for a while has something to say, only it cannot be read from here.
    static func isFresh(_ card: SessionCard?, _ reason: Unavailable, now: Date = Date()) -> Bool {
        guard let card, reason != .ambiguous else { return false }
        if card.state == .working, now.linkMilliseconds - card.stateAt > 15_000 { return false }
        return card.lastItem == nil && card.preview == nil && card.state != .done && card.state != .stopped
    }

    static func noRecord(_ reason: Unavailable, isFresh: Bool) -> String {
        if isFresh { return "还没有内容。说说要做什么。" }
        if reason == .ambiguous { return "Mac 上有几个会话对得上，分不清是哪一个。可以在终端里看。消息照样能发。" }
        return "读不到这个会话的记录，可以在终端里看。消息照样能发。"
    }

    /// Whether the assistant is at work. Without a record only the inbox knows it.
    static func turn(_ turn: Turn, _ card: SessionCard?, hasRecord: Bool) -> Turn {
        guard !hasRecord, let card else { return turn }
        return card.turn ?? (card.state == .working && (card.crew?.running ?? 0) == 0 ? .working : .idle)
    }

    static func live(_ lines: [String], activity: String?) -> [String] {
        let visible = lines.suffix(3).filter { !$0.allSatisfy(\.isWhitespace) }
        if !visible.isEmpty { return visible }
        if let activity, !activity.allSatisfy(\.isWhitespace) { return [activity] }
        return ["正在处理"]
    }

    /// While it waits for a command, what for stands first and what the command writes last.
    static func live(_ lines: [String], waits: Bool, activity: String?) -> [String] {
        waits ? ([activity].compactMap { $0 } + lines.suffix(2)) : lines
    }

    static func failure(_ item: FeedItem) -> String {
        switch item.reason {
        case .limit: return "已达到使用限额"
        case .temporary: return "服务暂时不可用，稍后再试"
        case nil: return item.text ?? "执行出错"
        }
    }

    /// “3 条新内容” for the way back to the end.
    static func latest(new: Int, waits: Bool) -> String {
        if waits { return "有事等你" }
        return new > 0 ? "\(new) 条新内容" : "回到最新"
    }

    private static func unique<T: Hashable>(_ list: [T]) -> [T] {
        var seen = Set<T>()
        return list.filter { seen.insert($0).inserted }
    }
}

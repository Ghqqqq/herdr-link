import Foundation

/// The feed as it is shown: one row per message, neighbouring tools in one row,
/// workers that were sent out together in one row. Pure, tested.
enum FeedRow: Equatable, Identifiable {
    case user(FeedItem, last: Bool)
    case assistant(FeedItem)
    case activity([FeedItem])
    case edit(FeedItem)
    /// Several changes in a row: the same file again, or three files and more.
    case edits([FeedItem])
    case question(FeedItem)
    case plan(FeedItem)
    case notice(FeedItem)
    case dispatch([FeedItem])
    case worker(FeedItem)
    /// Three workers and more that reported one after the other.
    case reports([FeedItem])

    /// Stable while the row grows, and while a local message becomes the Mac's.
    var id: String {
        switch self {
        case .user(let item, _): return item.nonce.map { "sent-" + $0 } ?? item.id
        case .activity(let items), .dispatch(let items): return "group-" + (items.first?.id ?? "")
        case .edits(let items), .reports(let items): return items.first?.id ?? ""
        case .assistant(let item), .edit(let item), .question(let item), .plan(let item), .notice(let item), .worker(let item): return item.id
        }
    }

    var items: [FeedItem] {
        switch self {
        case .user(let item, _): return [item]
        case .activity(let items), .dispatch(let items), .edits(let items), .reports(let items): return items
        case .assistant(let item), .edit(let item), .question(let item), .plan(let item), .notice(let item), .worker(let item): return [item]
        }
    }

    var isAsk: Bool { if case .user = self { return true } else { return false } }

    static func build(_ items: [FeedItem]) -> [FeedRow] {
        var rows: [FeedRow] = []
        rows.reserveCapacity(items.count)
        let lastUser = items.lastIndex { $0.kind == .user }
        /// Neighbours of one kind. They become rows when something else follows.
        var run: [FeedItem] = []
        var kind = Run.none
        for (index, item) in items.enumerated() {
            let next = Run(item)
            if next != kind || next == .none {
                finish(kind, run, into: &rows)
                run.removeAll(keepingCapacity: true)
                kind = next
            }
            guard next == .none else { run.append(item); continue }
            switch item.kind {
            case .user: rows.append(.user(item, last: index == lastUser))
            case .assistant: if let text = item.text, !text.isEmpty { rows.append(.assistant(item)) }
            case .question: rows.append(.question(item))
            case .plan: rows.append(.plan(item))
            case .notice: rows.append(.notice(item))
            case .worker: rows.append(.worker(item))
            case .tool, .edit: break
            }
        }
        finish(kind, run, into: &rows)
        return rows
    }

    private enum Run {
        case none, tools, edits, dispatch, reports
        init(_ item: FeedItem) {
            switch item.kind {
            case .tool: self = .tools
            case .edit: self = .edits
            case .worker: self = item.worker?.event == .started ? .dispatch : item.worker?.event == .finished ? .reports : .none
            default: self = .none
            }
        }
    }

    private static func finish(_ kind: Run, _ run: [FeedItem], into rows: inout [FeedRow]) {
        guard !run.isEmpty else { return }
        switch kind {
        case .none: break
        case .tools: rows.append(.activity(run))
        case .dispatch: rows.append(.dispatch(run))
        case .edits:
            let isSameFile = run.count == 2 && run[0].files?.count == 1 && run[1].files?.count == 1 && run[0].files?.first?.path == run[1].files?.first?.path
            if run.count > 2 || isSameFile { rows.append(.edits(run)) } else { rows += run.map { .edit($0) } }
        case .reports: if run.count > 2 { rows.append(.reports(run)) } else { rows += run.map { .worker($0) } }
        }
    }

    static func summary(_ tools: [FeedItem]) -> String { FeedWords.summary(tools) }
}

/// Rows and times of one state of the feed. Built once for each change of the
/// items, not for each change of the screen.
struct FeedDeck: Equatable {
    var rows: [FeedRow] = []
    /// Row ids that get a time above them, because a while has passed.
    var times: [String: Int64] = [:]
    /// Place of every item, so that a window can be kept by an item.
    private var places: [String: Int] = [:]

    static let pause: Int64 = 45 * 60_000

    init(_ items: [FeedItem] = []) {
        rows = FeedRow.build(items)
        places.reserveCapacity(items.count)
        var last: Int64?
        for (index, row) in rows.enumerated() {
            for item in row.items { places[item.id] = index }
            let start = row.items.first?.at
            if row.isAsk, let start, let last, start - last >= Self.pause { times[row.id] = start }
            last = row.items.last?.at ?? start ?? last
        }
    }

    func place(of item: String?) -> Int? { item.flatMap { places[$0] } }
    var lastAsk: Int? { rows.lastIndex(where: \.isAsk) }
}

/// Keeps the newest deck. Comparing is free while nothing has changed, because
/// both lists share their storage then.
@MainActor final class FeedDealer {
    private var items: [FeedItem] = []
    private var deck = FeedDeck()
    private var plan: (item: FeedItem, prompt: Prompt, isSame: Bool)?

    /// Two long texts are not compared for every line that arrives.
    func isSamePlan(_ item: FeedItem, _ prompt: Prompt) -> Bool {
        if let plan, plan.item == item, plan.prompt == prompt { return plan.isSame }
        let isSame = FeedWords.isSamePlan(item.text ?? "", prompt.detail ?? "")
        plan = (item, prompt, isSame)
        return isSame
    }

    func deck(_ new: [FeedItem]) -> FeedDeck {
        if new != items {
            items = new
            deck = FeedDeck(new)
        }
        return deck
    }
}

/// Flat rows of a parsed diff, ready to draw. Pure, tested.
struct DiffRows: Equatable, Sendable {
    struct Row: Equatable, Identifiable, Sendable {
        enum Kind: Sendable { case added, deleted, context, file, skip }
        var id: Int
        var kind: Kind
        var number: Int?
        var text: String
    }

    var rows: [Row] = []
    var added = 0
    var deleted = 0
    /// Longest line in columns. Chinese characters count for more.
    var columns: Double = 0

    init(_ raw: String) {
        let files = Diff.parse(raw)
        for file in files {
            added += file.additions
            deleted += file.deletions
            // A single file is already named by the row above.
            if files.count > 1 { append(.file, nil, file.path, id: file.id * 2 + 1) }
            for (index, hunk) in file.hunks.enumerated() {
                if index > 0 { append(.skip, nil, "", id: hunk.id * 2) }
                for line in hunk.lines {
                    let kind: Row.Kind = line.kind == .addition ? .added : line.kind == .deletion ? .deleted : .context
                    append(kind, line.newNumber ?? line.oldNumber, line.text, id: line.id * 2)
                }
            }
        }
    }

    private mutating func append(_ kind: Row.Kind, _ number: Int?, _ text: String, id: Int) {
        let clean = text.replacingOccurrences(of: "\t", with: "    ")
        rows.append(Row(id: id, kind: kind, number: number, text: clean))
        columns = max(columns, OutputText.columns(clean))
    }

    private static let cache = PrivateCache<DiffRows>("diff", limit: 40)

    /// Thread-safe. Prepare long diffs in a background task first.
    /// `epoch`: `Purge.epoch` from the moment when the diff was asked for.
    static func parsed(_ raw: String, since epoch: Int = Purge.epoch) -> DiffRows {
        if let hit = cache[raw] { return hit }
        let value = DiffRows(raw)
        cache.keep(value, for: raw, since: epoch)
        return value
    }

    /// For the tests of `Purge`.
    static func isKept(_ raw: String) -> Bool { cache[raw] != nil }
}

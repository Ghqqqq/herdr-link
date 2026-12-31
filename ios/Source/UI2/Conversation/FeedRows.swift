import Foundation

extension FeedMemory {
    /// When an older page extends the first group, its old first step is still a member.
    func activityKey(_ items: [FeedItem]) -> String {
        if !open.isEmpty, let step = items.first(where: { open.contains("group-" + $0.id) }) {
            return "group-" + step.id
        }
        return "group-" + (items.first?.id ?? "")
    }
}

/// The feed as it is shown: one row per message, neighbouring tools in one row,
/// workers that were sent out together in one row. Pure, tested.
enum FeedRow: Equatable, Identifiable {
    case user(FeedItem, last: Bool)
    case assistant(FeedItem)
    case activity([FeedItem])
    case edit(FeedItem)
    /// Several changes in a row: the same file again, or three files and more.
    case edits([FeedItem])
    /// Commands and changes that take turns, too many for lines of their own.
    case work(Work)
    case question(FeedItem)
    case plan(FeedItem)
    case notice(FeedItem)
    case dispatch([FeedItem])
    case worker(FeedItem)
    /// Three workers and more that reported one after the other.
    case reports([FeedItem])

    struct Work: Equatable {
        var items: [FeedItem]
        /// With so many steps they had more lines than `few`.
        var trip: Int
        /// Nothing was said after them. The newest steps stay in sight, so the row is as high
        /// as the lines that it took the place of, and never moves while more steps come.
        var isLast = false
    }

    /// Stable while the row grows, and while a local message becomes the Mac's.
    var id: String {
        switch self {
        case .user(let item, _): return item.nonce.map { "sent-" + $0 } ?? item.id
        case .activity(let items), .dispatch(let items): return "group-" + (items.first?.id ?? "")
        case .edits(let items), .reports(let items): return items.first?.id ?? ""
        // The row whose place it takes.
        case .work(let work): return (work.items.first?.kind == .edit ? "" : "group-") + (work.items.first?.id ?? "")
        case .assistant(let item), .edit(let item), .question(let item), .plan(let item), .notice(let item), .worker(let item): return item.id
        }
    }

    var items: [FeedItem] {
        switch self {
        case .user(let item, _): return [item]
        case .activity(let items), .dispatch(let items), .edits(let items), .reports(let items): return items
        case .work(let work): return work.items
        case .assistant(let item), .edit(let item), .question(let item), .plan(let item), .notice(let item), .worker(let item): return [item]
        }
    }

    var isAsk: Bool { if case .user = self { return true } else { return false } }
    /// It will be read after this turn. The last thing that was said stands above it.
    var waits: Bool { if case .user(let item, _) = self { return item.waits } else { return false } }
    var beginsTurn: Bool { if case .user(let item, _) = self { return item.beginsTurn } else { return false } }
    var isWork: Bool { if case .work = self { return true } else { return false } }
    var hasChanges: Bool {
        switch self {
        case .edit, .edits, .work: return true
        default: return false
        }
    }

    /// `kept`: steps of lines that somebody has opened. What is being read does not fold away.
    static func build(_ items: [FeedItem], kept: Set<String> = []) -> [FeedRow] {
        var rows: [FeedRow] = []
        rows.reserveCapacity(items.count)
        let lastUser = items.lastIndex(where: \.isSaid)
        /// Neighbours of one kind. They become rows when something else follows.
        var run: [FeedItem] = []
        var kind = Run.none
        for (index, item) in items.enumerated() {
            let next = Run(item)
            if next != kind || next == .none {
                finish(kind, run, kept, into: &rows)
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
        finish(kind, run, kept, into: &rows)
        markWork(true, in: &rows)
        return rows
    }

    /// A message that waits on the phone says nothing about the work before it.
    fileprivate static func markWork(_ isLast: Bool, in rows: inout [FeedRow]) {
        guard let index = rows.lastIndex(where: { !($0.isAsk && $0.items[0].isLocal) }), case .work(var work) = rows[index] else { return }
        work.isLast = isLast
        rows[index] = .work(work)
    }

    fileprivate enum Run {
        case none, steps, dispatch, reports
        init(_ item: FeedItem) {
            switch item.kind {
            case .tool, .edit: self = .steps
            case .worker: self = item.worker?.event == .started ? .dispatch : item.worker?.event == .finished ? .reports : .none
            default: self = .none
            }
        }

        init(_ row: FeedRow) {
            switch row {
            case .activity, .edit, .edits, .work: self = .steps
            case .dispatch: self = .dispatch
            case .reports: self = .reports
            default: self = .none
            }
        }
    }

    fileprivate static func finish(_ kind: Run, _ run: [FeedItem], _ kept: Set<String> = [], into rows: inout [FeedRow]) {
        guard !run.isEmpty else { return }
        switch kind {
        case .none: break
        case .steps: if let trip = trip(run), !isKept(run, kept) { rows.append(.work(Work(items: run, trip: trip))) } else { rows += lines(run) }
        case .dispatch: rows.append(.dispatch(run))
        case .reports: if run.count > 2 { rows.append(.reports(run)) } else { rows += run.map { .worker($0) } }
        }
    }

    // MARK: Commands and changes that take turns

    /// So many lines about work may stand one below the other.
    static let few = 4

    /// A line for neighbouring tools, and one or two for neighbouring changes.
    fileprivate static func lines(_ run: [FeedItem]) -> [FeedRow] {
        var rows: [FeedRow] = [], start = 0
        for end in 1...run.count where end == run.count || (run[end].kind == .edit) != (run[start].kind == .edit) {
            rows += lines(ofOneKind: start == 0 && end == run.count ? run : Array(run[start..<end]))
            start = end
        }
        return rows
    }

    fileprivate static func lines(ofOneKind part: [FeedItem]) -> [FeedRow] {
        if part[0].kind == .tool { return [.activity(part)] }
        if count(part[...]) == 1 { return [part.count == 1 ? .edit(part[0]) : .edits(part)] }
        return part.map { .edit($0) }
    }

    /// How many lines neighbours of one kind take.
    private static func count(_ part: ArraySlice<FeedItem>) -> Int {
        guard part.count == 2, let a = part.first, let b = part.last, a.kind == .edit else { return 1 }
        return a.files?.count == 1 && b.files?.count == 1 && a.files?.first?.path == b.files?.first?.path ? 1 : 2
    }

    fileprivate static func isKept(_ run: [FeedItem], _ kept: Set<String>) -> Bool { !kept.isEmpty && run.contains { kept.contains($0.id) } }

    /// The first number of steps that takes more lines than `few`.
    fileprivate static func trip(_ run: [FeedItem]) -> Int? {
        var above = 0, start = 0
        for index in run.indices {
            if (run[index].kind == .edit) != (run[start].kind == .edit) {
                above += count(run[start..<index])
                start = index
            }
            if above + count(run[start...index]) > few { return index + 1 }
        }
        return nil
    }

    static func summary(_ tools: [FeedItem]) -> String { FeedWords.summary(tools) }
}

/// What a turn has changed, for the key below its last row.
struct TurnEnd: Equatable {
    var files: Int
    /// False: its beginning is not among the rows.
    var isWhole: Bool
}

/// Rows and times of one state of the feed. Built once for each change of the
/// items, not for each change of the screen.
struct FeedDeck: Equatable {
    var rows: [FeedRow] = []
    /// Row ids that get a time above them, because a while has passed.
    var times: [String: Int64] = [:]
    /// The last row of every turn that has changed files and that a message by the user follows.
    private(set) var turns: [String: TurnEnd] = [:]
    /// Place of every item, so that a window can be kept by an item.
    private var places: [String: Int] = [:]

    private var sources: [String] = []
    private var asks: [Int] = []
    /// Rows with changes.
    private var changes: [Int] = []
    /// A run of commands and changes: its first row, and how many of its steps are kept. With one of them it never folds.
    private struct Head: Equatable { var row: Int, kept = 0 }
    private var heads: [Head] = []
    /// The time in force after each row, including ones with no time.
    private var ends: [Int64?] = []
    /// Steps of lines that somebody has opened.
    private(set) var kept: Set<String> = []

    static let pause: Int64 = 45 * 60_000

    init(_ items: [FeedItem] = [], kept: Set<String> = []) {
        self.kept = kept
        rows = FeedRow.build(items, kept: kept)
        sources = items.map(\.id)
        places.reserveCapacity(items.count)
        for index in rows.indices { indexRow(index) }
        for index in items.indices where FeedRow.Run(items[index]) == .steps {
            if index == 0 || FeedRow.Run(items[index - 1]) != .steps { heads.append(Head(row: places[items[index].id] ?? 0)) }
            if kept.contains(items[index].id) { heads[heads.count - 1].kept += 1 }
        }
    }

    /// A line that somebody opens or closes. What is being read does not fold away under it. One that is folded already stays so.
    mutating func keep(_ step: String) {
        if let row = places[step], rows[row].isWork { return }
        guard kept.insert(step).inserted, let row = places[step], let head = heads.lastIndex(where: { $0.row <= row }) else { return }
        heads[head].kept += 1
    }

    func place(of item: String?) -> Int? { item.flatMap { places[$0] } }
    /// Never one that still waits for the end of this turn.
    var lastAsk: Int? { asks.last { !rows[$0].waits } }

    /// What has changed since the turn has begun.
    var openTurn: TurnEnd? { turn(before: rows.count) }

    /// The row that a turn ends with, when another one begins at `index`: the last one that is no message by the user.
    private func end(before index: Int) -> String? {
        for row in rows[..<index].reversed() {
            if row.beginsTurn { return nil }
            if !row.isAsk { return row.id }
        }
        return nil
    }

    private func turn(before end: Int) -> TurnEnd? {
        let first = asks.last { $0 < end && rows[$0].beginsTurn }
        var paths = Set<String>()
        for row in changes.reversed() where row < end {
            guard row > first ?? -1 else { break }
            for item in rows[row].items where TurnChanges.counts(item) { for file in item.files ?? [] { paths.insert(TurnChanges.path(file.path)) } }
        }
        return paths.isEmpty ? nil : TurnEnd(files: paths.count, isWhole: first != nil)
    }

    private mutating func indexRow(_ index: Int) {
        for item in rows[index].items { places[item.id] = index }
        noteRow(index)
    }

    private mutating func noteRow(_ index: Int) {
        let row = rows[index], last = ends.last ?? nil, start = row.items.first?.at
        if row.isAsk {
            if row.beginsTurn, let end = end(before: index), let turn = turn(before: index) { turns[end] = turn }
            asks.append(index)
            if let start, let last, start - last >= Self.pause { times[row.id] = start }
        }
        if row.hasChanges { changes.append(index) }
        ends.append(row.items.last?.at ?? start ?? last)
    }

    private mutating func takeRow() -> FeedRow {
        let row = rows.removeLast()
        ends.removeLast()
        if changes.last == rows.count { changes.removeLast() }
        return row
    }

    private mutating func put(_ new: [FeedRow]) {
        for row in new {
            rows.append(row)
            indexRow(rows.count - 1)
        }
    }

    /// Only the last item of this row is new or has moved.
    private mutating func putGrown(_ row: FeedRow) {
        let index = rows.count
        rows.append(row)
        if let last = row.items.last { places[last.id] = index }
        noteRow(index)
    }

    private mutating func markLast(_ last: Bool) {
        if let index = asks.last(where: { !rows[$0].waits }), case .user(let user, _) = rows[index] { rows[index] = .user(user, last: last) }
    }

    mutating func replaceTail(from first: Int, with items: [FeedItem], visit: () -> Void) {
        FeedRow.markWork(false, in: &rows)
        var isLost = false
        while sources.count > first {
            visit()
            let id = sources.removeLast()
            guard places.removeValue(forKey: id) != nil else { continue }
            dropItem(id)
            if kept.contains(id) { isLost = true }
        }
        // What has kept this run apart is gone. It may come in again at once.
        if isLost, first > 0, FeedRow.Run(items[first - 1]) == .steps { fold(before: items[first...], anyway: true) }
        for i in first..<items.count {
            visit()
            let item = items[i], kind = FeedRow.Run(item)
            sources.append(item.id)
            let joins = kind != .none && i > 0 && FeedRow.Run(items[i - 1]) == kind
            switch kind {
            case .steps:
                let isKept = kept.contains(item.id)
                if joins { joinStep(item, isKept) } else {
                    heads.append(Head(row: rows.count, kept: isKept ? 1 : 0))
                    put(FeedRow.lines([item]))
                }
                fold(before: items[(i + 1)...])
            case .dispatch, .reports: joinWorker(item, kind, twice: joins && i > 1 && FeedRow.Run(items[i - 2]) == kind, joins: joins)
            case .none:
                guard let row = FeedRow.build([item]).first else { continue }
                if row.isAsk, !row.waits { markLast(false) }
                put([row])
            }
        }
        FeedRow.markWork(true, in: &rows)
    }

    /// Takes the last item out of the last row. A row that is still held somewhere would be copied with all its steps.
    private mutating func dropItem(_ id: String) {
        if rows[rows.count - 1].isAsk {
            let row = takeRow()
            times[row.id] = nil
            asks.removeLast()
            if row.beginsTurn, let end = end(before: rows.count) { turns[end] = nil }
            markLast(true)
        } else if rows[rows.count - 1].isWork {
            guard case .work(var work) = takeRow() else { return }
            work.items.removeLast()
            if work.items.count < work.trip { put(FeedRow.lines(work.items)) } else { putGrown(.work(work)) }
        } else {
            let isStep = FeedRow.Run(rows[rows.count - 1]) == .steps
            var run = takeRow().items
            run.removeLast()
            if isStep, kept.contains(id) { heads[heads.count - 1].kept -= 1 }
            guard !run.isEmpty else {
                if isStep, heads.last?.row == rows.count { heads.removeLast() }
                return
            }
            regroup(run, FeedRow.Run(run[0]))
        }
    }

    private mutating func regroup(_ run: [FeedItem], _ kind: FeedRow.Run) {
        var new: [FeedRow] = []
        if kind == .steps { new = FeedRow.lines(ofOneKind: run) } else { FeedRow.finish(kind, run, into: &new) }
        // The first changes or reports can still be separate rows. A longer run keeps all its places.
        if new.count == 1, run.count > 3 { putGrown(new[0]) } else { put(new) }
    }

    /// Neighbours in one row, the first two reports still in two.
    private mutating func joinWorker(_ item: FeedItem, _ kind: FeedRow.Run, twice: Bool, joins: Bool) {
        var run = joins ? takeRow().items : []
        if run.count == 1, twice { run.insert(contentsOf: takeRow().items, at: 0) }
        run.append(item)
        regroup(run, kind)
    }

    private mutating func joinStep(_ item: FeedItem, _ isKept: Bool) {
        guard let head = heads.last?.row else { return }
        if isKept { heads[heads.count - 1].kept += 1 }
        if rows[rows.count - 1].isWork {
            guard case .work(var work) = takeRow() else { return }
            work.items.append(item)
            return isKept ? put(FeedRow.lines(work.items)) : putGrown(.work(work))
        }
        if (rows[rows.count - 1].hasChanges) == (item.kind == .edit) {
            var run = takeRow().items
            // Two different files stand in two rows.
            if item.kind == .edit, run.count == 1, rows.count > head, case .edit(let before) = rows[rows.count - 1] {
                _ = takeRow()
                run.insert(before, at: 0)
            }
            run.append(item)
            regroup(run, .steps)
        } else { put(FeedRow.lines([item])) }
    }

    /// Makes one row of the last run when it has too many lines, as `FeedRow.build` does. `next`: what comes behind it in the
    /// same go, because one of these can be kept. With a kept step nothing is looked at: the run stays as it is.
    /// `anyway`: it can have had too many lines before, and fewer now.
    private mutating func fold(before next: ArraySlice<FeedItem>, anyway: Bool = false) {
        guard let head = heads.last, head.kept == 0, !rows[rows.count - 1].isWork, anyway || rows.count - head.row > FeedRow.few else { return }
        for item in next where !kept.isEmpty {
            guard FeedRow.Run(item) == .steps else { break }
            if kept.contains(item.id) { return }
        }
        var all: [FeedItem] = []
        for row in rows[head.row...] { all += row.items }
        guard let trip = FeedRow.trip(all) else { return }
        while rows.count > head.row { _ = takeRow() }
        put([.work(.init(items: all, trip: trip))])
    }
}

/// Each screen keeps one deck. A missed update or a different record needs
/// a fresh one, otherwise only the changed tail is dealt again.
@MainActor final class FeedDealer {
    #if DEBUG
    var visits = 0
    #endif
    private weak var owner: Conversation?
    private var revision = -1
    private var deck = FeedDeck()
    private var plan: (item: FeedItem, prompt: Prompt, isSame: Bool)?
    private var turn: (revision: Int, end: TurnEnd?)?

    func keep(_ step: FeedItem.ID) { deck.keep(step) }

    /// Two long texts are not compared for every line that arrives.
    func isSamePlan(_ item: FeedItem, _ prompt: Prompt) -> Bool {
        if let plan, plan.item == item, plan.prompt == prompt { return plan.isSame }
        let isSame = FeedWords.isSamePlan(item.text ?? "", prompt.detail ?? "")
        plan = (item, prompt, isSame)
        return isSame
    }

    /// What the last turn has changed. Asked for by the line below it, once for each change of the items.
    func latest(_ chat: Conversation) -> TurnEnd? {
        let deck = deck(chat)
        if turn?.revision != revision { turn = (revision, deck.openTurn) }
        return turn?.end
    }

    func deck(_ chat: Conversation) -> FeedDeck {
        guard owner !== chat || revision != chat.revision else { return deck }
        if owner === chat, revision + 1 == chat.revision, let first = chat.changedFrom, chat.items.count - first <= 80 {
            deck.replaceTail(from: first, with: chat.items) {
                #if DEBUG
                visits += 1
                #endif
            }
        } else {
            #if DEBUG
            visits += chat.items.count
            #endif
            deck = FeedDeck(chat.items, kept: owner === chat ? deck.kept : [])
        }
        if owner !== chat { turn = nil }
        owner = chat
        revision = chat.revision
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
        /// Goes on with the line above it.
        var isMore = false
        /// A continuation has no view of its own once the line no longer wraps.
        var lineID: Int { id < 0 ? -id / 1_000 : id }
    }

    /// The same for lines that break: nothing is left out. In pieces, because one picture has a limit.
    var pieces: [Row] {
        let length = 600
        guard rows.contains(where: { $0.text.utf8.count > length }) else { return rows }
        return rows.flatMap { row -> [Row] in
            guard row.text.utf8.count > length, row.text.count > length else { return [row] }
            var pieces: [Row] = [], rest = Substring(row.text)
            while !rest.isEmpty {
                pieces.append(Row(id: pieces.isEmpty ? row.id : -(row.id * 1_000 + pieces.count), kind: row.kind, number: pieces.isEmpty ? row.number : nil,
                                  text: String(rest.prefix(length)), isMore: !pieces.isEmpty))
                rest = rest.dropFirst(length)
            }
            return pieces
        }
    }

    var rows: [Row] = []
    /// As the Mac sent it, for copying.
    var source: String
    var added = 0
    var deleted = 0
    /// Longest line in columns. Chinese characters count for more.
    var columns: Double = 0
    struct Part: Equatable, Sendable {
        var path: String
        /// First and last line that can be seen, in the file as it is now. When all of them are gone, as it was.
        var numbers: ClosedRange<Int>?
    }
    /// Files in it.
    var parts: [Part] = []
    /// The highest number that stands in front of a line.
    var highest = 0
    /// Whether what was asked for stands at the beginning and at the end of the page.
    private(set) var isFirst = true
    private(set) var isLast = true

    /// `start`: where a page of a longer diff begins. `line`: its first line has begun on the page before, with this character.
    /// `path`: only this file. When it is not in there nothing is, and never another file. `paths`: all files of this change.
    init(_ raw: String, from start: BodyPage.Start? = nil, goingOn line: Character? = nil, only path: String? = nil, among paths: [String] = []) {
        source = raw
        let text = (line.map { String($0) } ?? "") + raw, goesOn = line != nil
        var files = Diff.parse(text, from: start)
        if let path = path.map(TurnChanges.path) {
            let all = files, bytes = Array(text.utf8), paths = Set(paths.map(TurnChanges.path)).union([path])
            files = all.filter { Self.owner(of: TurnChanges.path($0.path), among: paths) == path }
            // Two files of which only the end is known: nobody can tell which one was meant.
            if Set(files.map(\.path)).count > 1 { files = files.filter { TurnChanges.path($0.path) == path } }
            (isFirst, isLast) = (!files.isEmpty && files.first?.id == all.first?.id, !files.isEmpty && files.last?.id == all.last?.id)
            source = all.indices.filter { place in files.contains { $0.id == all[place].id } }.map { place in
                let from = place == 0 ? line.map { String($0).utf8.count } ?? 0 : all[place].id
                return String(decoding: bytes[from..<(place + 1 < all.count ? all[place + 1].id : bytes.count)], as: UTF8.self)
            }.joined()
        }
        for file in files {
            let lines = file.hunks.flatMap(\.lines), new = lines.compactMap(\.newNumber), seen = new.isEmpty ? lines.compactMap(\.oldNumber) : new
            parts.append(Part(path: file.path, numbers: seen.isEmpty ? nil : (seen.min() ?? 0)...(seen.max() ?? 0)))
            added += file.additions
            deleted += file.deletions
            // A single file is already named by the row above.
            if files.count > 1 { append(.file, nil, file.path, id: file.id * 2 + 1) }
            for (index, hunk) in file.hunks.enumerated() {
                if index > 0 { append(.skip, nil, "", id: hunk.id * 2) }
                for line in hunk.lines {
                    let kind: Row.Kind = line.kind == .addition ? .added : line.kind == .deletion ? .deleted : .context, isRest = goesOn && line.id == 0
                    append(kind, isRest ? nil : line.newNumber ?? line.oldNumber, line.text, id: line.id * 2)
                    // Its number stands on the page before.
                    if isRest { rows[rows.count - 1].isMore = true }
                }
            }
        }
    }

    /// The file that a header means. It can name the whole path or only its end, and then the one with the least difference
    /// is meant: “b.txt” in a folder that also has “x/b.txt” is the first of them. nil: none of them, or nobody knows which.
    private static func owner(of header: String, among paths: Set<String>) -> String? {
        if paths.contains(header) { return header }
        let near = paths.filter { $0.hasSuffix("/" + header) || header.hasSuffix("/" + $0) }.map { (path: $0, by: abs($0.utf8.count - header.utf8.count)) }
        guard let least = near.map(\.by).min() else { return nil }
        let best = near.filter { $0.by == least }
        return best.count == 1 ? best[0].path : nil
    }

    private mutating func append(_ kind: Row.Kind, _ number: Int?, _ text: String, id: Int) {
        highest = max(highest, number ?? 0)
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

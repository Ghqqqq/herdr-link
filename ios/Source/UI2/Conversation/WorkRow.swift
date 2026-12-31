import SwiftUI

extension FeedWords {
    // MARK: Commands and changes that take turns

    /// “62 步，改了 4 个文件”. `isPart`: there are earlier ones that are not on the phone.
    static func work(_ steps: [FeedItem], isPart: Bool = false) -> String {
        var files = Set<String>()
        for step in steps where TurnChanges.counts(step) { for file in step.files ?? [] { files.insert(TurnChanges.path(file.path)) } }
        return (isPart ? "至少 " : "") + "\(steps.count) 步" + (files.isEmpty ? "" : "，改了 \(files.count) 个文件")
    }

    /// Failed steps that worked later, when they were done again just the same. A change
    /// is none of them: only its file is known here, and that can be another change of it.
    static func retried(_ steps: [FeedItem]) -> Set<String> {
        var good = Set<String>(), result = Set<String>()
        for step in steps.reversed() where step.state == .ok || step.state == .failed {
            guard let what = same(step) else { continue }
            if step.state == .ok { good.insert(what) } else if good.contains(what) { result.insert(step.id) }
        }
        return result
    }

    /// What a step was about. nil: it cannot be told from another one.
    private static func same(_ step: FeedItem) -> String? {
        guard step.kind != .edit, step.tool != .edit else { return nil }
        // A preview that fills its room may have been cut.
        guard let sub = step.sub, !sub.isEmpty, sub.unicodeScalars.count < 200, let tool = step.tool else { return nil }
        return tool.rawValue + " " + sub
    }
}

/// What an open group shows: what went wrong before the last steps, how many there
/// were before them, and the last ones. Pure, tested.
struct StepWindow: Equatable {
    /// Not worth a gap.
    static let least = 6
    static let last = 3, page = 60, mostFailures = 5

    var failures: [FeedItem] = []
    /// Steps before the shown ones, failures as well.
    var earlier = 0
    var shown: ArraySlice<FeedItem>

    init(_ items: [FeedItem], from start: String?) {
        let first = Self.index(start, in: items) ?? Self.first(items)
        earlier = first
        shown = items[first...]
        failures = Array(items[..<first].filter { $0.state == .failed }.suffix(Self.mostFailures))
    }

    private static func index(_ start: String?, in items: [FeedItem]) -> Int? { start.flatMap { id in items.lastIndex { $0.id == id } } }
    private static func first(_ items: [FeedItem]) -> Int { items.count > least ? items.count - last : 0 }

    /// Where a group begins when somebody opens it. It stays there while more steps come.
    static func start(_ items: [FeedItem]) -> String? { items.isEmpty ? nil : items[first(items)].id }

    static func start(_ items: [FeedItem], before start: String?) -> String? {
        items.isEmpty ? nil : items[max(0, (index(start, in: items) ?? first(items)) - page)].id
    }
}

// MARK: - On the screen

/// Commands and changes that take turns, in one quiet line: how many steps, how many
/// files, and whether something went wrong. While nothing was said after them the newest
/// steps stand below it, as they would without the line.
struct WorkRow: View {
    let id: String
    let work: FeedRow.Work
    let isPart: Bool
    let chat: Conversation
    let memory: FeedMemory

    var body: some View {
        let key = memory.activityKey(work.items), open = memory.isOpen(key)
        VStack(alignment: .leading, spacing: 0) {
            FoldLine(open: open) { memory.toggle(key, steps: work.items) } label: { line }
                .accessibilityIdentifier("work-\(id)")
            if open {
                StepList(group: key, items: work.items, chat: chat, memory: memory)
                    .padding(.top, 2).padding(.bottom, Space.s)
                    .transition(.opacity)
            } else if work.isLast {
                // By place, not by step: the lines stay and their words change.
                ForEach(Array(work.items.suffix(StepWindow.last).enumerated()), id: \.offset) { _, step in NewestStep(item: step) }
                    .transition(.identity)
            }
            let shots = Shot.all(work.items)
            if !shots.isEmpty { PictureStrip(shots: shots, chat: chat).padding(.top, Space.xs).padding(.bottom, Space.s) }
        }
    }

    private var line: some View {
        let failures = FeedWords.failures(work.items)
        return HStack(spacing: Space.s) {
            Image(systemName: "list.bullet").font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.quiet).frame(minWidth: 20).accessibilityHidden(true)
            // Neither may be cut. Very large text gets more lines for them.
            Text("\(Text(FeedWords.work(work.items, isPart: isPart)).foregroundStyle(Tone.dim))\(Text(failures.map { "，" + $0 } ?? "").foregroundStyle(Tone.quiet))")
                .role(.live).monospacedDigit().multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

/// The line of a step that has just come. It cannot be touched, because the next one takes its place.
private struct NewestStep: View {
    let item: FeedItem
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        HStack(spacing: Space.s) {
            ToolIcon(tool: item.kind == .edit ? .edit : item.tool ?? .other, isPicture: isPicture(item))
            if item.kind == .edit { ChangeLine(change: FeedWords.change([item]), isOneLine: true) } else {
                // “运行了 swift” three times says nothing. The command does, when nobody said what it is for.
                let command = item.tool == .run && FeedWords.purpose(item) == nil ? item.sub?.replacingOccurrences(of: "\n", with: " ") ?? "" : ""
                Text(PathWords.home(command.isEmpty ? FeedWords.summary([item]) : command)).role(command.isEmpty ? .live : .path).foregroundStyle(Tone.dim).lineLimit(1)
                if let failure = FeedWords.failures([item]) { Text(failure).role(.live).foregroundStyle(Tone.quiet).fixedSize() }
            }
            Spacer(minLength: 0)
        }
        .frame(minHeight: Size.touch).padding(.vertical, type.isAccessibilitySize ? Space.s : 0)
        .accessibilityElement(children: .combine)
    }
}

/// The steps of an open group: what went wrong, a key for the earlier ones, then the last ones.
struct StepList: View {
    let group: String
    let items: [FeedItem]
    let chat: Conversation
    let memory: FeedMemory

    var body: some View {
        let window = StepWindow(items, from: memory.start(of: group)), retried = FeedWords.retried(items)
        VStack(alignment: .leading, spacing: 2) {
            ForEach(window.failures) { step($0, retried) }
            if window.earlier > 0 {
                Button { memory.showEarlier(group, steps: items) } label: {
                    HStack(spacing: Space.s) {
                        Image(systemName: "ellipsis").font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.quiet).frame(minWidth: 20).accessibilityHidden(true)
                        Text("更早的 \(window.earlier) 步").role(.liveStrong).foregroundStyle(Tone.ink)
                        Spacer(minLength: 0)
                    }
                    .frame(minHeight: Size.touch)
                }
                .buttonStyle(.fade).accessibilityHint("按顺序显示").accessibilityIdentifier("earlierSteps")
            }
            ForEach(window.shown) { step($0, retried) }
        }
    }

    @ViewBuilder private func step(_ item: FeedItem, _ retried: Set<String>) -> some View {
        if item.kind == .edit { EditStep(item: item, chat: chat, memory: memory, hasIcon: true) }
        else { ToolStep(item: item, chat: chat, memory: memory, alone: false, retried: retried.contains(item.id)) }
    }
}

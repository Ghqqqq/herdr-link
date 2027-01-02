import SwiftUI

/// Draws one row of the feed. Messages are in `MessageRows`, tools and changes
/// in `ToolRows`, workers in `Crew`. Equatable, so a message that arrives does
/// not touch the rows above it.
struct FeedRowView: View, Equatable {
    let row: FeedRow
    /// Time above the row, after a pause.
    var time: Int64?
    let page: MarkdownPages.Page?
    /// The turn has ended with this row, and so many files are other than before.
    var changed: String?
    /// What came before it is still on the Mac.
    var isPart = false
    let chat: Conversation
    let memory: FeedMemory

    nonisolated static func == (a: Self, b: Self) -> Bool { a.row == b.row && a.time == b.time && (a.page == nil) == (b.page == nil) && a.changed == b.changed && a.isPart == b.isPart }

    var body: some View {
        VStack(spacing: 0) {
            if let time {
                Text(FeedWords.time(time)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet)
                    .frame(maxWidth: .infinity).padding(.bottom, Space.l)
            }
            // Take space only at the outside of a group, never between its buttons.
            content.padding(.vertical, row.isLine ? -5 : 0)
            // Just where the line stood while this was the last turn, so a new message moves nothing.
            if let changed { FeedFooter(at: row.items.last?.at, changed: changed, showChanges: { memory.changes = row.items.last?.id }).padding(.top, Space.m).transition(.identity) }
        }
    }

    @ViewBuilder private var content: some View {
        switch row {
        case .user(let item, let last): UserRow(item: item, last: last, chat: chat, memory: memory)
        case .assistant(let item):
            if let page { AssistantRow(item: item, page: page, chat: chat, memory: memory) }
            else { reserved }
        case .activity(let items): ActivityRow(id: row.id, items: items, chat: chat, memory: memory)
        case .edit(let item): EditRow(items: [item], chat: chat, memory: memory)
        case .edits(let items): EditRow(items: items, chat: chat, memory: memory)
        case .work(let work): WorkRow(id: row.id, work: work, isPart: isPart, chat: chat, memory: memory)
        case .question(let item): QuestionRow(item: item)
        case .plan(let item):
            if let steps = item.steps { PlanListRow(id: row.id, steps: steps, memory: memory) }
            else if let page { PlanRow(item: item, page: page, memory: memory) }
            else { reserved }
        case .notice(let item): NoticeRow(item: item, chat: chat, memory: memory)
        case .dispatch(let items): DispatchRow(items: items, memory: memory)
        case .worker(let item): WorkerEventRow(item: item, memory: memory)
        case .reports(let items): ReportsRow(items: items, memory: memory)
        }
    }

    /// A replacement has no links or pictures from the old version.
    private var reserved: some View {
        Color.clear.frame(height: memory.keeper.height(of: row.id)).accessibilityHidden(true)
    }

    /// Space above a row. A message by the user begins a new part. Lines about
    /// work stand close together, words stand apart.
    static func gap(_ row: FeedRow, after previous: FeedRow?) -> CGFloat {
        guard let previous else { return 0 }
        switch (previous.isLine, row.isLine) {
        case (true, true): return 10
        case (false, true), (true, false): if case .user = row { return 28 } else { return 9 }
        case (false, false): if case .user = row { return 30 } else { return 16 }
        }
    }
}

private extension FeedRow {
    /// One quiet line that can be opened. It brings its own space for the finger.
    var isLine: Bool {
        switch self {
        case .activity, .edit, .edits, .work, .dispatch, .worker, .reports: return true
        case .plan(let item): return item.steps != nil
        case .user, .assistant, .question, .notice: return false
        }
    }
}

/// The line that opens tools, changes and workers. 44 points to touch, and the
/// line itself never moves when it opens.
struct FoldLine<Label: View>: View {
    var open: Bool?
    let action: () -> Void
    @ViewBuilder var label: Label
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        Button(action: action) {
            HStack(spacing: Space.s) {
                label
                Spacer(minLength: 0)
                Chevron(open: open == true)
            }
            .frame(minHeight: Size.touch)
        }
        .buttonStyle(.fade)
        .padding(.vertical, type.isAccessibilitySize ? Space.s : 0)
        .accessibilityValue(open.map { $0 ? "已展开" : "已收起" } ?? "")
    }
}

struct Chevron: View {
    var open = false
    var body: some View {
        Image(systemName: "chevron.right").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet)
            .rotationEffect(.degrees(open ? 90 : 0)).accessibilityHidden(true)
    }
}

// MARK: - Questions, plans, notices

private struct QuestionRow: View {
    let item: FeedItem
    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            ForEach(Array((item.questions ?? []).enumerated()), id: \.offset) { _, question in
                VStack(alignment: .leading, spacing: 3) {
                    Text(question.title).role(.live).foregroundStyle(Tone.dim)
                    if let answer = question.answer { Text(answer).role(.name).foregroundStyle(Tone.ink) }
                    else { Text(question.options.joined(separator: "、")).role(.live).foregroundStyle(Tone.quiet) }
                }
                .fixedSize(horizontal: false, vertical: true)
                .padding(.leading, 14)
                .overlay(alignment: .leading) { Capsule().fill(Tone.raised).frame(width: 3) }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("问：\(question.title)。\(question.answer.map { "你选了：\($0)" } ?? "没有回答")")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A plan, in the feed and in a request. Name, then the text. The two differ
/// only in what they stand on.
struct PlanText: View {
    let text: String
    let page: MarkdownPages.Page
    var ground: Color = Tone.surface
    /// Opens what is too long for this place.
    var read: ((Reading) -> Void)?
    var body: some View {
        let plan = FeedWords.plan(text)
        VStack(alignment: .leading, spacing: 10) {
            Text(plan.title).role(.section).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
            MarkdownView(text: plan.body, prepared: page, ground: ground, isPart: true, read: read)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct PlanRow: View {
    let item: FeedItem
    let page: MarkdownPages.Page
    let memory: FeedMemory
    @State private var height: CGFloat = 0
    /// Height of a folded plan. A plan that is only a little longer stays open.
    @ScaledMetric(relativeTo: .body) private var fold: CGFloat = 300

    var body: some View {
        let isLong = height > fold * 1.25, open = memory.isOpen(item.id)
        VStack(spacing: 0) {
            PlanText(text: item.text ?? "", page: page) { memory.reading = $0 }
                .padding(.horizontal, Space.l).padding(.top, 14).padding(.bottom, Space.l)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
                .frame(maxHeight: isLong && !open ? fold : nil, alignment: .top)
                .clipped()
                .overlay(alignment: .bottom) {
                    if isLong, !open { EdgeFade(edge: .bottom, color: Tone.surface, length: 56).frame(height: 56) }
                }
            if isLong {
                Button { memory.toggle(item.id) } label: { Text(open ? "收起" : "看完整计划").role(.liveStrong).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch) }
                    .buttonStyle(.fade)
                    .accessibilityIdentifier("planFold")
            }
        }
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.option))
        .contextMenu { MessageMenu(text: item.text ?? "", chat: nil, memory: memory) }
    }
}

private struct NoticeRow: View {
    let item: FeedItem
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app

    var body: some View {
        switch item.notice {
        case .error, nil:
            let mac = item.reason == .limit ? chat.usageMac : nil
            HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                Label(FeedWords.failure(item), systemImage: "exclamationmark.triangle").foregroundStyle(Tone.bad)
                Spacer(minLength: 0)
                Button {
                    if let mac { memory.usage = mac } else { app.router.openTerminal() }
                } label: {
                    Text(mac == nil ? "打开终端" : "查看额度").fontWeight(.semibold).foregroundStyle(Tone.ink).frame(minHeight: Size.touch)
                }
                .buttonStyle(.fade).padding(.vertical, -4).layoutPriority(1)
            }
            .role(.live).fixedSize(horizontal: false, vertical: true)
        case .interrupted: quiet("已停止")
        case .compacted: quiet("更早的内容已经整理成摘要")
        }
    }

    /// A line across the page, because the conversation goes on differently here.
    private func quiet(_ text: String) -> some View {
        HStack(spacing: Space.m) {
            rule
            Text(text).role(.note).foregroundStyle(Tone.quiet).multilineTextAlignment(.center).layoutPriority(1)
            rule
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .combine)
    }

    private var rule: some View { Rectangle().fill(Tone.line).frame(height: 0.5).frame(minWidth: 16, maxWidth: .infinity) }
}

// MARK: - The end of the feed

/// The last line while the assistant is working. It keeps its height, so the
/// words can change without moving anything.
struct LiveRow: View {
    let lines: [String]
    let activity: String?
    let since: Int64
    let frozen: Date?
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.feedKeeper) private var keeper
    @State private var open = false

    var body: some View {
        let preview = FeedWords.live(lines, activity: activity)
        let text = open ? preview.joined(separator: "\n") : preview.last ?? ""
        Button {
            keeper?.willMoveRows()
            open.toggle()
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                MarkView(mark: .working, frozen: frozen != nil).alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
                Text(verbatim: PathWords.home(text)).role(.live).foregroundStyle(Tone.dim)
                    .lineLimit(open ? 3 : 1, reservesSpace: true).truncationMode(open ? .head : .tail).multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .contentTransition(reduced ? .identity : .opacity).animation(.easeOut(duration: 0.18), value: text)
                Spacer(minLength: Space.s)
                ElapsedText(start: since, frozen: frozen).role(.note).monospacedDigit().foregroundStyle(Tone.quiet)
                Chevron(open: open)
            }
            .frame(minHeight: Size.touch)
        }
        .buttonStyle(.fade).padding(.vertical, open ? 0 : -7)
        .contextMenu { Button("复制进度", systemImage: "doc.on.doc") { UIPasteboard.general.string = preview.joined(separator: "\n") } }
        .accessibilityValue(open ? "已展开" : "已收起")
        .accessibilityIdentifier("liveRow")
    }
}

/// Stands below the last answer: when it came, what it changed, and the way to its beginning.
struct FeedFooter: View {
    let at: Int64?
    /// “改了 4 个文件”
    var changed: String?
    var showChanges: () -> Void = {}
    /// nil: the beginning can be seen already.
    var toStart: (() -> Void)?
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        // Never by what fits: a line that breaks when “从头看” comes would move the page, see below.
        if type.isAccessibilitySize, changed != nil {
            VStack(alignment: .leading, spacing: Space.m) { key; line }.role(.note).padding(.vertical, -6)
        } else { line.role(.note).frame(minHeight: 32).padding(.vertical, -6) }
    }

    @ViewBuilder private var key: some View {
        if let changed {
            Button(action: showChanges) {
                HStack(spacing: 5) {
                    Text(changed).monospacedDigit().lineLimit(1)
                    Chevron()
                }
                .fontWeight(.medium).foregroundStyle(Tone.dim).padding(.trailing, Space.s).frame(minHeight: Size.touch)
            }
            .buttonStyle(.fade).padding(.vertical, -6).accessibilityHint("列出文件").accessibilityIdentifier("turnChanges")
        }
    }

    private var line: some View {
        HStack(spacing: Space.m) {
            if let at { Text(FeedWords.time(at)).monospacedDigit().foregroundStyle(Tone.quiet).lineLimit(1) }
            if !type.isAccessibilitySize { key }
            Spacer(minLength: 0)
            if let toStart {
                Button(action: toStart) {
                    HStack(spacing: 5) {
                        Text("从头看")
                        Image(systemName: "arrow.up").font(.system(.caption2, weight: .bold)).accessibilityHidden(true)
                    }
                    .fontWeight(.medium).foregroundStyle(Tone.dim).frame(minWidth: 60, minHeight: Size.touch, alignment: .trailing)
                }
                // The line is as high as without it. Otherwise the page moves when it comes, and
                // that can take it away again, without end: unfolding a Duo hung the app.
                .buttonStyle(.fade).padding(.vertical, -6).accessibilityLabel("从头看这次回复").accessibilityIdentifier("toStart")
            }
        }
    }
}

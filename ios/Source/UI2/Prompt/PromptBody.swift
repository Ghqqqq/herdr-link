import SwiftUI

/// How much of a request is on the card.
enum Fold: Equatable {
    /// Not measured yet. Nothing can be answered then.
    case unknown
    case whole
    /// Lines that are not shown.
    case cut(Int)
}

/// What is known about the text of one request. Another request starts again.
struct TextMeasure: Equatable {
    var prompt: Prompt.ID?
    /// Lines of a change that are laid out. A long one grows below, picture by picture.
    var rows = 24
    var cut: FoldCut?
    var isMeasured = false

    static func lines(_ prompt: Prompt) -> Int { prompt.diff.map { $0.isEmpty ? 0 : DiffRows.parsed($0).rows.count } ?? 0 }

    func fold(isWhole: Bool, of prompt: Prompt) -> Fold {
        if isWhole { return Self.lines(prompt) > rows ? .unknown : .whole }
        guard isMeasured else { return .unknown }
        return cut.map { .cut($0.hidden) } ?? .whole
    }
}

/// Where a long text is cut: between two lines, and only when that hides enough
/// to be worth a tap. Pure, tested.
struct FoldCut: Equatable {
    var height: CGFloat
    var hidden: Int

    /// - `lines`: every line of text, in any order. Neighbours in one row count once.
    /// - `limit`: the height that a card may take.
    /// - `more`: lines of a change that were not laid out yet, `laid`: those that were.
    ///   They will break about as often.
    init?(lines: [CGRect], full: CGFloat, limit: CGFloat, more: Int = 0, laid: Int = 0, spare: Int = 5) {
        guard full > limit || more > 0 else { return nil }
        var rows: [ClosedRange<CGFloat>] = []
        for line in lines.sorted(by: { ($0.midY, $0.minX) < ($1.midY, $1.minX) }) where line.height > 0 {
            if let last = rows.last, min(last.upperBound, line.maxY) - max(last.lowerBound, line.minY) > min(last.upperBound - last.lowerBound, line.height) / 2 {
                rows[rows.count - 1] = min(last.lowerBound, line.minY)...max(last.upperBound, line.maxY)
            } else { rows.append(line.minY...line.maxY) }
        }
        guard !rows.isEmpty else { return nil }
        let shown = max(1, rows.prefix { $0.upperBound <= limit }.count)
        let rest = rows.count - shown + (laid > 0 ? more * max(laid, rows.count) / laid : more)
        guard rest > spare, shown < rows.count || more > 0 else { return nil }
        // The next line begins right below. The cut goes into the gap.
        let next = shown < rows.count ? rows[shown].lowerBound : full
        height = min(full, max(rows[shown - 1].upperBound, min(next, rows[shown - 1].upperBound + 6))).rounded(.up)
        hidden = rest
    }
}

/// What is being asked: title, command, plan, changes.
struct PromptBody: View {
    #if DEBUG
    static var meteredLines = 0
    #endif
    let prompt: Prompt
    let ask: Ask
    let before: [Trail.Step]
    /// The inbox shows the beginning of a long text, the session all of it.
    let isWhole: Bool
    /// There is nothing that could be longer than a card.
    private var isShort: Bool {
        ask.shape == .file && before.isEmpty && ask.replies.isEmpty && ask.code.isEmpty && (prompt.diff ?? "").isEmpty
    }
    @Binding var measure: TextMeasure
    @Environment(Pane.self) private var pane
    /// The plan as the assistant wrote it, when the conversation has it.
    @Environment(\.writtenPlan) private var writtenPlan
    @ScaledMetric(relativeTo: .callout) private var line: CGFloat = 23
    private var rows: Int { measure.rows }
    private var cut: FoldCut? { measure.cut }
    private var isMeasured: Bool { measure.isMeasured }

    var body: some View {
        let diff = prompt.diff.flatMap { $0.isEmpty ? nil : DiffRows.parsed($0) }
        let count = diff?.rows.count ?? 0
        let more = max(0, count - rows)
        let limit = min(8 * line, max(120, pane.size.height * 0.36))
        VStack(alignment: .leading, spacing: 5) {
            if ask.shape == .file {
                title
                remarks
            }
            FoldLayout(height: isWhole ? nil : isMeasured ? cut?.height : limit) {
                long(diff)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .modifier(LineMeter(prompt: prompt.id, line: line, isWhole: isWhole) { lines, full in
                        #if DEBUG
                        Self.meteredLines += lines.count
                        #endif
                        // Nothing is known before there is a line.
                        guard isShort || lines.contains(where: { $0.height > 0 }) else { return }
                        let next = FoldCut(lines: lines, full: full, limit: limit, more: more, laid: min(rows, count))
                        guard cut != next || !isMeasured else { return }
                        var value = measure
                        value.cut = next
                        value.isMeasured = true
                        measure = value
                    })
            }
            .clipped()
            .mask {
                VStack(spacing: 0) {
                    Rectangle()
                    LinearGradient(colors: [.black, .black.opacity(isCut ? 0.25 : 1)], startPoint: .top, endPoint: .bottom).frame(height: line)
                }
            }
            if ask.shape != .file { remarks }
            if let warning = ask.warning {
                Label { Text(warning).fixedSize(horizontal: false, vertical: true) } icon: { Image(systemName: "exclamationmark.triangle") }
                    .role(.live).foregroundStyle(Tone.bad).padding(.top, Space.xs)
                    .accessibilityElement(children: .ignore).accessibilityLabel("警告：\(warning)")
            }
        }
        .padding(.top, Space.m)
        .contentShape(Rectangle())
        .contextMenu {
            if let text = copy { Button("复制", systemImage: "doc.on.doc") { UIPasteboard.general.string = text; Haptic.tick.play() } }
        }
        .task(id: isWhole ? prompt.id : nil) {
            // Everything that is asked has to be there before it can be answered.
            while isWhole, rows < count, !Task.isCancelled {
                var value = measure
                value.rows += 24
                measure = value
                try? await Task.sleep(for: .milliseconds(16))
            }
        }
    }

    private var isCut: Bool { !isWhole && cut != nil }

    private var copy: String? {
        switch ask.shape {
        case .command, .file: return ask.body.isEmpty ? prompt.detail : ask.body
        case .words: return prompt.detail
        }
    }

    /// The part that can be longer than a card.
    private func long(_ diff: DiffRows?) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            if !before.isEmpty { AnswersBefore(steps: before, kept: prompt.batch != nil) }
            if ask.shape != .file { title }
            if !ask.replies.isEmpty { Replies(replies: ask.replies) }
            ForEach(Array(ask.code.enumerated()), id: \.offset) { _, line in
                Text(line).role(.diff).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
            }
            if prompt.kind == .plan, let source = writtenPlan ?? ask.source {
                Group {
                    if PlanPage.isExact(source) { MarkdownView(text: source, ground: Tone.lit) }
                    else { WholeCode(source: source) }
                }
                .environment(\.showsAllCode, true)
                .padding(.top, Space.xs)
            }
            if let diff { PromptDiff(diff: diff, file: ask.file, limit: rows, preview: ask.preview).padding(.top, Space.xs) }
        }
    }

    /// What the agent says about it, and what the phone does not know.
    @ViewBuilder private var remarks: some View {
        let missing = ask.lacksChanges ? "手机上看不到具体改了什么。" : prompt.kind == .plan && ask.isIncomplete && isWhole && writtenPlan == nil ? "计划没有传到手机上。" : nil
        ForEach(Array((ask.notes + [ask.draft.map { "Mac 上已经写了：\($0)" }, missing].compactMap { $0 }).enumerated()), id: \.offset) { _, note in
            Text(LinkWords.text(note)).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
        }
        if let action = prompt.batchAction, prompt.multi != true || prompt.freeText {
            let end = prompt.options.contains { $0.endsBatch == true } ? "，拒绝或取消会结束请求" : ""
            Text((action == .next ? "暂存回答，进入下一题" : "答完这题，全部提交") + end)
                .role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder private var title: some View {
        switch ask.shape {
        case .command:
            VStack(alignment: .leading, spacing: 5) {
                Text(ask.lead).role(.said).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                if !ask.body.isEmpty {
                    Text(Words.command(ask.body)).role(.command).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel(ask.body)
                }
            }
            .accessibilityElement(children: .combine)
        case .file:
            (Text(ask.lead + " ") + Text(ask.body).font(TextRole.command.font)).role(.said).foregroundStyle(Tone.ink)
                .fixedSize(horizontal: false, vertical: true)
        case .words:
            // A plan with a question of its own does not need ours.
            let asks = ask.lead.isEmpty || ask.body.last == "?" || ask.body.last == "？"
            let text = asks ? (ask.body.isEmpty ? ask.lead : ask.body) : ask.lead
            HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                Text(LinkWords.text(text)).role(.said).fontWeight(.medium).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                if let step = ask.step {
                    Text(step).role(.note).monospacedDigit().foregroundStyle(Tone.dim)
                        .accessibilityLabel("第 \(step.replacingOccurrences(of: "/", with: " 题，共 ")) 题")
                }
            }
            .accessibilityElement(children: .combine)
            if !asks, !ask.body.isEmpty {
                Text(LinkWords.text(ask.body)).role(.path).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

extension Trail.Step {
    func spoken(kept: Bool) -> String { "第 \(id) 题，\(question) \(kept ? "已暂存的回答" : "已回答")：\(answer)" }
}

/// The answers to the earlier questions of the same row.
private struct AnswersBefore: View {
    let steps: [Trail.Step]
    let kept: Bool
    @Environment(\.dynamicTypeSize) private var type
    var body: some View {
        let large = type.isAccessibilitySize
        let layout = large ? AnyLayout(VStackLayout(alignment: .leading, spacing: 2)) : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: Space.s))
        VStack(alignment: .leading, spacing: 2) {
            if kept { Text("已暂存，尚未提交").role(.note).foregroundStyle(Tone.dim) }
            ForEach(steps) { step in
                layout {
                    Text(step.question).foregroundStyle(Tone.dim).lineLimit(large ? nil : 1).fixedSize(horizontal: false, vertical: true)
                    Text(step.answer).fontWeight(.semibold).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                }
                .role(.note)
                .accessibilityElement(children: .ignore).accessibilityLabel(step.spoken(kept: kept))
            }
        }
        .padding(.bottom, Space.s)
        .accessibilityIdentifier("answersBefore")
    }
}

/// All answers once more, before they are handed in.
private struct Replies: View {
    let replies: [Ask.Reply]
    var body: some View {
        VStack(alignment: .leading, spacing: Space.s) {
            ForEach(Array(replies.enumerated()), id: \.offset) { _, reply in
                VStack(alignment: .leading, spacing: 0) {
                    if !reply.question.isEmpty { Text(reply.question).role(.note).foregroundStyle(Tone.dim) }
                    Text(reply.answer).role(.name).foregroundStyle(Tone.ink)
                }
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
            }
        }
        .padding(.top, Space.xs)
    }
}

/// Changes on a card. Long lines break, because nobody approves what stands
/// beyond the edge.
struct PromptDiff: View {
    let diff: DiffRows
    let file: String?
    let limit: Int
    let preview: Ask.Preview?
    @ScaledMetric(relativeTo: .footnote) private var gutter: CGFloat = 30

    private var contents: String? {
        if preview == .overwrite { return "覆盖后的内容，共 \(diff.added) 行" }
        if preview == .append { return "追加 \(diff.added) 行" }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                if let file { Text(file).role(.path).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true) }
                if let contents { Text(contents).role(.liveStrong).foregroundStyle(Tone.ink) }
                else {
                    if diff.added > 0 || diff.deleted == 0 { Text("+\(diff.added)").role(.liveStrong).foregroundStyle(Tone.add) }
                    if diff.deleted > 0 { Text("−\(diff.deleted)").role(.liveStrong).foregroundStyle(Tone.bad) }
                }
            }
            .monospacedDigit()
            .accessibilityElement(children: .ignore)
            .accessibilityLabel((file.map { $0 + "，" } ?? "") + (contents ?? "新增 \(diff.added) 行，删除 \(diff.deleted) 行"))
            VStack(alignment: .leading, spacing: 0) {
                ForEach(diff.rows.prefix(limit)) { PromptDiffLine(row: $0, gutter: gutter, preview: preview).equatable() }
            }
            // Once for all lines, because there can be hundreds.
            .role(.diff).monospacedDigit()
            .padding(.vertical, 6)
            .background(Tone.surface)
            .clipShape(RoundedRectangle.soft(Radius.code))
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("promptDiff")
    }
}

private struct PromptDiffLine: View, Equatable {
    let row: DiffRows.Row
    let gutter: CGFloat
    let preview: Ask.Preview?

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            if row.kind != .file, preview != .overwrite {
                if preview == nil {
                    Text(row.kind == .skip ? "" : row.number.map(String.init) ?? "").foregroundStyle(Tone.dim).frame(minWidth: gutter, alignment: .trailing)
                }
                Text(row.kind == .added ? "+" : row.kind == .deleted ? "−" : row.kind == .skip ? "…" : " ").fontWeight(.semibold)
                    .foregroundStyle(row.kind == .added ? Tone.add : row.kind == .deleted ? Tone.bad : Tone.dim)
                    .frame(width: gutter * 0.7)
            }
            Text(row.text.isEmpty ? " " : row.text).foregroundStyle(Tone.ink)
                .fontWeight(row.kind == .file ? .semibold : nil)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.leading, row.kind == .file || preview == .overwrite ? Space.m : 0).padding(.trailing, Space.s)
        }
        .padding(.vertical, row.kind == .file ? Space.xs : 1)
        .background(preview == .overwrite ? .clear : row.kind == .added ? Tone.addBack : row.kind == .deleted ? Tone.deleteBack : .clear)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel((preview == .overwrite ? "" : row.kind == .added ? "新增：" : row.kind == .deleted ? "删除：" : "") + row.text)
    }
}

/// Gives its content all the height it wants and shows the upper part of it.
private struct FoldLayout: Layout {
    /// `nil`: everything.
    var height: CGFloat?

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let size = subviews.first?.sizeThatFits(.init(width: proposal.width, height: nil)) ?? .zero
        return CGSize(width: proposal.width ?? size.width, height: height.map { min($0, size.height) } ?? size.height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: .init(width: bounds.width, height: nil))
    }
}

/// Reports where every line of text inside really is.
private struct LineMeter: ViewModifier {
    /// The same words can be asked again. They have to be measured again then.
    let prompt: Prompt.ID
    let line: CGFloat
    let isWhole: Bool
    let report: ([CGRect], CGFloat) -> Void

    private struct Reading: Equatable { var prompt: Prompt.ID; var lines: [CGRect]; var height: CGFloat }

    func body(content: Content) -> some View {
        if isWhole { content }
        else if #available(iOS 18.0, *) {
            content.overlayPreferenceValue(Text.LayoutKey.self) { layouts in
                GeometryReader { proxy in
                    let reading = Reading(prompt: prompt, lines: layouts.flatMap { item in
                        let origin = proxy[item.origin]
                        // Whole points. The last digits change with every layout and would never come to rest.
                        return item.layout.map { $0.typographicBounds.rect.offsetBy(dx: origin.x, dy: origin.y).integral }
                    }, height: proxy.size.height.rounded(.up))
                    Color.clear.onChange(of: reading, initial: true) { _, value in report(value.lines, value.height) }
                }
                .allowsHitTesting(false).accessibilityHidden(true)
            }
        } else {
            // Before iOS 18 a text does not tell its lines. They are counted from the height.
            content.overlay {
                GeometryReader { proxy in
                    Color.clear.onChange(of: Reading(prompt: prompt, lines: [], height: proxy.size.height), initial: true) { _, value in estimate(value.height) }
                }
                .allowsHitTesting(false).accessibilityHidden(true)
            }
        }
    }

    private func estimate(_ height: CGFloat) {
        let count = max(1, Int((height / line).rounded()))
        report((0..<count).map { CGRect(x: 0, y: CGFloat($0) * line, width: 1, height: line) }, height)
    }
}

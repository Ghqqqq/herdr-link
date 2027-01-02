import SwiftUI

extension FeedItem.Step {
    var isOpen: Bool { state == .pending || state == .running }
}

extension FeedWords {
    static func count(_ steps: [FeedItem.Step]) -> String { "\(steps.count { !$0.isOpen })/\(steps.count)" }

    /// “任务清单，做完 2/5”
    static func list(_ steps: [FeedItem.Step]) -> String {
        if !steps.contains(where: \.isOpen) {
            let failed = steps.count { $0.state == .failed }
            return "任务清单，\(steps.count) 步" + (failed == 0 ? "都做完了" : "，\(failed) 步没做成")
        }
        return "任务清单，做完 \(count(steps))"
    }
}

/// What a long list shows while the work goes on: how much is done, where it is, and what
/// comes next. Pure, tested.
struct PlanWindow: Equatable {
    static let ahead = 3

    /// Folded into one line, because nothing is left to do about them.
    var done = 0
    /// By their place in the list.
    var shown: [Int] = []
    var later = 0

    init(_ steps: [FeedItem.Step]) {
        let now = steps.firstIndex { $0.state == .running } ?? steps.firstIndex { $0.state == .pending } ?? steps.count
        let quiet = steps.indices.prefix(now).filter { steps[$0].state != .failed }
        // One line for one step would say less than the step.
        if quiet.count > 1 { done = quiet.count }
        var end = min(steps.count, now + 1 + Self.ahead)
        if steps.count - end == 1 { end += 1 }
        shown = steps.indices.prefix(now).filter { done == 0 || steps[$0].state == .failed } + Array(now..<max(now, end))
        later = steps.count - max(now, end)
    }
}

/// The list that is being worked on. It stands where the work stands, above the live line.
struct LivePlan: View {
    let steps: [FeedItem.Step]
    let memory: FeedMemory
    let frozen: Bool
    @Environment(Pane.self) private var pane

    var body: some View {
        // Over the terminal there is little room, and the terminal has the whole list.
        let isLow = pane.drawer > 0
        let key = isLow ? "plan-over-terminal" : "plan-folded", open = memory.isOpen(key) == isLow
        let window = PlanWindow(steps), now = steps.first { $0.state == .running } ?? steps.first(where: \.isOpen)
        Button { memory.toggle(key) } label: {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    if open { Text("任务清单").role(.note).foregroundStyle(Tone.quiet) } else if let now { PlanStep(step: now, frozen: frozen, isOneLine: true) }
                    Spacer(minLength: Space.s)
                    Text(FeedWords.count(steps)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet).accessibilityLabel("做完 \(FeedWords.count(steps))")
                    Chevron(open: open)
                }
                if open {
                    if window.done > 0 { PlanLine(symbol: "checkmark", words: Text("做完 \(window.done) 步").foregroundStyle(Tone.quiet)) }
                    ForEach(window.shown, id: \.self) { PlanStep(step: steps[$0], frozen: frozen) }
                    if window.later > 0 { PlanLine(symbol: "ellipsis", words: Text("后面还有 \(window.later) 步").foregroundStyle(Tone.quiet)) }
                }
            }
            .padding(.horizontal, Space.l).padding(.vertical, 12)
            .frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
            .background(Tone.surface, in: RoundedRectangle.soft(Radius.option))
            .contentShape(RoundedRectangle.soft(Radius.option))
        }
        .buttonStyle(.fade)
        .accessibilityElement(children: .combine)
        .accessibilityValue(open ? "已展开" : "已收起")
        .accessibilityIdentifier("livePlan")
    }
}

/// The same list in the conversation, where it began. One quiet line that can be opened.
struct PlanListRow: View {
    let id: String
    let steps: [FeedItem.Step]
    let memory: FeedMemory

    var body: some View {
        let open = memory.isOpen(id)
        VStack(alignment: .leading, spacing: 0) {
            FoldLine(open: open) { memory.toggle(id) } label: {
                PlanLine(symbol: "checklist", words: Text(FeedWords.list(steps)).foregroundStyle(Tone.dim))
            }
            .accessibilityIdentifier("plan-\(id)")
            if open {
                VStack(alignment: .leading, spacing: 10) {
                    // Nothing turns here. The list above the live line shows where it is.
                    ForEach(Array(steps.enumerated()), id: \.offset) { _, step in PlanStep(step: step, frozen: true) }
                }
                .padding(.leading, 28).padding(.top, Space.xs).padding(.bottom, Space.m)
                .transition(.opacity)
            }
        }
    }
}

private struct PlanStep: View {
    let step: FeedItem.Step
    let frozen: Bool
    var isOneLine = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            if step.state == .running {
                MarkView(mark: .working, frozen: frozen).alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
            } else { PlanSign(symbol: symbol, tone: step.state == .failed ? Tone.bad : Tone.quiet) }
            Text(verbatim: step.title).role(step.state == .running ? .liveStrong : .live).strikethrough(step.state == .skipped, color: Tone.quiet)
                .foregroundStyle(step.state == .running ? Tone.ink : step.state == .pending ? Tone.dim : Tone.quiet)
                .lineLimit(isOneLine ? 1 : 2).multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine).accessibilityValue(words)
    }

    private var symbol: String {
        switch step.state {
        case .pending, .running: return "circle"
        case .done: return "checkmark"
        case .skipped: return "minus"
        case .failed: return "xmark"
        }
    }

    private var words: String {
        switch step.state {
        case .pending: return "还没开始"
        case .running: return "正在做"
        case .done: return "做完了"
        case .skipped: return "跳过了"
        case .failed: return "没做成"
        }
    }
}

private struct PlanLine: View {
    let symbol: String
    let words: Text
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            PlanSign(symbol: symbol, tone: Tone.quiet)
            words.role(.live).monospacedDigit().multilineTextAlignment(.leading)
        }
        .accessibilityElement(children: .combine)
    }
}

private struct PlanSign: View {
    let symbol: String
    let tone: Color
    var body: some View { Image(systemName: symbol).font(.system(.footnote, weight: .semibold)).foregroundStyle(tone).frame(minWidth: 18).accessibilityHidden(true) }
}

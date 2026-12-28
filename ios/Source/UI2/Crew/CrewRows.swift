import SwiftUI

/// Workers in the feed: sent out, told more, handed back. Never raw arguments.
struct DispatchRow: View {
    let items: [FeedItem]
    let memory: FeedMemory
    var body: some View {
        let id = "group-" + (items.first?.id ?? "")
        VStack(alignment: .leading, spacing: 0) {
            FoldLine(open: items.count > 1 ? memory.isOpen(id) : nil) {
                if items.count > 1 { memory.toggle(id) } else { memory.worker = items.first?.worker?.id }
            } label: {
                WorkerArrow(isBack: false)
                Text(items.count > 1 ? "派出了 \(items.count) 个 worker" : CrewWords.event(items[0])).role(.live).foregroundStyle(Tone.dim).lines(1)
            }
            if items.count > 1, memory.isOpen(id) {
                WorkerLines(items: items, memory: memory) { $0.sub }
            }
        }
    }
}

/// Several workers that handed back one after the other.
struct ReportsRow: View {
    let items: [FeedItem]
    let memory: FeedMemory
    var body: some View {
        let id = "reports-" + (items.first?.id ?? ""), failed = items.filter { $0.state == .failed }.count
        VStack(alignment: .leading, spacing: 0) {
            FoldLine(open: memory.isOpen(id)) { memory.toggle(id) } label: {
                WorkerArrow(isBack: true)
                Text("\(items.count) 个 worker 交回了结果").role(.live).foregroundStyle(Tone.dim).lines(1)
                if failed > 0 { Text("\(failed) 个没做完").role(.live).foregroundStyle(Tone.bad).layoutPriority(1) }
            }
            if memory.isOpen(id) { WorkerLines(items: items, memory: memory) { CrewWords.firstLine($0.text) ?? $0.sub } }
        }
    }
}

struct WorkerEventRow: View {
    let item: FeedItem
    let memory: FeedMemory
    var body: some View {
        FoldLine(open: nil) { memory.worker = item.worker?.id } label: {
            WorkerArrow(isBack: item.worker?.event == .finished || CrewWords.isQuestion(item))
            Text(CrewWords.event(item)).role(.live).foregroundStyle(Tone.dim).lines(1)
            if item.state == .failed { Text("没做完").role(.live).foregroundStyle(Tone.bad).layoutPriority(1) }
        }
    }
}

/// One line for each worker of a group: name, then what it was about.
private struct WorkerLines: View {
    let items: [FeedItem]
    let memory: FeedMemory
    let detail: (FeedItem) -> String?

    var body: some View {
        VStack(spacing: 0) {
            ForEach(items) { item in
                let name = item.label ?? item.worker?.name ?? "worker", more = detail(item)
                FoldLine(open: nil) { memory.worker = item.worker?.id } label: {
                    Text(name).role(.liveStrong).foregroundStyle(Tone.ink).lines(1).layoutPriority(1)
                    if let more, more != name { Text(more).role(.live).foregroundStyle(Tone.dim).lines(1) }
                    if item.state == .failed { Text("没做完").role(.live).foregroundStyle(Tone.bad).layoutPriority(2) }
                }
            }
        }
        .padding(.leading, 28).padding(.bottom, Space.xs).transition(.opacity)
    }
}

private struct WorkerArrow: View {
    let isBack: Bool
    var body: some View {
        Image(systemName: isBack ? "arrow.turn.down.left" : "arrow.turn.down.right").font(.system(.footnote, weight: .medium))
            .foregroundStyle(Tone.quiet).frame(minWidth: 20).accessibilityHidden(true)
    }
}

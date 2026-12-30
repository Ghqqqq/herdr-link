import SwiftUI

struct WorkerSelection {
    var id: String
    var item: FeedItem?
    var gen: String?

    @MainActor func current(in chat: Conversation) -> Worker? {
        guard item == nil || gen == chat.request.gen else { return nil }
        return chat.crew?.workers.first { $0.id == id }
    }

    @MainActor func title(in chat: Conversation) -> String {
        guard let item else { return current(in: chat)?.name ?? "Worker" }
        let name = item.worker?.name ?? item.label ?? "Worker"
        if let round = item.worker?.round, round > 0 { return "第 \(round) 轮报告 · \(name)" }
        return "\(name) · 交回的结果"
    }

    @MainActor func load(in chat: Conversation) async -> ItemDetail? {
        guard let item, item.more == true, gen != nil, gen == chat.request.gen,
              let detail = try? await chat.detail(item), gen == chat.request.gen,
              !Task.isCancelled, !detail.diff, !detail.body.isEmpty else { return nil }
        return detail
    }
}

extension FeedMemory {
    func openWorker(_ item: FeedItem, in chat: Conversation) {
        guard let worker = item.worker else { return }
        guard worker.event == .finished else { self.worker = worker.id; return }
        var receipt = item
        // Older bridges and native workers lack a number. Count only from a
        // known beginning, once at the tap, never from the latest roster.
        if worker.round == nil, let index = chat.items.firstIndex(where: { $0.id == item.id }) {
            let prior = chat.items[..<index].filter { $0.worker?.id == worker.id }
            if !chat.hasMore || prior.contains(where: { $0.worker?.event == .started }) {
                receipt.worker?.round = 1 + prior.filter { $0.worker?.event == .finished }.count
            }
        }
        selection = WorkerSelection(id: worker.id, item: receipt, gen: chat.request.gen)
    }
}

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
    @Environment(Conversation.self) private var chat
    var body: some View {
        FoldLine(open: nil) { memory.openWorker(item, in: chat) } label: {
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
    @Environment(Conversation.self) private var chat

    var body: some View {
        VStack(spacing: 0) {
            ForEach(items) { item in
                let name = item.label ?? item.worker?.name ?? "worker", more = detail(item)
                FoldLine(open: nil) { memory.openWorker(item, in: chat) } label: {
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

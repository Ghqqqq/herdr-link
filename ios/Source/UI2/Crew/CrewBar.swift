import SwiftUI

/// Strip above a conversation with workers. Two lines at the newest message, one
/// line while reading, and a list of everybody when it is open.
struct CrewBar: View {
    let crew: CrewState
    let memory: FeedMemory
    /// Room for strip and list. nil: only the strip, which keeps the place in the
    /// header while the open list floats above the feed.
    var room: CGFloat?
    /// Takes settled workers out of the list, all of them or the one that is named.
    var clear: (Worker.ID?) -> Void = { _ in }
    @Environment(AppModel.self) private var app
    @Environment(Conversation.self) private var chat
    @State private var rosterHeight: CGFloat?
    @State private var headHeight: CGFloat = 58
    @State private var showsAll = false

    /// More workers than this stand in groups, and only the first settled ones.
    private static let many = 8, few = 6

    var body: some View {
        VStack(spacing: 0) {
            Button { Motion.expand.run { memory.crewOpen.toggle() } } label: { head }
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { headHeight = $0 }
                .buttonStyle(.fade).accessibilityIdentifier("crewBar")
                .accessibilityValue([memory.crewOpen ? "已展开" : "已收起", CrewWords.latest(crew), hidden].compactMap { $0 }.joined(separator: "，"))
            if memory.crewOpen, let room {
                // As high as it needs to be. It scrolls only beyond that.
                ScrollView { roster.onGeometryChange(for: CGFloat.self) { $0.size.height } action: { rosterHeight = $0 } }
                    .scrollBounceBehavior(.basedOnSize)
                    .frame(height: min(max(120, room - headHeight), rosterHeight ?? CGFloat(crew.workers.count) * 58))
                    .transition(.opacity)
            }
        }
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.crew))
        .clipShape(RoundedRectangle.soft(Radius.crew))
        .motion(.expand, value: memory.keeper.isReading)
    }

    private var hidden: String? { app.store.hiddenCrew(chat.crew, in: chat.id) }

    @ViewBuilder private var overview: some View {
        let usage = CrewWords.usage(crew)
        if crew.run != nil || usage != nil {
            VStack(alignment: .leading, spacing: Space.xs) {
                if let goal = crew.run?.goal, !goal.isEmpty { Text(PathWords.home(goal)).role(.live).foregroundStyle(Tone.ink).lines(2) }
                Text([crew.run.map(CrewWords.progress), usage].compactMap { $0 }.joined(separator: " · "))
                    .role(.note).monospacedDigit().foregroundStyle(Tone.dim)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14).padding(.vertical, Space.s).hairline(.top)
        }
        if let hidden { CrewUndo(id: chat.id, label: hidden) }
    }

    @ViewBuilder private var roster: some View {
        let groups = CrewWords.groups(crew)
        if crew.workers.count <= Self.many {
            VStack(spacing: 0) {
                overview
                ForEach(groups) { rows($0.workers) }
                if !crew.settled.isEmpty {
                    clearKey.frame(maxWidth: .infinity, minHeight: Size.touch).hairline(.top)
                }
            }
        } else {
            // At the first of those that it clears, so that nobody has to look for it at the end.
            let first = groups.first { $0.workers.first?.isSettled == true }?.id
            LazyVStack(spacing: 0, pinnedViews: .sectionHeaders) {
                overview
                ForEach(groups) { group in
                    let isCut = group.kind == .finished && !showsAll && group.workers.count > Self.few + 2
                    Section {
                        rows(isCut ? Array(group.workers.prefix(Self.few)) : group.workers)
                        if isCut {
                            Button("再看 \(group.workers.count - Self.few) 个") { Motion.expand.run { showsAll = true } }
                                .role(.liveStrong).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch + 4)
                                .hairline(.top).buttonStyle(.fade).accessibilityIdentifier("crewAll")
                        }
                    } header: { header(group, clears: group.id == first) }
                }
            }
        }
    }

    private func rows(_ workers: [Worker]) -> some View {
        ForEach(workers) { worker in
            CrewRow(worker: worker, frozen: app.frozenAt, offset: app.store.of(chat.id).clockOffset) { memory.worker = worker.id }
                .contextMenu {
                    // A settled one doesn't change any more, but the rows around it do.
                    if worker.isSettled {
                        Button(worker.state == .failed ? "隐藏这个没做完的 worker" : "从列表移除", systemImage: "minus.circle") {
                            Motion.expand.run { clear(worker.id) }
                        }
                    }
                }
        }
    }

    /// Quiet, and without a question: nothing is deleted, the list gets shorter.
    private var clearKey: some View {
        // It also hides the earlier ones, which the Mac only counts.
        let counted = chat.crew?.isCut == true ? app.store.card(chat.id).map(app.store.withoutCleared)?.crew?.failed ?? 0 : 0
        let failed = max(counted, crew.workers.filter { $0.state == .failed }.count)
        return Button(failed > 0 ? "隐藏已结束（含 \(failed) 个没做完）" : "隐藏已结束") { Motion.expand.run { clear(nil) } }
            .role(.note).fontWeight(.semibold).foregroundStyle(Tone.dim).buttonStyle(.link)
            .accessibilityIdentifier("crewClear")
    }

    private func header(_ group: CrewWords.Group, clears: Bool) -> some View {
        HStack(spacing: 6) {
            HStack(spacing: 6) {
                Text(group.title).fontWeight(.semibold).foregroundStyle(Tone.dim)
                Text("\(group.workers.count)").monospacedDigit().foregroundStyle(Tone.quiet)
            }
            .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
            Spacer(minLength: 0)
            // As large for the finger as every button, in a line that is lower.
            if clears { clearKey.frame(minHeight: Size.touch).padding(.vertical, -6) }
        }
        .role(.note).frame(maxWidth: .infinity, minHeight: 32, alignment: .leading).padding(.horizontal, 14)
        .background(Tone.surface).hairline(.top)
    }

    private var isSmall: Bool { memory.keeper.isReading && !memory.crewOpen }

    private var head: some View {
        let latest = CrewWords.latest(crew)
        let brief = isSmall && !crew.waiting.isEmpty ? latest ?? CrewWords.brief(crew) : CrewWords.brief(crew)
        return VStack(alignment: .leading, spacing: 1) {
            HStack(spacing: 10) {
                Text(memory.crewOpen ? CrewWords.headline(crew) : brief).role(.liveStrong).foregroundStyle(Tone.ink)
                    .lines(memory.crewOpen ? 2 : 1).minimumScaleFactor(0.8).layoutPriority(1)
                Spacer(minLength: 0)
                if !memory.crewOpen {
                    // As many animals as the words leave room for.
                    ViewThatFits(in: .horizontal) {
                        FlockView(workers: crew.workers)
                        FlockView(workers: Array(crew.workers.prefix(6)))
                        FlockView(workers: Array(crew.workers.prefix(4)))
                        Color.clear.frame(width: 0, height: 0)
                    }
                }
                Image(systemName: "chevron.down").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet)
                    .rotationEffect(.degrees(memory.crewOpen ? 180 : 0))
            }
            if !isSmall, let latest { Text(latest).role(.note).foregroundStyle(Tone.dim).lines(1) }
        }
        .padding(.horizontal, 14)
        .frame(minHeight: isSmall ? Size.touch : 58)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(CrewWords.headline(crew))
    }
}

struct CrewUndo: View {
    let id: SessionID
    let label: String
    @Environment(AppModel.self) private var app

    var body: some View {
        Button { Motion.expand.run { app.store.of(id).restoreCrew(in: id) } } label: {
            Text(label + " · 恢复显示").role(.note).foregroundStyle(Tone.dim)
                .frame(maxWidth: .infinity, minHeight: Size.touch)
        }
        .buttonStyle(.link).accessibilityIdentifier("crewUndo")
    }
}

private struct CrewRow: View {
    let worker: Worker
    let frozen: Date?
    let offset: Int64
    let open: () -> Void
    @Environment(\.dynamicTypeSize) private var type
    var body: some View {
        Button(action: open) {
            HStack(alignment: .top, spacing: 10) {
                AnimalView(kind: SceneModel.kind(worker.backend), pose: SceneModel.pose(worker.state), cell: 2, beat: (worker.activity ?? "").hashValue)
                    .frame(width: 24)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(worker.name).role(.liveStrong).foregroundStyle(Tone.ink).lines(1).layoutPriority(1)
                        if !type.isAccessibilitySize, worker.task != worker.name, worker.name.count <= 24 { Text(worker.task).role(.live).foregroundStyle(Tone.dim).lineLimit(1) }
                        Spacer(minLength: 0)
                        Group {
                            if worker.state == .running {
                                ElapsedText(start: worker.roundAt + offset, frozen: frozen, movedAt: worker.movement.map { $0 + offset })
                                    .foregroundStyle(Tone.quiet)
                            } else if let state = CrewWords.state(worker) { Text(state).foregroundStyle(worker.state == .failed ? Tone.bad : Tone.quiet) }
                        }
                        .role(.note).monospacedDigit().layoutPriority(2)
                    }
                    if type.isAccessibilitySize, worker.task != worker.name { Text(worker.task).role(.live).foregroundStyle(Tone.dim) }
                    let round = worker.state == .running ? CrewWords.state(worker) : nil
                    Text([round, CrewWords.line(worker)].compactMap { $0 }.joined(separator: " · ")).role(.note).foregroundStyle(Tone.dim).lines(1)
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 11)
            .hairline(.top)
        }
        .buttonStyle(.fade)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("worker-\(worker.id)")
    }
}

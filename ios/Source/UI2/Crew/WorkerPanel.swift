import SwiftUI

/// The receipt remains readable even after the worker leaves the roster.
struct CrewReportPanel: View {
    let selected: WorkerSelection
    let chat: Conversation
    let memory: FeedMemory
    @State private var detail: ItemDetail?
    @State private var finished = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Space.m) {
                if selected.current(in: chat) != nil {
                    Button("看它现在的情况") { memory.worker = selected.id }
                        .buttonStyle(.pill(.raised)).accessibilityIdentifier("currentWorker")
                }
                if let text = detail?.body ?? selected.item?.text, !text.isEmpty {
                    MarkdownView(text: text, ground: Tone.surface, isPart: true) {
                        memory.worker = nil
                        memory.reading = $0
                    }
                } else {
                    Text(finished ? "没有记录" : "正在取报告").role(.live).foregroundStyle(Tone.dim)
                }
                if detail?.truncated == true || (finished && detail == nil && selected.item?.more == true) {
                    Text("这里只显示已收到的部分。").role(.note).foregroundStyle(Tone.dim)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, Space.xl)
        }
        .scrollBounceBehavior(.basedOnSize)
        .scrollIndicators(.hidden)
        .task(id: selected.item?.id) {
            detail = await selected.load(in: chat)
            finished = true
        }
    }
}

/// One worker, read only: what it does, what it handed back, what it changed.
struct WorkerPanel: View {
    let id: String
    let chat: Conversation
    /// Opens long code of a report in the reader.
    var read: ((Reading) -> Void)?
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type
    @State private var detail: WorkerDetail?
    @State private var detailKey: Source?
    @State private var problem: String?
    @State private var waits = false
    @State private var showsLog = false
    @State private var showsFiles = false
    @State private var open: Set<String> = []

    private static let few = 12
    private var worker: Worker? { chat.crew?.workers.first { $0.id == id } }
    private var offset: Int64 { app.store.of(chat.id).clockOffset }
    private var source: Source {
        Source(id: id, gen: chat.request.gen, run: chat.crew?.run?.startedAt, started: worker?.startedAt,
               round: worker?.round, roundAt: worker?.roundAt)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let worker { head(worker) }
                if let detail, detailKey == source {
                    if problem != nil || chat.isStale {
                        Text("记录还没更新，显示上次收到的内容。").role(.note).foregroundStyle(Tone.dim)
                        if !chat.isStale, worker?.state != .running {
                            Button("再试一次") { Task { await load() } }.buttonStyle(.pill(.raised))
                        }
                    }
                    content(detail)
                } else if let problem, detailKey == source {
                    VStack(alignment: .leading, spacing: Space.m) {
                        Text(problem).role(.live).foregroundStyle(Tone.dim)
                        Button("再试一次") { Task { await load() } }.buttonStyle(.pill(.raised))
                    }
                } else if waits { Text(chat.isStale ? "连上后再取记录" : "正在取它的记录").role(.live).foregroundStyle(Tone.dim) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, Space.xl)
        }
        .scrollBounceBehavior(.basedOnSize)
        .scrollIndicators(.hidden)
        .task(id: TaskKey(source: source, state: worker?.state, paused: app.isBehind || chat.isStale)) {
            guard !app.isBehind, !chat.isStale else { return }
            // Follows a running worker calmly, not with every line it writes.
            repeat {
                await load()
                try? await Task.sleep(for: .seconds(3))
            } while !Task.isCancelled && !app.isBehind && worker?.state == .running
        }
        .task { try? await Task.sleep(for: .milliseconds(400)); waits = true }
    }

    private struct Source: Equatable {
        var id: String
        var gen: String?
        var run, started: Int64?
        var round: Int?
        var roundAt: Int64?
    }
    private struct TaskKey: Equatable { var source: Source; var state: Worker.State?; var paused: Bool }

    // MARK: Head

    private func head(_ worker: Worker) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: SceneModel.kind(worker.backend), pose: SceneModel.pose(worker.state)).frame(minWidth: Size.avatar)
                VStack(alignment: .leading, spacing: 3) {
                    if worker.task != worker.name { Text(worker.task).role(.name).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true) }
                    HStack(spacing: 0) {
                        if let state = CrewWords.state(worker), worker.state != .running || worker.verdict == .rework {
                            Text(state).foregroundStyle(worker.state == .failed ? Tone.bad : Tone.dim).padding(.trailing, Space.s)
                        }
                        if let end = worker.endedAt { Text("用时 " + Words.elapsed(from: worker.roundAt, to: end)) }
                        else if worker.state == .running || worker.state == .waiting {
                            ElapsedText(start: worker.roundAt + offset, frozen: app.frozenAt, prefix: "已用 ", movedAt: worker.movement.map { $0 + offset })
                        }
                    }.role(.live).monospacedDigit().foregroundStyle(Tone.dim)
                    Text(Self.facts(worker)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet)
                }
            }
            if worker.state == .running, let activity = worker.activity {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    MarkView(mark: .working, frozen: app.frozenAt != nil).alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
                    Text(PathWords.home(activity)).role(.live).foregroundStyle(Tone.ink).lines(2)
                }
            }
            if worker.state == .waiting {
                VStack(alignment: .leading, spacing: Space.xs) {
                    if let question = worker.question { Text(LinkWords.text(question)).role(.said).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true) }
                    if let options = worker.asking?.options, !options.isEmpty {
                        Text(LinkWords.text(options.joined(separator: " / "))).role(.live).foregroundStyle(Tone.dim)
                    }
                    if let end = worker.asking?.expiresAt, (1...253_402_300_799_999).contains(end) {
                        Text("截止 " + Words.stamp(end + offset)).role(.note).monospacedDigit().foregroundStyle(Tone.dim)
                    }
                    Text("由主会话回答，不需要你处理。").role(.note).foregroundStyle(Tone.dim)
                }
                .padding(.leading, 14).overlay(alignment: .leading) { Capsule().fill(Tone.raised).frame(width: 3) }
            }
        }
    }

    /// “第 2 轮，gpt-6.3-astra，xhigh”
    static func facts(_ worker: Worker) -> String {
        var parts: [String] = []
        if worker.round > 1 { parts.append("第 \(worker.round) 轮") }
        parts += [worker.model ?? (worker.backend == .claude ? "Claude" : nil), worker.effort].compactMap { $0 }
        switch worker.speed {
        case .normal: parts.append("常速")
        case .fast: parts.append("快速")
        case .ultrafast: parts.append("极速")
        default: break
        }
        if let tools = worker.tools, tools > 0 { parts.append("\(tools) 步") }
        if let tokens = worker.tokens { parts.append("\(CrewWords.amount(tokens)) token") }
        return parts.joined(separator: "，")
    }

    // MARK: Report and log

    @ViewBuilder private func content(_ detail: WorkerDetail) -> some View {
        if let report = detail.report {
            part("交回的结果") { MarkdownView(text: report.summary, ground: Tone.surface, isPart: true, read: read) }
            VStack(spacing: 0) {
                FactRow(label: "命令", value: Self.checks(report))
                if let claim = Self.claim(report) {
                    Text(claim).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, Space.m).hairline()
                }
                FactRow(label: "改动", value: Self.changes(report))
                if !report.files.isEmpty {
                    let files = showsFiles || report.files.count <= 6 ? report.files : Array(report.files.prefix(4))
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(files.enumerated()), id: \.offset) { _, path in file(path) }
                        if files.count < report.files.count {
                            Button("再看 \(report.files.count - files.count) 个") { Motion.expand.run { showsFiles = true } }
                                .role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch).buttonStyle(.fade)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.top, Space.s)
                }
            }
        }
        let entries = Self.entries(detail.log, for: worker)
        if !entries.isEmpty { part("最近动作") { log(entries) } }
        else if worker?.question == nil, detail.report == nil { Text("没有记录").role(.live).foregroundStyle(Tone.dim) }
    }

    static func checks(_ report: WorkerDetail.Report) -> String {
        guard let commands = report.commands else {
            guard report.checks > 0 else { return "没有记录" }
            return "旧记录共 \(report.checks) 项（命令或自述）" + (report.failedChecks > 0 ? "，\(report.failedChecks) 项失败" : "")
        }
        guard commands > 0 else { return "没有记录" }
        var words = (report.cumulative == true ? "累计" : "") + "跑了 \(commands) 条命令"
        if let failed = report.failedCommands, failed > 0 { words += "，\(failed) 条失败" }
        if let missing = report.unresolvedCommands, missing > 0 { words += "，\(missing) 条没有结果" }
        return words
    }

    static func claim(_ report: WorkerDetail.Report) -> String? {
        guard let words = report.verification, !words.isEmpty else { return nil }
        return "它说验证过：" + words.joined(separator: "\n")
    }

    static func changes(_ report: WorkerDetail.Report) -> String {
        guard !report.files.isEmpty else { return "没有记录" }
        return (report.cumulative == true ? "累计 " : "") + "\(report.files.count) 个文件"
    }

    private func file(_ path: String) -> some View {
        let place = PathWords.parts(path)
        return HStack(alignment: .firstTextBaseline, spacing: Space.s) {
            Text(place.name).role(.path).foregroundStyle(Tone.ink).lines(1).truncationMode(.middle).layoutPriority(1)
            if !place.folder.isEmpty, !type.isAccessibilitySize { FolderText(folder: place.folder) }
            Spacer(minLength: 0)
        }
        .frame(minHeight: 32).accessibilityElement(children: .combine)
    }

    static func entries(_ entries: [WorkerDetail.Entry], for worker: Worker?) -> [WorkerDetail.Entry] {
        // Only the open question stands above already. The same words may
        // have been asked in earlier rounds.
        guard worker?.state == .waiting, let question = worker?.question,
              let index = entries.lastIndex(where: { $0.kind == .question && $0.resolution == nil && $0.text == question }) else { return entries }
        var result = entries
        result.remove(at: index)
        return result
    }

    private func log(_ entries: [WorkerDetail.Entry]) -> some View {
        let newest = Array(entries.enumerated().reversed())
        let shown = showsLog ? newest : Array(newest.prefix(Self.few))
        return LazyVStack(alignment: .leading, spacing: 0) {
            ForEach(shown, id: \.offset) { offset, entry in line(entry, key: "\(entry.at)-\(offset)") }
            if shown.count < newest.count {
                Button("更早的 \(newest.count - shown.count) 条") { showsLog = true }
                    .role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch).buttonStyle(.fade)
            }
        }
    }

    /// Two lines of a command say what it is. A tap shows all of it.
    private func line(_ entry: WorkerDetail.Entry, key: String) -> some View {
        let isCode = entry.kind == .command
        let prefix = Self.prefix(entry)
        let text = prefix + PathWords.home(entry.text)
        return Button { if open.remove(key) == nil { open.insert(key) } } label: {
            HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                Image(systemName: Self.symbol(entry.kind)).font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.quiet).frame(minWidth: 20)
                if entry.kind == .edit, PathWords.isPath(entry.text) {
                    let place = PathWords.parts(entry.text)
                    Text(place.name).role(.live).foregroundStyle(Tone.ink).lines(1).truncationMode(.middle).layoutPriority(1)
                    if !place.folder.isEmpty, !type.isAccessibilitySize { FolderText(folder: place.folder) }
                } else {
                    Text(isCode ? Words.command(text) : text).role(isCode ? .code : .live).foregroundStyle(isCode ? Tone.dim : Tone.ink)
                        .multilineTextAlignment(.leading).lineLimit(open.contains(key) ? nil : isCode ? 2 : 4)
                }
                Spacer(minLength: Space.s)
                if !type.isAccessibilitySize { Text(Words.stamp(entry.at)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet).fixedSize() }
            }
            .padding(.vertical, 7)
        }
        .buttonStyle(.fade)
        .accessibilityElement(children: .ignore).accessibilityLabel("\(Self.name(entry.kind))：\(prefix)\(entry.text)，\(Words.stamp(entry.at))")
    }

    static func prefix(_ entry: WorkerDetail.Entry) -> String {
        if entry.kind == .report, let round = entry.round { return "第 \(round) 轮报告：" }
        if entry.kind == .question {
            if entry.resolution == "answered" { return "已回答：" }
            if entry.resolution == "expired" { return "已超时：" }
        }
        return ""
    }

    private func part<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            Text(title).role(.liveStrong).foregroundStyle(Tone.dim).accessibilityAddTraits(.isHeader)
            content()
        }
    }

    private static func symbol(_ kind: WorkerDetail.Entry.Kind) -> String {
        switch kind {
        case .message: return "arrow.turn.down.right"
        case .command: return "terminal"
        case .edit: return "pencil"
        case .tool: return "wrench.and.screwdriver"
        case .report: return "arrow.turn.down.left"
        case .question: return "questionmark.circle"
        case .answer: return "text.bubble"
        case .unknown: return "circle"
        }
    }

    private static func name(_ kind: WorkerDetail.Entry.Kind) -> String {
        switch kind {
        case .message: return "主会话说"
        case .command: return "运行"
        case .edit: return "改动"
        case .tool: return "工具"
        case .report: return "交回"
        case .question: return "问主会话"
        case .answer: return "主会话回答"
        case .unknown: return "动作"
        }
    }

    private func load() async {
        let key = source
        let held = detailKey == key ? detail : nil
        do {
            let result = try await chat.workerDetail(id, since: held)
            guard !Task.isCancelled, key == source else { return }
            if result.logRev == nil || held?.logRev != result.logRev {
                detail = result
                detailKey = key
            }
            if problem != nil { problem = nil }
        } catch is CancellationError {
        } catch {
            guard !Task.isCancelled, key == source else { return }
            if detailKey != key {
                detail = nil
                detailKey = key
            }
            if problem != error.localizedDescription { problem = error.localizedDescription }
        }
    }
}

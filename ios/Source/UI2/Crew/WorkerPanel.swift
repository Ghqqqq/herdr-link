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
    @State private var detailRound: Int?
    @State private var problem: String?
    @State private var waits = false
    @State private var showsLog = false
    @State private var showsFiles = false
    @State private var open: Set<String> = []

    private static let few = 12
    private var worker: Worker? { chat.crew?.workers.first { $0.id == id } }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let worker { head(worker) }
                if let detail, detailRound == worker?.round { content(detail) }
                else if let problem {
                    VStack(alignment: .leading, spacing: Space.m) {
                        Text(problem).role(.live).foregroundStyle(Tone.dim)
                        Button("再试一次") { Task { await load() } }.buttonStyle(.pill(.raised))
                    }
                } else if waits { Text("正在取它的记录").role(.live).foregroundStyle(Tone.dim) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, Space.xl)
        }
        .scrollBounceBehavior(.basedOnSize)
        .scrollIndicators(.hidden)
        .task(id: TaskKey(id: id, state: worker?.state, round: worker?.round, isBehind: app.isBehind)) {
            guard !app.isBehind else { return }
            // Follows a running worker calmly, not with every line it writes.
            repeat {
                await load()
                try? await Task.sleep(for: .seconds(3))
            } while !Task.isCancelled && !app.isBehind && worker?.state == .running
        }
        .task { try? await Task.sleep(for: .milliseconds(400)); waits = true }
    }

    private struct TaskKey: Equatable { var id: String; var state: Worker.State?; var round: Int?; var isBehind: Bool }

    // MARK: Head

    private func head(_ worker: Worker) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: SceneModel.kind(worker.backend), pose: SceneModel.pose(worker.state)).frame(minWidth: Size.avatar)
                VStack(alignment: .leading, spacing: 3) {
                    if worker.task != worker.name { Text(worker.task).role(.name).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true) }
                    HStack(spacing: 0) {
                        Text((CrewWords.state(worker) ?? "在跑") + "，").foregroundStyle(worker.state == .failed ? Tone.bad : Tone.dim)
                        if let end = worker.endedAt { Text("用时 " + Words.elapsed(from: worker.roundAt, to: end)) }
                        else { ElapsedText(start: worker.roundAt, frozen: app.frozenAt, prefix: "已用 ") }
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
        if let tools = worker.tools, tools > 0 { parts.append("\(tools) 步") }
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
        if !detail.log.isEmpty { part("最近动作") { log(detail.log) } }
        else if detail.report == nil { Text("没有记录").role(.live).foregroundStyle(Tone.dim) }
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

    private func log(_ entries: [WorkerDetail.Entry]) -> some View {
        // The open question stands above already.
        let open = worker?.state == .waiting ? worker?.question : nil
        let newest = Array(entries.enumerated().reversed()).filter { !($0.element.kind == .question && $0.element.text == open) }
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
        let round = entry.kind == .report ? entry.round.map { "第 \($0) 轮报告：" } ?? "" : ""
        let text = round + PathWords.home(entry.text)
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
        .accessibilityElement(children: .ignore).accessibilityLabel("\(Self.name(entry.kind))：\(round)\(entry.text)，\(Words.stamp(entry.at))")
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
        let round = worker?.round
        do {
            let result = try await chat.workerDetail(id)
            guard !Task.isCancelled, round == worker?.round else { return }
            detail = result
            detailRound = round
            problem = nil
        } catch is CancellationError {
        } catch {
            if !Task.isCancelled, round == worker?.round, detail == nil || detailRound != round {
                problem = error.localizedDescription
            }
        }
    }
}

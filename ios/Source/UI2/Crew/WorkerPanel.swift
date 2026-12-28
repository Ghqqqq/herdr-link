import SwiftUI

/// One worker, read only: what it does, what it handed back, what it changed.
struct WorkerPanel: View {
    let id: String
    let chat: Conversation
    /// Opens long code of a report in the reader.
    var read: ((Reading) -> Void)?
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type
    @State private var detail: WorkerDetail?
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
                if let detail { content(detail) }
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
                FactRow(label: "检查", value: Self.checks(report))
                FactRow(label: "改动", value: report.files.isEmpty ? "没有改文件" : "\(report.files.count) 个文件")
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
        else if detail.report == nil { Text("还没有动作。").role(.live).foregroundStyle(Tone.dim) }
    }

    static func checks(_ report: WorkerDetail.Report) -> String {
        guard report.checks > 0 else { return "没有运行" }
        let passed = report.checks - report.failedChecks
        return report.failedChecks == 0 ? "\(report.checks) 项通过" : "\(passed) 项通过，\(report.failedChecks) 项没过"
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
        let isCode = entry.kind == .command, text = PathWords.home(entry.text)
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
        .accessibilityElement(children: .ignore).accessibilityLabel("\(Self.name(entry.kind))：\(entry.text)，\(Words.stamp(entry.at))")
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
        do {
            detail = try await chat.workerDetail(id)
            problem = nil
        } catch is CancellationError {
        } catch { if detail == nil { problem = error.localizedDescription } }
    }
}

import SwiftUI

/// Everything the assistant did between two messages, in one quiet line.
struct ActivityRow: View {
    let id: String
    let items: [FeedItem]
    let chat: Conversation
    let memory: FeedMemory

    var body: some View {
        let key = memory.activityKey(items)
        let open = memory.isOpen(key)
        VStack(alignment: .leading, spacing: 0) {
            if FeedWords.isBare(items) {
                line.frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
            } else {
                FoldLine(open: open) {
                    memory.dealer.keep(items[0].id)
                    memory.toggle(key, steps: items)
                    if items.count == 1 { memory.load(items[0], from: chat) }
                } label: { line }
                    .accessibilityIdentifier("activity-\(id)")
            }
            if open {
                Group {
                    if items.count == 1 { ToolStep(item: items[0], chat: chat, memory: memory, alone: true) }
                    else { StepList(group: key, items: items, chat: chat, memory: memory) }
                }
                .padding(.top, 2).padding(.bottom, Space.s)
                .transition(.opacity)
            }
            let shots = Shot.all(items)
            if !shots.isEmpty { PictureStrip(shots: shots, chat: chat).padding(.top, Space.xs).padding(.bottom, Space.s) }
        }
    }

    private var line: some View {
        HStack(spacing: Space.s) {
            ToolIcon(tool: icon, isPicture: FeedWords.onlyPictures(items) != nil || items.count == 1 && isPicture(items[0]))
            StepWords(items: items)
        }
        .accessibilityElement(children: .combine)
    }

    /// What most of the steps were.
    private var icon: FeedItem.Tool {
        var counts: [FeedItem.Tool: Int] = [:]
        for item in items { counts[item.tool ?? .other, default: 0] += 1 }
        counts[.other] = counts.count > 1 ? 0 : counts[.other]
        return items.map { $0.tool ?? .other }.max { (counts[$0] ?? 0) < (counts[$1] ?? 0) } ?? .other
    }
}

/// What was done, and what did not work.
struct StepWords: View {
    let items: [FeedItem]
    var body: some View {
        let words = Text(PathWords.home(FeedWords.summary(items))).role(.live).foregroundStyle(Tone.dim)
        // Assistants try things. A step that failed is a detail, not an alarm.
        if let failures = FeedWords.failures(items) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Space.s) { words.lineLimit(1); Text(failures).role(.live).foregroundStyle(Tone.quiet).lineLimit(1) }
                words.lines(1)
            }
        } else { words.lines(1) }
    }
}

func isPicture(_ item: FeedItem) -> Bool { item.tool == .read && PathWords.isPicture(item.sub ?? item.label ?? "") }

struct ToolIcon: View {
    let tool: FeedItem.Tool
    var isPicture = false
    var body: some View {
        Image(systemName: symbol).font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.quiet).frame(minWidth: 20)
            .accessibilityHidden(true)
    }

    private var symbol: String {
        switch tool {
        case .run: return "terminal"
        case .read: return isPicture ? "photo" : "doc.text"
        case .search: return "magnifyingglass"
        case .edit: return "pencil"
        case .web: return "globe"
        case .agent: return "arrow.turn.down.right"
        case .other: return isPicture ? "photo" : "wrench.and.screwdriver"
        }
    }
}

/// One step of an open line. What it was for, the command, then what came out.
struct ToolStep: View {
    let item: FeedItem
    let chat: Conversation
    let memory: FeedMemory
    let alone: Bool
    /// It failed, and worked when it was done again.
    var retried = false
    @Environment(AppModel.self) private var app
    private var key: String { "step-" + item.id }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.xs) {
            if item.more == true, !alone {
                Button {
                    memory.toggle(key)
                    memory.load(item, from: chat)
                } label: { line }
                    .buttonStyle(.fade).accessibilityIdentifier(key)
            } else if !alone || hasWords { line }
            if item.more == true, alone || memory.isOpen(key) { DetailView(item: item, chat: chat, memory: memory).padding(.leading, 28) }
        }
    }

    /// The closed line has said it already, unless there is a command or a folder.
    private var hasWords: Bool { item.tool == .run ? item.sub != nil : (FeedWords.place(item)?.folder.isEmpty == false || item.tool == .web) }

    private var line: some View {
        HStack(alignment: .firstTextBaseline, spacing: Space.s) {
            if alone { Color.clear.frame(width: 20, height: 1) } else { ToolIcon(tool: item.tool ?? .other, isPicture: isPicture(item)) }
            words
            Spacer(minLength: Space.s)
            if item.state == .failed { Text(retried ? "重试成功" : "失败").role(.note).foregroundStyle(retried ? Tone.quiet : Tone.bad) }
            if item.state == .cancelled { Text("没有完成").role(.note).foregroundStyle(Tone.quiet) }
            if item.state == .running { MarkView(mark: .working) }
            if item.more == true, !alone { Chevron(open: memory.isOpen(key)) }
        }
        .frame(minHeight: item.more == true && !alone ? Size.touch : 30)
        .contentShape(Rectangle())
    }

    @ViewBuilder private var words: some View {
        VStack(alignment: .leading, spacing: 2) {
            if let place = FeedWords.place(item) {
                if !alone { Text(place.name).role(.live).foregroundStyle(Tone.ink).lines(1).truncationMode(.middle) }
                if !place.folder.isEmpty { FolderText(folder: place.folder) }
            } else {
                if !alone { Text(FeedWords.purpose(item) ?? FeedWords.summary([item])).role(.live).foregroundStyle(Tone.ink).lineLimit(3) }
                if let sub = item.sub, !sub.isEmpty { command(sub) }
            }
        }
    }

    @ViewBuilder private func command(_ sub: String) -> some View {
        if item.tool == .web, let url = URL(string: sub), url.host() != nil {
            Link(destination: url) { Text(sub).role(.note).foregroundStyle(Tone.tint).underline().lineLimit(2).multilineTextAlignment(.leading) }
        } else if item.tool == .run {
            Text(Words.command(PathWords.home(sub))).role(.code).foregroundStyle(Tone.dim).lineLimit(alone || memory.isOpen(key) ? nil : 2)
                .fixedSize(horizontal: false, vertical: true).accessibilityLabel(sub)
                .contextMenu { Button("复制命令", systemImage: "doc.on.doc", action: copyCommand) }
        }
    }

    private func copyCommand() {
        let clipboard = UIPasteboard.general, change = clipboard.changeCount, gen = chat.request.gen
        Task {
            let copy = try? await chat.command(item)
            guard app.router.route.session == chat.id, clipboard.changeCount == change else { return }
            guard let copy, gen == chat.request.gen else {
                app.toaster.show("没能取到完整命令", in: .session)
                return
            }
            clipboard.string = copy
            Haptic.tick.play()
            if let note = FeedWords.commandNote(item, copy: copy) { app.toaster.show(note, in: .session) }
        }
    }
}

/// The folder of a file: as much of its end as fits.
struct FolderText: View {
    let folder: String
    /// Space in front, which goes away together with the text.
    var gap: CGFloat = 0
    var body: some View {
        ViewThatFits(in: .horizontal) {
            ForEach(PathWords.folders(folder), id: \.self) { Text($0).lineLimit(1).padding(.leading, gap) }
            Text("").frame(width: 0)
        }
        .role(.note).foregroundStyle(Tone.quiet).accessibilityLabel("在 \(folder)")
    }
}

/// Output or diff that is fetched on demand.
struct DetailView: View {
    let item: FeedItem
    let chat: Conversation
    let memory: FeedMemory
    @State private var waits = false

    var body: some View {
        content.task(id: FeedMemory.key(item, in: chat)) { memory.load(item, from: chat) }
            .task(id: item.state == .running) {
                while item.state == .running {
                    try? await Task.sleep(for: .seconds(2))
                    if Task.isCancelled { return }
                    await memory.refresh(item, from: chat)
                }
            }
    }

    @ViewBuilder private var content: some View {
        switch memory.detail(item, in: chat) {
        case .diff(let diff, let isPart):
            if diff.rows.isEmpty { note("没有可以显示的改动") }
            else {
                let read = { (raw: Bool) in memory.reading = Reading(title: item.label ?? "改动", kind: .diff(diff), isPart: isPart, rawDiff: raw) }
                DiffView(diff: diff, isPart: isPart, select: { read(true) }, open: { read(false) })
            }
        case .output(let text, let preview, let isPart):
            if text.isEmpty { note("没有输出") } else {
                output(preview, (isPart ? "看收到的" : "看全部") + (preview.hidden > 0 ? " \(preview.lines) 行" : isPart ? "部分" : ""), isPart: isPart) {
                    memory.reading = Reading(title: "输出", kind: .output(text), isPart: isPart)
                }
            }
        case .long(let page):
            let read = { (raw: Bool) in memory.reading = Reading(title: page.isDiff ? item.label ?? "改动" : "输出", kind: .pages(PagedText(item: item, first: page)), rawDiff: raw) }
            switch page.content {
            case .diff(let diff): DiffView(diff: diff, isLong: true, select: { read(true) }, open: { read(false) })
            case .output(let text): output(OutputText.Preview(text, end: page.tail), "分页看全部") { read(false) }
            }
        case .failed(let reason):
            HStack(spacing: Space.s) {
                Text(reason).foregroundStyle(Tone.dim)
                Button { memory.load(item, from: chat) } label: { Text("再试一次").fontWeight(.semibold).foregroundStyle(Tone.ink).frame(minHeight: Size.touch) }
                    .buttonStyle(.fade)
            }.role(.note)
        case .loading, nil:
            note("正在取内容").opacity(waits ? 1 : 0)
                .task { try? await Task.sleep(for: .milliseconds(400)); waits = true }
        }
    }

    private func note(_ text: String) -> some View { Text(text).role(.note).foregroundStyle(Tone.dim).padding(.vertical, Space.xs) }

    /// Beginning and end. A tap opens all of it.
    private func output(_ preview: OutputText.Preview, _ key: String, isPart: Bool = false, open: @escaping () -> Void) -> some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 0) {
                SideScroll(ground: Tone.surface) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(preview.head).fixedSize()
                        if preview.hidden > 0 || preview.isLong {
                            Text(!preview.isLong ? "中间还有 \(preview.hidden) 行" : preview.tail.isEmpty ? "后面还有很多，记录里没有结尾" : "中间还有很多行")
                                .role(.note).foregroundStyle(Tone.quiet).padding(.vertical, 2)
                            if !preview.tail.isEmpty { Text(preview.tail).fixedSize() }
                        }
                    }
                    .role(.diff).foregroundStyle(Tone.dim).padding(.horizontal, Space.m).padding(.vertical, 10)
                }
                if isPart {
                    Text("只收到开头，结尾没有传来").role(.note).foregroundStyle(Tone.dim).padding(.horizontal, Space.m).padding(.vertical, Space.xs)
                }
                if preview.isCut || isPart {
                    Text(key).role(.liveStrong).foregroundStyle(Tone.ink)
                        .frame(maxWidth: .infinity, minHeight: Size.touch).hairline(.top)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Tone.surface, in: RoundedRectangle.soft(Radius.code))
            .clipShape(RoundedRectangle.soft(Radius.code))
        }
        .buttonStyle(FadeStyle(pressed: 0.7))
        .accessibilityLabel(preview.isLong ? "很长的输出" : "输出，\(preview.lines) 行")
        .accessibilityHint(isPart ? "只收到开头，查看收到的部分" : "打开全部").accessibilityIdentifier("output-\(item.id)")
    }
}

/// Changed files. Name first, then how much, then where.
struct EditRow: View {
    let items: [FeedItem]
    let chat: Conversation
    let memory: FeedMemory

    private var id: String { items[0].id }
    /// Every change stands alone below the line. One change opens directly.
    private var isList: Bool { items.count > 1 }

    var body: some View {
        // Each of them could have been opened while it had a line of its own.
        let key = items.first { memory.isOpen($0.id) }?.id ?? id
        let hasMore = FeedWords.canOpen(items), open = hasMore && memory.isOpen(key)
        VStack(alignment: .leading, spacing: 0) {
            Group {
                if hasMore {
                    FoldLine(open: open) {
                        memory.dealer.keep(id)
                        memory.toggle(key, steps: items)
                        if !isList { memory.load(items[0], from: chat) }
                    } label: { line }
                } else { HStack(spacing: Space.s) { line }.frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading) }
            }
            .accessibilityIdentifier("edit-\(id)")
            if open {
                VStack(alignment: .leading, spacing: 0) {
                    if isList { ForEach(items) { EditStep(item: $0, chat: chat, memory: memory) } }
                    else { EditDetail(item: items[0], chat: chat, memory: memory) }
                }
                .padding(.top, 4).padding(.bottom, Space.s)
                .transition(.opacity)
            }
        }
    }

    @ViewBuilder private var line: some View {
        ToolIcon(tool: .edit)
        ChangeLine(change: FeedWords.change(items))
    }
}

/// One change among others. It opens when there is a diff, or more files than its line can name.
struct EditStep: View {
    let item: FeedItem
    let chat: Conversation
    let memory: FeedMemory
    /// Among commands. Below a line about changes only it says nothing.
    var hasIcon = false
    private var key: String { "step-" + item.id }

    var body: some View {
        let canOpen = FeedWords.canOpen([item])
        VStack(alignment: .leading, spacing: 0) {
            Button {
                memory.toggle(key)
                memory.load(item, from: chat)
            } label: {
                HStack(spacing: Space.s) {
                    if hasIcon { ToolIcon(tool: .edit) }
                    ChangeLine(change: FeedWords.change([item]))
                    Spacer(minLength: Space.s)
                    if canOpen { Chevron(open: memory.isOpen(key)) }
                }
                .frame(minHeight: Size.touch).padding(.leading, hasIcon ? 0 : 28)
            }
            .buttonStyle(.fade).disabled(!canOpen).accessibilityIdentifier(key)
            if canOpen, memory.isOpen(key) { EditDetail(item: item, chat: chat, memory: memory, indent: 42).padding(.bottom, Space.s) }
        }
    }
}

/// The names of several files, then the diff.
private struct EditDetail: View {
    let item: FeedItem
    let chat: Conversation
    let memory: FeedMemory
    var indent: CGFloat = 28

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let files = item.files, files.count > 1 { ForEach(files, id: \.path) { file($0) }.padding(.leading, indent) }
            if item.more == true { DetailView(item: item, chat: chat, memory: memory).padding(.top, Space.xs) }
        }
    }

    private func file(_ file: FeedItem.File) -> some View {
        var part = item
        part.files = [file]
        return ChangeLine(change: FeedWords.change([part])).frame(minHeight: 30)
    }
}

struct ChangeLine: View {
    let change: FeedWords.Change
    /// As high as every other one, whatever has become of it and however large the text is.
    var isOneLine = false
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        Group {
            if !isOneLine, type.isAccessibilitySize || change.status != nil {
                VStack(alignment: .leading, spacing: 2) {
                    title
                    if !change.folder.isEmpty { FolderText(folder: change.folder) }
                    if change.applied { counts }
                    if let status = change.status {
                        Text(status).role(.live).foregroundStyle(change.failed ? Tone.bad : Tone.dim)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 0) {
                    title.layoutPriority(2)
                    Group {
                        if let status = change.status { Text(status).role(.live).foregroundStyle(change.failed ? Tone.bad : Tone.dim).lineLimit(1) } else { counts }
                    }
                    .fixedSize().padding(.leading, Space.s).layoutPriority(3)
                    if !change.folder.isEmpty { FolderText(folder: change.folder, gap: Space.s) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(FeedWords.spoken(change))
    }

    private var title: some View {
        Text(change.title).role(change.isFile ? .path : .live).foregroundStyle(change.isFile ? Tone.ink : Tone.dim)
            .lineLimit(type.isAccessibilitySize && !isOneLine ? 2 : 1).truncationMode(.middle)
    }

    private var counts: some View { ChangeCounts(remark: change.remark, added: change.added, deleted: change.deleted) }
}

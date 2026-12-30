import SwiftUI

/// Every file that one turn has changed. A tap shows what a step did to it, and the
/// file itself opens where the app has a page for its kind.
struct ChangesPanel: View {
    /// The last item of the turn.
    let last: String
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    @State private var loading: Task<Void, Never>?
    @State private var missed = false

    var body: some View {
        let changes = TurnChanges(chat.items, through: last, hasMore: chat.hasMore)
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                if changes.files.isEmpty { Text("会话更新过了，关掉再看一次").role(.live).foregroundStyle(Tone.dim).padding(.vertical, Space.m) } else {
                    Text(changes.facts).role(.note).foregroundStyle(Tone.dim).monospacedDigit().fixedSize(horizontal: false, vertical: true).padding(.bottom, Space.s)
                        .accessibilityIdentifier("changesFacts")
                }
                if !changes.isWhole { missing }
                ForEach(changes.files) { file in
                    ChangedFile(file: file, show: { show($0, of: file) }, memory: memory).equatable()
                }
                if !changes.files.isEmpty {
                    Text(TurnChanges.scope).role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true).padding(.vertical, Space.l)
                }
            }
        }
        .scrollBounceBehavior(.basedOnSize)
        .padding(.bottom, -Space.l)
        .onDisappear { loading?.cancel() }
    }

    /// The turn began before what is on the phone.
    private var missing: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(TurnChanges.missing).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("changesMissing")
            Button(action: loadEarlier) {
                Text(loading != nil ? "正在取更早的步骤" : missed ? "没有取到，再试一次" : "取更早的步骤").role(.liveStrong)
                    .foregroundStyle(loading != nil || !app.canAct ? Tone.dim : Tone.ink).frame(minHeight: Size.touch)
            }
            .buttonStyle(.link).disabled(loading != nil || !app.canAct).accessibilityIdentifier("changesEarlier")
        }
        .padding(.horizontal, Space.l).padding(.top, Space.m)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.ground, in: RoundedRectangle.soft(Radius.option)).padding(.bottom, Space.s)
    }

    private func loadEarlier() {
        missed = false
        loading = Task {
            let came = await chat.loadTurn(of: last)
            guard !Task.isCancelled else { return }
            loading = nil
            missed = !came
        }
    }

    /// What is on the phone already needs no connection.
    private func show(_ step: TurnChanges.Step, of file: TurnChanges.File) {
        let name = PathWords.parts(file.path).name, isOne = (step.item.files?.count ?? 1) == 1
        switch memory.detail(step.item, in: chat) {
        case .diff(let diff, let isPart) where isOne: memory.reading = Reading(title: name, kind: .diff(diff), isPart: isPart)
        case .long(let page) where isOne: memory.reading = Reading(title: name, kind: .pages(PagedText(item: step.item, first: page)))
        default: memory.reading = Reading(title: name, kind: .pages(PagedText(item: step.item, path: isOne ? nil : file.path)))
        }
    }
}

private struct ChangedFile: View, Equatable {
    let file: TurnChanges.File
    let show: (TurnChanges.Step) -> Void
    let memory: FeedMemory
    @Environment(\.openURL) private var openURL
    /// A file that was changed very often shows its last changes first.
    private static let few = 6

    nonisolated static func == (a: Self, b: Self) -> Bool { a.file == b.file }

    var body: some View {
        let key = "changes-" + file.id, isOpen = memory.isOpen(key), steps = file.steps
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: Space.xs) {
                if steps.count == 1 {
                    Button { show(steps[0]) } label: { name(chevron: steps[0].item.more == true) }
                        .buttonStyle(.fade).disabled(steps[0].item.more != true).accessibilityIdentifier("change-\(PathWords.parts(file.path).name)")
                } else { name(chevron: false) }
                if let url = file.page?.url {
                    Button { openURL(url) } label: {
                        Image(systemName: "doc.text").font(.system(size: 16, weight: .medium)).foregroundStyle(Tone.dim).frame(width: Size.touch, height: Size.touch)
                    }
                    .buttonStyle(.fade).padding(.trailing, -10).accessibilityLabel("打开 \(PathWords.parts(file.path).name)").accessibilityIdentifier("openFile-\(PathWords.parts(file.path).name)")
                }
            }
            .contextMenu {
                Button("复制路径", systemImage: "doc.on.doc") { UIPasteboard.general.string = file.path; Haptic.tick.play() }
            }
            if steps.count > 1 {
                let hidden = isOpen || steps.count <= Self.few ? 0 : steps.count - Self.few + 1
                VStack(alignment: .leading, spacing: 0) {
                    if hidden > 0 {
                        Button { memory.toggle(key) } label: { Text("更早的 \(hidden) 次").role(.liveStrong).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading) }
                            .buttonStyle(.fade)
                    }
                    ForEach(hidden..<steps.count, id: \.self) { place in step(steps[place], place + 1) }
                }
                .padding(.leading, 14)
                .overlay(alignment: .leading) { Capsule().fill(Tone.raised).frame(width: 3).padding(.vertical, 6) }
                .padding(.bottom, Space.m)
            }
        }
        .hairline()
    }

    private func name(chevron: Bool) -> some View {
        let place = PathWords.parts(file.path)
        return HStack(spacing: Space.s) {
            VStack(alignment: .leading, spacing: 2) {
                Text(place.name).role(.path).foregroundStyle(file.isGone ? Tone.dim : Tone.ink).strikethrough(file.isGone, color: Tone.quiet).lines(1).truncationMode(.middle)
                HStack(spacing: Space.s) {
                    ChangeCounts(remark: file.remark, added: file.added, deleted: file.deleted, size: .note).fixedSize()
                    if !place.folder.isEmpty { FolderText(folder: place.folder) }
                }
            }
            Spacer(minLength: Space.s)
            if chevron { Chevron() }
        }
        .padding(.vertical, 10).frame(maxWidth: .infinity, minHeight: 58, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel([place.name, place.folder.isEmpty ? nil : "在 \(place.folder)", file.remark, "新增 \(file.added) 行，删除 \(file.deleted) 行",
                             file.steps.count > 1 ? "改了 \(file.steps.count) 次" : nil].compactMap { $0 }.joined(separator: "，"))
    }

    private func step(_ step: TurnChanges.Step, _ number: Int) -> some View {
        let canOpen = step.item.more == true
        return Button { show(step) } label: {
            HStack(spacing: Space.s) {
                Text("第 \(number) 次").role(.live).monospacedDigit().foregroundStyle(Tone.dim)
                ChangeCounts(remark: nil, added: step.file.add, deleted: step.file.del)
                Spacer(minLength: Space.s)
                if let at = step.item.at { Text(Words.stamp(at)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet) }
                if canOpen { Chevron() }
            }
            .frame(minHeight: Size.touch)
        }
        .buttonStyle(.fade).disabled(!canOpen)
        .accessibilityLabel("第 \(number) 次，新增 \(step.file.add) 行，删除 \(step.file.del) 行")
        .accessibilityIdentifier("change-\(PathWords.parts(file.path).name)-\(number)")
    }
}

/// “新文件 +12 −3”
struct ChangeCounts: View {
    let remark: String?
    let added: Int
    let deleted: Int
    var size = TextRole.live
    var body: some View {
        HStack(spacing: 5) {
            if let remark { Text(remark).foregroundStyle(Tone.dim) }
            if added > 0 || deleted == 0 { Text("+\(added)").foregroundStyle(Tone.add) }
            if deleted > 0 { Text("−\(deleted)").foregroundStyle(Tone.bad) }
        }
        .role(size).monospacedDigit()
    }
}

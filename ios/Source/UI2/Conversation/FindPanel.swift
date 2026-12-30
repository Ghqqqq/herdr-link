import SwiftUI

/// Finds something that was said in this conversation, newest first. The words stand
/// at the bottom, where the thumb is.
struct FindPanel: View {
    @Bindable var find: ChatFind
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    @FocusState private var isWriting: Bool

    var body: some View {
        ScrollViewReader { scroll in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if let note { Text(note).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, Margin.text).padding(.bottom, Space.s).accessibilityIdentifier("findNote") }
                    Color.clear.frame(height: 0).id("top").accessibilityHidden(true)
                    ForEach(find.hits) { hit in
                        FoundRow(hit: hit, name: name) { open(hit) }.equatable().onAppear { find.reached(hit) }
                    }
                    FindEnd(find: find, chat: chat)
                }
            }
            .onChange(of: find.searches) { scroll.scrollTo("top", anchor: .top) }
        }
        .scrollDismissesKeyboard(.interactively)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            field.padding(.horizontal, Margin.bar)
                .background { EdgeFade(edge: .bottom, color: Tone.surface).padding(.top, -20).ignoresSafeArea() }
        }
        // The rows go from edge to edge, as in the list of old conversations.
        .padding(.horizontal, -Margin.text).padding(.bottom, -Space.l)
        .onAppear {
            find.chat = chat
            find.returned()
        }
        .task {
            // The panel first, then the keyboard. Whoever comes back to a list wants to read it.
            guard find.hits.isEmpty else { return }
            try? await Task.sleep(for: .milliseconds(350))
            if !Task.isCancelled { isWriting = true }
        }
        .onChange(of: app.canAct && !chat.isStale) { _, isBack in if isBack { find.returned() } }
        .onChange(of: chat.request.gen) { find.renewed() }
        .onChange(of: find.phase) { _, phase in
            // The list grows below the finger of somebody who cannot see it.
            guard [.enough, .done].contains(phase) else { return }
            AccessibilityNotification.Announcement(find.hits.isEmpty ? "没有找到" : "找到 \(find.hits.count) 条").post()
        }
    }

    private var name: String { app.store.card(chat.id).map { Words.agent($0.agent) } ?? "助手" }

    /// Why this is not everything.
    private var note: String? {
        guard find.isLocal, !find.query.isEmpty else { return nil }
        return chat.canFind ? "没有连上 Mac，先找手机上有的。连上后接着找全部。" : "这里只找手机上有的。Mac 上的 Herdr Link 更新后，才能找更早的内容。"
    }

    private func open(_ hit: FoundText) {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
        guard let item = chat.items.last(where: { $0.id == hit.item }) else { find.around = hit; return }
        find.isOpen = false
        memory.found = FoundPlace(item: item.id, depth: FindText.depth(find.words, in: item.text ?? ""), words: find.words)
    }

    private var field: some View {
        HStack(spacing: Space.s) {
            Image(systemName: "magnifyingglass").font(.system(size: 17, weight: .medium)).foregroundStyle(Tone.dim).accessibilityHidden(true)
            TextField("找你和助手说过的话", text: $find.query, prompt: Text("你和助手说过的话").font(TextRole.live.font).foregroundStyle(Tone.quiet))
                .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.search).focused($isWriting)
                .onSubmit { find.now() }
                .accessibilityIdentifier("findField")
            if !find.query.isEmpty {
                Button { find.query = ""; isWriting = true } label: {
                    Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim).frame(width: Size.touch, height: Size.touch)
                }
                .buttonStyle(.fade).accessibilityLabel("清空").padding(.trailing, -Space.m)
            }
        }
        .padding(.horizontal, Space.l).frame(minHeight: Size.bar)
        .floating(in: Capsule())
    }
}

/// Who said it, when, and the words.
private struct FoundRow: View, Equatable {
    let hit: FoundText
    let name: String
    let open: () -> Void

    nonisolated static func == (a: Self, b: Self) -> Bool { a.hit == b.hit && a.name == b.name }

    var body: some View {
        let who = hit.role == "user" ? "你" : name, at = hit.at.map { FeedWords.time($0) }
        Button(action: open) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Text(who).fontWeight(.semibold).foregroundStyle(hit.role == "user" ? Tone.ink : Tone.dim)
                    Spacer(minLength: 0)
                    if let at { Text(at).monospacedDigit().foregroundStyle(Tone.quiet) }
                }
                .role(.note)
                Text(FindText.shown(hit)).role(.live).lines(3).multilineTextAlignment(.leading)
            }
            .padding(.vertical, Space.m).padding(.horizontal, Margin.text)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(FoundRowStyle())
        .hairline(leading: Margin.text)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel([who, at, hit.text].compactMap { $0 }.joined(separator: "，"))
        .accessibilityAddTraits(.isButton).accessibilityAction(.default, open)
        .accessibilityIdentifier("found-\(hit.item)")
    }
}

/// On a panel the inbox's colour for a pressed row would not be seen.
private struct FoundRowStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.contentShape(Rectangle()).background(configuration.isPressed ? Tone.raised : .clear)
    }
}

/// Below the last one: what is going on, and the way on. One line and one key, always in the same place.
private struct FindEnd: View {
    let find: ChatFind
    let chat: Conversation
    /// Only for what takes longer than a moment.
    @State private var isSlow = false

    var body: some View {
        let isEmpty = find.hits.isEmpty
        VStack(alignment: .leading, spacing: 0) {
            switch find.phase {
            case .resting: words("命令和输出不在里面。输入几个词，就找同时提到它们的。").accessibilityIdentifier("findHint")
            case .searching:
                HStack(spacing: Space.s) {
                    MarkView(mark: .working)
                    words(find.isGoingBack ? "还在找更早的" : "正在找")
                    Spacer(minLength: 0)
                    key("停下", "findStop", find.stop)
                }
                .opacity(isSlow ? 1 : 0)
            case .enough: key("找更早的", "findMore", find.more)
            case .stopped:
                HStack(spacing: Space.s) {
                    words(isEmpty ? "没有找完" : "先找到这里")
                    Spacer(minLength: 0)
                    key("接着找", "findMore", find.more)
                }
            case .away: words(find.isLocal ? isEmpty ? "手机上有的里面没有" : "手机上有的都在这里了" : "没有连上 Mac，连上后接着找").accessibilityIdentifier("findAway")
            case .failed:
                HStack(spacing: Space.s) {
                    words("没有收到 Mac 的回音")
                    Spacer(minLength: 0)
                    key("再试一次", "findMore", find.more)
                }
            case .done:
                if isEmpty { words("没有找到「\(find.query.trimmingCharacters(in: .whitespacesAndNewlines))」。命令和输出不在里面。").accessibilityIdentifier("findEmpty") }
                else { words(find.isLocal ? "手机上有的都在这里了" : "都在这里了").foregroundStyle(Tone.quiet).accessibilityIdentifier("findDone") }
            }
        }
        .role(.live).foregroundStyle(Tone.dim)
        .frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
        .padding(.horizontal, Margin.text).padding(.vertical, Space.s)
        .task(id: find.phase) {
            isSlow = false
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isSlow = true }
        }
    }

    private func words(_ text: String) -> some View { Text(text).fixedSize(horizontal: false, vertical: true) }

    private func key(_ title: String, _ id: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) { Text(title).role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch) }
            .buttonStyle(.link).accessibilityIdentifier(id)
    }
}

// MARK: - What was said around it

/// A message from before what is on the phone, with its neighbours. Only to read: the
/// conversation below stays where it is.
struct AroundPanel: View {
    let hit: FoundText
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    @State private var items: [FeedItem] = []
    @State private var pages: [String: MarkdownPages.Page] = [:]
    @State private var issue: String?
    @State private var attempt = 0
    @State private var isSlow = false
    @State private var keeper = FeedKeeper()

    var body: some View {
        Group {
            if !items.isEmpty { list }
            else if let issue {
                VStack(alignment: .leading, spacing: Space.m) {
                    Text(issue).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("aroundIssue")
                    Button("再试一次") { attempt += 1 }.buttonStyle(.pill(.raised)).frame(maxWidth: 220).accessibilityIdentifier("aroundAgain")
                }
                .padding(.vertical, Space.m)
            } else { Text("正在取内容").role(.live).foregroundStyle(Tone.dim).opacity(isSlow ? 1 : 0).padding(.vertical, Space.m) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .task(id: [attempt, app.canAct ? 1 : 0]) { await load() }
        .task {
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isSlow = true }
        }
    }

    private func load() async {
        guard items.isEmpty else { return }
        let epoch = Purge.epoch
        do {
            let found = try await chat.around(hit.item)
            var ready: [String: MarkdownPages.Page] = [:]
            for item in found where item.kind == .assistant || item.kind == .plan { ready[item.id] = await MarkdownPages.prepared(Self.text(item), since: epoch) }
            guard !Task.isCancelled else { return }
            // It begins at this message, not at the end.
            keeper.hold()
            (pages, items, issue) = (ready, found, nil)
            await toWords()
        } catch is CancellationError {} catch {
            guard !Task.isCancelled else { return }
            if case LinkIssue.outdated = error { issue = "会话更新过了，回去再找一次" } else { issue = app.canAct ? "没有取到这条消息" : "没有连上 Mac，连上后再看" }
        }
    }

    /// The message can be longer than the page, or have the words where they are not shown.
    private func toWords() async {
        let since = CACurrentMediaTime()
        for _ in 0..<14 {
            try? await Task.sleep(for: .milliseconds(30))
            guard !Task.isCancelled, FingerWatch.rest > CACurrentMediaTime() - since else { return }
            // Near its beginning they are in sight already.
            guard let room = keeper.room, let depth = keeper.depth(ofWordsIn: "hit"), depth > room * 0.3 else { continue }
            keeper.show("hit", below: depth - room * 0.3, animated: false)
        }
        guard let item = items.first(where: { $0.id == hit.item }), let page = pages[hit.item],
              let all = FoundWords.hidden(memory.find.words, in: page, of: item.text ?? "") else { return }
        memory.reading = all
    }

    private static func text(_ item: FeedItem) -> String { item.kind == .plan ? FeedWords.plan(item.text ?? "").body : item.text ?? "" }

    private var list: some View {
        ScrollViewReader { scroll in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    FeedProbe(keeper: keeper).frame(width: 0, height: 0)
                    ForEach(items) { item in
                        AroundRow(item: item, page: pages[item.id], isHit: item.id == hit.item, memory: memory)
                            .environment(\.foundWords, item.id == hit.item ? memory.find.words : [])
                            .background(alignment: .top) { if item.id == hit.item { FeedProbe(keeper: keeper, name: "hit").frame(height: 0).accessibilityHidden(true) } }
                            .padding(.bottom, Space.xl).id(item.id)
                    }
                }
                .padding(.top, Space.xs)
            }
            .onAppear { scroll.scrollTo(hit.item, anchor: .top) }
        }
        .environment(\.feedKeeper, keeper)
        .padding(.bottom, -Space.l)
        .accessibilityIdentifier("around")
    }
}

private struct AroundRow: View {
    let item: FeedItem
    let page: MarkdownPages.Page?
    let isHit: Bool
    let memory: FeedMemory
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: Space.xs) {
            if let at = item.at, isHit || item.kind == .user { Text(FeedWords.time(at)).role(.note).monospacedDigit().foregroundStyle(Tone.quiet)
                .frame(maxWidth: .infinity, alignment: item.kind == .user ? .trailing : .leading) }
            content
        }
        // The one that was looked for. The others are only there to understand it.
        .opacity(isHit ? 1 : 0.72)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private var content: some View {
        switch item.kind {
        case .user:
            let text = FeedWords.ask(FileMarks.split(item.text ?? "").text).text
            let words = LinkWords.text(text.isEmpty ? "图片或文件" : text, shown: PathWords.home)
            Text(words).role(.asked).foregroundStyle(Tone.ink)
                .fixedSize(horizontal: false, vertical: true).textSelection(.enabled).marksWords(words, .asked)
                .padding(.horizontal, 15).padding(.vertical, 9).background(Tone.raised, in: RoundedRectangle.soft(20))
                .padding(.leading, 48).frame(maxWidth: .infinity, alignment: .trailing)
        case .assistant, .plan:
            VStack(alignment: .leading, spacing: Space.xs) {
                if item.kind == .plan { Text(FeedWords.plan(item.text ?? "").title).role(.section).foregroundStyle(Tone.ink) }
                if let page { MarkdownView(text: item.text ?? "", prepared: page, ground: Tone.surface) { memory.reading = $0 } }
                if item.clipped == true { Text(FeedWords.remainder).role(.note).foregroundStyle(Tone.dim) }
            }
        case .tool:
            HStack(spacing: Space.s) { ToolIcon(tool: item.tool ?? .other); StepWords(items: [item]) }
        case .edit:
            HStack(spacing: Space.s) { ToolIcon(tool: .edit); ChangeLine(change: FeedWords.change([item])) }
        case .question: Text((item.questions ?? []).map { [$0.title, $0.answer].compactMap { $0 }.joined(separator: " ") }.joined(separator: "\n")).role(.live).foregroundStyle(Tone.dim)
        case .notice, .worker: Text(item.text ?? item.label ?? "").role(.live).foregroundStyle(Tone.dim)
        }
    }
}

/// A soft light behind the message that was looked for. It goes by itself.
struct FoundGlow: View {
    @State private var isGone = false
    @Environment(\.accessibilityReduceMotion) private var reduced
    var body: some View {
        RoundedRectangle.soft(Radius.option).fill(Tone.raised).padding(.horizontal, -10).padding(.vertical, -8)
            .opacity(isGone ? 0 : 0.8).allowsHitTesting(false).accessibilityHidden(true)
            .task {
                try? await Task.sleep(for: .milliseconds(1_400))
                withAnimation(reduced ? nil : .easeOut(duration: 0.7)) { isGone = true }
            }
    }
}

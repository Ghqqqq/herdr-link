import SwiftUI

extension View {
    /// The list of old conversations rises in this column when `History` says so.
    /// Attach it to the outermost view of a screen.
    func showsHistory() -> some View { modifier(HistoryHost()) }
}

private struct HistoryHost: ViewModifier {
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    func body(content: Content) -> some View {
        content.panel("接着以前的", isPresented: Binding { app.history.column == pane.column } set: { if !$0 { app.history.close() } }, fills: true) { HistoryPanel() }
    }
}

/// Everything that was ever talked about with the three assistants, newest first.
/// Search and filter stand at the bottom, where the thumb is.
private struct HistoryPanel: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        let history = app.history, chats = history.chats
        let separate = history.agent == nil && app.launches.commonAccess(on: history.store) == nil
        ScrollViewReader { scroll in
            ScrollView {
                LazyVStack(spacing: 0) {
                    HistoryStart().id("top")
                    ForEach(chats) { chat in
                        HistoryRow(chat: chat, access: separate ? app.launches.access(for: chat.agent, on: history.store) : nil,
                                   isOpening: history.opening == chat.ref, isWaiting: history.opening != nil) {
                            // What comes of it needs the room of the keyboard.
                            UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
                            history.open(chat, app: app)
                        }
                        .equatable()
                        .onAppear { history.reached(chat) }
                    }
                    HistoryEnd()
                }
            }
            // Another list begins at its beginning, not where the last one was left.
            .onChange(of: history.searches) { scroll.scrollTo("top", anchor: .top) }
        }
        .scrollDismissesKeyboard(.interactively)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: Space.s) {
                if let refusal = history.refusal { HistoryRefusal(refusal: refusal).transition(.opacity) }
                HistoryBar()
            }
            .padding(.horizontal, Margin.bar)
            .background { EdgeFade(edge: .bottom, color: Tone.surface).padding(.top, -20).ignoresSafeArea() }
        }
        // The rows go from edge to edge, as in the inbox.
        .padding(.horizontal, -Margin.text)
        .padding(.bottom, -Space.l)
        .onChange(of: app.history.store.accepts) { _, accepts in if accepts { history.again() } }
    }
}

/// How the tapped one will start. While the Mac is away the same place says so.
private struct HistoryStart: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if app.store.several {
                MacPills(chosen: app.history.store, isLocked: app.history.opening != nil) { app.history.look(at: $0) }.padding(.horizontal, Space.xs).padding(.bottom, Space.xs)
            }
            // The animals below say it only to those who know them.
            if let only = app.history.agent {
                HStack(spacing: Space.m) {
                    Text("只列 \(Words.agent(only)) 的对话").role(.live).foregroundStyle(Tone.dim).lineLimit(1).minimumScaleFactor(0.7).accessibilityIdentifier("historyOnly")
                    Spacer(minLength: 0)
                    Button("看全部") { app.history.agent = nil; Haptic.tick.play() }
                        .role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch).buttonStyle(.link).accessibilityIdentifier("historyAll")
                }
                .padding(.horizontal, Space.s)
            }
            ZStack(alignment: .leading) {
                if app.history.store.isAway {
                    row.hidden()
                    VStack(alignment: .leading, spacing: 0) {
                        Text(app.store.several ? "没有连上 \(app.store.title(app.history.store))" : "没有连上 Mac").role(.liveStrong).foregroundStyle(Tone.ink)
                        Text(app.history.chats.isEmpty ? "连上后就能看到以前的对话" : "这是上次看到的，连上后才能接着聊").role(.note).foregroundStyle(Tone.dim)
                    }
                    .padding(.horizontal, Space.s).accessibilityElement(children: .combine).accessibilityIdentifier("historyOffline")
                } else { row }
            }
        }
        .padding(.horizontal, Space.m).padding(.bottom, Space.xs)
        .hairline()
    }

    @ViewBuilder private var row: some View {
        let mac = app.history.store
        if let kind = app.history.agent {
            AccessRow(access: Binding { app.launches.access(for: kind, on: mac) } set: { app.launches.choose($0, for: kind, on: mac) }, agent: kind)
        } else {
            let access = app.launches.commonAccess(on: mac)
            let name = access.map(Launches.name) ?? "跟随 Mac"
            let note = access == .full ? "不再询问权限，信任文件夹，Codex 不用沙盒" :
                access == .ask ? Launches.meaning(.ask, for: .claude) : "每个助手的启动方式写在对话旁"
            StartRow(symbol: access == .full ? "lock.open" : "lock", name: name, note: note, sign: "arrow.left.arrow.right") {
                app.launches.changeCommonAccess(on: mac)
                Haptic.tick.play()
            }
            .accessibilityLabel("启动方式，\(name)").accessibilityIdentifier("access")
        }
    }
}

private struct HistoryRow: View, Equatable {
    let chat: PastChat
    let access: LaunchAccess?
    let isOpening: Bool
    /// Another one is on its way.
    let isWaiting: Bool
    let open: () -> Void
    @Environment(\.dynamicTypeSize) private var type

    nonisolated static func == (a: Self, b: Self) -> Bool { a.chat == b.chat && a.access == b.access && a.isOpening == b.isOpening && a.isWaiting == b.isWaiting }

    var body: some View {
        // One that is open in a session can be reached without its folder.
        let gone = chat.gone == true && chat.open == nil
        let last = RowText.answer(chat.preview)
        let title = RowText.saysNothing(chat.title, chat.agent) ? Words.agent(chat.agent) : chat.title
        Button(action: open) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: chat.agent, pose: isOpening ? .a : .rest, fog: gone).padding(.top, 2)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(title).role(.nameRead).foregroundStyle(gone ? Tone.dim : Tone.ink).lines(1)
                        Spacer(minLength: 0)
                        // Very large text needs the whole width for the name.
                        if !type.isAccessibilitySize { Text(Words.ago(chat.at)).role(.live).monospacedDigit().foregroundStyle(Tone.quiet).layoutPriority(1) }
                    }
                    if isOpening || !last.isEmpty {
                        Text(isOpening ? "正在打开" : last).role(.live).foregroundStyle(gone ? Tone.quiet : Tone.dim).lines(1)
                    }
                    footer(gone).role(.note).foregroundStyle(Tone.quiet).lines(1)
                    if type.isAccessibilitySize { Text(Words.ago(chat.at)).role(.note).foregroundStyle(Tone.quiet) }
                }
            }
            .padding(.vertical, Space.m).padding(.horizontal, Margin.text)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(HistoryRowStyle())
        .disabled(isWaiting).opacity(isWaiting && !isOpening ? 0.45 : 1)
        .hairline(leading: 68)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
        .accessibilityIdentifier("chat-\(title)")
    }

    private func footer(_ gone: Bool) -> Text {
        var place = "\(Words.agent(chat.agent)) \(Words.at(chat.place))"
        if gone { return Text("目录已经不在了，\(place)") }
        if let access { place = "\(Launches.name(access))，\(place)" }
        guard chat.open != nil else { return Text(place) }
        return Text("\(Text("开着").fontWeight(.semibold).foregroundStyle(Tone.ink))，\(place)")
    }
}

/// On a panel the inbox's colour for a pressed row would not be seen.
private struct HistoryRowStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.contentShape(Rectangle()).background(configuration.isPressed ? Tone.raised : .clear)
    }
}

/// Below the last row: more is coming, nothing was found, or it did not work.
private struct HistoryEnd: View {
    private struct Sight: Equatable { var count: Int, isReady: Bool }

    @Environment(AppModel.self) private var app
    /// Only for what takes longer than a moment.
    @State private var isSlow = false

    var body: some View {
        let history = app.history, isEmpty = history.chats.isEmpty
        VStack(alignment: .leading, spacing: Space.m) {
            switch history.phase {
            // The top of the list says that the Mac is away.
            case .loading,
                 .failed where !app.history.store.accepts:
                if !app.history.store.isAway { Text(isEmpty ? "正在 Mac 上找" : "正在取更早的").opacity(isSlow ? 1 : 0) }
            case .ready where isEmpty:
                Text(nothing(history)).accessibilityIdentifier("historyEmpty")
                if history.agent != nil { Button("看全部助手的") { history.agent = nil }.buttonStyle(.pill(.raised)) }
            case .failed:
                Text("没有收到 Mac 的回音")
                Button("再试一次") { history.again() }.buttonStyle(.pill(.raised)).accessibilityIdentifier("historyAgain")
            case .ready: EmptyView()
            }
        }
        .role(.live).foregroundStyle(Tone.dim)
        .frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
        .padding(.horizontal, Margin.text).padding(.vertical, Space.m)
        .task(id: history.phase) {
            isSlow = false
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isSlow = true }
        }
        // In sight, although the last page is there: the list is still too short.
        .task(id: Sight(count: history.chats.count, isReady: history.phase == .ready)) { history.more() }
    }

    /// What the Mac looks through.
    static let scope = "标题、目录和对话首尾"

    private func nothing(_ history: History) -> String {
        let query = history.query.trimmingCharacters(in: .whitespacesAndNewlines)
        if history.week != nil { return query.isEmpty ? "上周没有对话" : "上周没有找到「\(query)」" }
        return query.isEmpty ? "这里还没有以前的对话" : "没有找到「\(query)」。这里只找\(Self.scope)。"
    }
}

/// Looks for words, and shows only one assistant.
private struct HistoryBar: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        @Bindable var history = app.history
        HStack(spacing: Space.s) {
            HStack(spacing: Space.s) {
                Image(systemName: "magnifyingglass").font(.system(size: 17, weight: .medium)).foregroundStyle(Tone.dim)
                TextField("找以前的对话，\(HistoryEnd.scope)", text: $history.query, prompt: Text(HistoryEnd.scope).font(TextRole.live.font).foregroundStyle(Tone.hint))
                    .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.done)
                    .accessibilityIdentifier("historySearch")
                if !history.query.isEmpty {
                    Button { history.query = "" } label: {
                        Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim).frame(width: Size.touch, height: Size.touch)
                    }
                    .buttonStyle(.fade).accessibilityLabel("清空").padding(.trailing, -Space.m)
                }
            }
            .padding(.horizontal, Space.l).frame(minHeight: Size.bar)
            .floating(in: Capsule())
            HStack(spacing: 0) {
                Button {
                    history.week = history.week == nil ? History.lastWeek() : nil
                    Haptic.tick.play()
                } label: {
                    Text("上周").role(.note).foregroundStyle(history.week == nil ? Tone.dim : Tone.ink)
                        .lineLimit(1).minimumScaleFactor(0.7).frame(width: Size.touch, height: Size.touch)
                        .background(history.week == nil ? .clear : Tone.raised, in: Circle())
                }
                .buttonStyle(.fade).accessibilityLabel("只看上周")
                .accessibilityAddTraits(history.week == nil ? [] : .isSelected).accessibilityIdentifier("historyLastWeek")
                ForEach([AgentKind.claude, .codex, .agy], id: \.self) { kind in choice(kind) }
            }
            .padding(.horizontal, 3).frame(height: Size.bar)
            .floating(in: Capsule(), interactive: true)
        }
    }

    private func choice(_ kind: AgentKind) -> some View {
        let history = app.history, selected = history.agent == kind
        return Button { history.agent = selected ? nil : kind; Haptic.tick.play() } label: {
            AnimalView(kind: kind, pose: .look, cell: 2)
                .opacity(selected || history.agent == nil ? 1 : 0.4)
                .frame(width: Size.touch, height: Size.touch)
                .background(selected ? Tone.raised : .clear, in: Circle())
        }
        .buttonStyle(.fade)
        .accessibilityLabel("只看 \(Words.agent(kind))").accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("only-\(kind.rawValue)")
    }
}

/// Why it did not open, and what can be done now. Close to the thumb, and there
/// also when the list has changed below it.
private struct HistoryRefusal: View {
    let refusal: History.Refusal
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            VStack(alignment: .leading, spacing: 2) {
                Text(refusal.chat.title).role(.name).foregroundStyle(Tone.ink).lines(1)
                Text(refusal.reason).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("historyIssue")
            }
            HStack(spacing: Space.s) {
                if refusal.way != .list { Button("知道了") { Motion.strip.run { app.history.refusal = nil } }.buttonStyle(.pill(.raised)) }
                Button(way, action: go).buttonStyle(.pill(.ink)).accessibilityIdentifier("historyWay")
            }
        }
        .padding(Space.l)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.ground, in: RoundedRectangle.soft(Radius.card))
        .accessibilityElement(children: .contain)
    }

    private var way: String {
        switch refusal.way {
        case .again: return "再试一次"
        case .new: return "开个新的"
        case .list: return "回列表"
        case .sessions: return "看会话列表"
        }
    }

    private func go() {
        switch refusal.way {
        case .again: app.history.open(refusal.chat, app: app)
        case .list: Motion.strip.run { app.history.refusal = nil }
        case .new:
            app.history.close()
            app.launches.openPanel(for: refusal.chat.agent, on: app.history.store, in: pane.column)
        case .sessions: app.history.close()
        }
    }
}

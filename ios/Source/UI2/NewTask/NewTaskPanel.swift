import SwiftUI

/// First the task, then who does it and where. One tap sends all of it.
struct NewTaskPanel: View {
    /// The session from which the panel was opened: the task starts in its folder.
    var here: SessionID?
    /// The Mac that it is about, whatever session is open.
    var on: AppStore?
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @State private var focus = EditorFocus()
    /// Fixed from the moment the panel opens. News from the Mac never move it.
    @State private var folder: Launches.Folder?
    /// Where the last task started, when no session is there any more. Until the user has chosen.
    @State private var lost: String?
    /// Why the Mac did not take the task at once. The text is still here then.
    @State private var refusal: String?
    @State private var asking: Launches.FirstCommand?
    @State private var isFinding = false
    /// The panel for model and effort lies over this one.
    @State private var isTuning = false
    @Environment(\.dynamicTypeSize) private var type
    /// More than a menu can show at a glance.
    private static let many = 9

    /// What is asked for again when one of them changes.
    private struct Wish: Equatable { var mac: String, agent: AgentKind? }

    var body: some View {
        // Very large text: the last line with the start key stays above the keyboard and
        // the rest goes by behind it. A phone on its side has no room for that.
        let keepsStart = type.isAccessibilitySize && pane.size.height > 500
        VStack(spacing: Space.s) {
            FitHeight {
                ScrollView { content(keepsStart).padding(.horizontal, Margin.text).padding(.bottom, keepsStart ? 0 : Space.l) }
                    .scrollBounceBehavior(.basedOnSize)
                    .overlay(alignment: .bottom) {
                        // What goes by behind the start key ends softly.
                        LinearGradient(colors: [Tone.surface.opacity(0), Tone.surface], startPoint: .top, endPoint: .bottom)
                            .frame(height: 18).opacity(keepsStart ? 1 : 0).allowsHitTesting(false)
                    }
            }
            if keepsStart { startLine.accessibilityHidden(isFinding || isTuning).padding(.horizontal, Margin.text).padding(.bottom, Space.l) }
        }
        .overlay { if keepsStart { pageAbove.padding(.horizontal, Margin.text).padding(.bottom, Space.l).background(isFinding || isTuning ? Tone.surface : .clear) } }
        .accessibilityHidden(asking != nil)
        .overlay {
            if let asking {
                ZStack {
                    Tone.surface
                    CommandPanel(items: [], asking: asking.command, room: pane.size.height, choose: { _ in }) { yes in
                        self.asking = nil
                        if yes, asking == app.launches.question(app.launches.agent, on: mac) { start(asking) }
                    }
                    .accessibilityAction(.escape) { self.asking = nil }
                }
            }
        }
        .motion(.strip, value: isFinding)
        .motion(.strip, value: isTuning)
        // So that the list is there before anybody asks for it.
        .task(id: Wish(mac: mac.scope, agent: mac.accepts ? app.launches.agent : nil)) { if mac.accepts { await app.launches.engines.load(app.launches.agent) } }
        .task(id: Wish(mac: mac.scope, agent: mac.accepts ? .shell : nil)) { await mac.askLook() }
        // In the same movement as the panel, not after it.
        .onAppear {
            app.launches.begin(on: on, from: here ?? app.store.focus)
            fix()
            // When the task has come back, the folder is next, not the text.
            if app.launches.agent != .shell, !app.launches.mustChoose { focus.focusWhenReady() }
        }
        // Opened before the Mac has said what there is.
        .onChange(of: mac.sessions.isEmpty) { fix() }
        .onChange(of: app.launches.draft) { refusal = nil; asking = nil }
        .onChange(of: folder) { refusal = nil }
        // Nothing may be typed into a field that cannot be seen.
        .onChange(of: app.launches.agent) { _, agent in if agent == .shell { focus.dismiss() } else { focus.focus() } }
    }

    /// Where it starts. Everything below is about this one.
    private var mac: AppStore { app.launches.mac }
    private var folders: [Launches.Folder] { Launches.folders(mac.sessions) }
    private var place: Launches.Folder { folder ?? opening }
    private var isThere: Bool { !app.launches.mustChoose && Launches.isThere(place, mac.sessions) }
    private var isBlank: Bool { app.launches.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    /// Why the text cannot be sent as it is.
    private var issue: String? { isBlank || app.launches.agent == .shell ? nil : InputRule.issue(app.launches.draft, submit: true) }

    private func content(_ keepsStart: Bool) -> some View {
        @Bindable var launches = app.launches
        let agent = launches.agent, place = place, isThere = isThere, blank = isBlank
        // One more line has to fit above the keyboard of a low screen.
        let hasEngine = mac.abilities.contains("engine"), isLow = hasEngine && pane.size.height < 720
        return VStack(alignment: .leading, spacing: isLow ? Space.s : Space.m) {
            if app.store.several, !isTight { MacPills(chosen: mac, choose: go) }
            // The editor stays while a shell is chosen, and with it the text.
            MessageEditor(text: $launches.draft, focus: focus, placeholder: isLow ? "想让它做什么" : "想让它做什么，也可以先不写", maxLines: 6, id: "taskDraft")
                .padding(.horizontal, Space.l)
                .frame(minHeight: isLow ? 50 : 76, alignment: .top)
                .opacity(agent == .shell ? 0 : 1)
                .overlay(alignment: .topLeading) {
                    if agent == .shell {
                        Text("打开一个空的终端，命令在里面输入。").role(.said).foregroundStyle(Tone.dim)
                            .padding(.horizontal, Space.l).padding(.vertical, 13).transition(.opacity)
                    }
                }
                .background(Tone.raised, in: RoundedRectangle.soft(Radius.option))
                .contentShape(Rectangle())
                .onTapGesture { if agent != .shell { focus.focus() } }
                // In the free corner of the empty field, so that it takes no room from the rest.
                .overlay(alignment: .bottomTrailing) { if offersHistory(blank), !type.isAccessibilitySize { historyKey.padding(.trailing, Space.l) } }
            if let issue = issue ?? refusal ?? (isThere ? nil : missing(place)) {
                Text(issue).role(.note).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("taskIssue")
            }
            HStack(spacing: Space.xs) {
                ForEach([AgentKind.claude, .codex, .agy, .shell], id: \.self) { kind in choice(kind, isLow: isLow) }
            }
            // Both keep their place for a shell, so that nothing jumps below the finger.
            let rows = VStack(spacing: 0) {
                // Very large text shows one of them without scrolling: what the assistant may do.
                if hasEngine, !keepsStart { engineRow(agent) }
                AccessRow(access: $launches.access, agent: agent == .shell ? .claude : agent)
                if hasEngine, keepsStart { engineRow(agent) }
            }
            if agent == .shell { rows.hidden() } else { rows }
            if !keepsStart { startLine }
            // Very large text fills the field, and nothing may push the start key further down.
            if offersHistory(blank), type.isAccessibilitySize { historyKey }
        }
        .motion(.strip, value: agent == .shell)
        .accessibilityHidden(isFinding || isTuning)
        .overlay { if !keepsStart { pageAbove } }
    }

    /// The start key has to stay above the keyboard of a low screen. Then the Macs are a menu
    /// beside the folder, which says the chosen one.
    private var isTight: Bool { app.store.several && pane.size.height < 720 }

    private func go(to next: AppStore) {
        // Unfinished Pinyin belongs to the text that is on the screen, not to the next one.
        focus.commit()
        guard !focus.isMarked else { return }
        app.launches.turn(to: next)
        // Its folders are other ones.
        folder = nil
        refusal = nil
        lost = nil
        fix()
    }

    private var macKey: some View {
        let macs = app.store.all, names = macs.map(app.store.title)
        return StillMenu(state: [names, mac.scope]) {
            Picker("Mac", selection: Binding { mac.scope } set: { scope in if let next = macs.first(where: { $0.scope == scope }) { go(to: next); Haptic.tick.play() } }) {
                ForEach(Array(macs.enumerated()), id: \.element.scope) { index, one in Text(names[index]).tag(one.scope) }
            }
        } face: {
            Image(systemName: "desktopcomputer").font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.ink)
                .frame(width: Size.button, height: Size.button).background(Tone.raised, in: Circle()).contentShape(Circle())
        }
        .equatable()
        .accessibilityLabel("Mac").accessibilityValue(app.store.title(mac)).accessibilityIdentifier("onMac")
    }

    /// Where it starts, and the key. One line also with very large text.
    private var startLine: some View {
        let launches = app.launches, agent = launches.agent, folders = folders, place = place, isThere = isThere
        return HStack(spacing: Space.s) {
            if isTight { macKey }
            if folders.count > Self.many {
                Button { isFinding = true } label: { folderLabel(place, isThere, detail(place)) }.buttonStyle(.fade)
                    .accessibilityLabel(spoken(place, isThere)).accessibilityIdentifier("folder")
            } else {
                let options = folders.map { folder in
                    Option(folder: folder, sessions: Launches.unclear(folder, mac.sessions).map { .init(folder: Launches.Folder($0), name: Self.beside(app.actions.title($0))) })
                }
                let detail = detail(place)
                StillMenu(state: [options, place, isThere, detail, type]) { choices(options, isThere ? place : nil) } face: { folderLabel(place, isThere, detail) }
                    .equatable()
                    .accessibilityLabel(spoken(place, isThere)).accessibilityIdentifier("folder")
            }
            Button {
                if let question = launches.question(agent, on: mac) {
                    focus.dismiss()
                    asking = question
                } else { start(nil) }
            } label: { Text(startLabel(agent, isBlank: isBlank)).lineLimit(1).minimumScaleFactor(0.5) }
            .buttonStyle(.pill(.ink))
            .disabled(!mac.accepts || !isThere || focus.isMarked || issue != nil)
            .accessibilityIdentifier("startTask")
        }
        // Two keys side by side: with larger text neither could be read to its end.
        .dynamicTypeSize(...DynamicTypeSize.accessibility2)
    }

    private func start(_ confirmed: Launches.FirstCommand?) {
        if let reason = app.launches.start(app.launches.agent, in: place, from: pane.column, confirmed: confirmed, app: app) {
            refusal = reason
        } else {
            focus.dismiss()
            done()
        }
    }

    /// Folders, or model and effort: they lie over the panel, which keeps its size.
    @ViewBuilder private var pageAbove: some View {
        if isFinding {
            FolderFinder(folders: folders, sessions: mac.sessions, chosen: isThere ? place : nil, title: app.actions.title,
                         search: mac.hasHistory ? { look(for: $0) } : nil, terminal: mac.accepts ? { goThere() } : nil) { choice in
                if let choice { choose(choice) }
                // The keyboard goes back to the task before the field is gone.
                if app.launches.agent != .shell { focus.focus() }
                isFinding = false
            }
            .transition(.opacity)
        } else if isTuning {
            EngineSheet(kind: app.launches.agent) {
                isTuning = false
                focus.focus()
            }
            .transition(.opacity)
        }
    }

    /// A conversation from before goes on in its folder, whether anybody is there or not.
    private func look(for name: String) {
        focus.dismiss()
        done()
        app.history.show(in: pane.column, of: mac, looking: name)
    }

    /// No session has been there yet: a terminal can go to every folder, and is one itself then.
    private func goThere() {
        app.launches.chose()
        refusal = app.launches.start(.shell, in: .home, on: mac, from: pane.column, usesDraft: false, app: app)
        if refusal == nil { done() } else { isFinding = false }
    }

    private func engineRow(_ kind: AgentKind) -> some View {
        let choice = app.launches.engines.choice(for: kind), name = choice.isEmpty ? "跟随 Mac" : choice.words("跟随 Mac")
        return StartRow(symbol: "cpu", name: name, note: choice.isEmpty ? app.launches.macEngine(kind) : "以后从手机新建都这样", sign: "chevron.up.chevron.down") {
            // Nothing may be typed into a field that cannot be seen.
            focus.dismiss()
            isTuning = true
        }
        .accessibilityLabel("模型，\(name)").accessibilityIdentifier("engine")
    }

    /// Until the user has begun to write something new.
    private func offersHistory(_ blank: Bool) -> Bool { mac.hasHistory && blank && app.launches.agent != .shell }

    private var historyKey: some View {
        Button {
            focus.dismiss()
            done()
            app.history.show(in: pane.column, of: mac)
        } label: {
            Label("接着以前的", systemImage: "clock.arrow.circlepath").role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch)
        }
        .buttonStyle(.link).accessibilityIdentifier("taskHistory")
    }

    /// The session that it is about.
    private var begun: SessionID? { [here ?? app.store.focus].compactMap { $0 }.first { app.store.of($0) === mac } }
    private var opening: Launches.Folder { Launches.start(folders, sessions: mac.sessions, here: begun, last: app.launches.lastFolder) }

    private func fix() {
        guard folder == nil, !app.launches.mustChoose, !mac.sessions.isEmpty else { return }
        folder = opening
        if !mac.sessions.contains(where: { $0.id == begun }), let last = app.launches.lastFolder, Launches.isLost(last, folders) { lost = last.title }
    }

    private func choose(_ option: Launches.Folder) {
        folder = option
        refusal = nil
        lost = nil
        app.launches.chose()
    }

    /// Why there is no choice any more.
    private func missing(_ place: Launches.Folder) -> String {
        app.launches.mustChoose || mac.sessions.contains { $0.id == place.like } ? Launches.moved : "那个会话已经关闭，请重新选目录"
    }

    /// What the key does: a task begins, or somebody only comes and listens.
    private func startLabel(_ agent: AgentKind, isBlank: Bool) -> String {
        if mac.accepts { return agent == .shell ? "打开终端" : isBlank ? "直接打开" : "开始" }
        // The first moment after coming back to the app.
        return mac.isAway ? "连上后才能新建" : "正在连接"
    }

    /// Which of several folders with this name it is.
    private func detail(_ place: Launches.Folder) -> String? {
        if let lost { return "上次的 \(lost) 没开着" }
        if isTight { return app.store.title(mac) }
        if let parent = place.parent { return Self.inside(parent) }
        guard let card = Launches.unclear(place, mac.sessions).first(where: { $0.id == place.like }) else { return nil }
        return Self.beside(app.actions.title(card))
    }

    fileprivate static func inside(_ parent: String) -> String { "在 \(parent) 里" }
    fileprivate static func beside(_ title: String) -> String { "和「\(title)」在同一个目录" }

    private func spoken(_ place: Launches.Folder, _ isThere: Bool) -> String {
        isThere ? "目录，" + [place.title, detail(place)].compactMap { $0 }.joined(separator: "，") : "目录，还没有选"
    }

    /// A folder to choose. When the Mac did not say whether equal names are one folder or
    /// several, the sessions in them are asked for.
    private struct Option: Hashable, Identifiable {
        struct Session: Hashable, Identifiable {
            var folder: Launches.Folder
            var name: String
            var id: String { folder.id }
        }
        var folder: Launches.Folder
        var sessions: [Session]
        var id: String { folder.id }
    }

    @ViewBuilder private func choices(_ options: [Option], _ place: Launches.Folder?) -> some View {
        ForEach(options) { option in
            let folder = option.folder
            if option.sessions.isEmpty {
                Toggle(isOn: chosen(place.map(folder.isSame) ?? false, folder)) {
                    Text(folder.title)
                    if let parent = folder.parent { Text("在 \(parent) 里") }
                }
            } else {
                Menu(folder.title) {
                    ForEach(option.sessions) { session in Toggle(session.name, isOn: chosen(session.id == place?.like, session.folder)) }
                }
            }
        }
    }

    private func chosen(_ isOn: Bool, _ option: Launches.Folder) -> Binding<Bool> {
        Binding { isOn } set: { _ in choose(option) }
    }

    private func folderLabel(_ place: Launches.Folder, _ isThere: Bool, _ detail: String?) -> some View {
        HStack(spacing: 6) {
            // Large text needs the room for the name.
            if !type.isAccessibilitySize {
                Image(systemName: place.like == nil ? "house" : "folder").font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.dim)
            }
            VStack(alignment: .leading, spacing: 0) {
                // Without a second line for it the name says itself which of two it is.
                let says = type.isAccessibilitySize || detail != place.parent.map(Self.inside)
                Text(isThere ? says ? place.told : place.title : "选目录").role(.liveStrong).foregroundStyle(Tone.ink).lineLimit(1).truncationMode(.middle)
                // Inside of the button, so that the panel is as high for every folder.
                // Very large text cuts it to nothing. The menu and VoiceOver say it.
                if isThere, !type.isAccessibilitySize, let detail {
                    Text(detail).font(.caption2).foregroundStyle(Tone.dim).lineLimit(1).truncationMode(.middle)
                        .frame(maxWidth: 140, alignment: .leading).fixedSize(horizontal: true, vertical: false)
                }
            }
            Image(systemName: "chevron.up.chevron.down").font(.system(.caption2, weight: .semibold)).foregroundStyle(Tone.dim)
        }
        .padding(.horizontal, 14).frame(minHeight: Size.button).background(Tone.raised, in: Capsule())
        .contentShape(Capsule())
    }

    private func choice(_ kind: AgentKind, isLow: Bool) -> some View {
        let selected = kind == app.launches.agent
        return Button { app.launches.agent = kind; Haptic.tick.play() } label: {
            VStack(spacing: 6) {
                AnimalView(kind: kind, pose: selected ? .look : .rest)
                Text(kind == .claude ? "Claude" : Words.agent(kind)).role(.note).fontWeight(selected ? .semibold : .regular)
                    .foregroundStyle(selected ? Tone.ink : Tone.dim).lineLimit(1).minimumScaleFactor(0.6)
                    // Four names side by side: beyond this size they would only be cut off.
                    .dynamicTypeSize(...DynamicTypeSize.accessibility1)
            }
            .frame(maxWidth: .infinity).padding(.vertical, isLow ? 6 : 10).padding(.horizontal, 2)
            .background(selected ? Tone.raised : .clear, in: RoundedRectangle.soft(Radius.option))
        }
        .buttonStyle(.fade)
        .accessibilityLabel(Words.agent(kind))
        .accessibilityAddTraits(selected ? .isSelected : [])
        .accessibilityIdentifier("agent-\(kind.rawValue)")
    }
}

/// Model and effort for the next start, over the panel, which keeps its size.
private struct EngineSheet: View {
    let kind: AgentKind
    let done: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        let engines = app.launches.engines, models = engines.models[kind]
        VStack(alignment: .leading, spacing: 0) {
            BackLine(title: "\(Words.agent(kind)) 的模型", id: "engineBack", act: done)
            ScrollView {
                EnginePicker(models: models, current: engines.choice(for: kind),
                             follow: .init(name: "跟随 Mac", note: app.launches.macEngine(kind), model: app.launches.mac.look?.start(kind).model),
                             issue: app.launches.mac.isSilent ? "连上 Mac 后才能选" : models == nil && engines.failed.contains(kind) ? "没有收到 Mac 的回音" : nil,
                             retry: app.launches.mac.accepts ? { Task { await engines.load(kind) } } : nil) { engines.choose($0, for: kind) }
            }
            .scrollIndicators(.hidden)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
    }
}

/// The way back from a page that lies over a panel.
struct BackLine: View {
    let title: String
    let id: String
    let act: () -> Void
    var body: some View {
        Button(action: act) {
            HStack(spacing: Space.s) {
                Image(systemName: "chevron.left").font(.system(.subheadline, weight: .semibold))
                Text(title).role(.name).lineLimit(1).minimumScaleFactor(0.7)
                Spacer(minLength: 0)
            }
            .foregroundStyle(Tone.ink).frame(minHeight: Size.touch).contentShape(Rectangle())
        }
        .buttonStyle(.fade).accessibilityLabel("返回").accessibilityValue(title).accessibilityIdentifier(id)
    }
}

extension View {
    /// Opens the panel of a new task again when the Mac has refused it because the
    /// folder had moved. Never over something else: `isFree`, nothing else is open.
    func reopensTask(isFree: Bool, open: @escaping (AppStore?) -> Void) -> some View { modifier(TaskComeback(isFree: isFree, open: open)) }
}

private struct TaskComeback: ViewModifier {
    let isFree: Bool
    let open: (AppStore?) -> Void
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    func body(content: Content) -> some View {
        content.onChange(of: app.launches.comeback) { _, column in
            guard column == pane.column, isFree, pane.isShown else { return }
            open(app.launches.resume())
        }
    }
}

/// Many folders: type a few letters. Lies over the panel, which keeps its size.
private struct FolderFinder: View {
    let folders: [Launches.Folder]
    let sessions: [SessionCard]
    let chosen: Launches.Folder?
    let title: (SessionCard) -> String
    /// Ways on when it is not there. Nil: this Mac cannot do that now.
    let search: ((String) -> Void)?
    let terminal: (() -> Void)?
    let choose: (Launches.Folder?) -> Void
    @State private var text = ""
    @FocusState private var focused: Bool

    private struct Line: Identifiable {
        var folder: Launches.Folder
        var detail: String?
        var isChosen: Bool
        var name: String
        var id: String { folder.id }
    }

    /// One line for each folder. When the Mac does not say whether equal names are
    /// one folder, one for each session.
    private var lines: [Line] {
        Launches.find(text, in: folders).flatMap { folder -> [Line] in
            let unclear = Launches.unclear(folder, sessions)
            if unclear.isEmpty {
                return [Line(folder: folder, detail: folder.parent.map { "在 \($0) 里" }, isChosen: chosen.map(folder.isSame) ?? false, name: "folder-\(folder.name)")]
            }
            return unclear.enumerated().map { index, card in
                Line(folder: Launches.Folder(card), detail: NewTaskPanel.beside(title(card)), isChosen: card.id == chosen?.like,
                     name: index == 0 ? "folder-\(folder.name)" : "folder-\(folder.name)-\(card.id)")
            }
        }
    }

    /// Of a whole path only the end, as in the list above.
    private var name: String { text.split(separator: "/").last.map { $0.trimmingCharacters(in: .whitespaces) } ?? text }

    var body: some View {
        let lines = lines
        VStack(spacing: 0) {
            HStack(spacing: Space.s) {
                HStack(spacing: Space.s) {
                    Image(systemName: "magnifyingglass").font(.system(.subheadline, weight: .medium)).foregroundStyle(Tone.dim)
                    TextField("找目录", text: $text, prompt: Text("找目录").foregroundStyle(Tone.quiet))
                        .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.done)
                        // Return takes a line only when it is clear which one is meant.
                        .focused($focused).onSubmit { if lines.count == 1 { choose(lines[0].folder) } else { focused = true } }
                        .accessibilityIdentifier("folderText")
                }
                .padding(.horizontal, Space.l).frame(minHeight: Size.button).background(Tone.raised, in: Capsule())
                Button("取消") { choose(nil) }.role(.live).foregroundStyle(Tone.ink)
                    .frame(minWidth: Size.touch, minHeight: Size.touch).buttonStyle(.fade)
            }
            ScrollView {
                LazyVStack(spacing: 0) {
                    ForEach(lines) { line in
                        Button { choose(line.folder) } label: {
                            HStack(spacing: Space.m) {
                                Image(systemName: line.folder.like == nil ? "house" : "folder").font(.system(.subheadline)).foregroundStyle(Tone.dim).frame(width: 22)
                                VStack(alignment: .leading, spacing: 0) {
                                    Text(line.folder.title).role(.nameRead).foregroundStyle(Tone.ink).lineLimit(1).truncationMode(.middle)
                                    if let detail = line.detail { Text(detail).role(.note).foregroundStyle(Tone.quiet).lineLimit(1).truncationMode(.middle) }
                                }
                                Spacer(minLength: 0)
                                if line.isChosen { Image(systemName: "checkmark").font(.system(.footnote, weight: .semibold)).foregroundStyle(Tone.ink) }
                            }
                            .padding(.horizontal, Space.xs).padding(.vertical, line.detail == nil ? 0 : Space.xs)
                            .frame(minHeight: Size.touch).contentShape(Rectangle())
                        }
                        .buttonStyle(.fade).hairline(leading: 38)
                        .accessibilityAddTraits(line.isChosen ? .isSelected : [])
                        .accessibilityIdentifier(line.name)
                    }
                    if lines.isEmpty {
                        VStack(spacing: Space.s) {
                            Text("现在没有会话开在这样的目录里。").role(.live).foregroundStyle(Tone.dim)
                                .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
                            if let search {
                                Button("找那里以前的对话") { search(name) }.accessibilityIdentifier("folderHistory")
                            }
                            if let terminal {
                                Button("开个终端，自己过去") { terminal() }.accessibilityIdentifier("folderTerminal")
                            }
                        }
                        .buttonStyle(.pill(.raised)).padding(.vertical, Space.m)
                    }
                }
            }
            .scrollIndicators(.hidden)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
        .onAppear { focused = true }
    }
}

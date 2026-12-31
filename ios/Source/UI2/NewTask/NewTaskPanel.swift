import SwiftUI

/// First the task, then who does it and where. One tap sends all of it.
struct NewTaskPanel: View {
    /// The session from which the panel was opened: the task starts in its folder.
    var here: SessionID?
    /// The Mac that it is about, whatever session is open.
    var on: AppStore?
    /// It opens with the words for another assistant, see `HandOn`.
    var handsOn = false
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @State private var focus = EditorFocus()
    /// Fixed from the moment the panel opens. News from the Mac never move it.
    @State private var folder: Launches.Folder?
    /// Where the last task started, when no session is there any more. Until the user has chosen.
    @State private var lost: String?
    /// The folder comes from the text that was here already.
    @State private var isMeant = false
    /// The last folder, before the Mac has said whether it still knows it.
    @State private var isGuess = false
    /// The Mac has been asked for its folders, and has answered or not.
    @State private var hasAsked = false
    @State private var isSlow = false
    /// Nobody can have read a folder that has just changed by itself.
    @State private var isFresh = false
    /// The text was there when the panel opened, and nobody has said since where it is to start.
    @State private var isOld = false
    /// Height of what scrolls, and of the place for it.
    @State private var tall: CGFloat = 0
    @State private var room: CGFloat = 0
    /// Why the Mac did not take the task at once. The text is still here then.
    @State private var refusal: String?
    @State private var asking: Launches.FirstCommand?
    @State private var isFinding = false
    /// Instead of the open and the recent ones: one folder after the other.
    @State private var walks = false
    /// The assistant that was there before the last tap.
    @State private var known: AgentKind?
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
        let isLarge = type.isAccessibilitySize && pane.size.height > 500
        // On a low screen the same goes for a long text.
        let keepsStart = isLarge || isLow && pane.size.height > 500
        VStack(spacing: isLarge || isDense ? Space.s : Space.m) {
            FitHeight {
                ScrollView {
                    content(isLarge, keepsStart).padding(.horizontal, Margin.text).padding(.bottom, keepsStart ? 0 : Space.l)
                        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { tall = $0 }
                }
                    .scrollBounceBehavior(.basedOnSize)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { room = $0 }
                    .overlay(alignment: .bottom) {
                        // What goes by behind the start key ends softly.
                        LinearGradient(colors: [Tone.surface.opacity(0), Tone.surface], startPoint: .top, endPoint: .bottom)
                            .frame(height: 18).opacity(isLarge || keepsStart && tall > room + 1 ? 1 : 0).allowsHitTesting(false)
                    }
            }
            // The keyboard has a margin of its own, and the rows above need the room.
            if keepsStart { startLine.accessibilityHidden(isFinding || isTuning).padding(.horizontal, Margin.text).padding(.bottom, !isLarge && pane.keyboard > 120 ? Space.s : Space.l) }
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
        .onChange(of: isFinding) { _, opens in if opens, knowsMore { Task { await mac.loadFolders(keeping: place.isRecent ? place.path : nil) } } else if !opens { walks = false } }
        // So that the list is there before anybody asks for it.
        .task(id: Wish(mac: mac.scope, agent: mac.accepts ? app.launches.agent : nil)) { if mac.accepts { await app.launches.engines.load(app.launches.agent) } }
        .task(id: Wish(mac: mac.scope, agent: mac.accepts ? .shell : nil)) { await mac.askLook() }
        .task(id: Wish(mac: mac.scope, agent: mac.accepts && knowsMore ? .shell : nil)) { await askFolders() }
        .task(id: isChecking) {
            isSlow = false
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isSlow = isChecking }
        }
        // In the same movement as the panel, not after it.
        .onAppear {
            app.launches.begin(on: on, from: here ?? app.store.focus, isNamed: isNamed)
            isOld = !isBlank
            known = app.launches.agent
            fix()
            app.launches.mean(folder)
            // When the task has come back, the folder is next, not the text. And one for somebody else is
            // looked at before it is changed.
            if app.launches.agent != .shell, !app.launches.mustChoose, !handsOn, isThere || isChecking { focus.focusWhenReady() }
        }
        // Before it is saved with the text.
        .onChange(of: isBlank) { _, isBlank in if !isBlank { hold() } }
        .onChange(of: Meant(kind: app.launches.agent, place: folder?.place, engine: app.launches.engine(for: app.launches.agent), isBlank: isBlank)) { app.launches.mean(folder) }
        .onDisappear { app.launches.end() }
        .panelLead(type.isAccessibilitySize || !offersDrafts ? nil : draftsKey.padding(.leading, Margin.text))
        // Opened before the Mac has said what there is.
        .onChange(of: mac.sessions.isEmpty) { fix() }
        .onChange(of: app.launches.draft) { refusal = nil; asking = nil }
        .onChange(of: folder) { refusal = nil }
        // Nothing may be typed into a field that cannot be seen.
        .onChange(of: app.launches.agent) { _, agent in
            // The one that came with the text was not chosen just now.
            guard agent != known else { return }
            known = agent
            if agent == .shell { focus.dismiss() } else if !handsOn { focus.focus() }
        }
    }

    /// Where it starts. Everything below is about this one.
    private var mac: AppStore { app.launches.mac }
    private var folders: [Launches.Folder] { Launches.folders(mac.sessions, recent: mac.recentFolders) }
    private var place: Launches.Folder { folder ?? opening }
    /// It can start there now.
    private var isThere: Bool {
        !app.launches.mustChoose && Launches.now(place, mac.sessions, recent: mac.knowsFolders ? mac.recentFolders : []) != nil
    }
    /// This Mac can say where conversations were, also when nobody is there.
    private var knowsMore: Bool { mac.abilities.contains("launch.folders") }
    private var isChecking: Bool { knowsMore && !hasAsked && !app.launches.mustChoose && !isThere }
    /// Not the panel of the inbox, and not one that has come back.
    private var isNamed: Bool { here != nil && on == nil }

    /// What has to be kept with the text.
    private struct Meant: Equatable { var kind: AgentKind, place: TaskPlan.Place?, engine: EngineChoice, isBlank: Bool }
    private var isBlank: Bool { app.launches.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    /// Why the text cannot be sent as it is.
    private var issue: String? { isBlank || app.launches.agent == .shell ? nil : InputRule.issue(app.launches.draft, submit: true) }

    private var isLow: Bool { pane.size.height < 720 }
    /// One more line has to fit above the keyboard of a low screen.
    private var isDense: Bool { mac.abilities.contains("engine") && isLow }

    private func content(_ isLarge: Bool, _ keepsStart: Bool) -> some View {
        @Bindable var launches = app.launches
        let agent = launches.agent, place = place, isThere = isThere, blank = isBlank
        let hasEngine = mac.abilities.contains("engine"), isLow = isDense
        return VStack(alignment: .leading, spacing: isLow ? Space.s : Space.m) {
            if type.isAccessibilitySize, offersDrafts { draftsKey }
            if app.store.several, !isTight { MacPills(chosen: mac, choose: go) }
            // The editor stays while a shell is chosen, and with it the text.
            MessageEditor(text: $launches.draft, focus: focus, placeholder: isLow ? "想让它做什么" : "想让它做什么，也可以先不写", maxLines: handsOn && pane.keyboard < 120 ? type.isAccessibilitySize ? 4 : 10 : 6, id: "taskDraft")
                .padding(.horizontal, Space.l)
                .frame(minHeight: isLow ? 50 : 76, alignment: .top)
                .opacity(agent == .shell ? 0 : 1)
                .overlay(alignment: .topLeading) {
                    if agent == .shell {
                        Text("打开一个空的终端，命令在里面输入。").role(.said).foregroundStyle(Tone.dim)
                            .padding(.horizontal, Space.l).padding(.vertical, 13).transition(.opacity)
                    }
                }
                // More text than the field shows goes by behind its edges.
                .overlay {
                    if focus.overflows {
                        VStack { edge(.top); Spacer(minLength: 0); edge(.bottom) }.clipShape(RoundedRectangle.soft(Radius.option)).allowsHitTesting(false)
                    }
                }
                .background(Tone.raised, in: RoundedRectangle.soft(Radius.option))
                .contentShape(Rectangle())
                .onTapGesture { if agent != .shell { focus.focus() } }
                // In the free corner of the empty field, so that it takes no room from the rest.
                .overlay(alignment: .bottomTrailing) { if offersHistory(blank), !type.isAccessibilitySize { historyKey.padding(.trailing, Space.l) } }
            if let issue = issue ?? refusal ?? (isThere || isChecking ? nil : missing(place)) {
                Text(issue).role(.note).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("taskIssue")
            }
            VStack(spacing: Space.xs) {
                HStack(spacing: Space.xs) {
                    ForEach([AgentKind.claude, .codex, .agy, .shell], id: \.self) { kind in choice(kind, isLow: isLow) }
                }
                let model = agent == .agy ? launches.engine(for: agent).model ?? mac.look?.start(agent).model : nil
                let reading = UsageLevel.launch(agent, model: model, usage: mac.hasConfirmedInbox ? mac.usage : [])
                if !reading.isEmpty || !type.isAccessibilitySize {
                    Text(reading.isEmpty ? " " : reading).role(.note).foregroundStyle(Tone.dim)
                        .lineLimit(type.isAccessibilitySize ? 2 : 1, reservesSpace: !type.isAccessibilitySize)
                        .minimumScaleFactor(0.7).accessibilityIdentifier(reading.isEmpty ? "" : "taskUsage").accessibilityHidden(reading.isEmpty)
                }
            }
            // Both keep their place for a shell, so that nothing jumps below the finger.
            let rows = VStack(spacing: 0) {
                // Very large text shows one of them without scrolling: what the assistant may do.
                if hasEngine, !isLarge { engineRow(agent) }
                AccessRow(access: $launches.access, agent: agent == .shell ? .claude : agent)
                if hasEngine, isLarge { engineRow(agent) }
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

    private func edge(_ edge: VerticalEdge) -> some View {
        LinearGradient(colors: [Tone.raised, Tone.raised.opacity(0)], startPoint: edge == .top ? .top : .bottom, endPoint: edge == .top ? .bottom : .top).frame(height: 13)
    }

    /// The start key has to stay above the keyboard of a low screen. Then the Macs are a menu
    /// beside the folder, which says the chosen one.
    private var isTight: Bool { app.store.several && isLow }

    private func go(to next: AppStore) {
        // Unfinished Pinyin belongs to the text that is on the screen, not to the next one.
        focus.commit()
        guard !focus.isMarked else { return }
        app.launches.turn(to: next)
        // Its folders are other ones.
        look()
        isOld = false
    }

    /// Another text or another Mac: where that one starts.
    private func look() {
        folder = nil
        refusal = nil
        lost = nil
        isMeant = false
        isGuess = false
        // It came with its text, nobody has tapped it.
        known = app.launches.agent
        if known == .shell { focus.dismiss() }
        fix()
        app.launches.mean(folder)
    }

    // MARK: Drafts

    /// The folder that was named, while the text was written for another one.
    private var elsewhere: Launches.Folder? {
        guard isNamed, isOld, !isBlank, let card = app.store.card(here) else { return nil }
        let folder = Launches.Folder(card)
        return app.store.of(card.id) === mac && folder.isSame(as: place) ? nil : folder
    }
    private var offersDrafts: Bool { !handsOn && (elsewhere != nil || !app.launches.others.isEmpty) }

    /// The texts beside this one. Two of them are never made one, and none is lost.
    private var draftsKey: some View {
        let others = app.launches.others, elsewhere = elsewhere
        return StillMenu(state: [others, elsewhere, type]) {
            if let elsewhere {
                Button("改到 \(elsewhere.told)", systemImage: "folder") { bringHere(elsewhere) }
                Button("放着，另写一份", systemImage: "square.and.pencil") { beginAnew(elsewhere) }
            }
            let rest = ForEach(others) { other in
                Button { bring(other) } label: { Text(other.line); Text(other.note) }
            }
            if elsewhere == nil { rest } else if !others.isEmpty { Section("另外的草稿") { rest } }
        } face: {
            HStack(spacing: Space.xs) {
                Text(elsewhere == nil ? "另有 \(others.count) 份草稿" : "上次的草稿").role(.live).foregroundStyle(Tone.dim).lineLimit(1)
                Image(systemName: "chevron.up.chevron.down").font(.system(.caption2, weight: .semibold)).foregroundStyle(Tone.dim)
            }
            .frame(minHeight: Size.touch).contentShape(Rectangle())
        }
        .equatable()
        .accessibilityLabel(elsewhere == nil ? "另有 \(others.count) 份草稿" : "上次的草稿，写给 \(place.title)").accessibilityIdentifier("otherDrafts")
    }

    /// Unfinished Pinyin belongs to the text that is on the screen.
    private var isSettled: Bool { focus.commit(); return !focus.isMarked }

    private func bring(_ other: Launches.Other) {
        guard isSettled else { return }
        app.launches.bring(other)
        isOld = false
        look()
        Haptic.tick.play()
    }

    private func bringHere(_ folder: Launches.Folder) {
        guard isSettled, let here else { return }
        app.launches.move(to: app.store.of(here))
        choose(folder)
        Haptic.tick.play()
    }

    private func beginAnew(_ folder: Launches.Folder) {
        guard isSettled, let here else { return }
        app.launches.putAside()
        app.launches.turn(to: app.store.of(here))
        // On another Mac there may be one as well.
        if !isBlank { app.launches.putAside() }
        choose(folder)
        focus.focus()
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
        let detail = detail(place), caption = Self.caption(place, mac: isTight ? app.store.title(mac) : nil, detail: detail)
        return HStack(spacing: Space.s) {
            if isTight { macKey }
            // One way for all of them, also before the Mac has said which ones there are.
            if knowsMore || folders.count > Self.many {
                Button { isFinding = true } label: { folderLabel(place, isThere || isChecking, caption, detail) }.buttonStyle(.fade)
                    .layoutPriority(detail == nil ? 0 : 1)
                    .accessibilityLabel(spoken(place, isThere || isChecking)).accessibilityIdentifier("folder")
            } else {
                let options = folders.map { folder in
                    Option(folder: folder, sessions: Launches.unclear(folder, mac.sessions).map { .init(folder: Launches.Folder($0), name: Self.beside(app.actions.title($0))) })
                }
                StillMenu(state: [options, place, isThere, caption, detail, type]) { choices(options, isThere ? place : nil) } face: { folderLabel(place, isThere, caption, detail) }
                    .equatable()
                    .layoutPriority(detail == nil ? 0 : 1)
                    .accessibilityLabel(spoken(place, isThere)).accessibilityIdentifier("folder")
            }
            Button {
                if let question = launches.question(agent, on: mac) {
                    focus.dismiss()
                    asking = question
                } else { start(nil) }
            } label: { Text(startLabel(agent, isBlank: isBlank)).lineLimit(1).minimumScaleFactor(0.5) }
            .buttonStyle(.pill(.ink))
            .frame(minWidth: 2 * Size.touch)
            .disabled(!mac.accepts || !isThere || isFresh || focus.isMarked || issue != nil)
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
        if isFinding, walks {
            FolderBrowser(walk: FolderWalk(mac), start: walked, back: { walks = false }) { spot in
                app.launches.walked[mac.scope] = spot.path
                if spot.path != "~" { mac.found(spot) }
                choose(spot.path == "~" ? .home : Launches.Folder(RecentFolder(spot)))
                if app.launches.agent != .shell { focus.focus() }
                (walks, isFinding) = (false, false)
            }
            .transition(.opacity)
        } else if isFinding {
            FolderFinder(rows: FolderRows(folders, mac.sessions), folders: folders, sessions: mac.sessions, chosen: isThere ? place : nil, knowsMore: knowsMore, title: app.actions.title,
                         browse: mac.browsesFolders && mac.accepts ? { walks = true } : nil,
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

    /// The folder that is chosen now, otherwise where somebody was the last time.
    private var walked: String? {
        if let path = place.path, !path.hasPrefix("…"), isThere { return path }
        return app.launches.walked[mac.scope]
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
        let choice = app.launches.engine(for: kind), name = choice.isEmpty ? "跟随 Mac" : choice.words("跟随 Mac")
        let note = choice.isEmpty ? app.launches.macEngine(kind) : choice == app.launches.engines.choice(for: kind) ? "以后从手机新建都这样" : "这份草稿选的"
        return StartRow(symbol: "cpu", name: name, note: note, sign: "chevron.up.chevron.down") {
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
        guard folder == nil, !app.launches.mustChoose else { return }
        // A text keeps the folder that it was written for. Whether that is there is another question.
        if !isBlank, let meant = mac.taskPlan?.place {
            isMeant = true
            folder = named(Launches.Folder(meant))
            return
        }
        // Nobody is where the last one started. The Mac may know the folder all the same, and says so in a moment.
        if knowsMore, !mac.knowsFolders, !hasAsked, mac.hasInbox, !isBegun, let last = app.launches.lastFolder, Launches.isLost(last, folders) {
            // Only while nothing is written another one may take its place.
            isGuess = isBlank
            folder = last
            return
        }
        guard !mac.sessions.isEmpty || knowsMore && mac.hasInbox else { return }
        fall()
    }

    /// From the first letter on the folder on the screen is meant. When the Mac cannot confirm it, the panel
    /// asks, and never puts another one in its place.
    private func hold() {
        isGuess = false
        if folder == nil, !app.launches.mustChoose { folder = place }
    }

    private var isBegun: Bool { mac.sessions.contains { $0.id == begun } }

    private func fall() {
        folder = opening
        if !isBegun, let last = app.launches.lastFolder, Launches.isLost(last, folders) { lost = last.title }
    }

    /// With the parent folder, when others are called the same.
    private func named(_ folder: Launches.Folder) -> Launches.Folder {
        var folder = folder
        folder.parent = folder.parent ?? folders.first(where: folder.isSame)?.parent
        return folder
    }

    private func askFolders() async {
        hasAsked = false
        guard mac.accepts, knowsMore else { return }
        // Asked again for the folder that is chosen by then.
        var far: String? { place.isRecent ? place.path : nil }
        await mac.loadFolders(keeping: far)
        // The first answer can come before the Mac has read everything. Nothing is said to be gone after that one.
        if !isBlank, !isThere, !Task.isCancelled {
            try? await Task.sleep(for: .seconds(1))
            if !Task.isCancelled { await mac.loadFolders(keeping: far) }
        }
        guard !Task.isCancelled else { return }
        hasAsked = true
        if let known = folder { folder = named(known) }
        guard isGuess else { return }
        isGuess = false
        guard !isThere else { return }
        // As ever then. The key waits for a moment, because the name on the screen is another one now.
        isFresh = true
        fall()
        try? await Task.sleep(for: .milliseconds(400))
        isFresh = false
    }

    private func choose(_ option: Launches.Folder) {
        folder = option
        refusal = nil
        lost = nil
        isMeant = false
        isGuess = false
        isOld = false
        app.launches.chose()
    }

    /// Why there is no choice any more.
    private func missing(_ place: Launches.Folder) -> String {
        if app.launches.mustChoose { return app.launches.lostReason }
        if mac.sessions.contains(where: { $0.id == place.like }) { return Launches.moved }
        if isMeant { return knowsMore ? "草稿原来的目录 \(place.told) 找不到了，请重新选" : "草稿原来在 \(place.told)，那里现在没有会话，请重新选" }
        return knowsMore ? "\(place.told) 这个目录找不到了，请重新选" : "那个会话已经关闭，请重新选目录"
    }

    /// What the key does: a task begins, or somebody only comes and listens.
    private func startLabel(_ agent: AgentKind, isBlank: Bool) -> String {
        if mac.accepts { return agent == .shell ? "打开终端" : isBlank ? "直接打开" : "开始" }
        // The first moment after coming back to the app.
        return mac.isAway ? "连上后才能新建" : "正在连接"
    }

    /// Which of several folders with this name it is.
    private func detail(_ place: Launches.Folder) -> String? {
        if let lost { return knowsMore ? "上次的 \(lost) 找不到了" : "上次的 \(lost) 没开着" }
        if isChecking { return isSlow ? "正在核对" : place.parent.map(Self.inside) }
        if let card = Launches.unclear(place, mac.sessions).first(where: { $0.id == place.like }) {
            return Self.beside(app.actions.title(card))
        }
        if isTight { return app.store.title(mac) }
        return place.parent.map(Self.inside)
    }

    fileprivate static func inside(_ parent: String) -> String { "在 \(parent) 里" }
    static func beside(_ title: String) -> String { "同目录 · \(title)" }

    static func caption(_ place: Launches.Folder, mac: String?, detail: String?) -> String {
        if let mac, detail != mac { return "\(mac) · \(place.told)" }
        return detail == place.parent.map(inside) ? place.title : place.told
    }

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

    private func folderLabel(_ place: Launches.Folder, _ isThere: Bool, _ caption: String, _ detail: String?) -> some View {
        HStack(spacing: 6) {
            // Large text needs the room for the name.
            if !type.isAccessibilitySize {
                Image(systemName: place.isHome ? "house" : "folder").font(.system(.footnote, weight: .medium)).foregroundStyle(Tone.dim)
            }
            VStack(alignment: .leading, spacing: 0) {
                // Without a second line for it the name says itself which of two it is.
                Text(isThere ? type.isAccessibilitySize ? place.told : caption : "选目录").role(.liveStrong).foregroundStyle(Tone.ink).lineLimit(1).truncationMode(.middle)
                // Inside of the button, so that the panel is as high for every folder.
                // Very large text cuts it to nothing. The menu and VoiceOver say it.
                if isThere, !type.isAccessibilitySize, let detail {
                    Text(detail).font(.caption2).foregroundStyle(Tone.dim).lineLimit(1).truncationMode(.middle)
                }
            }
            Image(systemName: "chevron.up.chevron.down").font(.system(.caption2, weight: .semibold)).foregroundStyle(Tone.dim)
        }
        .padding(.horizontal, 14).frame(minHeight: Size.button).background(Tone.raised, in: Capsule())
        .contentShape(Capsule())
    }

    private func choice(_ kind: AgentKind, isLow: Bool) -> some View {
        let selected = kind == app.launches.agent
        return Button {
            // Restore the text's folder before the change of assistant saves it.
            if app.launches.agent == .shell, kind != .shell, !isBlank, folder?.place != mac.taskPlan?.place { look() }
            app.launches.agent = kind
            Haptic.tick.play()
        } label: {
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
        let launches = app.launches, engines = launches.engines, models = engines.models[kind]
        VStack(alignment: .leading, spacing: 0) {
            BackLine(title: "\(Words.agent(kind)) 的模型", id: "engineBack", act: done)
            ScrollView {
                EnginePicker(models: models, current: launches.engine(for: kind),
                             follow: .init(name: "跟随 Mac", note: app.launches.macEngine(kind), model: app.launches.mac.look?.start(kind).model),
                             issue: app.launches.mac.isSilent ? "连上 Mac 后才能选" : models == nil && engines.failed.contains(kind) ? "没有收到 Mac 的回音" : nil,
                             retry: app.launches.mac.accepts ? { Task { await engines.load(kind) } } : nil) { launches.choose($0, for: kind) }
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
    /// As they stood when the page opened. News from the Mac only join at the end.
    @State var rows: FolderRows
    let folders: [Launches.Folder]
    let sessions: [SessionCard]
    let chosen: Launches.Folder?
    /// Also those where nobody is.
    let knowsMore: Bool
    let title: (SessionCard) -> String
    /// Through all folders of the Mac. Nil: an older Mac cannot show them.
    let browse: (() -> Void)?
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
        var id: String
    }

    private var lines: [Line] {
        var named = Set<String>()
        return rows.found(text).map { row in
            let folder = row.folder, name = "folder-\(folder.name)"
            guard let id = row.session, let card = sessions.first(where: { $0.id == id }) else {
                return Line(folder: folder, detail: folder.parent.map { "在 \($0) 里" }, isChosen: chosen.map(folder.isSame) ?? false, name: name, id: row.id)
            }
            // Those of one name are told apart by their session, for tests as well.
            return Line(folder: folder, detail: NewTaskPanel.beside(title(card)), isChosen: id == chosen?.like, name: named.insert(name).inserted ? name : "\(name)-\(id)", id: row.id)
        }
    }

    /// Of a whole path only the end, as in the list above.
    private var name: String { text.split(separator: "/").last.map { $0.trimmingCharacters(in: .whitespaces) } ?? text }

    var body: some View {
        let lines = lines, isWay = Launches.isWay(text), misses = isWay && !lines.isEmpty && Launches.at(text, in: lines.map(\.folder)).isEmpty
        let first = text.isEmpty ? rows.older : nil
        VStack(spacing: 0) {
            HStack(spacing: Space.s) {
                HStack(spacing: Space.s) {
                    Image(systemName: "magnifyingglass").font(.system(.subheadline, weight: .medium)).foregroundStyle(Tone.dim)
                    TextField("找目录", text: $text, prompt: Text("找目录").foregroundStyle(Tone.quiet))
                        .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.done)
                        // Return takes a line only when it is clear which one is meant.
                        .focused($focused).onSubmit { if let sure = Launches.certain(text, in: lines.map(\.folder)) { choose(sure) } else { focused = true } }
                        .accessibilityIdentifier("folderText")
                }
                .padding(.horizontal, Space.l).frame(minHeight: Size.button).background(Tone.raised, in: Capsule())
                Button("取消") { choose(nil) }.role(.live).foregroundStyle(Tone.ink)
                    .frame(minWidth: Size.touch, minHeight: Size.touch).buttonStyle(.fade)
            }
            ScrollView {
                LazyVStack(spacing: 0) {
                    if text.isEmpty, let browse {
                        Button(action: browse) {
                            HStack(spacing: Space.m) {
                                Image(systemName: "macwindow").font(.system(.subheadline)).foregroundStyle(Tone.ink).frame(minWidth: 22)
                                Text("浏览 Mac 上的文件夹").role(.nameRead).foregroundStyle(Tone.ink)
                                Spacer(minLength: 0)
                                Image(systemName: "chevron.right").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet)
                            }
                            .padding(.horizontal, Space.xs).frame(minHeight: Size.touch).contentShape(Rectangle())
                        }
                        .buttonStyle(.fade).hairline(leading: 38).accessibilityIdentifier("folderBrowse")
                    }
                    if misses { heading("没有这个路径。同名的目录：", above: Space.xs) }
                    ForEach(lines) { line in
                        if line.id == first { heading("最近用过") }
                        Button { choose(line.folder) } label: {
                            HStack(spacing: Space.m) {
                                Image(systemName: line.folder.isHome ? "house" : "folder").font(.system(.subheadline)).foregroundStyle(Tone.dim).frame(minWidth: 22)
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
                    if lines.isEmpty || misses {
                        VStack(spacing: Space.s) {
                            if !misses {
                                Text(!knowsMore ? "现在没有会话开在这样的目录里。" : isWay ? "没有这个路径，最近也没有用过同名的目录。" : "最近没有用过这样的目录。").role(.live).foregroundStyle(Tone.dim)
                                    .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
                            }
                            if let search {
                                Button("找那里以前的对话") { search(name) }.accessibilityIdentifier("folderHistory")
                            }
                            if let browse {
                                Button("浏览 Mac 上的文件夹", action: browse).accessibilityIdentifier("folderBrowseInstead")
                            } else if let terminal {
                                Button("开个终端，自己过去") { terminal() }.accessibilityIdentifier("folderTerminal")
                            }
                        }
                        .buttonStyle(.pill(.raised)).padding(.top, misses ? Space.s : Space.m)
                    }
                }
                .padding(.bottom, 14)
            }
            .scrollIndicators(.hidden)
            .overlay(alignment: .bottom) {
                LinearGradient(colors: [Tone.surface.opacity(0), Tone.surface], startPoint: .top, endPoint: .bottom).frame(height: 14).allowsHitTesting(false)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
        .onAppear { focused = true }
        .onChange(of: FolderRows.rows(folders, sessions)) { _, now in rows.take(now) }
    }

    private func heading(_ text: String, above: CGFloat = Space.m) -> some View {
        Text(text).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, Space.xs).padding(.top, above).padding(.bottom, 2)
            .accessibilityAddTraits(.isHeader)
    }
}

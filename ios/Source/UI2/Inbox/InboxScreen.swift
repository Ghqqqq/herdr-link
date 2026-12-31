import SwiftUI

/// The first screen. Requests on top, then running work, then the rest.
struct InboxScreen: View {
    private enum Sheet: String { case task, settings, usage, link, forget, add, rename, leftover, close, sweep }

    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @State private var scroll = InboxScroll()
    @State private var calm = InboxCalm()
    @State private var sheet: Sheet?
    /// Whose connection the panel is about.
    @State private var mac: AppStore?
    @State private var renaming: SessionCard?
    @State private var leaving: SessionCard?
    @State private var leftover: Leftover?
    /// Where “在这里开新任务” was chosen.
    @State private var here: SessionID?
    /// The Mac that a new task is about, when it is not the one of `here`.
    @State private var on: AppStore?
    /// Answer to pulling the list down. Stands in the subtitle for a moment.
    @State private var news: String?
    @State private var refreshing = false
    @State private var quick = QuickStart()
    /// Without the Mac for longer than a moment.
    @State private var isLongGone = false

    var body: some View {
        let digest = InboxDigest(app.store.sessions, unread: app.unread, held: app.decisions.held, known: app.store.all.contains(where: \.hasInbox), stuck: app.store.stuck,
                                 open: app.launches.problems.first.map(LeftoverWords.open) ?? app.store.leftovers.first.map(LeftoverWords.title),
                                 partial: app.store.partialInbox)
        ZStack(alignment: .top) {
            InboxSky(digest: digest, news: news, captioned: !showsStrip, scroll: scroll)
            ScrollViewReader { proxy in
                list(digest, proxy)
                    .onChange(of: app.router.wantsQuestion) { _, id in
                        guard let id else { return }
                        app.router.wantsQuestion = nil
                        if digest.waiting.contains(where: { $0.id == id }) { proxy.scrollTo(id, anchor: .center) }
                    }
            }
            InboxBar(title: digest.title, missing: digest.missing, scroll: scroll, bar: bar)
            QuickNote(quick: quick)
        }
        .rail(bar)
        .showsHistory()
        .panel("新任务", isPresented: showing(.task), scrolls: false) { NewTaskPanel(here: here, on: on) { sheet = nil } }
        .reopensTask(isFree: isFree) { newTask(on: $0) }
        .panel("额度", isPresented: showing(.usage)) { UsagePanel() }
        .panel(linkTitle, isPresented: showing(.link)) { ConnectionPanel(mac: linked) { sheet = nil } }
        .panel(linkTitle, isPresented: showing(.forget)) { ConnectionPanel(mac: linked, leaving: true) { sheet = nil } }
        .panel("添加一台 Mac", isPresented: showing(.add)) { AddMacPanel { sheet = nil } }
        .panel("设置", isPresented: showing(.settings), fills: true) {
            SettingsPanel(usage: { sheet = .usage }, link: { mac = $0; sheet = .link }, forget: { mac = $0; sheet = .forget }, add: { sheet = .add })
        }
        .panel("重命名", isPresented: showing(.rename)) {
            if let renaming { RenamePanel(card: renaming) { sheet = nil } }
        }
        .panel("关闭会话", isPresented: showing(.close), asks: true) {
            if let leaving { ClosePanel(id: leaving.id, column: .inbox, seen: leaving) { sheet = nil } }
        }
        .panel("关闭几个会话", isPresented: showing(.sweep), scrolls: false) { SweepPanel { sheet = nil } }
        .panel(leftover?.isUncertain == true ? "可能已经送到的文字" : "没有发出去的文字", isPresented: showing(.leftover)) {
            if let leftover { LeftoverPanel(leftover: leftover) { sheet = nil } }
        }
        .onAppear(perform: prepare)
        .task(id: app.store.bestSteadyLink) {
            guard case .waiting(let since) = app.store.bestSteadyLink else { isLongGone = false; return }
            try? await Task.sleep(for: .seconds(max(0, 8 - Date().timeIntervalSince(since))))
            if !Task.isCancelled { isLongGone = true }
        }
        // A panel about one Mac does not stay for the next.
        .onChange(of: app.era) { sheet = nil; mac = nil; leftover = nil; renaming = nil; leaving = nil; here = nil; on = nil }
        .onChange(of: app.decisions.held.count) { old, new in if new > old { calm.touch() } }
    }

    /// What does not pass by itself gets a line of its own, with a way to the advice.
    private var showsStrip: Bool {
        // Each of several has a line of its own.
        guard !app.store.several else { return false }
        switch app.store.steadyLink {
        case .refused: return true
        case .waiting: return isLongGone || app.store.waitingReason != nil
        case .none, .connecting, .online: return app.store.storageIssue != nil
        }
    }

    private var linked: AppStore { mac ?? app.store.all[0] }
    private var linkTitle: String { app.store.several ? app.store.title(linked) : "连接" }

    private func tell(_ sentence: String) {
        news = sentence
        UIAccessibility.post(notification: .announcement, argument: sentence)
        Task {
            try? await Task.sleep(for: .seconds(4))
            if news == sentence { news = nil }
        }
    }

    private func prepare() {
        calm.shown = { [pane] in pane.isShown }
        calm.others = { [app] in app.store.sessions.contains { $0.state == .needsYou && app.decisions.held[$0.id] == nil } }
        calm.asksAgain = { [app] id in
            guard let prompt = app.store.sessions.first(where: { $0.id == id })?.prompt else { return false }
            return prompt.id != app.decisions.held[id]?.prompt?.id
        }
        scroll.moved = { [calm] in calm.touch() }
        app.decisions.rest = { [calm] in await calm.rest($0) }
        if app.greets {
            app.greets = false
            Haptic.success.play()
            if !app.store.sessions.isEmpty { tell("连上了，Mac 上的会话都在这里") }
        }
        switch app.options.screen {
        case .newtask: sheet = .task
        case .history: showHistory()
        case .settings: sheet = .link
        case .preferences: sheet = .settings
        case .usage: sheet = .usage
        default: break
        }
    }

    private func showing(_ item: Sheet) -> Binding<Bool> {
        Binding { sheet == item } set: { if !$0, sheet == item { sheet = nil } }
    }

    private func newTask(in id: SessionID? = nil, on mac: AppStore? = nil) {
        here = id
        on = mac
        sheet = .task
    }

    /// No panel lies over the list.
    private var isFree: Bool { sheet == nil && app.history.column != .inbox }

    private func tapNewTask() {
        if let plan = quick.take() { start(plan) } else { newTask() }
    }

    /// The panel says what is wrong when it could not start.
    private func start(_ plan: QuickStart.Plan) {
        // Exactly the one that stood there, whatever has opened meanwhile.
        guard let mac = app.store.all.first(where: { $0.pairing == plan.pairing }) else { return newTask() }
        if app.launches.start(plan.kind, in: plan.folder, on: mac, usesDraft: false, access: plan.access, engine: plan.choice, app: app) != nil { newTask(on: mac) }
    }

    private var hold: Hold {
        let plan = app.launches.quick
        return Hold(label: plan.map { "马上开始，\($0.words)" }) { if let plan { start(plan) } } touched: { [quick, app] in
            quick.touch($0) { app.launches.quick }
        }
    }

    private func showHistory() { app.history.show(in: .inbox, of: app.store.all.contains { $0 === app.store.front && $0.hasHistory } ? nil : app.store.all.first(where: \.hasHistory)) }

    private var bar: BarSet {
        // The gauge turns into a number when it is getting tight.
        let low = UsageLevel.alarm(app.store), sweeps = app.actions.offersSweep
        return BarSet(
            top: BarItem("gauge.with.dots.needle.33percent", low.map { "额度，\($0.detail)" } ?? "额度", id: "usage", alarm: low?.badge) { sheet = .usage },
            second: BarItem(menu: "ellipsis", "更多", id: "inboxMore", state: [app.store.several, sweeps]) {
                Button("刷新", systemImage: "arrow.clockwise") { Task { await refresh() } }
                if sweeps { Button("关闭几个会话", systemImage: "checklist") { sheet = .sweep } }
                // Several stand in the settings, each with its connection.
                if !app.store.several { Button("连接", systemImage: "info.circle") { mac = nil; sheet = .link } }
                Button("设置", systemImage: "gearshape") { sheet = .settings }
            },
            first: BarItem("square.and.pencil", "新任务", id: "newTask", hold: hold, action: tapNewTask),
            third: app.store.hasHistory ? BarItem("clock.arrow.circlepath", "接着以前的", id: "history", action: showHistory) : nil)
    }

    // MARK: List

    private func list(_ digest: InboxDigest, _ proxy: ScrollViewProxy) -> some View {
        // One flat list. A session keeps its identity through all groups, so its
        // card moves and shrinks into its row.
        let entries = InboxEntry.list(digest, launches: app.launches.running, problems: app.launches.problems, leftovers: app.store.leftovers)
        return List {
            Group {
                InboxTop(scroll: scroll)
                ForEach(entries) { entry in line(entry, digest) }
            }
            .listRowInsets(EdgeInsets())
            .listRowSeparator(.hidden)
            .listRowBackground(Color.clear)
        }
        .listStyle(.plain)
        .environment(\.defaultMinListRowHeight, 0)
        .scrollContentBackground(.hidden)
        .contentMargins(.vertical, 0, for: .scrollContent)
        .motion(.move, value: entries.map(\.id))
        .refreshable { await refresh() }
        .scrollDismissesKeyboard(.interactively)
        .overlay(alignment: .top) { HorizonFade(scroll: scroll) }
        .padding(.top, pane.isSingle ? 0 : max(0, app.sky.height - pane.insets.top))
        .safeAreaInset(edge: .bottom, alignment: .trailing, spacing: 0) {
            // The key can disappear while a finger is down on the new task.
            VStack(alignment: .trailing, spacing: Space.s) {
                if digest.showsResultJump {
                    ResultJump(digest: digest) { proxy.scrollTo($0, anchor: .center) }
                        .padding(.horizontal, Margin.bar)
                        .zIndex(1)
                }
                if pane.rail == nil {
                    NewTaskBar(hold: hold, action: tapNewTask, history: app.store.hasHistory ? showHistory : nil)
                        .padding(.horizontal, Margin.bar)
                        .background { EdgeFade(edge: .bottom).padding(.top, -20).ignoresSafeArea() }
                }
            }
            .animation(nil, value: digest.showsResultJump)
            // The keyboard of a panel would push it up in front of the panel.
            .opacity(isFree ? 1 : 0).animation(.easeOut(duration: 0.12), value: isFree)
            .allowsHitTesting(isFree)
        }
        .onChange(of: digest.groups.map(\.title), initial: true) { _, titles in scroll.titles = titles }
    }

    @ViewBuilder private func line(_ entry: InboxEntry, _ digest: InboxDigest) -> some View {
        switch entry.content {
        case .link:
            // Always there, so that nothing is inserted above the requests.
            VStack(spacing: 0) {
                if pane.leads, showsStrip {
                    LinkStrip(always: true) { mac = nil; sheet = .link }.padding(.horizontal, Margin.text).padding(.bottom, Space.xs)
                }
                ForEach(app.store.all, id: \.scope) { one in
                    HealthLine(HealthNote(one.herdrLoss, on: app.store.several ? app.store.title(one) : nil), seen: app.phone.healthRead)
                }
                .padding(.horizontal, Margin.text)
                if app.store.several {
                    ForEach(app.store.all, id: \.scope) { one in MacStrip(mac: one, dated: digest.missing != nil) { mac = one; sheet = .link } }
                        .padding(.horizontal, Margin.text).padding(.bottom, Space.xs)
                }
            }
        case .problem(let problem):
            LaunchProblemCard(problem: problem) { newTask(on: $0) }
                .padding(.horizontal, Margin.bar).padding(.bottom, 10)
        case .launch(let launch):
            LaunchRow(launch: launch)
        case .request(let card): session(card, nil, digest)
        case .row(let card, let day, let last): session(card, (day, last), digest)
        case .leftover(let text):
            LeftoverRow(leftover: text, isTerminal: app.store.sessions.contains { $0.id == text.id }) {
                leftover = text
                sheet = .leftover
            }
        case .title(let group, let first):
            SectionTitle(text: group.title, count: group.count, first: first)
                .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { scroll.place(group.title, at: $0) }
                .onDisappear { scroll.recycle(group.title) }
        case .empty:
            EmptyInbox(start: { newTask() }, history: app.store.hasHistory ? showHistory : nil)
        }
    }

    private func session(_ card: SessionCard, _ row: (day: InboxDigest.Group.Day, last: Bool)?, _ digest: InboxDigest) -> some View {
        let unread = row != nil && digest.unread.contains(card.id)
        let stuck = app.store.stuck[card.id]
        let stamp = digest.remembered.contains(card.id) ? app.store.of(card.id).inboxAt.map { MacWords.lastCheck($0) } ?? "上次的内容" : nil
        return ZStack(alignment: .top) {
            if let row {
                InboxRow(card: app.store.withoutCleared(card), title: app.actions.title(card), unread: unread, draft: draft(card), files: app.store.draftFiles[card.id] ?? 0, stuck: stuck, frozen: app.frozenAt(card.id),
                         selected: isOpen(card), stopping: app.actions.stopping.contains(card.id),
                         closing: app.actions.closing.contains(card.id), day: row.day, last: row.last) {
                    // It opens at the message that did not arrive.
                    app.router.wantsMessage = stuck?.first
                    app.router.open(card.id)
                }
                .equatable()
                .contextMenu {
                    Still(state: [card.id, card.key, card.state, unread, canStop(card), app.actions.canClose(card), app.actions.closing.contains(card.id)]) {
                        menu(card, unread: unread)
                    }
                    .equatable()
                }
                .transition(.opacity)
            } else {
                PromptCard(card: card, place: isOpen(card) ? .brief : .inbox) { app.router.open(card.id) }
                    .opensPages(from: card.id, over: .inbox)
                    .disabled(app.actions.closing.contains(card.id)).opacity(app.actions.closing.contains(card.id) ? 0.45 : 1)
                    .padding(.horizontal, Margin.bar).padding(.bottom, 10)
                    .transition(.opacity)
            }
        }
        .environment(\.inboxStamp, stamp)
        .opacity(calm.fading.contains(card.id) ? 0 : 1)
        .swipeActions(edge: .trailing, allowsFullSwipe: false) { swipe(card) }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            if unread {
                Button("标为已读", systemImage: "checkmark") { app.router.read(card.id) }.tint(Self.swipeRead)
            }
        }
    }

    /// In two columns the open request keeps its buttons in one place only.
    private func isOpen(_ card: SessionCard) -> Bool { !pane.isSingle && app.router.route.session == card.id }

    private func draft(_ card: SessionCard) -> String? {
        // A terminal has no place for it. What was written there stands in a line of its own.
        card.agent != .shell && app.store.drafts.contains(card.id) ? app.store.conversation(card.id).draft : nil
    }

    // MARK: Actions on a session

    private static let swipeClose = Color(uiColor: UIColor(rgb: 0xB3261E))
    private static let swipeStop = Color(uiColor: UIColor(rgb: 0x3D3F54))
    private static let swipeRename = Color(uiColor: UIColor(rgb: 0x5A5D78))
    private static let swipeRead = Color(uiColor: UIColor(rgb: 0x3F49C0))

    /// Only the main turn can be stopped. Workers go on by themselves.
    private func canStop(_ card: SessionCard) -> Bool {
        card.state == .working && card.turn == .working && app.canAct(card.id) && !app.actions.stopping.contains(card.id) && !app.actions.closing.contains(card.id)
    }

    @ViewBuilder private func swipe(_ card: SessionCard) -> some View {
        if !app.actions.closing.contains(card.id) {
            // The outermost place, as everywhere in the system. A long swipe does nothing.
            if app.actions.canClose(card) { Button("关闭", systemImage: "xmark") { close(card) }.tint(Self.swipeClose) }
            Button("重命名", systemImage: "pencil") { rename(card) }.tint(Self.swipeRename)
        }
        if canStop(card) {
            Button("停止", systemImage: "stop.fill") { app.actions.stop(card, from: .inbox) }.tint(Self.swipeStop)
        }
    }

    @ViewBuilder private func menu(_ card: SessionCard, unread: Bool) -> some View {
        if !app.actions.closing.contains(card.id) { entries(card, unread: unread) }
    }

    @ViewBuilder private func entries(_ card: SessionCard, unread: Bool) -> some View {
        if unread { Button("标为已读", systemImage: "checkmark") { app.router.read(card.id) } }
        if card.agent != .shell { Button("打开终端", systemImage: "apple.terminal") { app.router.open(card.id, terminal: true) } }
        Button("在这里开新任务", systemImage: "square.and.pencil") { newTask(in: card.id) }
        Button("重命名", systemImage: "pencil") { rename(card) }
        if canStop(card) {
            Divider()
            Button("停止", systemImage: "stop.fill", role: .destructive) { app.actions.stop(card, from: .inbox) }
        }
        if app.actions.canClose(card) {
            Divider()
            Button("关闭会话", systemImage: "xmark", role: .destructive) { close(card) }
        }
    }

    private func close(_ card: SessionCard) {
        leaving = card
        sheet = .close
    }

    private func rename(_ card: SessionCard) {
        renaming = card
        sheet = .rename
    }

    // MARK: Refresh

    /// The wheel turns until the Mac has really answered or cannot be reached.
    private func refresh() async {
        guard !refreshing else { return }
        refreshing = true
        news = nil
        let pull = InboxRefresh(app.store)
        app.reconnect()
        for _ in 0..<70 {
            try? await Task.sleep(for: .milliseconds(100))
            if Task.isCancelled || pull.result() != .pending { break }
        }
        refreshing = false
        guard !Task.isCancelled else { return }
        // The wheel stops now, the sentence stays a little longer.
        switch pull.result(expired: true) {
        case .answered: tell(pull.confirmation)
        case .failed:
            if app.store.several { app.toaster.show(pull.noReply, in: .inbox) }
            else { tell(pull.noReply + (app.store.inboxAt.map { "，内容截至 \(Words.clock($0))" } ?? "")) }
        // The subtitle already says how many Macs are missing. Keep it there.
        case .partial: app.toaster.show(pull.confirmation, in: .inbox)
        case .pending: break
        }
    }
}

/// Scroll state that only the sky and the bar read, so the list is not
/// evaluated again while a finger moves it.
@MainActor @Observable final class InboxScroll {
    /// Distance the content has moved. Positive while it is pulled down.
    var offset: CGFloat = 0
    var isCollapsed = false
    /// Name of the group under the bar, for long lists.
    private(set) var group: String?
    /// Lower edge of the bar in the window.
    @ObservationIgnored var edge: CGFloat = 44
    @ObservationIgnored fileprivate var last: CGFloat?
    @ObservationIgnored var titles: [String] = [] { didSet { find() } }
    @ObservationIgnored var moved: () -> Void = {}
    @ObservationIgnored private var places: [String: CGFloat] = [:]

    func place(_ title: String, at y: CGFloat) {
        places[title] = y
        find()
    }

    /// A row that left through the top stays above, one that left through the
    /// bottom stays below.
    func recycle(_ title: String) {
        guard let y = places[title] else { return }
        places[title] = y < 200 ? -10_000 : 10_000
        find()
    }

    private func find() {
        let next = titles.last { (places[$0] ?? 10_000) < edge }
        if group != next { group = next }
    }
}

/// Empty first row. It has the height of the sky and reports where it is.
private struct InboxTop: View {
    let scroll: InboxScroll
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    var body: some View {
        let height = pane.isSingle ? max(1, app.sky.height - pane.insets.top) : 1
        Color.clear.frame(height: height)
            .onGeometryChange(for: CGFloat.self) { $0.frame(in: .global).minY } action: { move(to: $0) }
            // A recycled row reports nothing, neither when it leaves nor when it
            // comes back to the same place.
            .onDisappear { scroll.offset = -2000; scroll.isCollapsed = pane.isSingle }
            .onAppear { if let y = scroll.last { move(to: y) } }
            // A row without content would be a silent stop for VoiceOver.
            .accessibilityElement().accessibilityLabel("会话列表").accessibilityAddTraits(.isHeader)
    }

    private func move(to y: CGFloat) {
        scroll.last = y
        let origin = pane.isSingle ? pane.insets.top : app.sky.height
        scroll.edge = pane.isSingle ? pane.insets.top + 12 : app.sky.height - 22
        let offset = (y - origin).rounded()
        if scroll.offset != offset {
            scroll.offset = offset
            scroll.moved()
        }
        let collapsed = pane.isSingle && offset < -34
        if scroll.isCollapsed != collapsed { scroll.isCollapsed = collapsed }
    }
}

/// Sky, title and subtitle. They move with the list on one column and stay in
/// place when they are shared by two.
private struct InboxSky: View {
    let digest: InboxDigest
    let news: String?
    /// Short outages speak in the line under the title.
    let captioned: Bool
    let scroll: InboxScroll
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.colorScheme) private var scheme
    @Environment(\.colorSchemeContrast) private var contrast
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.dynamicTypeSize) private var type
    @State private var text: CGFloat = 63

    var body: some View {
        let current = digest.remembered.isEmpty ? app.store.sessions : app.store.sessions.filter { !digest.remembered.contains($0.id) }
        let model = SceneModel(sessions: current.map(app.store.withoutCleared), link: app.store.bestSteadyLink, unread: digest.unread,
                               choice: app.phone.sky, hour: Calendar.current.component(.hour, from: Date()), paper: app.mac.paper)
        let metrics = SkyMetrics(single: pane.isSingle, size: pane.size, top: pane.insets.top, text: text,
                                 keyboard: pane.keyboard > 120, largest: type > .accessibility2)
        let width = pane.isSingle ? pane.size.width : pane.windowWidth
        // Both columns share this sky. With very large text and the keyboard the answer beside it needs the line,
        // and that nothing runs is what the title says already.
        let isShort = !metrics.showsHerd && type.isAccessibilitySize
        let herd = HerdLayout(model.animals, width: pane.size.width, leading: pane.insets.leading + Space.m, trailing: pane.insets.trailing + Space.m)
        let aim = Sky.Aim(size: CGSize(width: width, height: metrics.height), plain: metrics.plain, sunX: herd.sunX,
                          moon: isShort ? CGPoint(x: -100, y: -100) : CGPoint(x: herd.sunX, y: metrics.height - 45), light: model.light, sun: metrics.showsHerd ? model.sun : 0,
                          fog: model.fog, dark: scheme != .light,
                          ground: Tone.Role.ground.value(dark: scheme != .light, more: contrast == .increased))

        ZStack(alignment: .topLeading) {
            SkyView(sky: app.sky, height: metrics.height, herd: metrics.showsHerd ? herd : nil, fog: model.fog)
                .background(alignment: .bottom) {
                    // Pulling the list down shows more of the same sky.
                    Color(uiColor: UIColor(rgb: app.sky.zenith)).frame(height: 1200).offset(y: -metrics.height + 1)
                }
                .padding(.leading, -pane.insets.leading).padding(.trailing, -pane.insets.trailing)
            VStack(alignment: .leading, spacing: 0) {
                Text(digest.title).role(.hero).foregroundStyle(Tone.ink)
                    .lineLimit(type.isAccessibilitySize ? 2 : 1).minimumScaleFactor(0.7)
                    .contentTransition(reduced ? .identity : .numericText())
                    .accessibilityAddTraits(.isHeader).accessibilityIdentifier("inboxTitle")
                LinkCaption(active: pane.leads && captioned && news == nil && digest.missing == nil, isHome: true) {
                    if !(isShort && !pane.isSingle && digest.isIdle && digest.missing == nil && news == nil) {
                        Text(digest.missing ?? news ?? digest.subtitle).foregroundStyle(Tone.dim).lineLimit(2)
                            .contentTransition(.opacity).accessibilityIdentifier("inboxSubtitle")
                    }
                }.role(.live)
            }
            .motion(.strip, value: news)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { text = $0 }
            .padding(.leading, Margin.text).padding(.trailing, pane.rail == nil ? 104 : Margin.text)
            .accessibilitySortPriority(2)
            .padding(.top, pane.insets.top + metrics.lead)
            .modifier(FadesWithScroll(scroll: scroll))
        }
        .modifier(MovesWithScroll(scroll: scroll))
        .ignoresSafeArea(.container, edges: .top)
        .allowsHitTesting(false)
        .onChange(of: aim, initial: true) { _, aim in app.sky.aim(aim, reduced: reduced) }
    }
}

/// These two read the scroll position, so that the sky itself does not: with 60
/// sessions it would be laid out again for every frame.
private struct MovesWithScroll: ViewModifier {
    let scroll: InboxScroll
    @Environment(Pane.self) private var pane
    func body(content: Content) -> some View { content.offset(y: pane.isSingle ? scroll.offset : 0) }
}

/// In two columns the sky stays, and the list goes under its horizon softly.
private struct HorizonFade: View {
    let scroll: InboxScroll
    @Environment(Pane.self) private var pane
    var body: some View {
        let isUnder = !pane.isSingle && scroll.offset < -2
        LinearGradient(colors: [Tone.ground, Tone.ground.opacity(0)], startPoint: .top, endPoint: .bottom)
            .frame(height: 18).opacity(isUnder ? 1 : 0)
            .animation(.easeOut(duration: 0.15), value: isUnder)
            .allowsHitTesting(false).accessibilityHidden(true)
    }
}

private struct FadesWithScroll: ViewModifier {
    let scroll: InboxScroll
    @Environment(Pane.self) private var pane
    func body(content: Content) -> some View {
        content.opacity(pane.isSingle ? 1 - min(1, max(0, -scroll.offset / 40)) : 1)
    }
}

/// Buttons that stay, and the title once it has scrolled away.
private struct InboxBar: View {
    let title: String
    let missing: String?
    let scroll: InboxScroll
    let bar: BarSet
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    var body: some View {
        // Without buttons in it the bar is only as high as its text.
        let slim = pane.rail != nil
        HStack(spacing: Space.s) {
            // Only there once the large title has gone, so it is never read twice.
            if scroll.isCollapsed { VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Text(title).role(.name).foregroundStyle(Tone.ink)
                    if let group = scroll.group { Text(group).role(.live).foregroundStyle(Tone.dim).id(group).transition(.opacity) }
                }
                .lineLimit(1)
                // No line of its own while everything is fine.
                if let missing { Text(missing).role(.note).foregroundStyle(Tone.dim).lineLimit(1) }
                else if app.homeLink.notice?.isPassing == true { LinkCaption(isHome: true) { EmptyView() }.role(.note) }
            }
                .padding(.leading, Space.s)
                .transition(.opacity)
                .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader).accessibilitySortPriority(2)
            }
            Spacer(minLength: 0)
            BarCapsule(items: [bar.top, bar.second])
        }
        .frame(minHeight: slim ? 30 : Size.touch)
        .padding(.horizontal, Margin.bar)
        .padding(.top, pane.insets.top > 30 ? 0 : slim ? Space.m : 8)
        .background(alignment: .top) {
            EdgeFade(edge: .top, length: slim ? 20 : 30)
                .padding(.top, -pane.insets.top).padding(.bottom, slim ? -20 : -26)
                .padding(.leading, -pane.insets.leading).padding(.trailing, -pane.insets.trailing)
                .opacity(scroll.isCollapsed ? 1 : 0)
        }
        .animation(.easeOut(duration: 0.2), value: scroll.isCollapsed)
        .animation(.easeOut(duration: 0.2), value: scroll.group)
    }
}

struct SectionTitle: View {
    let text: String
    var count: Int?
    var first = false
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            Text(text).role(.section).foregroundStyle(Tone.ink)
            if let count, count > 0 { Text("\(count)").role(.section).fontWeight(.medium).monospacedDigit().foregroundStyle(Tone.quiet) }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, Margin.text).padding(.top, first ? Space.s : 22).padding(.bottom, Space.xs)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

/// Nothing is open on the Mac. Says where sessions come from.
private struct EmptyInbox: View {
    let start: () -> Void
    let history: (() -> Void)?
    @Environment(Pane.self) private var pane

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            Text("在 Mac 的 Herdr 里打开的会话，也会自己出现在这里。")
                .role(.said).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            // Elsewhere the bar at the bottom says it.
            if pane.rail != nil {
                Button("写第一个任务", action: start).buttonStyle(.pill(.ink)).accessibilityIdentifier("firstTask")
            }
            if let history {
                Button("接着以前的", action: history).buttonStyle(.pill(.raised)).accessibilityIdentifier("firstHistory")
            }
        }
        .padding(.horizontal, Margin.text).padding(.top, Space.xl)
        .frame(maxWidth: Size.reading, alignment: .leading)
        .accessibilityElement(children: .contain)
    }
}

/// Looking at a preview neither marks it read nor replaces the open conversation.
private struct ResultJump: View {
    let digest: InboxDigest
    let jump: (SessionID) -> Void
    @State private var last: SessionID?

    var body: some View {
        Button {
            guard let id = digest.nextResult(after: last) else { return }
            last = id
            jump(id)
            if UIAccessibility.isVoiceOverRunning, let card = digest.recent.first(where: { $0.id == id }) {
                let result = card.outcome == nil ? card.preview.map(RowText.flat) : Words.state(card)
                UIAccessibility.post(notification: .announcement, argument: [card.title, card.mac, result].compactMap { $0 }.joined(separator: "，"))
            }
        } label: {
            ViewThatFits(in: .horizontal) {
                Text("\(digest.results.count) 个新结果").fixedSize()
                Label("\(digest.results.count)", systemImage: "envelope.badge").labelStyle(.titleAndIcon)
            }
            .role(.liveStrong).monospacedDigit().foregroundStyle(Tone.ink)
            .lineLimit(1).minimumScaleFactor(0.65)
            .frame(width: Size.bar * 2 - Space.m, height: Size.bar).contentShape(Capsule())
        }
        .buttonStyle(.fade)
        .floating(in: Capsule(), interactive: true)
        .accessibilityLabel("下一个新结果").accessibilityValue("\(digest.results.count) 个未读")
        .accessibilityIdentifier("nextResult")
    }
}

/// The place to speak on this screen, always at the same spot.
struct NewTaskBar: View {
    let hold: Hold
    let action: () -> Void
    /// Nil when the Mac cannot go on with old conversations.
    let history: (() -> Void)?
    @Environment(AppModel.self) private var app
    var body: some View {
        // What was typed and not started stands here, like a draft in a session.
        let draft = app.launches.draftLine
        HStack(spacing: Space.s) {
            Button(action: action) {
                HStack(spacing: 10) {
                    Image(systemName: "square.and.pencil").font(.system(size: 18, weight: .medium)).foregroundStyle(Tone.ink)
                    Text(draft ?? "新任务").role(.said).foregroundStyle(draft == nil ? Tone.dim : Tone.ink).lineLimit(1)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, Space.l).frame(minHeight: Size.bar).contentShape(Capsule())
            }
            .buttonStyle(FadeStyle(pressed: 0.6, touched: hold.touched))
            .accessibilityLabel("新任务").accessibilityValue(draft.map { "草稿，\($0)" } ?? "")
            .holds(hold)
            .accessibilityIdentifier("newTask")
            .floating(in: Capsule(), interactive: true)
            if let history {
                BarItemView(item: BarItem("clock.arrow.circlepath", "接着以前的", id: "history", action: history), size: Size.bar)
                    .floating(in: Circle(), interactive: true)
            }
        }
    }
}

@MainActor struct InboxRefresh {
    enum Result { case pending, answered, partial, failed }
    private let macs: [(mac: AppStore, live: Bool, name: String)]

    init(_ store: Macs) {
        macs = store.all.map { ($0, $0.isConnected && !$0.isUnsure, store.title($0)) }
    }

    var confirmation: String {
        let names = macs.filter { $0.mac.refreshed }.map(\.name)
        return "已和" + names.joined(separator: "、") + "核对过"
    }
    var noReply: String { "还没收到" + macs.map(\.name).joined(separator: "、") + "的回应" }

    func result(expired: Bool = false) -> Result {
        var answered = 0
        var trying = false
        for (mac, live, _) in macs {
            if mac.refreshed { answered += 1; continue }
            switch mac.steadyLink {
            case .refused, .none: break
            case .online, .connecting, .waiting:
                if live && !expired { return .pending }
                trying = true
            }
        }
        if answered == 0 { return trying && !expired ? .pending : .failed }
        return answered == macs.count ? .answered : .partial
    }
}

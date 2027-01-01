import SwiftUI

/// One session as a conversation: header, crew, feed, the open request, composer.
struct ConversationScreen: View {
    let id: SessionID
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @State private var memory: FeedMemory
    @State private var renaming = false
    @State private var startsTask = false
    /// Set when the panel comes back for another reason than this session.
    @State private var startsOn: AppStore?
    /// The panel has the words for another assistant.
    @State private var handsOn = false
    @State private var closes = false
    @State private var reopens = false
    /// Where the crew strip stands. Measured, because large text and the
    /// connection strip push it down.
    @State private var crewTop = Size.touch

    init(id: SessionID, at place: ReadingPlace? = nil) {
        self.id = id
        _memory = State(initialValue: FeedMemory(place))
    }

    var body: some View {
        let chat = app.store.conversation(id)
        let card = app.decisions.held[id] ?? app.store.card(id)
        // Pages of workers and messages in the feed use everybody, `chat.crew`.
        let crew = app.store.listed(chat.crew, in: id)
        // The feed ends at the header. Behind it nothing can be seen, but the messages there
        // would count as lying in front of its keys, for tests and for what reads the screen.
        VStack(spacing: 0) {
            top(chat, card, crew).zIndex(1)
            FeedView(chat: chat, card: card, memory: memory)
                // The panels of this screen have said it already.
                .transformEnvironment(\.isCovered) { $0 = $0 || memory.crewOpen && crew?.workers.isEmpty == false }
        }
            .overlay(alignment: .top) { openCrew(chat, crew) }
            .coordinateSpace(.named("session"))
            .rail(bar(chat, card))
            .environment(chat)
            .panel(memory.selection?.title(in: chat) ?? "Worker", isPresented: flag(\.worker), fills: true) {
                if let selected = memory.selection, selected.item != nil {
                    CrewReportPanel(selected: selected, chat: chat, memory: memory)
                } else if let worker = memory.worker {
                    WorkerPanel(id: worker, chat: chat) { memory.worker = nil; memory.reading = $0 }
                }
            }
            .panel("改过的文件", isPresented: flag(\.changes), fills: true) { if let last = memory.changes { ChangesPanel(last: last, chat: chat, memory: memory) } }
            .panel("在对话里找", isPresented: Binding { memory.find.isOpen } set: { memory.find.isOpen = $0 }, fills: true) { FindPanel(find: memory.find, chat: chat, memory: memory) }
            .panel("那时说的", isPresented: Binding { memory.find.around != nil } set: { if !$0 { memory.find.around = nil } }, fills: true) {
                if let hit = memory.find.around { AroundPanel(hit: hit, chat: chat, memory: memory) }
            }
            .panel(memory.reading?.title ?? "", isPresented: Binding { memory.reading != nil } set: { if !$0 { memory.reading = nil } }, fills: true) {
                if let reading = memory.reading { ReaderPanel(reading: reading, chat: chat) { memory.quote($0, into: chat) } }
            }
            .panel("额度", isPresented: Binding { memory.usage != nil } set: { if !$0 { memory.usage = nil } }) {
                if let mac = memory.usage, app.store.all.contains(where: { $0 === mac }) {
                    if app.store.several || card?.agent == .claude { SessionUsage(mac: mac, agent: card?.agent) }
                    else { UsagePanel() }
                }
            }
            .panel("常用语", isPresented: Binding { memory.editsPhrases } set: { memory.editsPhrases = $0 }, fills: true) { PhrasesEditor() }
            .panel("重命名", isPresented: $renaming) { if let card { RenamePanel(card: card) { renaming = false } } }
            .panel("关闭会话", isPresented: $closes, asks: true) { ClosePanel(id: id, column: .session) { closes = false } }
            .panel("换成直接连接", isPresented: $reopens, asks: true) { ReopenPanel(id: id, column: .session) { reopens = false } }
            .panel(handsOn ? "交给另一个助手" : "新任务", isPresented: $startsTask, scrolls: false) { NewTaskPanel(here: id, on: startsOn, handsOn: handsOn) { startsTask = false } }
            .reopensTask(isFree: !startsTask && !renaming && !closes && !reopens && memory.worker == nil && memory.reading == nil && memory.usage == nil && !memory.find.isOpen && memory.changes == nil) { startsOn = $0; handsOn = false; startsTask = true }
            .opensPages(from: id, over: .session)
            .onChange(of: pane.isShown, initial: true) { _, isShown in
                if isShown { app.store.snags?.shown(chat, rows: chat.items.count) }
                app.router.pages.comes(id, isShown)
            }
            .onDisappear { app.router.pages.comes(id, false) }
            .onAppear { memory.crewOpen = app.options.screen == .crew }
            .accessibilityAction(.escape) { app.router.back() }
    }

    private func flag(_ path: ReferenceWritableKeyPath<FeedMemory, String?>) -> Binding<Bool> {
        Binding { memory[keyPath: path] != nil } set: { if !$0 { memory[keyPath: path] = nil } }
    }

    /// In two columns next to the inbox both titles stand in the same sky.
    private var sharesSky: Bool { !pane.isSingle && pane.origin > 0 }

    @ViewBuilder private func top(_ chat: Conversation, _ card: SessionCard?, _ crew: CrewState?) -> some View {
        VStack(spacing: Space.s) {
            ConversationHeader(card: card, title: card.map(app.actions.title) ?? "会话", bar: bar(chat, card))
                .accessibilitySortPriority(2)
                .frame(minHeight: sharesSky ? max(Size.touch, app.sky.height - pane.insets.top - 8) : nil, alignment: .top)
                .padding(.top, pane.insets.top > 30 ? 0 : 8)
            VStack(spacing: 0) {
                HealthLine(HealthNote(card), isWriting: memory.focus.isActive, isTall: memory.focus.isTall, seen: app.phone.healthRead).padding(.horizontal, Space.s)
                VStack(spacing: Space.s) {
                    if pane.leads { LinkStrip().padding(.horizontal, Space.s) }
                    if let crew, !crew.workers.isEmpty {
                        // The open list floats above this place and has its own strip.
                        Group {
                            if memory.crewOpen { Color.clear.frame(height: 58) } else { CrewBar(crew: crew, memory: memory) }
                        }
                            .onGeometryChange(for: CGFloat.self) { $0.frame(in: .named("session")).minY } action: { crewTop = $0 }
                    } else if memory.crewCleared, let hidden = app.store.hiddenCrew(chat.crew, in: id) {
                        CrewUndo(id: id, label: hidden)
                    }
                }
            }
            .padding(.horizontal, Margin.bar).readingWidth()
        }
        .padding(.bottom, Space.xs)
        .background(alignment: .top) {
            if sharesSky {
                VStack(spacing: 0) {
                    SkyView(sky: app.sky, height: app.sky.height, offset: pane.origin)
                    Spacer(minLength: 0)
                }
                .background(Tone.ground)
                .overlay(alignment: .bottom) {
                    LinearGradient(colors: [Tone.ground, Tone.ground.opacity(0)], startPoint: .top, endPoint: .bottom)
                        .frame(height: 22).offset(y: 22).allowsHitTesting(false)
                }
                .padding(.top, -pane.insets.top).padding(.leading, -pane.insets.leading).padding(.trailing, -pane.insets.trailing)
            } else {
                EdgeFade(edge: .top)
                    .padding(.top, -pane.insets.top).padding(.bottom, -22)
                    .padding(.leading, -pane.insets.leading).padding(.trailing, -pane.insets.trailing)
            }
        }
    }

    /// The open list floats above the feed, so opening it moves nothing.
    @ViewBuilder private func openCrew(_ chat: Conversation, _ crew: CrewState?) -> some View {
        if memory.crewOpen, let crew, !crew.workers.isEmpty {
            GeometryReader { proxy in
                let lead = crewTop - proxy.frame(in: .named("session")).minY
                ZStack(alignment: .top) {
                    Color.clear.contentShape(Rectangle()).onTapGesture { Motion.expand.run { memory.crewOpen = false } }
                        .padding(.top, lead)
                        // As an element it would lie over the list for a searching
                        // finger. The strip itself closes the list as well.
                        .accessibilityHidden(true)
                    CrewBar(crew: crew, memory: memory, room: proxy.size.height - lead - memory.barHeight - Space.m) { worker in
                        // Everybody, also those that are hidden already.
                        if let all = chat.crew { app.store.clear(all, in: id, only: worker) }
                        memory.crewCleared = true
                        // With the last one the strip goes. It comes back closed.
                        if app.store.listed(chat.crew, in: id)?.workers.isEmpty != false { memory.crewOpen = false }
                    }
                        .padding(.horizontal, Margin.bar).readingWidth().padding(.top, lead)
                }
            }
            .transition(.answer)
        }
    }

    private func bar(_ chat: Conversation, _ card: SessionCard?) -> BarSet {
        let count = pane.isSingle ? app.router.otherWaits(than: id).count : 0
        let label = count > 0 ? "返回收件箱，另有 \(count) 件事等你" : "返回收件箱"
        return BarSet(top: pane.isSingle ? BarItem("chevron.left", label, id: "back", alarm: count > 0 ? "‹ \(count)" : nil) { app.router.backToInbox() } : nil,
               second: BarItem(menu: "ellipsis", "会话选项", id: "sessionMore", state: state(of: chat, card)) { more(chat, card) },
               first: terminal)
    }

    /// Closes a drawer as well. Beside the terminal it is not needed.
    private var terminal: BarItem? {
        let isOpen = app.router.route.terminal && app.router.route.page == nil
        guard pane.isSingle || !isOpen else { return nil }
        return BarItem("apple.terminal", isOpen ? "收起终端" : "打开终端", id: "openTerminal") { isOpen ? app.router.back() : app.router.openTerminal() }
    }

    private func canFill(_ chat: Conversation, _ card: SessionCard?) -> Bool {
        !chat.draft.isEmpty && !chat.draft.contains("\n") && card?.state != .needsYou && app.canAct && chat.draftTarget == .same && !memory.focus.isMarked
    }

    /// Everything that decides about the entries below, and who is meant by them.
    private func state(of chat: Conversation, _ card: SessionCard?) -> [AnyHashable] {
        [chat.canJumpToQuestion, chat.unavailable == nil, !memory.focus.isMarked && app.actions.canInterrupt(card, with: chat), !memory.focus.isMarked && app.actions.canSendLater(card, with: chat),
         canFill(chat, card), app.store.isDemo,
         card.map(app.actions.canClose), card?.agent, card?.key, card?.stateAt, card?.fallback, app.tuning.isOffered(card), card.map(app.actions.canReopen)]
    }

    /// The panel of a new task with what is needed to go on here. Nothing starts by itself.
    private func handOn(_ chat: Conversation, _ card: SessionCard) {
        guard let text = HandOn.text(chat.items, from: card.agent) else { return app.toaster.show("还没有读到你的要求，等内容到了再试", in: .session) }
        memory.focus.commit()
        memory.focus.dismiss()
        guard let mac = app.launches.handOn(text, from: card) else { return app.toaster.show(LinkIssue.storage.localizedDescription, in: .session) }
        startsOn = mac
        handsOn = true
        startsTask = true
    }

    @ViewBuilder private func more(_ chat: Conversation, _ card: SessionCard?) -> some View {
            if let card, app.actions.canReopen(card) {
                Button("换成直接连接", systemImage: "link") { memory.focus.commit(); memory.focus.dismiss(); reopens = true }
            } else if let fallback = card?.fallback { Text(fallback.words).role(.note).foregroundStyle(Tone.dim) }
            Button("跳到我上一句", systemImage: "arrow.up.message") { memory.jump += 1 }
                .disabled(!chat.canJumpToQuestion)
            // What is about the words in the editor cannot wait, and with very large text the menu shows only its
            // first entries. A held key shows its symbol then instead of its menu.
            if !memory.focus.isMarked, app.actions.canSendLater(card, with: chat) {
                Button("等这轮结束再发", systemImage: "clock") {
                    guard app.decisions.isMessage(in: id) else { return app.toaster.show(Decisions.gone, in: .session) }
                    if chat.sendLater() { Haptic.send.play() }
                }
            }
            if let card, !memory.focus.isMarked, app.actions.canInterrupt(card, with: chat) {
                Button("打断并发送", systemImage: "stop.circle") {
                    if app.decisions.isMessage(in: id) { _ = app.actions.interrupt(card, with: chat) } else { app.toaster.show(Decisions.gone, in: .session) }
                }
            }
            if canFill(chat, card) {
                Button("只填入，不提交", systemImage: "text.cursor") { if chat.send(.fill) { Haptic.send.play() } }
            }
            Button("在这里开新任务", systemImage: "square.and.pencil") { startsOn = nil; handsOn = false; startsTask = true }
            if let card, card.canReceiveDraft, chat.canJumpToQuestion {
                Button("交给另一个助手", systemImage: "arrow.turn.up.right") { handOn(chat, card) }
            }
            Button("重命名", systemImage: "pencil") { renaming = true }
            // Its key at the editor makes room for what is being written.
            if app.tuning.isOffered(card) {
                Button("换模型", systemImage: "cpu") { memory.focus.commit(); memory.focus.dismiss(); app.tuning.show(id) }
            }
            if chat.unavailable == nil {
                Button("在对话里找", systemImage: "magnifyingglass") { memory.focus.commit(); memory.focus.dismiss(); memory.find.isOpen = true }
            }
            if !memory.crewCleared, app.store.listed(chat.crew, in: id)?.workers.isEmpty == true, app.store.hiddenCrew(chat.crew, in: id) != nil {
                Button("显示已隐藏的 worker", systemImage: "eye") { Motion.expand.run { app.store.of(id).restoreCrew(in: id) } }
            }
            if app.store.isDemo { Button("模拟断线", systemImage: "wifi.slash") { app.store.simulateDemoDisconnect() } }
            if let card, app.actions.canClose(card) {
                Divider()
                Button("关闭会话", systemImage: "xmark", role: .destructive) { closes = true }
            }
    }
}

/// Animal and title, and the buttons when the column has no rail for them.
struct ConversationHeader: View {
    let card: SessionCard?
    let title: String
    let bar: BarSet
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane

    var body: some View {
        HStack(spacing: Space.s) {
            if pane.rail == nil, let back = bar.top { BarItemView(item: back, size: Size.touch).floating(in: Circle(), interactive: true) }
            if let card, pane.size.width > 340 {
                AnimalView(kind: card.agent, pose: SceneModel.pose(card), cell: 2).padding(.leading, pane.rail == nil && bar.top != nil ? 0 : Space.s)
            }
            VStack(alignment: .leading, spacing: 0) {
                Text(title).role(.name).foregroundStyle(Tone.ink).lines(1).accessibilityAddTraits(.isHeader)
                if let card {
                    let decision = card.state == .needsYou ? app.decisions.phase(card.id).heading : nil
                    let state = app.actions.progress(card.id) ?? decision ?? Words.state(card)
                    LinkCaption(active: pane.leads) {
                        ViewThatFits(in: .horizontal) {
                            if card.mac != nil { Text("\(state)，\(Words.whole(card))") }
                            Text("\(state)，\(Words.place(card))")
                            Text("\(state)，\(Words.at(card.folder))")
                            Text(state)
                        }.foregroundStyle(Tone.dim).lines(1)
                    }.role(.note)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine).accessibilityIdentifier("sessionTitle")
            BarCapsule(items: [bar.first, bar.second])
        }
        .frame(minHeight: Size.touch)
        .padding(.horizontal, Margin.bar)
    }
}


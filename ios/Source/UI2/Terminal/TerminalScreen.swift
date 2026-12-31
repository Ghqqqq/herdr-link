import SwiftUI

/// The Mac's screen. Dark in both appearances, because it is a window onto it.
struct TerminalScreen: View {
    let id: SessionID
    @Environment(AppModel.self) private var app
    var body: some View { TerminalBody(session: app.terminals.session(id)) }
}

private struct TerminalBody: View {
    let session: TerminalSession
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @State private var check: FirstRun?
    @State private var pasting: PasteDraft?
    /// The line that several pasted lines would go on with.
    @State private var prefix: FirstRun?
    @State private var waits = false
    @State private var showsDropped = false
    @State private var closes = false
    @State private var startsTask = false
    @State private var startsOn: AppStore?
    /// Of the header on the whole screen.
    @State private var headerHeight: CGFloat = Size.touch
    /// 0 follows the text size of the system.
    @AppStorage("consoleFont") private var chosenSize = 0
    @Environment(\.dynamicTypeSize) private var type

    private var card: SessionCard? { app.store.card(session.id) }
    /// A terminal that the inbox does not list yet is treated like a shell when it was opened as one.
    private var isShell: Bool { card.map { $0.agent == .shell } ?? app.router.route.isShell }
    private var hasFolder: Bool { card.map { $0.agent == .shell && !$0.folder.isEmpty } ?? false }
    private var isOpen: Bool { app.router.route.session == session.id && app.router.route.showsTerminal }
    /// A page lies on it. In two columns it stands beside it, and both can be used.
    private var isBelowPage: Bool { app.router.route.page == .terminal && pane.isSingle }
    /// It covers the lower part of the conversation.
    private var isDrawer: Bool { pane.drawer > 0 }
    private var fontSize: Int { TerminalInk.sizes.contains(chosenSize) ? chosenSize : TerminalInk.standard(UIContentSizeCategory(type)) }
    /// A key would really be written now.
    private var isReady: Bool { session.link.ready && session.isLive && !session.isRenewing && app.canAct(session.id) }

    var body: some View {
        VStack(spacing: 0) {
            header.zIndex(1)
            screen
            keys
        }
        .coordinateSpace(.named("terminal"))
        .background { Tone.screen.ignoresSafeArea() }
        .rail(bar)
        .panel(pasting?.text.contains("\n") == true ? "粘贴多行内容" : "粘贴内容", isPresented: Binding { pasting != nil } set: { if !$0 { pasting = nil } }) {
            if let pasting {
                PasteReview(paste: pasting, isReady: isReady || !pasting.target.isShell, line: session.commandLine, prefix: prefix, cancel: { self.pasting = nil }, run: insert)
            }
        }
        .panel("关闭会话", isPresented: $closes, asks: true) { ClosePanel(id: session.id, column: .terminal) { closes = false } }
        .panel("新任务", isPresented: $startsTask, scrolls: false) {
            NewTaskPanel(here: session.id, on: startsOn) { startsTask = false }
        }
        .reopensTask(isFree: !startsTask && !closes && pasting == nil && app.history.column != .terminal) { mac in
            guard isOpen, isShell, canEdit() else { return }
            startsOn = mac
            startsTask = true
        }
        .showsHistory()
        .onAppear(perform: connect)
        .onChange(of: isOpen, initial: true) { _, open in
            if open {
                session.open()
                pasting = session.unsent
                session.unsent = nil
            } else { session.rest(); endCheck(); pasting = nil; showsDropped = false; startsTask = false }
        }
        .onChange(of: session.link.ready) { _, ready in session.readyChanged(ready, online: app.canAct) }
        .onChange(of: isOpen && pane.isShown && !isBelowPage && isReady) { _, visible in
            if visible { app.router.markVisible() }
        }
        .onChange(of: app.canAct) { _, online in if online { session.cameOnline() } }
        .onChange(of: fontSize, initial: true) { _, size in
            session.canvas.setFont(size)
            app.terminals.drawer.line = session.canvas.ink.cell.height
        }
        .onChange(of: session.glances) { look() }
        .onChange(of: session.dropped) { warnDropped() }
        .onChange(of: isReady) { _, ready in
            if !ready, session.link.unconfirmed { showsDropped = false }
            guard ready else { if !session.isRenewing { endCheck() }; return }
            Task { [view = session.link.view] in
                try? await Task.sleep(for: .seconds(3))
                if isReady, session.link.view == view { session.forgetLostKeys() }
            }
        }
        // A key that is held down must not go on behind something else.
        .onChange(of: isBelowPage || pasting != nil || closes || startsTask) { _, covered in if covered { session.canvas.catcher.release(); session.keyboard.dismiss() } }
        .onChange(of: pasting?.runs == true) { _, runs in
            prefix = runs ? FirstRun(session.commandLine) : nil
            session.followsLine = runs || check != nil
        }
        .task(id: isOpen) { waits = false; try? await Task.sleep(for: .milliseconds(400)); waits = true }
        .accessibilityAction(.escape) { app.router.back() }
    }

    private func connect() {
        let keyboard = session.keyboard, canvas = session.canvas, catcher = canvas.catcher
        canvas.tapped = { if canEdit() { keyboard.toggle() } }
        canvas.reachedEnd = { [weak app, id = session.id] in
            guard let app, app.router.route.session == id, app.router.route.showsTerminal else { return }
            app.router.markVisible()
        }
        canvas.linkTapped = { url in follow(url) }
        canvas.historyNotice = { [toaster = app.toaster] in toaster.show($0, in: .terminal) }
        keyboard.view = catcher
        catcher.keyboard = keyboard
        catcher.typed = { text in
            guard canEdit() else { return }
            endCheck()
            if !session.type(text) { Haptic.failure.play() }
        }
        catcher.pressed = press
        catcher.accepts = {
            // Opened again by itself, it only takes a moment. The key is refused by the link.
            if isReady || session.isRenewing { return true }
            endCheck()
            session.miss()
            return false
        }
        catcher.pasted = { paste($0, for: session.target) }
        catcher.composing = { text in
            endCheck()
            session.compose(text)
        }
        catcher.resizes = { resize($0) }
        catcher.activeChanged = { [weak canvas, terminals = app.terminals] in
            canvas?.paintCaret()
            terminals.typingChanged?()
        }
        catcher.copies = { [weak canvas] in
            guard let canvas, canvas.hasSelection else { return false }
            canvas.copySelection()
            return true
        }
        canvas.fontChosen = { chosenSize = $0 }
        canvas.menuActions = { text in
            guard !isShell else { return [] }
            return [UIAction(title: "引用到对话") { _ in quote(text) }]
        }
    }

    // MARK: Header

    private var back: BarItem {
        BarItem(isDrawer ? "chevron.down" : "chevron.left", isShell ? "返回收件箱" : isDrawer ? "收起终端" : "返回对话", id: "terminalBack") { app.router.back() }
    }
    private var options: BarItem { BarItem(menu: "ellipsis", "终端选项", id: "terminalMore", state: [fontSize, chosenSize, session.isWide, isReady, isShell, hasFolder, isDrawer, pane.isSingle, pane.size.height >= Drawer.least, card.map(app.actions.canClose)]) { more } }

    /// A drawer closes where the key stands that has opened it.
    private var bar: BarSet { isDrawer ? BarSet(second: options, first: back) : BarSet(top: back, first: options) }

    private var header: some View {
        HStack(alignment: isDrawer ? .top : .center, spacing: Space.s) {
            if pane.rail == nil { BarItemView(item: back, size: Size.touch).floating(in: Circle(), interactive: true) }
            VStack(alignment: .leading, spacing: 0) {
                Text(pane.isSingle || isShell ? card.map(app.actions.title) ?? "终端" : "终端").role(.name).foregroundStyle(Tone.ink).lines(1)
                if let card { LinkCaption(active: pane.leads) { Text(Words.whole(card)).foregroundStyle(Tone.dim).lines(1) }.role(.note) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
            .opacity(isDrawer ? 0 : 1).accessibilityHidden(isDrawer)
            BarCapsule(items: [options])
        }
        .frame(minHeight: Size.touch)
        // Also in a drawer, where large text is cut: the Mac hears of the whole screen.
        .fixedSize(horizontal: false, vertical: true)
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { headerHeight = $0 }
        // With its keys in the rail a drawer only needs room for the handle.
        .frame(height: isDrawer ? pane.rail == nil ? Size.touch : 26 : nil, alignment: .top)
        .overlay(alignment: .top) { if isDrawer { handle } }
        // Of its own, otherwise a single key gets the frame of all of it.
        .accessibilityElement(children: .contain).accessibilitySortPriority(2)
        // On one line with the text of the terminal.
        .padding(.horizontal, Margin.bar).padding(.top, isDrawer ? Space.xs : lead).padding(.bottom, Self.gap)
    }

    /// Above the header of the whole screen.
    private var lead: CGFloat { pane.insets.top > 30 ? 0 : 8 }

    /// Pulling it is up to `ShellHost`.
    private var handle: some View {
        Button { app.router.pull(to: 1) } label: {
            Capsule().fill(Tone.screenInk.opacity(0.4)).frame(width: 40, height: 5)
                .padding(.top, pane.rail == nil ? 0 : Space.s).frame(width: 140, height: Size.touch, alignment: pane.rail == nil ? .center : .top)
                .contentShape(Rectangle())
        }
        .buttonStyle(.fade).accessibilityLabel("终端铺满屏幕").accessibilityIdentifier("terminalHandle")
    }

    @ViewBuilder private var more: some View {
        ControlGroup {
            Button("缩小", systemImage: "textformat.size.smaller") { resize(-1) }.disabled(fontSize <= TerminalInk.sizes.lowerBound)
            Button("放大", systemImage: "textformat.size.larger") { resize(1) }.disabled(fontSize >= TerminalInk.sizes.upperBound)
        }
        if chosenSize != 0 { Button("字号跟随系统", systemImage: "arrow.uturn.backward") { chosenSize = 0 } }
        Button(session.isWide ? "恢复宽度" : "看宽一点", systemImage: session.isWide ? "arrow.uturn.backward" : "arrow.left.and.right") {
            if canEdit() { session.toggleWidth() }
        }.disabled(!isReady)
        Button("拷贝画面文字", systemImage: "doc.on.doc") { copy(session.canvas.visibleText) }
        Button("按原行拷贝", systemImage: "text.alignleft") { copy(session.canvas.visibleRowsText) }
        Section {
            Button("上一页", systemImage: "chevron.up") { session.canvas.page(older: true) }
            Button("下一页", systemImage: "chevron.down") { session.canvas.page(older: false) }
        }
        if !isDrawer, !isShell, pane.isSingle, pane.size.height >= Drawer.least {
            Button("只占下半屏", systemImage: "rectangle.bottomhalf.inset.filled") { app.router.pull(to: Drawer.half) }
        }
        if hasFolder {
            Button("在这里开新任务", systemImage: "square.and.pencil") {
                guard isOpen, hasFolder, canEdit() else { return }
                startsOn = nil
                startsTask = true
            }
        }
        // An assistant is closed from its conversation, a shell has only this place.
        if isShell, let card, app.actions.canClose(card) {
            Button("关闭会话", systemImage: "xmark", role: .destructive) { if canEdit() { closes = true } }
        }
    }

    private func copy(_ text: String) {
        UIPasteboard.general.string = text
        Haptic.tick.play()
        app.toaster.show("已拷贝", in: .terminal)
    }

    private func resize(_ step: Int) { chosenSize = min(TerminalInk.sizes.upperBound, max(TerminalInk.sizes.lowerBound, fontSize + step)) }

    // MARK: Screen

    /// Height of the terminal on the whole screen without the keyboard. The Mac only
    /// hears of this one, so nothing is arranged again there when the keyboard comes
    /// and goes, or when a drawer is pulled.
    private func fullHeight(from top: CGFloat) -> CGFloat {
        let below = ColumnRoot<EmptyView>.lift(pane.insets.bottom, 0, line: pane.barLine) + KeyBar.rest(hasRail: pane.rail != nil) + Self.gap
        return pane.size.height - pane.insets.top - top - below
    }

    private static let gap = Drawer.gap

    private var screen: some View {
        GeometryReader { proxy in
            let visible = proxy.size.height
            let full = max(visible, fullHeight(from: isDrawer ? lead + headerHeight + Self.gap : proxy.frame(in: .named("terminal")).minY))
            CanvasHolder(canvas: session.canvas, covered: full - visible, isPulled: pane.isPulled).frame(width: proxy.size.width, height: full)
        }
        .padding(.horizontal, Margin.bar).padding(.bottom, Self.gap)
        .overlay(alignment: .bottom) {
            if session.isWide {
                WidthMark(canvas: session.canvas).frame(height: 2).padding(.bottom, 2).padding(.horizontal, Margin.bar)
                    .allowsHitTesting(false).accessibilityHidden(true)
            }
        }
        .overlay(alignment: .top) { if pane.leads { LinkStrip().padding(.horizontal, Margin.bar).background(Tone.screen) } }
        .overlay(alignment: .top) {
            // Lines come out below the handle, cut wherever the drawer stands.
            if isDrawer { LinearGradient(colors: [Tone.screen, Tone.screen.opacity(0)], startPoint: .top, endPoint: .bottom).frame(height: 14).allowsHitTesting(false) }
        }
        .overlay { state }
        .overlay(alignment: .bottom) {
            if session.isReading {
                Button { session.canvas.toEnd(animated: true) } label: {
                    Label("回到最新", systemImage: "arrow.down").role(.liveStrong).foregroundStyle(Tone.ink)
                        .padding(.horizontal, Space.l).frame(minHeight: Size.touch)
                }
                .buttonStyle(.fade).floating(in: Capsule(), interactive: true).padding(.bottom, Space.m).accessibilityIdentifier("latest").transition(.opacity)
            }
        }
        .motion(.strip, value: session.isReading)
    }

    @ViewBuilder private var state: some View {
        if session.isLost, app.canAct {
            let failed = session.closeCode == "input_failed"
            VStack(spacing: Space.m) {
                Text(failed ? "终端连接已断开" : session.closeCode == "busy" ? "Mac 正忙，暂时打不开终端" : "Mac 没有送来画面").role(.live).foregroundStyle(Tone.ink)
                Button(failed ? "重新连接" : "再试一次") { session.open() }.buttonStyle(.pill(.raised)).fixedSize().accessibilityIdentifier("retryTerminal")
            }
            .padding(Space.xl).background(Color(uiColor: Self.deck), in: RoundedRectangle.soft(Radius.card))
        } else if !session.isLive, waits, !session.canvas.hasPicture {
            Text(app.isOffline ? "连上后显示画面" : "正在取画面").role(.live).foregroundStyle(Tone.dim)
        }
    }

    // MARK: Keys

    private static let deck = UIColor(rgb: 0x23243B)

    private var keys: some View {
        VStack(spacing: 0) {
            if let check { FirstRunStrip(check: check, isFirst: !session.isTrusted, cancel: { endCheck() }, run: { run() }).transition(.opacity) }
            else if session.hasLostKeys { notice(session.link.unconfirmed ? "上次的按键可能已送到，请先看终端" : "正在重新连接，刚才的按键没有发出", id: "lostKeys") }
            else if session.pasteLeft != nil {
                HStack(spacing: Space.s) {
                    Text("正在一行一行执行，还剩 \(session.pasteLinesLeft) 行").role(.note).foregroundStyle(Tone.screenInk).monospacedDigit().frame(maxWidth: .infinity, alignment: .leading)
                    Button("停下") { session.stopPaste() }.buttonStyle(.pill(.raised)).fixedSize().accessibilityIdentifier("stopPaste")
                }
                .padding(.horizontal, Space.m).padding(.top, Space.m).transition(.opacity)
            }
            else if showsDropped { notice("刚才的按键没有送到，请先看终端", id: "droppedKeys") }
            KeyBar(keyboard: session.keyboard, agent: card?.agent ?? .shell, ready: isReady || session.isRenewing, canEdit: canEdit, press: press, type: { session.canvas.catcher.typed?($0) }, beginPaste: beginPaste, drawer: app.terminals.drawer)
        }
        .background { Color(uiColor: Self.deck).ignoresSafeArea() }
        .motion(.strip, value: check != nil)
        .motion(.strip, value: showsDropped)
        .motion(.strip, value: session.pasteLeft == nil)
        .motion(.strip, value: session.hasLostKeys)
    }

    private func notice(_ text: String, id: String) -> some View {
        Label(text, systemImage: "exclamationmark.circle").role(.note).foregroundStyle(Tone.screenInk)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, Space.m).padding(.top, Space.m)
            .accessibilityIdentifier(id).transition(.opacity)
    }

    private func canEdit() -> Bool {
        guard session.isComposing else { return true }
        app.toaster.show("请先选好正在输入的字", in: .terminal)
        return false
    }

    private func press(_ pressed: ControlKey) {
        guard canEdit() else { return }
        let key = isShell && pressed == .newline ? ControlKey.enter : pressed
        // Only the named program may receive this Return. It earns no shell trust.
        if key == .enter, isShell, check == nil, let program = session.link.program, !TerminalPrompt.isPrivate(session.canvas.latest) {
            if !session.press(.enter, program: program) { Haptic.failure.play() }
            return
        }
        // Also later a line that nobody can have seen yet is shown first.
        if key == .enter, isShell, check != nil || !session.isTrusted || !session.isFamiliar {
            if check != nil { run(); return }
            guard isReady else { session.miss(); Haptic.failure.play(); return }
            beginCheck()
            return
        }
        // Whatever else is pressed can change the line. It has to be looked at again.
        endCheck()
        if !session.press(key) {
            Haptic.failure.play()
            if key == .newline || key.isModifiedArrow { app.toaster.show("这个按键没有发出，请检查 Mac 上的版本", in: .terminal) }
        }
    }

    private func beginCheck() {
        session.canvas.learnAbove()
        session.followsLine = true
        let line = session.commandLine
        check = FirstRun(line)
        if line.isSettled, line.isCertain { UIAccessibility.post(notification: .announcement, argument: "第一次执行：" + FirstRunStrip.clean(line.text)) }
    }

    private func look() {
        check?.look(at: session.commandLine)
        prefix?.look(at: session.commandLine)
    }

    private func endCheck() {
        session.followsLine = prefix != nil
        if check != nil { check = nil }
    }

    /// Runs exactly the line that is shown, or nothing.
    private func run() {
        look()
        guard let check, check.canRun() else { return }
        endCheck()
        if session.runFirst(earnsTrust: check.earnsTrust, view: session.link.view) { Haptic.decide.play() } else { Haptic.failure.play() }
    }

    private func warnDropped() {
        guard !session.link.unconfirmed else { return }
        Haptic.failure.play()
        showsDropped = true
        let count = session.dropped
        Task {
            try? await Task.sleep(for: .seconds(4))
            if session.dropped == count { showsDropped = false }
        }
    }

    // MARK: Paste, links, quotes

    private func beginPaste() -> (String) -> Void {
        let target = session.target, view = session.link.view, n = session.link.lastSequence
        return { text in
            paste(text, for: target, review: session.link.view != view || session.link.lastSequence != n || check != nil)
        }
    }

    private func paste(_ text: String, for target: PasteTarget, review: Bool = false) {
        guard isOpen, canEdit() else { return }
        endCheck()
        guard let paste = TerminalPaste(text) else { app.toaster.show("剪贴板里没有文字", in: .terminal); return }
        if paste.text.isEmpty, let problem = paste.problem { app.toaster.show(problem, in: .terminal); return }
        if let draft = session.paste(paste, for: target, review: review) { pasting = draft }
    }

    private func insert() {
        guard let draft = pasting, draft.problem == nil, canEdit() else { return }
        // Looked at for this program in this opening, and for nothing else.
        guard draft.target == session.target else {
            pasting = PasteDraft(text: draft.text, target: draft.target, note: PasteResult(reason: .moved).note)
            return
        }
        guard draft.target.isShell else { if quote(draft.text, asQuote: false) { pasting = nil }; return }
        look()
        guard !draft.steps.isEmpty, !draft.runs || prefix?.isKnown() == true else { return }
        let line = prefix?.line
        pasting = nil
        Haptic.decide.play()
        Task {
            let result = await session.paste(draft.steps, after: line, for: draft.target)
            guard result.reason != .done else { return }
            Haptic.failure.play()
            guard !result.rest.text.isEmpty else { if let note = result.note { app.toaster.show(note, in: .terminal) }; return }
            // What was not sent is not lost. It only goes on when nothing of it can have arrived.
            let rest = PasteDraft(text: result.rest.text, steps: result.canGoOn ? result.rest : [], target: draft.target, note: result.note)
            if isOpen { pasting = rest } else { session.unsent = PasteDraft(text: rest.text, target: rest.target, note: rest.note) }
        }
    }

    /// Several lines would be sent one by one here. In the conversation they stay together.
    @discardableResult
    private func quote(_ text: String, asQuote: Bool = true) -> Bool {
        let chat = app.store.conversation(session.id)
        // The editor beside it would overwrite the quote with its unfinished word.
        guard !chat.isComposing else { app.toaster.show("先选好正在输入的字，再引用", in: .terminal); return false }
        let piece = asQuote ? text.split(separator: "\n", omittingEmptySubsequences: false).map { "> " + $0 }.joined(separator: "\n") + "\n" : text
        chat.draft = chat.draft.isEmpty ? piece : chat.draft + "\n" + piece
        session.canvas.clearSelection()
        Haptic.tick.play()
        app.router.wantsKeyboard = session.id
        if pane.isSingle, !isDrawer { app.router.back() }
        return true
    }

    private func follow(_ url: URL) {
        guard canEdit() else { return }
        session.keyboard.dismiss()
        app.router.openPage(url, from: session.id, over: .terminal)
    }
}

private struct WidthMark: UIViewRepresentable {
    let canvas: TerminalCanvas

    func makeUIView(context: Context) -> UIView {
        let track = UIView(), mark = UIView()
        mark.backgroundColor = Tone.Role.screenInk.uiColor.withAlphaComponent(0.45)
        mark.layer.cornerRadius = 1
        track.addSubview(mark)
        return track
    }

    func updateUIView(_ view: UIView, context: Context) { canvas.widthMark = view.subviews.first }
}

/// The view belongs to the session, so it survives every change of the layout.
private struct CanvasHolder: UIViewRepresentable {
    let canvas: TerminalCanvas
    let covered: CGFloat
    let isPulled: Bool
    func makeUIView(context: Context) -> TerminalCanvas { canvas }
    func updateUIView(_ view: TerminalCanvas, context: Context) {
        view.isPulled = isPulled
        view.covered = max(0, covered.rounded())
    }
}

/// A paste that waits for a look, or the rest of one that was stopped.
struct PasteDraft {
    var text: String
    /// Empty when it can only be read and copied.
    var steps: [PasteStep] = []
    var target: PasteTarget
    var note: String?
    /// Why nothing of it can be sent.
    var problem: String?
    var conversion: String?
    /// Something of it is executed, and the first line together with what stands
    /// at the cursor.
    var runs: Bool { steps.contains(.enter) }
}

/// Everything that a paste would do, before it does it.
private struct PasteReview: View {
    let paste: PasteDraft
    let isReady: Bool
    /// What stands at the cursor. The first line continues it.
    let line: TerminalSession.CommandLine
    let prefix: FirstRun?
    let cancel: () -> Void
    let run: () -> Void

    /// Nothing to send, only something to keep.
    private var isOver: Bool { paste.steps.isEmpty && (paste.target.isShell || paste.note != nil || paste.problem != nil) }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            if let note = paste.note ?? paste.conversion { Text(note).role(.live).foregroundStyle(Tone.ink).accessibilityIdentifier("pasteNote") }
            if let problem = paste.problem { Text(problem).role(.live).foregroundStyle(Tone.bad) }
            ScrollView {
                Text(paste.text.prefix(TerminalPaste.mostShown)).role(.code).foregroundStyle(Tone.ink).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(Space.m)
            }
            .scrollBounceBehavior(.basedOnSize).frame(maxHeight: 240).fixedSize(horizontal: false, vertical: true)
            .background(Tone.raised.opacity(0.5), in: RoundedRectangle.soft(Radius.code))
            if !paste.steps.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    Text("会接在这一行后面").role(.note).foregroundStyle(Tone.dim)
                    ScrollView { Text(FirstRunStrip.clean(line.text)).role(.path).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, alignment: .leading) }
                        .scrollBounceBehavior(.basedOnSize).frame(maxHeight: 96).fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
            if !isOver { Text(advice).role(.live).foregroundStyle(Tone.dim).accessibilityIdentifier("pasteAdvice") }
            HStack(spacing: Space.s) {
                Button(isOver ? "关闭" : "取消", action: cancel).buttonStyle(.pill(.raised)).accessibilityIdentifier("cancelPaste")
                if isOver {
                    Button("拷贝") {
                        UIPasteboard.general.string = paste.text
                        Haptic.tick.play()
                        cancel()
                    }
                    .buttonStyle(.pill(.ink)).accessibilityIdentifier("copyPaste")
                } else {
                    TimelineView(.periodic(from: .now, by: 0.25)) { context in
                        Button(label, action: run).buttonStyle(.pill(.ink)).disabled(!isReady || paste.runs && prefix?.isKnown(context.date) != true).accessibilityIdentifier("approvePaste")
                    }
                }
            }
        }
    }

    private var label: String {
        if !paste.target.isShell { return "放进对话" }
        return paste.runs ? "执行 \(paste.steps.lineCount) 行" : "填入"
    }

    private var advice: String {
        if !paste.target.isShell { return "终端里会一行一行发出去。放进对话的输入框，可以整段一起发。" }
        if paste.runs {
            if !line.isSettled { return "正在等画面更新" }
            if line.isCertain, !line.hasUnseen, !line.isAtEnd { return "光标不在这一行的末尾，所以不能在这里执行。先按“行尾”，或清空那一行。" }
            if !line.isKnown { return "看不全光标前面的内容，所以不能在这里执行。先清空那一行，或在 Mac 上执行。" }
        }
        return paste.runs ? "这 \(paste.steps.lineCount) 行会在 Mac 上一行接一行地执行，有一行没送到就停下。" : "填入后还没有执行，按回车才会。"
    }
}

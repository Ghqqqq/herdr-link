import SwiftUI

/// Chooses between pairing and the workspace, measures the window and forwards
/// what the system says to the store.
struct RootView: View {
    let app: AppModel
    @Environment(\.scenePhase) private var phase
    /// Set while something with a colour of its own lies below the clock.
    @State private var clock: ColorScheme?

    var body: some View {
        ZStack {
            Tone.ground.ignoresSafeArea()
            if app.options.screen == .gallery {
                #if DEBUG
                SceneGallery()
                #endif
            } else if app.options.screen == .pairing, !app.store.isDemo {
                PairingScreen()
            } else if app.store.isLoading && app.store.sessions.isEmpty {
                EmptyView()
            } else if app.store.isPaired || app.store.isDemo, !app.isFirstContact {
                // The first inbox can be read while the other folders are still coming.
                workspace.allowsHitTesting(!app.store.isLoading).disabled(app.store.isLoading).transition(.opacity)
            } else if !app.store.isRestoring, app.earlierMac == nil {
                PairingScreen().transition(.opacity)
            }
        }
        .motion(.panel, value: app.isFirstContact)
        .onAppear { PrivacyCover.shared.watch(); app.actions.herald = app.herald }
        .environment(app)
        .tint(Tone.tint)
        // The status bar stands on the terminal then, which is always dark, or on a web page.
        .preferredColorScheme(clock ?? app.scheme)
        // It costs a rebuild of the whole window. The column starts to move first,
        // and the render server moves it on meanwhile.
        .task(id: app.schemeUnderTheClock) {
            let next = app.schemeUnderTheClock
            guard next != clock else { return }
            try? await Task.sleep(for: .milliseconds(60))
            if !Task.isCancelled { clock = next }
        }
        .onChange(of: phase) { _, value in app.sceneChanged(value) }
        .onChange(of: app.store.ending) { app.pairingChanged() }
        .onChange(of: app.store.isLoading ? app.store.focus : nil, initial: true) { _, id in
            guard let id, let point = ReturnPoint.load(), point.session == id, point.isFresh(Date()),
                  app.store.card(id) != nil else { return }
            app.restored(point)
        }
        .onChange(of: app.store.isRestoring, initial: true) { _, restoring in 
            guard !restoring else { return }
            app.takeOverEarlierMac()
            if !app.store.isPaired { app.store.snags?.unpaired() }
            app.restored(ReturnPoint.load())
        }
        .onChange(of: app.store.bestSteadyLink) { old, new in linkChanged(old, new) }
        .onChange(of: app.store.all.contains(where: \.fallingBack)) { _, fallback in
            if fallback { app.toaster.show("当前通过 Tailscale App 连接", in: .inbox) }
        }
        .task(id: notice) { await app.link.follow(notice) }
        .task(id: homeNotice) { await app.homeLink.follow(homeNotice) }
        .task(id: app.wallpaper.wish) { await app.wallpaper.follow(app.wallpaper.wish) }
        .onChange(of: app.store.sessions) { old, new in sessionsChanged(old, new) }
    }

    private var notice: LinkNotice? {
        let mac = app.current
        return LinkNotice(link: mac.steadyLink, inboxAt: mac.inboxAt, storageIssue: mac.storageIssue, reason: mac.waitingReason)
    }

    /// Above the list. With several Macs only what is true for all of them: each has its own line for the rest.
    private var homeNotice: LinkNotice? {
        guard app.store.several else { return notice }
        guard let next = LinkNotice(link: app.store.bestSteadyLink, inboxAt: app.store.inboxAt), next.isPassing else { return nil }
        return next
    }

    private var workspace: some View {
        // The keyboard is handled inside of the columns.
        GeometryReader { proxy in
            ShellHost(app: app, screen: screen(proxy), route: app.router.route, scheme: app.scheme).ignoresSafeArea()
        }
        .ignoresSafeArea(.keyboard)
        .onAppear { app.store.snags?.drawingInbox() }
        .onChange(of: phase) { _, phase in if phase == .active { app.store.snags?.drawingInbox() } }
    }

    private func screen(_ proxy: GeometryProxy) -> Screenful {
        let insets = proxy.safeAreaInsets
        let size = CGSize(width: proxy.size.width + insets.leading + insets.trailing,
                          height: proxy.size.height + insets.top + insets.bottom)
        var screen = Screenful(size: size, insets: insets, division: Self.division(proxy)?.offsetBy(dx: insets.leading, dy: insets.top))
        if Arrangement.mode(screen) == .single {
            let drawer = app.terminals.drawer
            screen.typingRoom = Drawer.room(keys: KeyBar.typing(extra: drawer.extra), line: drawer.line, hasRail: app.pane(.terminal).rail != nil)
        }
        return screen
    }

    /// The hinge of an unfolded Duo, when it runs from top to bottom.
    static func division(_ proxy: GeometryProxy) -> CGRect? {
        #if compiler(>=6.4)
        if #available(iOS 27.1, *) {
            return proxy.reservedRegions(kind: .division).first { $0.isActive && $0.frame.height > $0.frame.width }?.frame
        }
        #endif
        return nil
    }

    private func linkChanged(_ old: AppStore.Link, _ new: AppStore.Link) {
        guard case .online = new, case .waiting = old, phase == .active else { return }
        Haptic.success.play()
    }

    private func sessionsChanged(_ old: [SessionCard], _ new: [SessionCard]) {
        app.decisions.follow(new)
        app.actions.follow(new)
        app.router.follow(new)
        app.openTarget()
        if old.isEmpty, !new.isEmpty {
            Task { try? await Task.sleep(for: .milliseconds(900)); app.router.prepare() }
        }
        // The first list after a start is not news.
        guard app.store.inboxAt != nil, case .online = app.store.bestSteadyLink else { return }
        let open = app.router.route.session
        if app.router.leaveIfGone(since: old) { app.toaster.show(app.actions.wasClosedHere(open) ? "已关闭" : "这个会话已经在 Mac 上关闭", in: .inbox) }
        if phase == .active { app.router.markVisible() }
        if phase == .active, Self.finished(old, new.filter { app.store.of($0.id).hasFreshInbox }) { Haptic.success.play() }
        if !new.isEmpty, app.router.route.session == nil { app.router.adapt(to: app.pane(.inbox).mode) }
    }

    nonisolated static func finished(_ old: [SessionCard], _ new: [SessionCard]) -> Bool {
        let working = Dictionary(old.filter { $0.state == .working }.map { ($0.id, $0) }) { first, _ in first }
        return new.contains { card in
            guard card.state == .done, card.outcome == nil, let before = working[card.id],
                  card.owns(DraftRecipient(before)) else { return false }
            return card.end == nil || card.end != before.end
        }
    }
}

/// The second column: a conversation, or a resting place when nothing is open.
struct SessionColumn: View {
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    var body: some View {
        if let id = app.router.shownSession, pane.isSingle || app.router.route.session != nil {
            ConversationScreen(id: id, at: app.router.places[id]).id(id).showsHistory().showsEngine(of: id)
        } else {
            VStack(spacing: Space.m) {
                AnimalView(kind: .claude, pose: .rest)
                Text(app.store.sessions.isEmpty ? "还没有会话" : "从左边选一个会话").role(.live).foregroundStyle(Tone.dim)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

struct TerminalColumn: View {
    @Environment(AppModel.self) private var app
    var body: some View {
        ZStack {
            if let id = app.router.shownTerminal { TerminalScreen(id: id).id(id) }
        }
        // Built while nothing happens, so that opening it only has to move it.
        // Nothing is sent to the Mac before it is open.
        .task(id: app.router.route.session) {
            try? await Task.sleep(for: .milliseconds(700))
            if !Task.isCancelled, app.router.route.session != nil, !app.router.route.showsTerminal { app.router.prepareTerminal() }
        }
    }
}

struct PageColumn: View {
    @Environment(AppModel.self) private var app
    var body: some View {
        ZStack { if let page = app.router.pages.current { PageScreen(page: page).id(page.id) } }
    }
}

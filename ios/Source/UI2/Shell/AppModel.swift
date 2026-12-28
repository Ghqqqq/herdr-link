import SwiftUI

/// Everything the interface shares. One instance, created with the app, passed
/// to every column as `@Environment(AppModel.self)`. The parts are constants, so
/// a view is only updated by the values that it really reads.
@MainActor @Observable final class AppModel {
    let store: AppStore
    let router: Router
    let decisions: Decisions
    let actions: Actions
    let launches: Launches
    let history: History
    var phone: PhoneSettings { store.phone }
    let mac: MacSettings
    let wallpaper: Wallpaper
    let tuning: SessionEngines
    let toaster = Toaster()
    let link = LinkWatch()
    let sky = Sky()
    let terminals: TerminalRack
    let options: LaunchOptions
    let panes = Dictionary(uniqueKeysWithValues: Column.allCases.map { ($0, Pane($0)) })

    /// The Mac that version 1.2 was connected to, until it is taken over.
    private(set) var earlierMac = EarlierPairing.address()

    init(store: AppStore? = nil, options: LaunchOptions = LaunchOptions()) {
        let store = store ?? AppStore()
        self.store = store
        self.options = options
        known = store.pairing
        router = Router(store: store)
        decisions = Decisions(store: store)
        actions = Actions(store: store, toaster: toaster)
        launches = Launches(store: store)
        history = History(store: store)
        mac = MacSettings(store: store)
        wallpaper = Wallpaper(store: store, phone: store.phone)
        tuning = SessionEngines(store: store, toaster: toaster)
        terminals = TerminalRack(store: store)
        router.terminalLeft = { [terminals] in terminals.rest($0) }
        target = options.target
        ScenePainter.warmUp()
        if options.demo { startDemo(latency: options.latency) }
    }

    func pane(_ column: Column) -> Pane { panes[column] ?? Pane(column) }

    /// Opens the session of `--screen` or `--session` once the inbox has it.
    @ObservationIgnored private var target: SessionID?

    func openTarget() {
        guard let id = target, store.sessions.contains(where: { $0.id == id }) else { return }
        target = nil
        router.open(id, terminal: options.screen == .terminal)
    }

    /// Nothing of one Mac is left when another one, or the demo, takes its place.
    func purge() {
        router.reset()
        router.pages.forget()
        terminals.forget()
        actions.forget()
        history.forget()
        mac.forget()
        wallpaper.forget()
        tuning.forget()
        launches.engines.forget()
        toaster.clear()
        Purge.run()
    }

    /// The pairing that everything in memory belongs to.
    @ObservationIgnored private var known: UUID

    /// A pairing begins in several places. This one follows the store.
    func pairingChanged() {
        guard known != store.pairing else { return }
        known = store.pairing
        purge()
        WebPages.erase(all: false)
    }

    func startDemo(latency: Int) {
        purge()
        store.startDemo(latency: .milliseconds(latency), state: options.state)
        known = store.pairing
    }

    func endDemo() {
        purge()
        store.endDemo()
        known = store.pairing
    }

    func forget() {
        purge()
        ReturnPoint.clear()
        WebPages.erase(all: true)
        store.forget()
        known = store.pairing
        EarlierPairing.clear()
    }

    /// Where the user was when the app went into the background.
    @ObservationIgnored private var left: ReturnPoint?

    func sceneChanged(_ phase: ScenePhase, now: Date = Date()) {
        if phase == .background {
            var point = router.returnPoint
            point.at = now
            left = point
            if !store.isDemo { point.save() }
        } else if let point = left {
            // Before the store hears of it: it takes up again whatever is open.
            left = nil
            router.wake(point, now: now)
            if router.route.session == nil { router.adapt(to: pane(.inbox).mode) }
        }
        store.scene(phase)
        router.pages.scene(phase)
        guard phase == .active else { return }
        router.markVisible()
        // The user may come back from allowing this phone on the Mac.
        if case .refused = store.steadyLink { reconnect() }
    }

    /// Somebody who comes from 1.2 does not type the address again. Called once
    /// the store has read its own record.
    func takeOverEarlierMac() {
        guard let address = earlierMac else { return }
        earlierMac = nil
        guard store.pairedAddress == nil, !store.isDemo else { return }
        try? store.pair(address)
    }

    /// Set by the first connection. The inbox greets once.
    @ObservationIgnored var greets = false

    /// Paired, but the Mac has never answered: nobody knows its sessions yet, so
    /// an inbox that says “还没有会话” would be a lie.
    /// Drafts or an open session prove that it did answer once. Then only the
    /// cache is gone, and nobody may be asked to start over.
    var isFirstContact: Bool {
        !store.isDemo && store.pairedAddress != nil && store.inboxAt == nil && store.sessions.isEmpty
            && store.drafts.isEmpty && store.focus == nil && store.launchIssues.isEmpty
    }

    /// The clock stands on the last column when that is alone, or on a Duo when
    /// it is the one at the right. On an iPad the clock is at the left.
    var schemeUnderTheClock: ColorScheme? {
        guard let last = router.route.stack.last, last == .terminal || last == .page else { return nil }
        let pane = pane(last)
        guard pane.isSingle || pane.insets.trailing >= Rail.width else { return nil }
        // Above a drawer stands the conversation.
        if last == .terminal { return pane.isSingle && router.route.share < 1 ? nil : .dark }
        guard let page = router.pages.current, page.hasPainted, page.problem == nil, let paint = page.paint else { return nil }
        // On a Duo the clock stands beside the page, elsewhere above it.
        return (pane.insets.top > 0 ? WebPage.Paint.isDark(paint.top) : paint.isDark) ? .dark : .light
    }

    /// Chosen by the user, or for a test. Nil follows the system.
    var scheme: ColorScheme? { options.appearance ?? phone.look.scheme }

    /// Unread sessions, for the sky, the title and the rows.
    var unread: Set<SessionID> { Set(store.sessions.lazy.map(\.id).filter(store.isUnread)) }

    var isOffline: Bool {
        switch store.steadyLink {
        case .online, .connecting: return false
        case .none, .waiting, .refused: return true
        }
    }

    /// Answers, stop and launch are never queued, so they need a link that takes
    /// them now. After coming back it is checked first, for one round trip.
    var canAct: Bool { store.accepts }

    /// While offline clocks stop at the last thing the Mac said.
    var frozenAt: Date? { isOffline ? (store.inboxAt ?? Date()) : nil }
}

import SwiftUI

/// Everything the interface shares. One instance, created with the app, passed
/// to every column as `@Environment(AppModel.self)`. The parts are constants, so
/// a view is only updated by the values that it really reads.
@MainActor @Observable final class AppModel {
    let store: Macs
    let router: Router
    let decisions: Decisions
    let actions: Actions
    let launches: Launches
    let history: History
    var phone: PhoneSettings { store.phone }
    let wallpaper: Wallpaper
    let tuning: SessionEngines
    let toaster = Toaster()
    /// About the Mac of the open session, and about all of them in the inbox.
    let link = LinkWatch()
    let homeLink = LinkWatch()
    let sky = Sky()
    let terminals: TerminalRack
    let herald: Herald
    @ObservationIgnored private var noticeActions: NoticeActions?
    @ObservationIgnored private var hasBeenActive = false
    let options: LaunchOptions
    let panes = Dictionary(uniqueKeysWithValues: Column.allCases.map { ($0, Pane($0)) })

    /// The Mac that version 1.2 was connected to, until it is taken over.
    private(set) var earlierMac = EarlierPairing.address()

    convenience init(store: AppStore, options: LaunchOptions = LaunchOptions()) { self.init(store: Macs(store), options: options) }

    /// One for each Mac, and one node for all of them.
    static func macs() -> Macs {
        let phone = PhoneSettings(), node = NodeHub(NativeNode())
        let macs = Macs(.files { AppStore(disk: $0, phone: phone, driver: node.seat(), scope: $1) })
        macs.awake = awake(phone)
        return macs
    }

    static func awake(_ phone: PhoneSettings) -> Awake {
        let awake = Awake()
        awake.isAllowed = { phone.staysAwake }
        return awake
    }

    init(store: Macs? = nil, options: LaunchOptions = LaunchOptions(), herald given: Herald? = nil) {
        let live = (store == nil || options.keepsSnags) && !options.demo
        let store = store ?? Self.macs()
        if live {
            store.snags = Snags(clock: store.front.clock, store: SnagFile(), launchedAt: Snags.processStart(),
                                enabled: store.phone.recordsSnags, rest: { FingerWatch.rest })
            store.snags?.observe()
        }
        self.store = store
        self.options = options
        known = store.ending
        router = Router(store: store)
        decisions = Decisions(store: store)
        actions = Actions(store: store, toaster: toaster)
        launches = Launches(store: store)
        history = History(store: store)
        wallpaper = Wallpaper(store: store, phone: store.phone)
        tuning = SessionEngines(store: store, toaster: toaster)
        terminals = TerminalRack(store: store)
        let herald = given ?? Herald()
        self.herald = herald
        router.terminal = (terminals, pane(.terminal), pane(.session))
        herald.choice = { [phone = store.phone] in phone.notices }
        herald.startedAt = store.front.clock.now.linkMilliseconds
        herald.clockOffset = { [weak store] in store?.of($0).clockOffset ?? 0 }
        herald.opened = { [weak self] in self?.show($0) }
        // A notice may still be waiting for its Mac when the user chooses a session.
        router.didChoose = { [weak self] in self?.called = nil }
        herald.isInFront = { [weak self] in self?.isInFront == true }
        herald.showReason = { [weak self] words in
            guard let self else { return }
            self.toaster.show(words, in: self.router.route.stack.last ?? .inbox)
        }
        herald.before = { [decisions] card in card.prompt.map { decisions.answersBefore($0, in: card.id) } ?? [] }
        herald.canOffer = { [decisions, weak store] card in
            guard let prompt = card.prompt else { return true }
            guard case .open(nil) = decisions.phase(card.id) else { return false }
            return store?.of(card.id).alreadyAnswered(prompt, in: card.id) != true
        }
        herald.forgotten = { [weak store] id, owner in
            guard let store, !store.isRestoring, !store.isDemo else { return false }
            let mac = store.of(id)
            return mac.pairedAddress == nil || (owner != nil && mac.noticeOwner != owner)
        }
        herald.answered = { [weak store, decisions] card in
            switch decisions.phase(card.id) {
            case .delivered: return true
            case .sending, .uncertain: return false
            case .open, .elsewhere: return card.prompt.map { store?.of(card.id).alreadyAnswered($0, in: card.id) == true } ?? false
            }
        }
        herald.restored = { [weak self] in
            guard let self else { return }
            self.followNotices(self.store.sessions)
        }
        router.didRead = { [weak self] id in
            guard let self, self.isInFront, let card = self.store.card(id) else { return }
            self.herald.read(id, seeing: card)
        }
        herald.owner = { [weak store] id in store?.of(id).ownerForNotice() }
        if NSClassFromString("XCTestCase") == nil {
            let actions = NoticeActions(store, herald: herald, clock: SystemLinkClock(),
                                        inbox: .local)
            listenForNoticeActions(actions) { !UIApplication.shared.connectedScenes.isEmpty }
        }
        store.turning = { [weak router] in router?.pages.forget() }
        target = options.target
        ScenePainter.warmUp()
        if options.demo { startDemo(latency: options.latency) }
        watch()
    }

    func listenForNoticeActions(_ actions: NoticeActions, hasScene: @escaping () -> Bool) {
        noticeActions = actions
        herald.acted = { [weak self] response, done in
            guard let self, let actions = self.noticeActions else { return done() }
            // A cold action can arrive before any window. Only its own lease may keep it running.
            if !self.hasBeenActive, !self.isBehind, !hasScene() {
                self.isBehind = true
                self.router.isBehind = true
                self.store.scene(.background, leavingScene: false)
            }
            actions.receive(response, done: done)
        }
    }

    func recoverNoticeWords() { noticeActions?.recover() }

    func pane(_ column: Column) -> Pane { panes[column] ?? Pane(column) }

    /// Opens the session of `--screen` or `--session` once the inbox has it.
    @ObservationIgnored private var target: SessionID?

    /// The session of the notice that was tapped last, and when.
    @ObservationIgnored private var called: (id: SessionID, at: Date)?
    /// Later nobody expects the app to go anywhere by itself.
    static let patience: TimeInterval = 30

    func openTarget() {
        openCalled()
        guard let id = target, store.sessions.contains(where: { $0.id == id }) else { return }
        target = nil
        router.open(id, terminal: options.screen == .terminal)
    }

    /// Counts how often everything on the screen has lost its Mac.
    private(set) var era = 0

    /// A notice was tapped. The app may still be on its way, or may only have been started by it.
    func show(_ id: SessionID, now: Date = Date()) {
        called = (id, now)
        openCalled(now)
    }

    /// Everything on the phone was read. A notice that has started the app leads somewhere else than back,
    /// also when its session is not in the list yet.
    func restored(_ point: ReturnPoint?, now: Date = Date()) {
        guard let (id, at) = called, now.timeIntervalSince(at) < Self.patience else {
            router.restore(point, now: now)
            // The first column may already have appeared while another Mac was loading.
            if router.route.session == nil { router.adapt(to: pane(.inbox).mode) }
            return
        }
        for mac in store.all {
            guard let old = mac.focus, old != id else { continue }
            mac.conversation(old).close()
            mac.focus = nil
        }
        openTarget()
    }

    private func openCalled(_ now: Date = Date()) {
        guard let (id, at) = called, !isBehind, !store.isRestoring else { return }
        guard now.timeIntervalSince(at) < Self.patience else { called = nil; return }
        guard let card = store.sessions.first(where: { $0.id == id }) else { return }
        called = nil
        herald.read(id)
        router.wantsMessage = card.state == .needsYou ? nil : store.stuck[id]?.first
        // The question stands in the conversation, below a page and behind a terminal.
        let isThere = router.route.session == id && router.route.page == nil && (card.agent == .shell || !router.route.showsTerminal)
        if isThere { router.engage() } else { router.open(id) }
        if card.state == .needsYou, card.agent != .shell { router.wantsPrompt = id }
    }

    @ObservationIgnored private var heard: [SessionID: SessionCard] = [:]

    @discardableResult private func followNotices(_ sessions: [SessionCard]) -> Set<SessionID> {
        // An empty list is evidence only once the Mac that owns the id is known.
        let restoring = store.isRestoring
        let known = Set(store.all.filter(\.hasConfirmedInbox).flatMap { $0.sessions.map(\.id) })
        herald.follow(sessions) { known.contains($0) || !restoring && store.of($0).hasConfirmedInbox }
        if !restoring { herald.follow(store.lost) }
        router.waiting(sessions.filter { $0.state == .needsYou && !$0.hasOptionalQuestion && known.contains($0.id) && !herald.answered($0) })
        return known
    }

    /// Goes on behind other apps, where no view is drawn.
    private func watch() {
        withObservationTracking {
            let sessions = store.sessions
            let known = followNotices(sessions), sure = sessions.filter { known.contains($0.id) }
            // A Mac that comes and goes tells the same again. That is no news.
            store.awake?.change(isWanted: store.isBusy, hasNews: sure.contains { heard[$0.id] != $0 })
            heard = Dictionary(sessions.compactMap { card in (known.contains(card.id) ? card : heard[card.id]).map { (card.id, $0) } }) { first, _ in first }
            if isInFront { askForNotices() }
        } onChange: { [weak self] in
            Task { @MainActor in self?.watch() }
        }
        router.finishFilling()
    }

    /// Asked once, when there is something that could be worth a notice.
    @ObservationIgnored private var hasAsked = false
    private func askForNotices() {
        guard !hasAsked, store.awake != nil, store.isBusy else { return }
        hasAsked = true
        Task { await herald.ask() }
    }

    /// Nothing of one Mac is left when another one, or the demo, takes its place.
    func purge() {
        era += 1
        called = nil
        router.reset()
        router.pages.forget()
        terminals.forget()
        actions.forget()
        history.forget()
        settings = [:]
        wallpaper.forget()
        tuning.forget()
        launches.forget()
        toaster.clear()
        Purge.run()
    }

    /// The pairing that everything in memory belongs to.
    @ObservationIgnored private var known: UUID

    /// A pairing ends in several places. This one follows the store. One more Mac ends nothing.
    func pairingChanged() {
        guard known != store.ending else { return }
        known = store.ending
        if let id = router.route.session, store.of(id).pairedAddress != nil { router.quit() }
        purge()
    }

    func startDemo(latency: Int) {
        router.quit(returns: true)
        purge()
        store.startDemo(latency: .milliseconds(latency), state: options.state)
        known = store.ending
    }

    func endDemo() {
        purge()
        store.endDemo()
        known = store.ending
    }

    /// The others keep everything. What the phone has open belongs to nobody then, so it closes.
    func forget(_ mac: AppStore? = nil) {
        // While its Mac is still there, so that nothing invisible stays open on it.
        router.quit()
        purge()
        ReturnPoint.clear()
        let mac = mac ?? store.front
        WebPages.erase(of: mac)
        launches.leave(mac)
        store.forget(mac)
        known = store.ending
        if mac.scope.isEmpty { EarlierPairing.clear() }
    }

    /// One that never answered. Nothing was said with it, so the rest of the app does not hear of it.
    func withdraw(_ mac: AppStore) {
        launches.leave(mac)
        settings[ObjectIdentifier(mac)] = nil
        store.forget(mac)
        known = store.ending
    }

    /// Settings of a Mac, as they are shown while a change is on its way.
    @ObservationIgnored private var settings: [ObjectIdentifier: MacSettings] = [:]
    func settings(of mac: AppStore) -> MacSettings {
        if let known = settings[ObjectIdentifier(mac)] { return known }
        let new = MacSettings(store: mac)
        settings[ObjectIdentifier(mac)] = new
        return new
    }
    /// Of the first one, which also gives the phone its wallpaper.
    var mac: MacSettings { settings(of: store.all[0]) }

    /// Where the user was when the app went into the background.
    @ObservationIgnored private var left: ReturnPoint?
    /// From the moment in which it left until it stands in front again.
    private(set) var isBehind = false {
        // Resume the canvas before the router checks what is visible on return.
        didSet { terminals.isBehind = isBehind }
    }
    @ObservationIgnored private var isInFront = false

    func sceneChanged(_ phase: ScenePhase, now: Date = Date()) {
        if phase != .active { isInFront = false }
        if phase == .background, !isBehind {
            isBehind = true
            router.isBehind = true
            var point = router.returnPoint
            point.at = now
            left = point
            if !store.isDemo { point.save() }
            herald.leave(store.sessions)
        } else if phase != .background, let point = left {
            // Before the store hears of it: it takes up again whatever is open.
            if phase == .active { left = nil }
            router.wake(point, now: now)
            if router.route.session == nil { router.adapt(to: pane(.inbox).mode) }
        }
        store.scene(phase)
        router.pages.scene(phase)
        guard phase == .active else { return }
        hasBeenActive = true
        if isBehind { isBehind = false }
        router.isBehind = false
        herald.comeBack()
        followNotices(store.sessions)
        isInFront = true
        askForNotices()
        // What was only on its way out of sight has not been read.
        openCalled(now)
        router.markVisible()
    }

    /// Somebody who comes from 1.2 does not type the address again. Called once
    /// the store has read its own record.
    func takeOverEarlierMac() {
        guard let address = earlierMac else { return }
        earlierMac = nil
        guard !store.isPaired, !store.isDemo else { return }
        try? store.pair(address)
    }

    /// Set by the first connection. The inbox greets once.
    @ObservationIgnored var greets = false

    /// Paired, but the Mac has never answered: nobody knows its sessions yet, so
    /// an inbox that says “还没有会话” would be a lie.
    /// Drafts or an open session prove that it did answer once. Then only the
    /// cache is gone, and nobody may be asked to start over.
    var isFirstContact: Bool { !store.several && !store.isDemo && isNew(store.front) }

    /// Nothing is known of this one but its address.
    func isNew(_ mac: AppStore) -> Bool {
        mac.pairedAddress != nil && !mac.hasInbox && mac.sessions.isEmpty && mac.focus == nil && !mac.holdsWords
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
    var unread: Set<SessionID> {
        store.all.reduce(into: []) { result, mac in
            for card in mac.sessions where mac.isUnread(card) { result.insert(card.id) }
        }
    }

    /// The Mac of the session that is open. Without one, the one that was open last.
    var current: AppStore { router.route.session.map { store.of($0) } ?? store.front }
    var isOffline: Bool { current.isAway }
    func isOffline(_ id: SessionID) -> Bool { store.of(id).isAway }

    /// Answers, stop and launch are never queued, so they need a link that takes
    /// them now. After coming back it is checked first, for one round trip.
    var canAct: Bool { current.accepts }
    func canAct(_ id: SessionID) -> Bool { store.of(id).accepts }

    /// While offline clocks stop at the last thing the Mac said.
    var frozenAt: Date? { current.frozenAt }
    func frozenAt(_ id: SessionID) -> Date? { store.of(id).frozenAt }
}

extension AppStore {
    var isAway: Bool {
        switch steadyLink {
        case .online, .connecting: return false
        case .none, .waiting, .refused: return true
        }
    }

    var frozenAt: Date? { isAway ? (inboxAt ?? Date()) : nil }
}

import SwiftUI

/// Moves between inbox, session and terminal, and opens and closes the feeds
/// and terminals that belong to them. Screens call it from button actions. It
/// never waits for the network.
@MainActor @Observable final class Router {
    private(set) var route = Route()
    /// Content of the session column. Stays while the column slides away.
    private(set) var shownSession: SessionID?
    private(set) var shownTerminal: SessionID?
    /// Set by “写回答”. The composer of that session takes the focus and clears it.
    var wantsKeyboard: SessionID?
    /// The message that a session is opened for, by its nonce. The feed shows it and clears it.
    var wantsMessage: String?
    /// A tap on the back key, not the arrival of a new question, moves the list.
    var wantsQuestion: SessionID?
    /// An explicit notice tap also reaches a feed that never left the screen.
    var wantsPrompt: SessionID?
    private var questions: [SessionID] = []
    @ObservationIgnored var didRead: ((SessionID) -> Void)?
    @ObservationIgnored var didChoose: (() -> Void)?
    /// Chosen by the app to fill the second column, not by the user. Until the
    /// user touches it, it does not count as read and is not remembered.
    private(set) var isAutomatic = false {
        didSet {
            fillingUntil = isAutomatic && store.several && store.all.contains(where: { !$0.hasReceivedInbox })
                ? store.front.clock.now.addingTimeInterval(10) : nil
        }
    }
    @ObservationIgnored private var fillingUntil: Date?
    /// How high the terminal was left over each conversation.
    @ObservationIgnored private var shares: [SessionID: CGFloat] = [:]
    /// Nobody looks at the app. What opens by itself meanwhile does not count as read.
    @ObservationIgnored var isBehind = false
    /// The conversation whose end cannot be seen: somebody reads further up, or something lies over it.
    @ObservationIgnored private var turnedAway: SessionID?
    /// The one feed on screen can show a reply before the inbox names it.
    @ObservationIgnored private var visibleFeedEnd: SessionID?
    /// Where somebody was reading when another conversation came in between.
    @ObservationIgnored private(set) var places: [SessionID: ReadingPlace] = [:]
    @ObservationIgnored private let store: Macs
    @ObservationIgnored let pages: WebPages

    init(store: Macs, pages: WebPages? = nil) {
        self.store = store
        self.pages = pages ?? WebPages(store: store)
    }

    /// `isShell` is for a session that has just been started. The inbox does not list it yet,
    /// or still as the terminal that it was for a moment before its assistant came.
    func open(_ id: SessionID, terminal: Bool = false, isShell: Bool? = nil) {
        didChoose?()
        show(id, terminal: terminal, automatic: false, isShell: isShell)
    }

    private func show(_ id: SessionID, terminal: Bool, automatic: Bool, isShell known: Bool? = nil) {
        let isShell = known ?? store.sessions.first { $0.id == id }.map { $0.agent == .shell } ?? false
        pages.close()
        store.face(id)
        if !isGood(places[id], in: id) { places[id] = nil }
        if let previous = route.session {
            if previous != id {
                leave(previous)
            } else {
                // An agent may have started in the pane that was a shell, or ended in
                // it. The session is the same, but one of its two views goes away.
                if route.showsTerminal, !isShell, !terminal { closeTerminal(id) }
                if !route.isShell, isShell { store.conversation(id).close() }
            }
        }
        if isAutomatic != automatic { isAutomatic = automatic }
        if isShell {
            visibleFeedEnd = nil
            shownTerminal = id
            store.focus = id
        } else {
            shownSession = id
            store.conversation(id).open()
            // Opening it has said so to its own Mac. The others have to forget theirs.
            store.focus = automatic ? nil : id
            if terminal { shownTerminal = id }
        }
        route = Route(session: id, isShell: isShell, terminal: terminal && !isShell, share: shares[id] ?? Drawer.half)
        markVisible(following: false)
        pages.warm()
    }

    /// The user touched the second column: now it is their session.
    func engage() {
        guard isAutomatic, let id = route.session else { return }
        didChoose?()
        isAutomatic = false
        store.focus = id
        markVisible(following: false)
    }

    /// A terminal can be reading old output. The conversation beside it may still report its own end.
    func markVisible(following: Bool = true) {
        guard !isAutomatic, !isBehind, let id = route.session else { return }
        if route.showsTerminal {
            guard let terminal else { return }
            let live = terminal.pane.isShown && (route.page == nil || !terminal.pane.isSingle) && terminal.rack.followsEnd(of: id)
            // The inbox or foreground callback can precede the feed's change of visibility.
            if visibleFeedEnd == id, !terminal.beside.isShown || store.conversation(id).isStale { visibleFeedEnd = nil }
            guard live || visibleFeedEnd == id else { return }
        } else if !showsNewest(id) { return }
        store.markRead(id, following: following)
        if route.page == nil { didRead?(id) }
    }

    func read(_ id: SessionID) {
        store.markRead(id)
        didRead?(id)
    }

    func waiting(_ cards: [SessionCard]) {
        let ids = cards.sorted(by: InboxDigest.waitOrder).map(\.id)
        if questions != ids { questions = ids }
    }

    func otherWaits(than id: SessionID) -> [SessionID] { questions.filter { $0 != id } }

    func backToInbox() {
        let next = route.session.flatMap { otherWaits(than: $0).first }
        back(whole: true)
        if route.session == nil { wantsQuestion = next }
    }

    /// What follows on a live connection comes into sight by itself. What was kept on the phone
    /// may be older than the inbox.
    private func showsNewest(_ id: SessionID) -> Bool {
        guard turnedAway != id, places[id] == nil else { return false }
        let chat = store.conversation(id), newest = store.sessions.first { $0.id == id }?.lastItem
        return newest == nil || chat.unavailable != nil || !chat.isStale || chat.items.contains { $0.id == newest }
    }

    /// Said by the conversation on the screen.
    func shows(end: Bool, of id: SessionID) {
        if end { places[id] = nil }
        guard route.session == id, !route.isShell else { return }
        visibleFeedEnd = end && !store.conversation(id).isStale ? id : nil
        guard end else { turnedAway = id; return }
        let returned = turnedAway == id
        if returned { turnedAway = nil }
        markVisible(following: !returned)
    }

    // MARK: Where somebody was reading

    /// The feed disappeared, even when there is no reading place to save.
    func keep(_ place: ReadingPlace?, of id: SessionID) {
        if visibleFeedEnd == id { visibleFeedEnd = nil }
        places[id] = place
    }

    /// Only in the same record, and not while something waits for an answer.
    private func isGood(_ place: ReadingPlace?, in id: SessionID) -> Bool {
        guard let place, store.sessions.first(where: { $0.id == id })?.state != .needsYou else { return false }
        let chat = store.conversation(id)
        return chat.request.gen == place.gen && chat.items.contains { $0.id == place.item }
    }

    /// The last fresh list can be identical to the cache, with no change of sessions.
    func finishFilling() {
        if fillingUntil != nil, store.all.allSatisfy(\.hasReceivedInbox) { follow(store.sessions) }
    }

    /// A request comes first, also when it is answered meanwhile.
    func follow(_ sessions: [SessionCard]) {
        if let until = fillingUntil {
            // Include the last Mac's first list. A replacement never restarts the ten seconds.
            let inTime = store.front.clock.now < until
            if !inTime || store.all.allSatisfy(\.hasReceivedInbox) { fillingUntil = nil }
            if inTime, !isBehind, route.page == nil, store.several,
               let id = Self.suggestion(sessions, remembered: store.partialInbox?.remembered ?? []),
               id != route.session, sessions.contains(where: { $0.id == id && $0.state == .needsYou }) {
                show(id, terminal: false, automatic: true)
            }
        }
        guard !places.isEmpty else { return }
        for card in sessions where card.state == .needsYou { places[card.id] = nil }
    }

    func openTerminal() {
        guard let id = route.session else { return }
        engage()
        shownTerminal = id
        closePage()
        route.terminal = true
    }

    /// The terminal takes this much of the height from its conversation, now and next time.
    func pull(to share: CGFloat) {
        guard let id = route.session else { return }
        shares[id] = share
        route.share = share
    }

    /// A tapped link: the page comes over this column, or stands beside it.
    /// Returns false for addresses that belong to other apps, like mail.
    @discardableResult
    func openPage(_ url: URL, from session: SessionID?, over column: Column) -> Bool {
        guard let link = pages.link(url, session: session) else { return false }
        if column == .session { engage() }
        // A terminal that goes out of sight rests, and comes back when the page has gone.
        if column != .terminal, route.showsTerminal, let id = route.session { closeTerminal(id) }
        if let session { store.face(session) }
        pages.open(link, from: session)
        if route.page != column { route.page = column }
        return true
    }

    /// Nothing below it has moved.
    func closePage() {
        guard route.page != nil else { return }
        pages.close()
        route.page = nil
    }

    /// The terminal column gets its content before it comes in under a finger.
    func prepareTerminal() { shownTerminal = route.session }

    /// One step back: page, terminal, session, inbox. `whole`: from the conversation
    /// to the inbox, and its drawer goes along.
    func back(whole: Bool = false) {
        if route.page != nil { return closePage() }
        guard let id = route.session else { return }
        if route.terminal, !route.isShell, !whole {
            closeTerminal(id)
            route.terminal = false
            return
        }
        leave(id)
        store.focus = nil
        isAutomatic = false
        // A drawer leaves as high as it is.
        route = Route(share: route.share)
    }

    @ObservationIgnored var terminal: (rack: TerminalRack, pane: Pane, beside: Pane)?

    private func closeTerminal(_ id: SessionID) {
        terminal?.rack.rest(id)
        store.terminal(id).close()
    }

    private func leave(_ id: SessionID) {
        visibleFeedEnd = nil
        if wantsPrompt == id { wantsPrompt = nil }
        closeTerminal(id)
        store.conversation(id).close()
    }

    /// The session that is open rests on its Mac, before everything on the phone goes.
    /// `returns`: only for a while. Its Mac remembers it for the way back.
    func quit(returns: Bool = false) {
        guard let id = route.session else { return }
        leave(id)
        if !returns { store.focus = nil }
    }

    /// After pairing, forgetting or switching to the demo nothing old may stay.
    func reset() {
        pages.close()
        route = Route()
        shownSession = nil
        shownTerminal = nil
        wantsKeyboard = nil
        wantsQuestion = nil
        wantsPrompt = nil
        questions = []
        isAutomatic = false
        shares = [:]
        places = [:]
        turnedAway = nil
        visibleFeedEnd = nil
    }

    /// Builds the session column while nothing happens, for the session that is
    /// most likely next. The first tap then only has to move it. Nothing is
    /// opened on the Mac and nothing counts as read.
    func prepare() {
        guard route.session == nil, shownSession == nil, let id = suggestion() else { return }
        shownSession = id
    }

    // MARK: Following the store and the window

    /// Goes back to where the user was before the app was closed. Runs before the
    /// first picture, with what is on the phone.
    func restore(_ point: ReturnPoint?, now: Date = Date()) {
        guard route.session == nil, let id = store.focus else { return }
        guard let point, point.session == id, point.isFresh(now), store.sessions.contains(where: { $0.id == id }) else {
            // The core has already prepared that conversation. Nobody will look at it.
            store.conversation(id).close()
            store.focus = nil
            return
        }
        shares[id] = point.share
        open(id, terminal: point.terminal)
    }

    /// The same rule for an app that was only in the background. Runs before the
    /// connection is taken up again, so that nothing old is opened on the Mac and
    /// nothing counts as read that nobody has seen.
    func wake(_ left: ReturnPoint, now: Date = Date()) {
        guard !left.isRecent(now) else { return }
        closePage()
        guard let id = route.session else { return }
        leave(id)
        store.focus = nil
        isAutomatic = false
        wantsKeyboard = nil
        route = Route()
    }

    /// What `restore` needs. Nil in the inbox and for a session nobody chose.
    var returnPoint: ReturnPoint {
        ReturnPoint(session: isAutomatic ? nil : route.session, terminal: route.terminal, at: Date(), share: route.share)
    }

    /// Two columns are never half empty. Folding again takes the choice back.
    func adapt(to mode: Arrangement.Mode) {
        if mode == .single {
            guard isAutomatic, let id = route.session else { return }
            // A page that was opened from the inbox stays above it.
            leave(id)
            store.focus = nil
            isAutomatic = false
            let page = route.page == .inbox ? Column.inbox : nil
            if page == nil { closePage() }
            route = Route(page: page)
        } else if route.session == nil, !store.isLoading, store.focus == nil, let id = suggestion() {
            // A page from the inbox has the second column already.
            if route.page == nil { show(id, terminal: false, automatic: true) }
        }
    }

    private func suggestion() -> SessionID? {
        Self.suggestion(store.sessions, remembered: store.partialInbox?.remembered ?? [])
    }

    static func suggestion(_ sessions: [SessionCard], remembered: Set<SessionID> = []) -> SessionID? {
        let agents = sessions.filter { $0.agent != .shell }
        let wait = agents.filter { $0.state == .needsYou }.min { a, b in
            if remembered.contains(a.id) != remembered.contains(b.id) { return !remembered.contains(a.id) }
            return InboxDigest.waitOrder(a, b)
        }
        return (wait ?? agents.first { $0.state == .working }
            ?? agents.max { ($0.lastAt ?? $0.stateAt) < ($1.lastAt ?? $1.stateAt) })?.id
    }

    /// Returns true when the open session has disappeared on the Mac. A session
    /// that was just created may not be listed yet, so it must have been in `old`.
    func leaveIfGone(since old: [SessionCard]) -> Bool {
        guard let id = route.session, old.contains(where: { $0.id == id }), !store.sessions.contains(where: { $0.id == id }) else { return false }
        // What somebody is reading stays. It does not need the session.
        let page = route.page == nil ? nil : Column.inbox
        leave(id)
        store.focus = nil
        isAutomatic = false
        route = Route(page: page, share: route.share)
        return true
    }
}

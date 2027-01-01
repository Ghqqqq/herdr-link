import Foundation
import Observation
import SwiftUI

/// All Macs of this phone at the same time. Each is an `AppStore`: a connection, a folder and
/// sessions of its own. Here they become one list, and whatever is done to a session goes to
/// the Mac that it runs on. What is asked without naming a session is about the Mac in front,
/// the one of the session that is open.
@MainActor @Observable @dynamicMemberLookup final class Macs {
    private var stores: [AppStore]
    @ObservationIgnored var snags: Snags? {
        didSet {
            snags?.macs = self
            for store in stores { store.snags = snags; store.phone.snags = snags }
        }
    }
    private(set) var front: AppStore
    @ObservationIgnored fileprivate var reopened: ((SessionID, SessionID) -> Void)?
    /// Another Mac comes to the front: its ports and pages are different ones.
    @ObservationIgnored var turning: (() -> Void)?
    @ObservationIgnored var webChanged: (() -> Void)?
    @ObservationIgnored private let shelf: MacShelf?
    @ObservationIgnored private var places: [ObjectIdentifier: String] = [:]
    /// Folders with something in them that cannot be read. Nobody else gets them, and nobody deletes
    /// them. When they can be read again their Mac comes back.
    @ObservationIgnored private var closed: [AppStore] = []

    init(_ shelf: MacShelf) {
        self.shelf = shelf
        var names = shelf.discover == nil ? shelf.folders() : []
        if names.isEmpty { names = [MacShelf.first] }
        let made = names.map { ($0, shelf.make($0)) }
        stores = made.map(\.1)
        front = made[0].1
        for (name, store) in made { places[ObjectIdentifier(store)] = name; take(store) }
        isStarting = true
        // The original folder has a fixed name. Read it while looking for the others.
        if let discover = shelf.discover {
            finding = true
            discover { [weak self] folders in self?.found(folders) }
        } else { tidy() }
    }

    /// One Mac and no place for others.
    init(_ store: AppStore) {
        shelf = nil
        stores = [store]
        front = store
        take(store)
    }

    subscript<Value>(dynamicMember path: KeyPath<AppStore, Value>) -> Value { front[keyPath: path] }

    private func take(_ store: AppStore) {
        store.snags = snags
        store.phone.snags = snags
        store.webChanged = { [weak self, weak store] in if let self, self.front === store { self.webChanged?() } }
        store.reopened = { [weak self] old, id in self?.reopened?(old, id) }
        store.restored = { [weak self] in self?.tidy() }
        store.ended = { [weak self] in self?.ending = UUID() }
        store.lingers = { [weak self] in
            guard let awake = self?.awake, awake.isAway else { return 3 }
            return awake.lingers
        }
    }

    private func make(_ name: String, in shelf: MacShelf) -> AppStore {
        let store = shelf.make(name)
        places[ObjectIdentifier(store)] = name
        take(store)
        return store
    }

    private var isStarting = false
    private var finding = false
    @ObservationIgnored private var away = false
    /// The start is over when every folder was read. Before that nobody can write into one that is still coming.
    var isLoading: Bool { isStarting && (finding || stores.contains(where: \.isRestoring)) }

    private func found(_ folders: [String]) {
        guard finding, let shelf else { return }
        for name in folders where name != MacShelf.first {
            let store = make(name, in: shelf)
            stores.append(store)
            if away { store.scene(.background) }
        }
        finding = false
        tidy()
    }

    /// After a folder was read. One without a Mac in it is no Mac.
    private func tidy() {
        guard !finding else { return }
        closed += stores.filter(\.isUnread)
        let back = closed.filter { !$0.isUnread && $0.pairedAddress != nil && !$0.isResting }
        closed.removeAll { one in back.contains { $0 === one } }
        var next = inOrder(stores.filter { !$0.isUnread } + back)
        // While its folder could not be read the same Mac may have been paired again. Two would fight
        // for it. The newer one counts, unless only the older one has something of the user.
        for (index, one) in next.enumerated().reversed() {
            guard let address = one.pairedAddress, let twin = next[..<index].last(where: { $0.pairedAddress == address }) else { continue }
            let loser = one.holdsWords || !twin.holdsWords ? twin : one
            let winner = loser === twin ? one : twin
            let saved = winner.keepDetails(of: loser, newer: loser === one)
            next.removeAll { $0 === loser }
            if loser.holdsWords || !saved { loser.rest(); closed.append(loser) } else { loser.forget() }
        }
        if next.contains(where: { $0.pairedAddress != nil }) { next.removeAll { $0.pairedAddress == nil && !$0.isRestoring && !$0.isDemo } }
        if next.isEmpty, let shelf {
            guard let name = try? shelf.next(besides: Set(places.values)) else {
                // Nowhere to go. The old one stays, and says that it cannot be used.
                closed.removeAll { one in stores.contains { $0 === one } }
                isStarting = false
                return
            }
            next = [make(name, in: shelf)]
        }
        if !next.isEmpty, next.count != stores.count || !zip(next, stores).allSatisfy({ $0 === $1 }) {
            stores = next
            if !stores.contains(where: { $0 === front }) { face(stores[0]) }
        }
        if !stores.contains(where: \.isRestoring) { isStarting = false }
    }

    private func inOrder(_ some: [AppStore]) -> [AppStore] {
        let order = MacShelf.sorted(some.compactMap { places[ObjectIdentifier($0)] })
        func place(_ store: AppStore) -> Int { places[ObjectIdentifier(store)].flatMap(order.firstIndex) ?? 0 }
        return some.enumerated().sorted { (place($0.element), $0.offset) < (place($1.element), $1.offset) }.map(\.element)
    }

    // MARK: Which ones there are

    /// In the order in which they came. In the demo there is only its own.
    var all: [AppStore] { stores.first(where: \.isDemo).map { [$0] } ?? stores }
    var several: Bool { all.count > 1 }
    var affected: String { all.map(title).joined(separator: "、") }
    // A grant alone does not mean the new path has reached this Mac.
    var needsExternal: [String] { all.filter { $0.usingWay != .builtIn }.map(title) }
    var isPaired: Bool { all.contains { $0.pairedAddress != nil } }
    var isRestoring: Bool { finding && !front.isDemo || all.contains(where: \.isRestoring) }
    /// Changes when a pairing or the demo has ended, of whichever Mac. One more Mac ends nothing.
    private(set) var ending = UUID()

    /// How it is called wherever there is more than one.
    func title(_ store: AppStore) -> String {
        // One that never answered has not said its name.
        if store.name == nil, store.host == nil, !store.hasInbox, let address = store.pairedAddress { return address }
        let name = store.title
        // Two that call themselves the same are told apart by their place.
        guard store.name == nil, all.contains(where: { $0 !== store && $0.title == name && $0.hasInbox }), let index = all.firstIndex(where: { $0 === store }) else { return name }
        return "\(name) \(index + 1)"
    }

    func of(_ id: SessionID?) -> AppStore {
        guard let id else { return front }
        let all = all
        guard all.count > 1 else { return all[0] }
        return all.first { !$0.scope.isEmpty && id.hasPrefix($0.scope) } ?? all.first(where: \.scope.isEmpty) ?? front
    }

    /// The session that somebody looks at decides which Mac is meant.
    func face(_ id: SessionID) {
        snags?.selecting(id)
        face(of(id))
    }

    func face(_ store: AppStore) {
        guard front !== store else { return }
        // The pages say goodbye to the Mac that they came from.
        turning?()
        front = store
        webChanged?()
    }

    // MARK: Coming and going

    var canAdd: Bool { shelf != nil && !front.isDemo }

    /// One more. The others go on as they are. An address that is known already only connects again.
    @discardableResult func add(_ address: String) throws -> AppStore {
        guard PrivateMac(address) != nil else { throw LinkIssue.address }
        guard !finding else { throw LinkIssue.timeout }
        if let known = stores.first(where: { $0.goal == address }) {
            try known.pair(address)
            return known
        }
        // One that is still being read may be this one.
        guard !stores.contains(where: { $0.isRestoring && $0.goal == nil }) else { throw LinkIssue.timeout }
        if let free = stores.first(where: { $0.goal == nil && !$0.isUnread }) ?? (shelf == nil ? front : nil) {
            try free.pair(address)
            return free
        }
        guard let shelf else { return front }
        isStarting = false
        let store = make(try shelf.next(besides: Set(places.values)), in: shelf)
        stores.append(store)
        // It looks into its empty folder first and connects then.
        try store.pair(address)
        return store
    }

    func pair(_ address: String) throws {
        guard !isLoading || front.isRestoring else { throw LinkIssue.timeout }
        // A rehearsal can supply both addresses synchronously at launch.
        if finding, let shelf { found(shelf.folders()) }
        guard !isLoading || !several else { throw LinkIssue.timeout }
        try front.pair(address)
    }

    /// Everything of this one goes, here and on the phone. The others stay.
    func forget(_ store: AppStore) {
        // An older folder of the same Mac goes as well.
        for twin in closed where twin.pairedAddress != nil && twin.pairedAddress == store.pairedAddress {
            closed.removeAll { $0 === twin }
            twin.forget()
        }
        store.forget()
        guard stores.count > 1 else { return }
        // Its folder is still there when it could not be deleted, and it says so.
        guard store.storageIssue == nil else { return }
        stores.removeAll { $0 === store }
        places[ObjectIdentifier(store)] = nil
        if front === store { face(stores[0]) }
    }

    func forget() { forget(front) }

    /// Keeps the app running behind others. Nil in tests and rehearsals.
    @ObservationIgnored var awake: Awake? {
        didSet {
            awake?.ended = { [weak self] in self?.stores.forEach { $0.part() } }
            awake?.changed = { [weak self] in self?.stores.forEach { $0.lingersChanged() } }
        }
    }

    /// There is something to wait for. A Mac that cannot be reached does not count: it may sleep all night.
    var isBusy: Bool { !front.isDemo && all.contains { $0.isConnected && $0.isBusy } }

    func scene(_ phase: ScenePhase, leavingScene: Bool = true) {
        snags?.scene(phase)
        if phase != .inactive { away = phase == .background }
        // It decides first whether the connections may stay.
        if phase == .background, leavingScene, !front.isDemo, all.contains(where: \.isWithinReach) { awake?.leave(isWanted: isBusy) }
        for store in stores + closed { store.scene(phase) }
        // The system had no time for it at all.
        if phase == .background, awake?.isAway == true, awake?.isOver == true { stores.forEach { $0.part() } }
        if phase == .active { awake?.comeBack() }
    }
    func refresh() { for store in all { store.refresh() } }

    func startDemo(latency: Duration, state: DemoState = .normal) {
        let store = stores[0]
        isStarting = false
        snags?.demo = true
        store.startDemo(latency: latency, state: state)
        face(store)
    }

    func endDemo() {
        for store in stores { store.endDemo() }
        snags?.demo = false
    }
    func simulateDemoDisconnect() { front.simulateDemoDisconnect() }
    func simulateDemoStale(_ stale: Bool = true) { front.simulateDemoStale(stale) }

    // MARK: One list

    struct PartialInbox {
        let total: Int
        let missing: Int
        let remembered: Set<SessionID>
    }

    /// When nobody answers, the whole list already has the offline presentation.
    var partialInbox: PartialInbox? {
        let all = all
        guard all.count > 1 else { return nil }
        let missing = all.filter { !$0.hasConfirmedInbox }
        guard !missing.isEmpty, missing.count < all.count else { return nil }
        return PartialInbox(total: all.count, missing: missing.count, remembered: Set(missing.flatMap { $0.sessions.map(\.id) }))
    }

    private func spent(_ card: SessionCard, on store: AppStore) -> Bool {
        guard card.outcome == .limit, store.hasConfirmedInbox else { return false }
        return UsageLevel.spent(card.agent, model: card.engine?.model, usage: store.usage, now: store.clock.now.linkMilliseconds)
    }

    /// Of all Macs. With several of them every card says where it runs.
    var sessions: [SessionCard] {
        let all = all
        guard all.count > 1 else {
            var cards = all[0].sessions
            for i in cards.indices where spent(cards[i], on: all[0]) { cards[i].quotaSpent = true }
            return cards
        }
        return all.flatMap { store in
            let name = title(store)
            return store.sessions.map { card in
                var card = card
                card.mac = name
                card.quotaSpent = spent(card, on: store)
                return card
            }
        }
    }

    var drafts: Set<SessionID> { all.count == 1 ? all[0].drafts : all.reduce(into: []) { $0.formUnion($1.drafts) } }
    var draftFiles: [SessionID: Int] { all.count == 1 ? all[0].draftFiles : all.reduce(into: [:]) { $0.merge($1.draftFiles) { first, _ in first } } }
    var leftovers: [Leftover] { all.flatMap(\.leftovers) }
    var stuck: [SessionID: Stuck] { all.count == 1 ? all[0].stuck : all.reduce(into: [:]) { $0.merge($1.stuck) { first, _ in first } } }
    var lost: [SessionID: [LostSend]] { all.count == 1 ? all[0].lost : all.reduce(into: [:]) { $0.merge($1.lost) { first, _ in first } } }
    var launchIssues: [LaunchIssue] { all.flatMap(\.launchIssues) }
    var usage: [Usage] { all.filter(\.hasFreshInbox).flatMap(\.usage) }
    var hasHistory: Bool { all.contains(where: \.hasHistory) }
    var storageIssue: String? { all.lazy.compactMap(\.storageIssue).first }
    /// The newest word of any Mac.
    var inboxAt: Date? { all.compactMap(\.inboxAt).max() }

    /// The list is alive as long as one Mac answers.
    var bestLink: AppStore.Link { best(\.link) }
    var bestSteadyLink: AppStore.Link { best(\.steadyLink) }

    private func best(_ link: KeyPath<AppStore, AppStore.Link>) -> AppStore.Link {
        func rank(_ link: AppStore.Link) -> Int {
            switch link {
            case .online: return 0
            case .connecting: return 1
            case .waiting: return 2
            case .refused: return 3
            case .none: return 4
            }
        }
        let links = all.map { $0[keyPath: link] }
        return links.min { rank($0) < rank($1) } ?? .none
    }

    // MARK: The session that is open

    /// Only one in the whole app.
    var focus: SessionID? {
        get { front.focus ?? all.lazy.compactMap(\.focus).first }
        set {
            let owner = newValue.map { of($0) }
            for store in all where store !== owner && store.focus != nil { store.focus = nil }
            owner?.focus = newValue
        }
    }

    func card(_ id: SessionID?) -> SessionCard? {
        guard let id else { return nil }
        let owner = of(id)
        guard var card = owner.card(id) else { return nil }
        if several { card.mac = title(owner) }
        card.quotaSpent = spent(card, on: owner)
        return card
    }
    func conversation(_ id: SessionID) -> Conversation { of(id).conversation(id) }
    func terminal(_ id: SessionID) -> TerminalLink { of(id).terminal(id) }
    func markRead(_ id: SessionID, following: Bool = false) { of(id).markRead(id, following: following) }
    func isUnread(_ id: SessionID) -> Bool { of(id).isUnread(id) }
    func answer(_ prompt: Prompt, in id: SessionID, with answer: Answer) -> Pending { of(id).answer(prompt, in: id, with: answer) }
    func stop(_ card: SessionCard) -> Pending { of(card.id).stop(card) }
    func reopen(_ card: SessionCard) -> Pending { of(card.id).reopen(card) }
    func close(_ card: SessionCard, working: Bool) -> Pending { of(card.id).close(card, working: working) }
    func rename(_ id: SessionID, to title: String) -> Pending { of(id).rename(id, to: title) }
    func stopped(_ nonce: String, in id: SessionID, problem: String?) { of(id).stopped(nonce, in: id, problem: problem) }
    func setEngine(_ choice: EngineChoice, for card: SessionCard, heard: @escaping (HostMessage?) -> Void) { of(card.id).setEngine(choice, for: card, heard: heard) }
    func noteEngine(_ engine: SessionEngine?, of id: SessionID) { of(id).noteEngine(engine, of: id) }
    func commands(in id: SessionID) -> [Command]? { of(id).commands(in: id) }
    func listed(_ crew: CrewState?, in id: SessionID) -> CrewState? { of(id).listed(crew, in: id) }
    func hiddenCrew(_ crew: CrewState?, in id: SessionID) -> String? { of(id).hiddenCrew(crew, in: id) }
    func clear(_ crew: CrewState, in id: SessionID, only worker: Worker.ID? = nil) { of(id).clear(crew, in: id, only: worker) }
    func withoutCleared(_ card: SessionCard) -> SessionCard { of(card.id).withoutCleared(card) }
    func draftRequest(in id: SessionID) -> Prompt.ID? { of(id).draftRequest(in: id) }
    func bindDraft(in id: SessionID, to request: Prompt.ID?) { of(id).bindDraft(in: id, to: request) }
    func files(in id: SessionID) -> [Attachment] { of(id).files(in: id) }
    /// Every file has a name of its own, but only one Mac has it.
    func place(of file: Attachment) -> URL {
        let places = all.map { $0.place(of: file) }
        return places.first { places.count == 1 || FileManager.default.fileExists(atPath: $0.path) } ?? front.place(of: file)
    }
    func takesFiles(_ card: SessionCard?) -> Bool { of(card?.id).takesFiles(card) }
    func webFile(_ path: String, in id: SessionID) async -> Result<WebFile, WebFileProblem> { await of(id).webFile(path, in: id) }
    @discardableResult func discardLeftover(_ id: SessionID) -> Bool { of(id).discardLeftover(id) }

    /// A text stays with its Mac: there the message is kept until it has arrived.
    @discardableResult func moveLeftover(_ shown: Leftover, to target: SessionCard) -> Bool {
        let store = of(shown.id)
        return store === of(target.id) && store.moveLeftover(shown, to: target)
    }

    // MARK: Pages of the Mac in front

    func openWeb() { front.openWeb() }
    func watchWeb(_ on: Bool) { front.watchWeb(on) }

    // MARK: Tasks that did not become a session

    func owner(ofIssue nonce: String) -> AppStore? { all.first { $0.launchIssues.contains { $0.id == nonce } } }
    @discardableResult func dismissLaunchIssue(_ nonce: String) -> Bool { (owner(ofIssue: nonce) ?? front).dismissLaunchIssue(nonce) }
    /// The Mac that the text has gone back to.
    func recoverLaunchIssue(_ nonce: String) -> AppStore? {
        guard let store = owner(ofIssue: nonce), store.recoverLaunchIssue(nonce) else { return nil }
        return store
    }
}

extension AppStore {
    var hasConfirmedInbox: Bool { hasFreshInbox && !isUnsure }
    var offersApproval: Bool { phone.connectionWay == .builtIn && usingWay == .external && node.state == .permission && node.canAsk }

    /// “Studio-Mac” is a name for the network, “Studio Mac” one for people.
    var title: String {
        name ?? ownTitle
    }

    /// macOS names a Mac after its owner: “annadeMacBook-Pro” is “anna的MacBook Pro” in the network. Every row
    /// needs the place of the second half for what the session does.
    var ownTitle: String { Self.title(of: host) }

    nonisolated static func title(of host: String?) -> String {
        let name = host?.replacingOccurrences(of: "-", with: " ") ?? "Mac"
        guard let owner = name.firstMatch(of: #/^(.*[^\s])(?:de|的|[’']s )(?=(?:MacBook|iMac|Mac (?:mini|Studio|Pro))\b)/#) else { return name }
        return String(owner.output.1)
    }
}

extension Router {
    convenience init(store: Macs) {
        self.init(store: store, pages: nil)
        store.reopened = { [weak self, weak store] old, id in
            guard let self, route.session == old || route.session == nil && store?.focus == id else { return }
            open(id, isShell: false)
        }
    }
}

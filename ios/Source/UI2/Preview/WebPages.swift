import SwiftUI
import WebKit

/// The pages of the app: the one in front, the last ones in memory, and the
/// tunnel that they share. `Router` opens and closes them.
@MainActor @Observable final class WebPages {
    /// In front, or still sliding away.
    private(set) var current: WebPage?
    /// A page is meant to be seen. Ports of the phone are only open then.
    private(set) var isOpen = false
    /// Text of the last measurement, `--meter` only.
    private(set) var meter = "-"

    @ObservationIgnored let store: Macs
    @ObservationIgnored let tunnel = LocalTunnel()
    /// The finger pulls the page. The shell moves it.
    @ObservationIgnored var pulled: ((UIPanGestureRecognizer) -> Void)?
    @ObservationIgnored private var kept: [WebPage] = []
    /// A web view takes a while to begin, so one is ready before the tap.
    @ObservationIgnored private var spare: WKWebView?
    @ObservationIgnored private var isAway = false
    @ObservationIgnored private var usesMac = false
    @ObservationIgnored private var watchesPorts = false
    @ObservationIgnored private var visit = 0
    @ObservationIgnored private var portList = 0
    @ObservationIgnored private var closing: Task<Void, Never>?
    @ObservationIgnored private var fading: Task<Void, Never>?
    @ObservationIgnored private var warming: Task<Void, Never>?
    @ObservationIgnored private var lease: WebLease?
    @ObservationIgnored private var tapped: ContinuousClock.Instant?
    /// The conversation on the screen, and its answers in sight that link to the Mac.
    @ObservationIgnored private var front: SessionID?
    @ObservationIgnored private var links: [SessionID: Set<String>] = [:]
    @ObservationIgnored private var resting: Task<Void, Never>?
    @ObservationIgnored private var isReady = false
    @ObservationIgnored private let calm: Duration

    /// Pages that stay in memory after they were closed, and for how long.
    static let most = 3
    static let patience = Duration.seconds(900)

    /// `calm`: how long a conversation has to stand still.
    convenience init(store: AppStore, calm: Duration = .milliseconds(900)) { self.init(store: Macs(store), calm: calm) }
    init(store: Macs, calm: Duration = .milliseconds(900)) {
        self.store = store
        self.calm = calm
        store.webChanged = { [weak self] in self?.macChanged() }
        NotificationCenter.default.addObserver(forName: UIApplication.didReceiveMemoryWarningNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.shrink() }
        }
        NotificationCenter.default.addObserver(forName: .NSProcessInfoPowerStateDidChange, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.getReady() }
        }
    }

    func link(_ url: URL, session: SessionID?) -> PageLink? { PageLink(url, session: session, hosts: store.of(session).webHosts) }

    // MARK: Opening and closing

    /// `session`: where the link was. Its news decide whether a kept page is still right.
    func open(_ link: PageLink, from session: SessionID? = nil) {
        let link = PageLink(link.address, session: link.session ?? session)
        visit += 1
        tapped = .now
        closing?.cancel()
        fading?.cancel()
        isOpen = true
        // A quick return can interrupt the slide before the watch ends.
        defer { if usesMac { macChanged() } }
        if let current {
            if current.stands(on: link) { return comeBack(current) }
            if current.link == link { current.end() } else { keep(current) }
        }
        if let index = kept.firstIndex(where: { $0.link == link }) {
            let page = kept.remove(at: index)
            if page.stands(on: link) {
                current = page
                return comeBack(page)
            }
            page.end()
        }
        let page = WebPage(link, origin: link.session, web: takeWeb(), pages: self)
        current = page
        page.start()
    }

    /// When the session went on, refresh behind the kept page if it has no edits.
    private func comeBack(_ page: WebPage) {
        let turn = visit
        let doors = page.doors, isOld = !doors.isEmpty && page.news != news(of: page)
        if !doors.isEmpty { beginMac(watching: page.needsWebPorts) }
        Task {
            for (port, goal) in doors {
                // It may have left for another one, or for another Mac, before its ports were open.
                guard turn == visit, shows(page), !page.isOver else { return }
                _ = await tunnel.open(port, to: goal)
            }
            guard turn == visit, shows(page), !page.isOver else { return }
            page.nameFiles()
            returned(page, isOld: isOld)
        }
        if page.hasPainted { painted(page) }
    }

    private func returned(_ page: WebPage, isOld: Bool = false) {
        // A close or a pause can interrupt the first tap before the port opens.
        let interrupted = page.isLoading && page.web.url == nil && !page.web.isLoading
        if page.problem == nil, interrupted { page.reload() } else { page.returned(refresh: isOld) }
    }

    /// The newest thing that the session has said.
    func news(of page: WebPage) -> String? {
        store.sessions.first { $0.id == page.origin }.map { ($0.lastItem ?? "") + $0.state.rawValue }
    }

    func close() {
        guard isOpen else { return }
        visit += 1
        isOpen = false
        current?.web.endEditing(true)
        current?.isEditing = false
        closing = Task { [weak self] in
            // It is still seen while it slides away.
            try? await Task.sleep(for: .milliseconds(600))
            guard !Task.isCancelled, let self else { return }
            self.endMac()
            if let page = self.current { self.current = nil; self.keep(page) }
        }
        fading = Task { [weak self] in
            try? await Task.sleep(for: Self.patience)
            if !Task.isCancelled { self?.drop() }
        }
    }

    private func keep(_ page: WebPage) {
        page.web.removeFromSuperview()
        kept.append(page)
        while kept.count > Self.most { kept.removeFirst().end() }
    }

    private func drop() {
        kept.forEach { $0.end() }
        kept = []
    }

    private func shrink() {
        drop()
        spare = nil
    }

    /// Another Mac, or none.
    func forget() {
        visit += 1
        closing?.cancel()
        fading?.cancel()
        isOpen = false
        links = [:]
        endMac()
        current?.end()
        current = nil
        drop()
        // It was made for the Mac that is leaving.
        warming?.cancel()
        warming = nil
        spare = nil
    }

    /// What pages keep on the phone. Every Mac has its own: the same address is another page there.
    /// A Mac from before there were several keeps the place that it always had.
    static func data(of mac: AppStore) -> WKWebsiteDataStore { mac.web.map { WKWebsiteDataStore(forIdentifier: $0) } ?? .default() }

    /// Everything that pages have stored while they came from this Mac.
    static func erase(of mac: AppStore) {
        let id = mac.web
        data(of: mac).removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) {
            // The empty place itself, once no page holds it any more.
            guard let id else { return }
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(2))
                try? await WKWebsiteDataStore.remove(forIdentifier: id)
            }
        }
    }

    func shows(_ page: WebPage) -> Bool { isOpen && !isAway && current === page }

    // MARK: Web views

    private func takeWeb() -> WKWebView {
        defer { spare = nil }
        // Only one that was made for this pairing.
        if let spare, spare.configuration.websiteDataStore.identifier == Self.data(of: store.front).identifier { return spare }
        return Self.makeWeb(for: store.front)
    }

    private static func makeWeb(for mac: AppStore) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = data(of: mac)
        configuration.allowsInlineMediaPlayback = true
        configuration.dataDetectorTypes = []
        configuration.userContentController.addUserScript(WebPage.paintScript)
        let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 390, height: 700), configuration: configuration)
        web.accessibilityIdentifier = "pageContent"
        web.allowsLinkPreview = true
        #if DEBUG
        web.isInspectable = true
        #endif
        return web
    }

    /// Called when a conversation or a terminal has come to rest.
    func warm() {
        #if DEBUG
        // Hundreds of models are made in unit tests, and each would start a process.
        guard NSClassFromString("XCTestCase") == nil else { return }
        #endif
        guard spare == nil, warming == nil else { return }
        warming = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(900))
            guard let self, !Task.isCancelled else { return }
            self.warming = nil
            guard self.spare == nil, !self.isAway else { return }
            let web = Self.makeWeb(for: self.store.front)
            // Starts the process of the page, which is what takes the time.
            web.loadHTMLString("", baseURL: nil)
            self.spare = web
        }
    }

    // MARK: The Mac

    /// Waits until the Mac can be reached, or says on the page why it cannot.
    func reachMac(for page: WebPage?) async -> Bool {
        guard isOpen, page == nil || current === page else { return false }
        let turn = visit
        if store.isDemo { page?.fail(.demo); return false }
        // The way back tries it again.
        if isAway { page?.fail(.offline); return false }
        beginMac(watching: page?.needsWebPorts ?? true)
        if !watchesPorts { tunnel.warm(1) }
        store.openWeb()
        // Connecting takes a moment. After that the page says what is missing.
        for _ in 0..<60 {
            if Task.isCancelled || turn != visit { return false }
            if isAway { break }
            if store.webLease != nil { return true }
            if store.hasWeb == false { page?.fail(.old); return false }
            if case .connecting = store.link {} else if case .online = store.link {} else { break }
            try? await Task.sleep(for: .milliseconds(50))
        }
        guard turn == visit else { return false }
        if store.webLease != nil, !isAway { return true }
        if case .online = store.link, !isAway { page?.fail(.unreachable) } else { page?.fail(.offline) }
        return false
    }

    /// The Mac did not take a connection. Right after the app came back that only
    /// means that the old lease is over and the new one is on its way.
    func waitForLease(after old: WebLease?) async -> Bool {
        for _ in 0..<80 where !Task.isCancelled && !isAway {
            if store.webLease != old, store.webLease != nil { return true }
            try? await Task.sleep(for: .milliseconds(50))
        }
        return false
    }

    /// The port is open on the phone and the Mac is there.
    func reach(_ port: UInt16, for page: WebPage?) async -> Bool {
        guard isOpen, page == nil || current === page else { return false }
        let turn = visit
        if store.isDemo { page?.fail(.demo); return false }
        if isAway { page?.fail(.offline); return false }
        beginMac()
        // First the port, so that it is there while the Mac is still on its way.
        async let connected = page == nil ? true : await reachMac(for: page)
        let isFree = await tunnel.open(port)
        let isThere = await connected
        guard turn == visit, !isAway, !Task.isCancelled else { return false }
        guard isFree else { if isThere { page?.fail(.taken(port)) }; return false }
        return isThere
    }

    /// A port for files. The same file gets the same one, so what its page has
    /// stored is there again.
    func door(for file: MacFile, _ session: SessionID, token: String) async -> UInt16? {
        guard isOpen, usesMac, !isAway else { return nil }
        let turn = visit
        let key = file.path.hasPrefix("/") || file.path.hasPrefix("~") ? file.path : session + "/" + file.path
        let first = key.utf8.reduce(UInt64(14_695_981_039_346_656_037)) { ($0 ^ UInt64($1)) &* 1_099_511_628_211 }
        for step in 0..<20 {
            let port = UInt16(20_000 + (first &+ UInt64(step * 37)) % 9_000)
            if Task.isCancelled { return nil }
            if store.webPorts.contains(Int(LocalTunnel.remote(port))) { continue }
            let opened = await tunnel.open(port, to: .file(token))
            guard turn == visit, !isAway else { return nil }
            if opened { return port }
        }
        return nil
    }

    /// Keep the live document's ports until WebKit commits its replacement.
    func visitingFile(_ url: URL, on page: WebPage) {
        let ports = page.documentNeedsWebPorts || MacFile.needsWebPorts(url.pathExtension)
        guard shows(page), watchesPorts != ports else { return }
        beginMac(watching: ports)
    }

    private func beginMac(watching ports: Bool = true) {
        guard isOpen, !isAway else { return }
        let starting = !usesMac
        if starting {
            usesMac = true
            lease = store.webLease
            tunnel.use(lease.map(Self.tunnelLease))
        }
        if starting || ports != watchesPorts {
            watchesPorts = ports
            if ports {
                tunnel.hold()
            } else {
                tunnel.fileOnly()
                if !starting { tunnel.follow([], keeping: []) {} }
            }
            if ports || !starting { store.watchWeb(ports) }
            getReady()
        }
        if ports { tunnel.warm() }
    }

    private func endMac() {
        guard usesMac else { return }
        connectionsEnded()
        usesMac = false
        watchesPorts = false
        store.watchWeb(false)
        tunnel.close()
        lease = nil
        getReady()
    }

    private func connectionsEnded() {
        current?.connectionsEnded()
        for page in kept { page.connectionsEnded() }
    }

    // MARK: Ready before the tap

    /// The conversation has come to the screen, or has left it.
    func comes(_ session: SessionID, _ isShown: Bool) {
        if isShown { front = session } else if front == session { front = nil } else { return }
        getReady()
    }

    /// An answer that links to the Mac is in sight, or no longer.
    func sees(_ row: String, in session: SessionID, _ isSeen: Bool) {
        if isSeen { links[session, default: []].insert(row) } else if links[session]?.remove(row) == nil { return }
        getReady()
    }

    /// One connection to the Mac while a web app is open, and before the tap when a
    /// link to the Mac is on the screen and nothing moves any more.
    private func getReady() {
        resting?.cancel()
        if usesMac && !watchesPorts { isReady = false; return }
        let isSeen = front.map { links[$0]?.isEmpty == false } ?? false
        // The conversation leaves the screen before the page has asked for anything.
        let isOpening = isOpen && current.map { if case .web = $0.link.address { return false } else { return true } } ?? false
        guard !isAway, !ProcessInfo.processInfo.isLowPowerModeEnabled, let next = store.webLease, usesMac || isSeen || isOpening else {
            isReady = false
            tunnel.keepReady(false)
            if !usesMac { tunnel.use(nil) }
            return
        }
        guard !isReady, !usesMac, !isOpening else {
            isReady = true
            tunnel.use(Self.tunnelLease(next))
            tunnel.keepReady(true)
            return
        }
        resting = Task { [weak self, calm] in
            try? await Task.sleep(for: calm)
            guard !Task.isCancelled, let self, let lease = self.store.webLease else { return }
            self.isReady = true
            self.tunnel.use(Self.tunnelLease(lease))
            self.tunnel.keepReady(true)
        }
    }

    static func tunnelLease(_ lease: WebLease) -> LocalTunnel.Lease {
        var host = lease.address
        #if DEBUG && targetEnvironment(simulator)
        if let fixtureHost { host = fixtureHost }
        #endif
        return LocalTunnel.Lease(host: host, port: lease.port, ticket: lease.ticket, route: lease.route)
    }

    #if DEBUG && targetEnvironment(simulator)
    /// The test host listens on this Mac only, not in the private network.
    static var fixtureHost: String?
    #endif

    private func macChanged() {
        // Nothing is opened behind other apps. The way back looks at it again.
        guard !isAway else { return }
        guard usesMac else { return getReady() }
        guard isOpen else { return }
        portList += 1
        if lease != store.webLease {
            if lease != nil { connectionsEnded() }
            lease = store.webLease
            tunnel.use(lease.map(Self.tunnelLease))
            if lease != nil {
                if watchesPorts { tunnel.warm() }
                current?.leaseArrived()
            }
            getReady()
        }
        guard watchesPorts, store.knowsWebPorts else { return }
        let ports = Set(store.webPorts.compactMap(LocalTunnel.local))
        let needed = Set(current?.doors.map { $0.0 } ?? [])
        tunnel.follow(ports, keeping: needed) { [weak self, visit, portList] in
            guard let self, self.visit == visit, self.portList == portList, self.watchesPorts, self.isOpen, !self.isAway else { return }
            tunnel.release()
            current?.portsChanged(ports)
        }
    }

    /// Ports are only taken while the app is in front.
    func scene(_ phase: ScenePhase) {
        switch phase {
        case .background:
            guard !isAway else { return }
            isAway = true
            connectionsEnded()
            tunnel.pause()
            if watchesPorts { store.watchWeb(false) }
            getReady()
        case .active:
            guard isAway else { return }
            isAway = false
            tunnel.resume()
            if watchesPorts { store.watchWeb(true) }
            macChanged()
            getReady()
            if isOpen, let current { returned(current) }
        default: break
        }
    }

    // MARK: Measuring

    func painted(_ page: WebPage) {
        guard page === current, let start = tapped else { return }
        tapped = nil
        #if DEBUG
        let time = start.duration(to: .now)
        meter = "\(Int(time.components.seconds * 1000 + time.components.attoseconds / 1_000_000_000_000_000))"
        NSLog("PAGE content after %@ ms", meter)
        #endif
    }
}

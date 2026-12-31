import SwiftUI
import WebKit

/// What a tap on a link leads to. Equal links lead to the same page, which may
/// still be in memory.
struct PageLink: Hashable {
    var address: PageAddress
    /// Even a web page can later open a path from this session's folder.
    var session: SessionID?

    init?(_ url: URL, session: SessionID?, hosts: [String]) {
        guard let address = PageAddress(url, hosts: hosts) else { return nil }
        self.init(address, session: session)
    }

    init(_ address: PageAddress, session: SessionID?) {
        self.address = address
        self.session = session
    }
}

/// One page and everything it needs from the Mac. The web view stays when the
/// page is closed, so that the same link shows it again at once.
@MainActor @Observable final class WebPage: NSObject {
    /// Colour of the page. The room around it takes it on, so there is no frame.
    struct Paint: Equatable {
        var top: UIColor
        var ground: UIColor
        /// Light letters belong on it.
        var isDark: Bool

        init(theme: UIColor?, ground: UIColor) {
            self.ground = ground
            top = theme ?? ground
            isDark = Self.isDark(ground)
        }

        static func isDark(_ color: UIColor) -> Bool {
            var red: CGFloat = 0, green: CGFloat = 0, blue: CGFloat = 0, alpha: CGFloat = 0
            guard color.getRed(&red, green: &green, blue: &blue, alpha: &alpha) else { return false }
            let rgb = [red, green, blue].reduce(UInt32(0)) { $0 << 8 | UInt32(min(1, max(0, $1)) * 255) }
            return Contrast.luminance(rgb) < 0.18
        }
    }

    let id = UUID()
    let link: PageLink
    /// The session whose link was tapped.
    let origin: SessionID?
    private(set) var title = ""
    private(set) var url: URL?
    private var hasBefore = false
    private(set) var canGoForward = false
    private(set) var isLoading = true
    private(set) var progress = 0.0
    private(set) var problem: PageProblem?
    /// False until there is something to see. An empty web view is a white flash.
    private(set) var hasPainted = false
    private(set) var paint: Paint?
    /// A short notice may cover a connection warning, but cannot clear it.
    private var notice: String?
    private var lostSockets: Set<UInt16> = []
    private var missingPort: UInt16?
    private var waitingForServer = false
    private var mayHaveChanged = false
    var note: String? {
        if let notice { return notice }
        guard problem == nil else { return nil }
        if let missingPort { return "没连上 Mac 的 \(missingPort) 端口，刷新再试。" }
        if waitingForServer { return "正在等 Mac 上的网页启动，刷新可重试。" }
        if !lostSockets.isEmpty { return "网页的连接已断开，刷新可重新连接。" }
        if mayHaveChanged { return "网页可能有更新，刷新后查看。" }
        return nil
    }
    private(set) var isWide = false
    /// The address is being changed in the bar.
    var isEditing = false

    @ObservationIgnored let web: WKWebView
    @ObservationIgnored private unowned let pages: WebPages
    @ObservationIgnored private var watches: [NSKeyValueObservation] = []
    @ObservationIgnored private var work: Task<Void, Never>?
    @ObservationIgnored private var noteEnd: Task<Void, Never>?
    @ObservationIgnored private var sockets: Set<UInt16> = []
    @ObservationIgnored private var serverPort: UInt16?
    @ObservationIgnored private var extraPort: UInt16?
    struct MarkdownDocument: Equatable {
        let page: MarkdownPages.Page
        let path: String
    }

    enum Part { case head, headWithTail, tail }
    private(set) var part: Part?
    private(set) var markdownDocument: MarkdownDocument?
    var markdown: MarkdownPages.Page? { markdownDocument?.page }
    var source = false
    @ObservationIgnored private var nextPart: Part?
    @ObservationIgnored private var nextFileVersion: String?
    @ObservationIgnored private var fileVersion: String?
    @ObservationIgnored private var changedFileReload: WKNavigation?
    @ObservationIgnored private var reading: Task<Void, Never>?
    var downloaded: PageCopy?
    @ObservationIgnored private var downloadLinks: Set<URL> = []
    @ObservationIgnored private var downloading: WKDownload?
    @ObservationIgnored private var incoming: (copy: PageCopy, length: Int64)?
    /// Where the page is going, or was going when something went wrong.
    private var goal: URL?
    /// A provisional navigation can change web.url while the old document is still live.
    @ObservationIgnored private var document: URL?
    /// There is no URL yet while the Mac is looking for this file.
    private var requestedFile: MacFile?
    /// What the last load went over.
    @ObservationIgnored private var usedLease: WebLease?
    @ObservationIgnored private var files: [UInt16: Mount] = [:]
    @ObservationIgnored private var isCrashed = false
    @ObservationIgnored private(set) var isOver = false
    @ObservationIgnored private var lastCrash: Date?
    /// When a file had to be named to the Mac again.
    @ObservationIgnored private var named: Date?
    /// The newest thing in the session when the page was loaded.
    @ObservationIgnored private(set) var news: String?

    /// Files of one folder of the Mac behind one port of the phone.
    private struct Mount {
        var file: MacFile
        var session: SessionID
        /// Path of the first page, as the Mac named it.
        var start: String
        var startURL: URL
        var name: String
        /// Only good for the lease that it came with.
        var token: String
        var lease: WebLease?
    }

    init(_ link: PageLink, origin: SessionID?, web: WKWebView, pages: WebPages) {
        self.link = link
        self.origin = origin
        self.web = web
        self.pages = pages
        super.init()
        web.navigationDelegate = self
        web.uiDelegate = self
        web.scrollView.panGestureRecognizer.addTarget(self, action: #selector(pulled))
        web.configuration.userContentController.removeAllScriptMessageHandlers()
        web.configuration.userContentController.add(Ear(self), contentWorld: Self.world, name: "painted")
        web.configuration.userContentController.add(Ear(self), contentWorld: .page, name: "localSocket")
        web.configuration.userContentController.addUserScript(Self.socketScript)
        watches = [
            web.observe(\.estimatedProgress) { [weak self] web, _ in MainActor.assumeIsolated { self?.progress = web.estimatedProgress } },
            web.observe(\.title) { [weak self] web, _ in MainActor.assumeIsolated { self?.title = String((web.title ?? "").prefix(200)) } },
            web.observe(\.url) { [weak self] web, _ in MainActor.assumeIsolated { if let url = web.url, url.scheme != "about" { self?.url = url } } },
            web.observe(\.canGoBack) { [weak self] web, _ in MainActor.assumeIsolated { self?.hasBefore = web.canGoBack } },
            web.observe(\.canGoForward) { [weak self] web, _ in MainActor.assumeIsolated { self?.canGoForward = web.canGoForward } },
            web.observe(\.themeColor) { [weak self] _, _ in MainActor.assumeIsolated { self?.mix() } },
            web.observe(\.underPageBackgroundColor) { [weak self] _, _ in MainActor.assumeIsolated { self?.mix() } }
        ]
    }

    func start() { open(link.address) }

    /// Nothing of it is needed any more.
    func end() {
        isOver = true
        downloading?.cancel(nil)
        downloading = nil
        downloadLinks = []
        incoming = nil
        downloaded = nil
        reading?.cancel()
        work?.cancel()
        noteEnd?.cancel()
        watches = []
        web.scrollView.panGestureRecognizer.removeTarget(self, action: #selector(pulled))
        web.stopLoading()
        web.navigationDelegate = nil
        web.uiDelegate = nil
        web.removeFromSuperview()
    }

    // MARK: What the bar says

    /// The first line, or nil when the page has no title of its own. The title of
    /// the page before does not belong to the address of the next.
    var name: String? { requestedFile != nil || title.isEmpty || title == place || goal != nil && goal != url ? nil : title }

    /// A form can post to the same address. Back dismisses the error before moving in history.
    var isBelowProblem: Bool { problem != nil && hasPainted && document != nil }
    var canGoBack: Bool { hasBefore || isBelowProblem }

    /// The second line: a file has its name, everything else its address.
    var place: String {
        if let requestedFile { return requestedFile.name }
        guard let url = goal ?? url else { return Self.label(link.address) }
        guard let mount = mount(url) else { return PageAddress.label(url) }
        return url.path(percentEncoded: true) == mount.start ? mount.name : url.lastPathComponent
    }

    private static func label(_ address: PageAddress) -> String {
        switch address {
        case .local(let url), .web(let url): return PageAddress.label(url)
        case .file(let file): return file.name
        }
    }

    /// What can be edited and copied: the address, or the path on the Mac.
    var address: String {
        if let requestedFile { return requestedFile.path }
        guard let url = goal ?? url else {
            switch link.address {
            case .local(let url), .web(let url): return url.absoluteString
            case .file(let file): return file.path
            }
        }
        guard let mount = mount(url) else { return url.absoluteString }
        return filePath(for: url, in: mount)
    }

    private func filePath(for url: URL, in mount: Mount) -> String {
        let path = url.path(percentEncoded: true)
        guard path != mount.start else { return mount.file.path }
        // The part of the written path that the Mac serves is known by its end.
        let written = mount.file.path, start = mount.start.removingPercentEncoding ?? mount.start, now = url.path(percentEncoded: false)
        if written.hasSuffix(start) { return written.dropLast(start.count) + now }
        return written.hasPrefix("/") || written.hasPrefix("~") ? (written as NSString).deletingLastPathComponent + "/" + url.lastPathComponent : String(now.dropFirst())
    }

    private var committedFilePath: String? {
        guard let url, let mount = mount(url) else { return nil }
        return filePath(for: url, in: mount)
    }

    var isFile: Bool {
        if requestedFile != nil { return true }
        if let url = goal ?? url { return mount(url) != nil }
        if case .file = link.address { return true }
        return false
    }

    var documentNeedsWebPorts: Bool {
        guard let document, PageAddress(document)?.port != nil else { return false }
        return mount(document) == nil || MacFile.needsWebPorts(document.pathExtension)
    }

    var needsWebPorts: Bool {
        if documentNeedsWebPorts { return true }
        if let requestedFile { return MacFile.needsWebPorts((requestedFile.name as NSString).pathExtension) }
        if let url = goal ?? url, mount(url) != nil { return MacFile.needsWebPorts(url.pathExtension) }
        return true
    }

    /// Safari can open it as well.
    var outside: URL? {
        guard requestedFile == nil, let url = goal ?? url, case .web? = PageAddress(url, hosts: pages.store.webHosts) else { return nil }
        return url
    }

    private func mount(_ url: URL) -> Mount? {
        guard PageAddress.isLoopback(url.host ?? ""), let port = url.port.flatMap(UInt16.init(exactly:)) else { return nil }
        return files[port]
    }

    // MARK: Opening

    private static func tail(of url: URL) -> String {
        var result = ""
        if let query = url.query(percentEncoded: true) { result += "?" + query }
        if let fragment = url.fragment(percentEncoded: true) { result += "#" + fragment }
        return result
    }

    /// A kept web page resumes where it was left; a kept file page is reused
    /// only when it still stands on this very file and requested location.
    func stands(on link: PageLink) -> Bool {
        guard case .file(let file) = link.address else { return self.link == link }
        guard self.link == link else { return false }
        if let requestedFile { return url == nil && requestedFile == file && (self.link.session ?? origin) == link.session }
        func matches(_ targetURL: URL) -> Bool {
            guard let mount = mount(targetURL) else { return false }
            return targetURL.path(percentEncoded: true) == mount.start
                && Self.tail(of: targetURL) == Self.tail(of: mount.startURL)
                && mount.file == file && mount.session == link.session
        }
        guard let url else { return goal.map(matches) ?? false }
        if let goal, goal != url, !matches(goal) { return false }
        guard matches(url) else { return false }
        if file.line != nil, part == .tail || (markdownDocument != nil && !source) { return false }
        return true
    }

    /// Resolve a relative file link against the rendered Markdown document's path
    /// (or the committed file), regardless of what is loading meanwhile.
    func resolved(_ address: PageAddress, beside base: String? = nil) -> PageAddress {
        guard case .file(let file) = address,
              let origin = base ?? markdownDocument?.path ?? committedFilePath,
              let target = file.resolved(beside: origin) else { return address }
        return .file(target)
    }

    /// Goes there in this page. Everything that has to wait does so in `work`.
    func open(_ address: PageAddress) {
        reading?.cancel()
        work?.cancel()
        downloadLinks = []
        requestedFile = nil
        missingPort = nil
        extraPort = nil
        problem = nil
        isLoading = true
        progress = 0
        switch address {
        case .web(let url):
            goal = url
            load(url)
        case .local(let url):
            goal = url
            guard let port = address.port else { return fail(.closedPort) }
            work = Task { [weak self] in
                guard let self, await self.pages.reach(port, for: self), !Task.isCancelled else { return }
                self.load(url)
            }
        case .file(let file):
            if web.isLoading { web.stopLoading() }
            requestedFile = file
            goal = nil
            guard let session = link.session ?? origin else { return fail(.file(.outside, name: file.name)) }
            work = Task { [weak self] in await self?.open(file, session) }
        }
    }

    private func open(_ file: MacFile, _ session: SessionID) async {
        guard await pages.reachMac(for: self), !Task.isCancelled else { return }
        let answer = await pages.store.webFile(file.requestPath, in: session)
        guard !Task.isCancelled else { return }
        switch answer {
        case .failure(let problem): fail(.file(problem, name: file.name))
        case .success(let page):
            guard let port = await pages.door(for: file, session, token: page.token), !Task.isCancelled,
                  let url = URL(string: "http://localhost:\(port)" + page.path + Self.encoded(file.tail)) else {
                if !Task.isCancelled { fail(.file(.failed, name: file.name)) }
                return
            }
            files[port] = Mount(file: file, session: session, start: page.path, startURL: url, name: page.name.isEmpty ? file.name : page.name,
                                token: page.token, lease: pages.store.webLease)
            requestedFile = nil
            goal = url
            load(url)
        }
    }

    private static func encoded(_ tail: String) -> String {
        tail.addingPercentEncoding(withAllowedCharacters: .urlFragmentAllowed.union(CharacterSet(charactersIn: "#%"))) ?? ""
    }

    private func load(_ url: URL) {
        usedLease = pages.store.webLease
        // Small servers do not say how long something stays right, and the
        // assistant changes it all the time. So the Mac is always asked.
        let isOwn = PageAddress.isLoopback(url.host ?? "")
        web.load(URLRequest(url: url, cachePolicy: isOwn ? .reloadRevalidatingCacheData : .useProtocolCachePolicy, timeoutInterval: 30))
    }

    func fail(_ problem: PageProblem) {
        isLoading = false
        self.problem = problem
        UIAccessibility.post(notification: .screenChanged, argument: nil)
    }

    /// The same place again, from the network.
    func reload() {
        guard requestedFile == nil, problem == nil, !isCrashed, let url = web.url, url.scheme != "about" else { return again() }
        isLoading = true
        // The watch names at most 64 ports. On an explicit refresh also try
        // the missing one, through the same checks as a typed localhost URL.
        if let port = missingPort, extraPort == nil, pages.store.webPorts.count == 64,
           !pages.store.webPorts.contains(Int(LocalTunnel.remote(port))), PageAddress.isLoopback(url.host ?? "") {
            missingPort = nil
            extraPort = port
            work?.cancel()
            work = Task { [weak self] in
                guard let self, await self.pages.reach(port, for: self), !Task.isCancelled, self.web.url == url else { return }
                self.web.reloadFromOrigin()
            }
            return
        }
        // Keep the tail view on refresh instead of dropping its request header.
        if part == .tail, mount(url) != nil {
            reading?.cancel()
            var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
            request.setValue("1", forHTTPHeaderField: "X-Herdr-Tail")
            web.load(request)
            return
        }
        // Styles and scripts of the Mac as well, see `load`.
        if PageAddress.isLoopback(url.host ?? "") { web.reloadFromOrigin() } else { web.reload() }
    }

    private func again() {
        isCrashed = false
        if let requestedFile { return open(.file(requestedFile)) }
        guard let url = goal ?? url else { return open(link.address) }
        guard let mount = mount(url) else { return open(PageAddress(url, hosts: pages.store.webHosts) ?? link.address) }
        // The file may be a new one with the same name, so the Mac looks again.
        guard url.path(percentEncoded: true) == mount.start else { problem = nil; isLoading = true; load(url); return }
        open(.file(mount.file))
    }

    func stop() {
        reading?.cancel()
        work?.cancel()
        downloadLinks = []
        requestedFile = nil
        web.stopLoading()
        isLoading = false
        // What is on the screen is still the page before.
        if hasPainted { goal = nil }
        followDocument()
    }

    func goBack() {
        let staysHere = isBelowProblem
        work?.cancel()
        requestedFile = nil
        goal = nil
        problem = nil
        if staysHere { followDocument() } else { web.goBack() }
    }

    private func followDocument() {
        if let document, PageAddress(document)?.port != nil { pages.visitingFile(document, on: self) }
    }

    func goForward() { work?.cancel(); requestedFile = nil; goal = nil; problem = nil; web.goForward() }

    func setWide(_ value: Bool) {
        isWide = value
        let scripts = web.configuration.userContentController
        scripts.removeAllUserScripts()
        scripts.addUserScript(Self.paintScript)
        scripts.addUserScript(Self.socketScript)
        if value { scripts.addUserScript(Self.wideScript) }
        reload()
    }

    func say(_ sentence: String) {
        notice = sentence
        UIAccessibility.post(notification: .announcement, argument: sentence)
        noteEnd?.cancel()
        noteEnd = Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            if !Task.isCancelled { self?.notice = nil }
        }
    }

    func clearNote() {
        noteEnd?.cancel()
        notice = nil
    }

    // MARK: Sharing

    var canExport: Bool {
        guard hasPainted, !isLoading, problem == nil, let url, PageAddress.isLoopback(url.host ?? "") else { return false }
        return url.scheme == "http" || url.scheme == "https"
    }

    func fileCopy() async throws -> PageCopy {
        guard canExport, part == nil, let url, let mount = mount(url), mount.token != "none", let lease = mount.lease,
              lease == pages.store.webLease else { throw PageCopy.Issue.incomplete }
        let version = fileVersion
        func stillHere() -> Bool {
            !Task.isCancelled && !isOver && canExport && self.url == url && fileVersion == version &&
                self.mount(url)?.token == mount.token && pages.store.webLease == lease
        }
        do {
            let copy = try await PageCopy.fetch(url, name: place, version: version)
            guard stillHere() else { throw LinkIssue.outdated }
            return copy
        } catch PageCopy.Issue.changed {
            guard stillHere(), pages.shows(self) else { throw LinkIssue.outdated }
            clearNote()
            if MacFile.needsWebPorts(url.pathExtension) {
                let safe = try? await web.evaluateJavaScript(Self.canRefresh, in: nil, contentWorld: Self.world)
                guard stillHere(), pages.shows(self) else { throw LinkIssue.outdated }
                guard safe as? Bool == true else { mayHaveChanged = true; throw PageCopy.Issue.changed }
            }
            guard let reload = web.reloadFromOrigin() else { throw PageCopy.Issue.incomplete }
            changedFileReload = reload
            isLoading = true
            throw PageCopy.Issue.changed
        }
    }

    func snapshot() async throws -> PageCopy {
        guard canExport, !isFile, let url else { throw PageCopy.Issue.incomplete }
        let cleanTitle = String(title.unicodeScalars.filter { $0.properties.generalCategory != .control }).trimmingCharacters(in: .whitespacesAndNewlines)
        let name = FileRules.name(cleanTitle.isEmpty ? "网页" : cleanTitle, ext: "pdf")
        let data = try await web.pdf()
        guard !isOver, self.url == url, !data.isEmpty else { throw LinkIssue.outdated }
        let copy = try PageCopy(name: name)
        try await Task.detached { try data.write(to: copy.url, options: .atomic) }.value
        try copy.check(length: Int64(data.count))
        return copy
    }

    // MARK: Text on the Mac

    func showEnd(_ end: Bool) {
        guard let url = web.url, mount(url) != nil, end ? part == .headWithTail : part == .tail else { return }
        reading?.cancel()
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
        if end { request.setValue("1", forHTTPHeaderField: "X-Herdr-Tail") }
        isLoading = true
        web.load(request)
    }

    private func previewPart(_ response: URLResponse) -> Part? {
        guard let http = response as? HTTPURLResponse, let url = http.url, mount(url) != nil,
              http.value(forHTTPHeaderField: "X-Herdr-Truncated") == "1" else { return nil }
        if url.pathExtension.lowercased() == "log" {
            switch http.value(forHTTPHeaderField: "X-Herdr-Tail") {
            case "available": return .headWithTail
            case "1": return .tail
            default: break
            }
        }
        return .head
    }

    /// Use the text WebKit has already read, including for the source switch.
    /// Never interpret any of the file as HTML or script.
    private func readText() -> Bool {
        guard let url = web.url, let mount = mount(url), url.path(percentEncoded: true) == mount.start else { return false }
        let line = part == .tail ? nil : mount.file.line
        let report = url.pathExtension.lowercased() == "md"
        guard report || line != nil || part == .tail else { return false }
        let path = mount.file.path
        let epoch = Purge.epoch
        reading = Task { [weak self, web] in
            guard let self else { return }
            defer { if !Task.isCancelled { self.isLoading = false; self.painted() } }
            if self.part == .tail {
                _ = try? await web.evaluateJavaScript("window.scrollTo(0, Math.max(document.body.scrollHeight, document.documentElement.scrollHeight))", in: nil, contentWorld: Self.world)
                return
            }
            if let line {
                let marked = try? await web.callAsyncJavaScript(Self.markLine, arguments: ["line": line], in: nil, contentWorld: Self.world)
                guard !Task.isCancelled else { return }
                if marked as? Bool != true {
                    self.say(self.part != nil ? "前 1 MB 里没有第 \(line) 行。" : "这里没有第 \(line) 行。")
                }
            }
            if report, let text = try? await web.evaluateJavaScript("document.body.textContent", in: nil, contentWorld: Self.world) as? String,
               !Task.isCancelled, self.web.url == url, let page = await MarkdownPages.prepared(text, since: epoch),
               !Task.isCancelled, self.web.url == url {
                self.source = line != nil
                self.markdownDocument = MarkdownDocument(page: page, path: path)
            }
        }
        return true
    }

    private static let markLine = #"""
    const pre = document.querySelector('pre');
    if (!pre) return false;
    const text = pre.textContent;
    let start = 0;
    for (let i = 1; i < line; i++) {
      start = text.indexOf('\n', start) + 1;
      if (!start) return false;
    }
    if (start >= text.length) return false;
    const next = text.indexOf('\n', start), end = next < 0 ? text.length : next;
    const mark = document.createElement('mark');
    mark.style.cssText = 'color:inherit;background:color-mix(in srgb,currentColor 18%,transparent);outline:1px solid currentColor';
    mark.textContent = text.slice(start, end);
    if (start === end) mark.style.display = 'inline-block', mark.style.minWidth = '1ch', mark.style.height = '1em';
    pre.replaceChildren(text.slice(0, start), mark, text.slice(end));
    mark.scrollIntoView({block:'center', inline:'nearest'});
    return true;
    """#

    // MARK: Following the Mac

    /// A new lease: what has failed is tried again.
    func leaseArrived() {
        nameFiles()
        switch problem?.kind {
        case .offline?, .old?, .unreachable?: returned()
        default: break
        }
    }

    /// Files need a new word with every lease. Connections wait for it meanwhile.
    func nameFiles() {
        guard !isOver else { return }
        let lease = pages.store.webLease
        for (port, mount) in files where mount.lease != lease {
            pages.tunnel.point(port, to: .file(nil))
            guard lease != nil else { continue }
            files[port]?.lease = lease
            Task { [weak self] in
                guard let self else { return }
                // Without a word the Mac refuses, and then the page says why.
                let answer = await self.pages.store.webFile(mount.file.requestPath, in: mount.session)
                // The port may be that of another page or another Mac by now.
                guard !self.isOver, self.files[port]?.lease == lease, self.pages.store.webLease == lease else { return }
                let token = (try? answer.get())?.token ?? "none"
                self.files[port]?.token = token
                self.pages.tunnel.point(port, to: .file(token))
            }
        }
    }

    /// Something has started on the Mac.
    func portsChanged(_ ports: Set<UInt16>) {
        if case .silent(let port)? = problem?.kind, ports.contains(port) { returned() }
        guard let port = url.flatMap({ PageAddress($0)?.port }), files[port] == nil else { return }
        if ports.contains(port) {
            serverPort = port
            if waitingForServer { waitingForServer = false }
        } else if serverPort == port, pages.store.webPorts.count < 64, !waitingForServer {
            waitingForServer = true
        }
    }

    func connectionsEnded() {
        if !sockets.isEmpty {
            lostSockets.formUnion(sockets)
            sockets.removeAll()
        }
    }

    private func socket(_ event: String, on port: UInt16) {
        switch event {
        case "open":
            sockets.insert(port)
            if lostSockets.contains(port) { lostSockets.remove(port) }
            if missingPort == port { missingPort = nil }
            if waitingForServer, serverPort == port { waitingForServer = false }
        case "close":
            if sockets.remove(port) != nil { lostSockets.insert(port) }
        case "error":
            guard port >= 1024, files[port] == nil, pages.shows(self),
                  missingPort != port, !pages.store.webPorts.contains(Int(LocalTunnel.remote(port))) else { return }
            missingPort = port
        default: break
        }
    }

    /// The page comes back to the screen.
    func returned(refresh: Bool = false) {
        if isCrashed { return again() }
        if !isLoading, refresh || problem != nil { refreshIfSafe() }
    }

    /// Even a failed navigation can leave a form on the previous page.
    private func refreshIfSafe(after failure: PageProblem? = nil) {
        guard hasPainted else { return again() }
        let url = web.url
        work?.cancel()
        work = Task { [weak self, web] in
            let safe = try? await web.evaluateJavaScript(Self.canRefresh, in: nil, contentWorld: Self.world)
            guard let self, !Task.isCancelled, self.web.url == url, !web.isLoading else { return }
            if let failure {
                if safe as? Bool == true, self.pages.shows(self) { self.again() }
                else { self.fail(failure) }
            } else if safe as? Bool == true, self.pages.shows(self), !self.isLoading { self.reload() }
            else { self.mayHaveChanged = true }
        }
    }

    private static let canRefresh = """
    !globalThis.edited && !frames.length && !document.querySelector('[contenteditable]:not([contenteditable=false])') &&
      !Array.from(document.querySelectorAll('input, textarea, select')).some(field =>
        field === document.activeElement || (field.options
          ? Array.from(field.options).some(option => option.selected !== option.defaultSelected)
          : field.value !== field.defaultValue || field.checked !== field.defaultChecked))
    """

    /// Ports that this page needs, also after it was away.
    var doors: [(UInt16, LocalTunnel.Goal)] {
        let lease = pages.store.webLease
        var result = files.map { ($0.key, LocalTunnel.Goal.file($0.value.lease == lease ? $0.value.token : nil)) }
        if let extraPort { result.append((extraPort, .port(LocalTunnel.remote(extraPort)))) }
        for url in [url, goal].compactMap({ $0 }) {
            if let port = PageAddress(url).flatMap(\.port), files[port] == nil { result.append((port, .port(LocalTunnel.remote(port)))) }
        }
        return result
    }

    // MARK: Paint

    static let world = WKContentWorld.world(name: "herdr")

    /// WebKit does not tell the navigation delegate about a failed WebSocket.
    /// Watch only local pages and report only the port, never the URL or data.
    private static let socketScript = WKUserScript(source: """
    (() => {
      const local = host => ['localhost', '127.0.0.1', '[::1]'].includes(host) || host.endsWith('.localhost');
      if (!local(location.hostname)) return;
      const tell = (event, port) => { try { webkit.messageHandlers.localSocket.postMessage([event, port]) } catch (_) {} };
      const counts = new Map();
      window.WebSocket = new Proxy(WebSocket, {
        construct(target, args, type) {
          const socket = Reflect.construct(target, args, type), url = new URL(socket.url);
          if (local(url.hostname)) {
            const port = url.port;
            socket.addEventListener('open', () => {
              counts.set(port, (counts.get(port) || 0) + 1);
              tell('open', port);
              socket.addEventListener('close', () => {
                counts.set(port, counts.get(port) - 1);
                if (!counts.get(port)) tell('close', port);
              }, {once: true});
            }, {once: true});
            socket.addEventListener('error', () => tell('error', port), {once: true});
          }
          return socket;
        }
      });
    })();
    """, injectionTime: .atDocumentStart, forMainFrameOnly: true, in: .page)

    /// Tells when the first words or pictures of a page are on the screen.
    static let paintScript = WKUserScript(source: """
    (() => {
      const edited = () => { globalThis.edited = true; };
      for (const event of ['input', 'change']) addEventListener(event, edited, {capture: true, once: true});
      const tell = () => { try { webkit.messageHandlers.painted.postMessage(1) } catch (_) {} };
      try {
        new PerformanceObserver(list => { for (const e of list.getEntries()) if (e.name === 'first-contentful-paint') tell(); })
          .observe({ type: 'paint', buffered: true });
      } catch (_) {}
    })();
    """, injectionTime: .atDocumentStart, forMainFrameOnly: true, in: world)

    /// Most pages say that they are as wide as the screen. For the look of a
    /// computer they are told something else, and then shown as a whole.
    static let wideScript = WKUserScript(source: """
    (() => {
      const wide = 'width=1180';
      const fix = () => {
        let meta = document.querySelector('meta[name=viewport]');
        if (!meta) { if (!document.head) return; meta = document.createElement('meta'); meta.name = 'viewport'; document.head.append(meta); }
        if (meta.content !== wide) meta.content = wide;
      };
      new MutationObserver(fix).observe(document, { childList: true, subtree: true });
      document.addEventListener('DOMContentLoaded', fix);
    })();
    """, injectionTime: .atDocumentStart, forMainFrameOnly: true, in: world)

    /// Does not keep the page alive, as the web view would.
    private final class Ear: NSObject, WKScriptMessageHandler {
        weak var page: WebPage?
        init(_ page: WebPage) { self.page = page }
        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
            if message.name == "painted" { page?.painted() }
            else if message.frameInfo.isMainFrame, PageAddress.isLoopback(message.frameInfo.securityOrigin.host),
                    let event = message.body as? [String], event.count == 2, let port = UInt16(event[1]) {
                page?.socket(event[0], on: port)
            }
        }
    }

    fileprivate func painted() {
        mix()
        guard !hasPainted else { return }
        hasPainted = true
        pages.painted(self)
    }

    private func mix() {
        guard web.url != nil, web.url?.scheme != "about" else { return }
        let next = Paint(theme: web.themeColor, ground: web.underPageBackgroundColor.resolvedColor(with: web.traitCollection))
        if next != paint { paint = next }
    }

    @objc private func pulled(_ recognizer: UIPanGestureRecognizer) { pages.pulled?(recognizer) }

    /// The page stands at its beginning, so pulling it down moves all of it.
    var isAtTop: Bool { web.scrollView.contentOffset.y <= -web.scrollView.adjustedContentInset.top + 0.5 }

    func holdTop() {
        let top = -web.scrollView.adjustedContentInset.top
        if web.scrollView.contentOffset.y != top { web.scrollView.contentOffset.y = top }
    }
}

// MARK: - Navigation

extension WebPage: WKNavigationDelegate {
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, preferences: WKWebpagePreferences,
                 decisionHandler: @escaping @MainActor (WKNavigationActionPolicy, WKWebpagePreferences) -> Void) {
        preferences.preferredContentMode = isWide ? .desktop : .mobile
        guard let url = action.request.url else { decisionHandler(.cancel, preferences); return }
        let isMain = action.targetFrame?.isMainFrame ?? true
        if isMain {
            let fromMac = action.sourceFrame.isMainFrame && Self.isOfTheMac(action) && Self.localDownload(url)
            let isRedirect = action.navigationType == .other && !downloadLinks.isEmpty && Self.localDownload(url)
            let isUserAction = action.navigationType == .linkActivated || action.navigationType == .formSubmitted
            let allowsAttribute: Bool
            if #available(iOS 18.2, *) { allowsAttribute = action.shouldPerformDownload } else { allowsAttribute = false }
            if fromMac && (isUserAction || allowsAttribute) {
                downloadLinks = [url]
            } else if isRedirect {
                downloadLinks.insert(url)
            } else {
                downloadLinks = []
            }
        }
        if action.shouldPerformDownload {
            if isMain, downloadLinks.contains(url), downloading == nil, pages.shows(self) {
                decisionHandler(.download, preferences)
            } else {
                decisionHandler(.cancel, preferences)
                if isMain { say(downloading != nil ? "正在下载另一个文件，请稍候。" : "这个文件请在 Mac 上下载。") }
            }
            return
        }
        let address = PageAddress(url, hosts: pages.store.webHosts)
        switch address {
        case .local(let own):
            if let port = url.port.flatMap(UInt16.init(exactly:)), let mount = files[port] {
                // A report serves scripts and styles whole. A tapped text link
                // needs its own bounded preview, just like a link in the chat.
                if isMain, action.navigationType == .linkActivated, action.request.httpMethod == "GET",
                   Self.isOfTheMac(action), action.sourceFrame.securityOrigin.port == Int(port),
                   MacFile.text.contains(url.pathExtension.lowercased()) {
                    decisionHandler(.cancel, preferences)
                    // Walk from the written file back to the root of its mounted URLs.
                    let up = String(repeating: "../", count: mount.start.split(separator: "/").dropLast().count)
                    let path = url.path(percentEncoded: true).dropFirst()
                    guard !url.path(percentEncoded: false).split(separator: "/").contains(where: { $0.hasPrefix(".") }),
                          let target = MacFile(link: up + path + Self.tail(of: url))?.resolved(beside: mount.file.path) else {
                        return fail(.file(.kind, name: url.lastPathComponent))
                    }
                    open(.file(target))
                    return
                }
                if isMain { pages.visitingFile(url, on: self) }
                decisionHandler(.allow, preferences)
                return
            }
            guard let port = address?.port else {
                decisionHandler(isMain ? .cancel : .allow, preferences)
                if isMain { goal = own; fail(.closedPort) }
                return
            }
            // Another name of the Mac: the same page under the name that works here.
            guard own == url else {
                var request = action.request
                decisionHandler(.cancel, preferences)
                guard isMain else { return }
                // WebKit can withhold a form body. Never submit an empty replacement.
                guard request.httpMethod == "GET" || request.httpMethod == "HEAD" || request.httpBody != nil else {
                    say("这个表单没有发出去，请改用 localhost 的地址打开这一页")
                    return
                }
                request.url = own
                webView.load(request)
                return
            }
            if isMain {
                goal = url
                usedLease = pages.store.webLease
            }
            Task {
                let isOpen = await pages.reach(port, for: isMain ? self : nil)
                decisionHandler(isOpen ? .allow : .cancel, preferences)
            }
        case .file(let file):
            decisionHandler(.cancel, preferences)
            if isMain, Self.isOfTheMac(action) { open(.file(file)) }
        case .web:
            // A tap would otherwise leave for the app of that website.
            if isMain, action.navigationType == .linkActivated, action.request.httpMethod == "GET", url.host != webView.url?.host {
                decisionHandler(.cancel, preferences)
                goal = url
                webView.load(URLRequest(url: url, timeoutInterval: 30))
            } else { decisionHandler(.allow, preferences) }
        case nil:
            // Frames and pages without an address of their own.
            if ["about", "blob", "data"].contains(url.scheme?.lowercased() ?? "") { decisionHandler(.allow, preferences); return }
            decisionHandler(.cancel, preferences)
            // Mail, telephone and other apps, but only after a tap.
            if action.navigationType == .linkActivated { UIApplication.shared.open(url) }
        }
    }

    /// Files of the Mac open from pages of the Mac, never because a page from the internet says so.
    private static func isOfTheMac(_ action: WKNavigationAction) -> Bool { PageAddress.isLoopback(action.sourceFrame.securityOrigin.host) }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping @MainActor (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let http = response.response as? HTTPURLResponse,
           let url = http.url, mount(url) != nil, http.statusCode >= 400 {
            decisionHandler(.cancel)
            goal = url
            fail(.file(http.statusCode == 404 ? .missing : http.statusCode == 403 ? .access : .failed, name: url.lastPathComponent))
            return
        }
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")?
            .trimmingCharacters(in: .whitespaces).lowercased() ?? ""
        guard response.canShowMIMEType, !(response.isForMainFrame && disposition.hasPrefix("attachment")) else {
            if response.isForMainFrame, let responseURL = response.response.url, downloadLinks.contains(responseURL),
               downloading == nil, pages.shows(self) {
                decisionHandler(.download)
                return
            }
            decisionHandler(.cancel)
            guard response.isForMainFrame else { return }
            isLoading = false
            if hasPainted {
                goal = nil
                say("这个文件不能在手机上显示。")
            } else { fail(.unsupported(response.response.url)) }
            return
        }
        if response.isForMainFrame {
            nextPart = previewPart(response.response)
            nextFileVersion = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "X-Herdr-File-Version")
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didReceive challenge: URLAuthenticationChallenge,
                 completionHandler: @escaping @MainActor (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let space = challenge.protectionSpace
        switch space.authenticationMethod {
        case NSURLAuthenticationMethodServerTrust:
            // The bytes come through the private network from the Mac itself.
            if PageAddress.isLoopback(space.host), let trust = space.serverTrust { completionHandler(.useCredential, URLCredential(trust: trust)) }
            else { completionHandler(.performDefaultHandling, nil) }
        case NSURLAuthenticationMethodHTTPBasic, NSURLAuthenticationMethodHTTPDigest:
            guard challenge.previousFailureCount < 3 else { completionHandler(.performDefaultHandling, nil); return }
            askForLogin(space.host) { name, word in
                if let name { completionHandler(.useCredential, URLCredential(user: name, password: word, persistence: .forSession)) }
                else { completionHandler(.cancelAuthenticationChallenge, nil) }
            }
        default: completionHandler(.performDefaultHandling, nil)
        }
    }

    /// A prepared view may still be on its way to its own empty page. That is no news of
    /// this one: it took away what had just gone wrong, and left a white page.
    private func isEmpty(_ webView: WKWebView) -> Bool { webView.url.map { $0.scheme == "about" } ?? true }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        guard requestedFile == nil, !isEmpty(webView) else { return }
        reading?.cancel()
        news = pages.news(of: self)
        isLoading = true
        problem = nil
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        guard !isEmpty(webView) else { return }
        document = webView.url
        followDocument()
        downloadLinks = []
        sockets.removeAll()
        lostSockets.removeAll()
        missingPort = nil
        waitingForServer = false
        mayHaveChanged = false
        serverPort = webView.url.flatMap { PageAddress($0)?.port }.flatMap { port in
            pages.store.webPorts.contains(Int(LocalTunnel.remote(port))) ? port : nil
        }
        goal = nil
        notice = nil
        part = nextPart
        nextPart = nil
        fileVersion = nextFileVersion
        nextFileVersion = nil
        markdownDocument = nil
        source = false
        mix()
        guard !hasPainted else { return }
        // Documents without scripts never tell when they are painted.
        Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(900))
            self?.painted()
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard requestedFile == nil, !isEmpty(webView) else { return }
        if let changedFileReload, navigation === changedFileReload {
            self.changedFileReload = nil
            say("文件刚刚变了，已换成最新的，请再分享一次")
        }
        if !readText() {
            isLoading = false
            painted()
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed(error as NSError) }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(error as NSError, afterCommit: true)
    }

    private func failed(_ error: NSError, afterCommit: Bool = false) {
        // Cancelled by the next page, or by a decision above that has its own words.
        guard requestedFile == nil, error.code != NSURLErrorCancelled, !(error.domain == "WebKitErrorDomain" && [102, 204].contains(error.code)) else {
            return
        }
        if afterCommit { document = nil }
        downloadLinks = []
        let url = error.userInfo[NSURLErrorFailingURLErrorKey] as? URL ?? goal ?? self.url
        goal = url
        guard let url, PageAddress.isLoopback(url.host ?? ""), let port = url.port.flatMap(UInt16.init(exactly:)) else { return fail(.failure(error, at: url)) }
        if pages.store.webLease == nil { return fail(.offline) }
        switch pages.tunnel.outcome(port) {
        case .refused?:
            guard let mount = files[port] else { return fail(.silent(port)) }
            // The Mac keeps the last sixteen files. This one has to be named again.
            let isFirst = named.map { Date().timeIntervalSince($0) > 5 } ?? true
            named = Date()
            let problem = PageProblem.file(.failed, name: url.lastPathComponent)
            if isFirst, url.path(percentEncoded: true) == mount.start { refreshIfSafe(after: problem) }
            else { fail(problem) }
        case .unreachable?:
            isLoading = true
            work = Task { [weak self] in
                guard let self else { return }
                let isBack = await self.pages.waitForLease(after: self.usedLease)
                guard !Task.isCancelled else { return }
                if isBack { self.refreshIfSafe(after: .unreachable) }
                else { self.fail(self.pages.store.webLease == nil ? .offline : .unreachable) }
            }
        case .open?, nil: fail(.failure(error, at: url))
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        document = nil
        isCrashed = true
        // In the background the system takes the memory of pages. That is nobody's fault.
        guard pages.shows(self) else { return }
        let now = Date()
        defer { lastCrash = now }
        if let lastCrash, now.timeIntervalSince(lastCrash) < 20 { fail(.crashed) } else { again() }
    }
}

// MARK: - Downloads started by a tap on a local page

extension WebPage: WKDownloadDelegate {
    private static func localDownload(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "data": return true
        case "blob":
            guard let inner = URL(string: String(url.absoluteString.dropFirst(5))),
                  ["http", "https"].contains(inner.scheme?.lowercased() ?? "") else { return false }
            return PageAddress.isLoopback(inner.host ?? "") && PageAddress(inner)?.port != nil
        default:
            return PageAddress.isLoopback(url.host ?? "") && PageAddress(url)?.port != nil
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { receive(download) }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { receive(download) }

    private func receive(_ download: WKDownload) {
        let allowed = downloadLinks
        downloadLinks = []
        guard !isOver, pages.shows(self), downloading == nil,
              let requestURL = download.originalRequest?.url, allowed.contains(requestURL) else {
            if !web.isLoading { isLoading = false }
            download.cancel(nil)
            return
        }
        if #available(iOS 18.2, *), !download.isUserInitiated {
            if !web.isLoading { isLoading = false }
            download.cancel(nil)
            return
        }
        isLoading = false
        goal = nil
        downloading = download
        download.delegate = self
    }

    func download(_ download: WKDownload, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                  decisionHandler: @escaping @MainActor (WKDownload.RedirectPolicy) -> Void) {
        decisionHandler(request.url.map(Self.localDownload) == true ? .allow : .cancel)
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping @MainActor (URL?) -> Void) {
        guard !isOver, download === downloading else { completionHandler(nil); return }
        do {
            let length = try PageCopy.length(response, allowEncoded: true)
            let copy = try PageCopy(name: suggestedFilename)
            incoming = (copy, length)
            completionHandler(copy.url)
        } catch {
            completionHandler(nil)
            downloadFailed(download)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard !isOver, download === downloading, let incoming else { return }
        do {
            try incoming.copy.check(length: incoming.length)
            downloaded = incoming.copy
            self.incoming = nil
            downloading = nil
            UIAccessibility.post(notification: .announcement, argument: "已下载 \(incoming.copy.url.lastPathComponent)")
        } catch { downloadFailed(download) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) { downloadFailed(download) }

    private func downloadFailed(_ download: WKDownload) {
        guard download === downloading else { return }
        downloading = nil
        incoming = nil
        if !isOver { say("文件没有下载完整，请再试一次。") }
    }
}

// MARK: - Questions of a page

extension WebPage: WKUIDelegate {
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        // A new window opens in place.
        guard let url = action.request.url, let address = PageAddress(url, hosts: pages.store.webHosts) else { return nil }
        if case .file = address, !Self.isOfTheMac(action) { return nil }
        if action.request.httpMethod == "GET" || action.request.httpMethod == nil { open(address) } else { webView.load(action.request) }
        return nil
    }

    /// The menu of the system would open the address of the Mac in Safari, where
    /// nothing leads to it.
    func webView(_ webView: WKWebView, contextMenuConfigurationForElement element: WKContextMenuElementInfo,
                 completionHandler: @escaping @MainActor (UIContextMenuConfiguration?) -> Void) {
        guard let url = element.linkURL, let address = PageAddress(url, hosts: pages.store.webHosts) else { completionHandler(nil); return }
        completionHandler(UIContextMenuConfiguration(identifier: nil, previewProvider: nil) { [weak self] _ in
            var actions = [UIAction(title: "打开", image: UIImage(systemName: "arrow.right")) { _ in self?.open(address) },
                           UIAction(title: "拷贝网址", image: UIImage(systemName: "doc.on.doc")) { _ in
                               UIPasteboard.general.url = url
                               Haptic.tick.play()
                           }]
            if case .web = address { actions.append(UIAction(title: "用 Safari 打开", image: UIImage(systemName: "safari")) { _ in UIApplication.shared.open(url) }) }
            return UIMenu(title: PageAddress.label(url), children: actions)
        })
    }

    private func ask(_ alert: UIAlertController) -> Bool {
        guard pages.shows(self), var top = web.window?.rootViewController else { return false }
        while let next = top.presentedViewController { top = next }
        top.present(alert, animated: true)
        return true
    }

    private func alert(_ text: String) -> UIAlertController {
        UIAlertController(title: place, message: String(text.prefix(800)), preferredStyle: .alert)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor () -> Void) {
        let alert = alert(message)
        alert.addAction(UIAlertAction(title: "好", style: .default) { _ in completionHandler() })
        if !ask(alert) { completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor (Bool) -> Void) {
        let alert = alert(message)
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "好", style: .default) { _ in completionHandler(true) })
        if !ask(alert) { completionHandler(false) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping @MainActor (String?) -> Void) {
        let alert = alert(prompt)
        alert.addTextField { $0.text = defaultText }
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in completionHandler(nil) })
        alert.addAction(UIAlertAction(title: "好", style: .default) { [weak alert] _ in completionHandler(alert?.textFields?.first?.text ?? "") })
        if !ask(alert) { completionHandler(nil) }
    }

    private func askForLogin(_ host: String, then answer: @escaping (String?, String) -> Void) {
        let alert = UIAlertController(title: host, message: "这个网页要登录。", preferredStyle: .alert)
        alert.addTextField { $0.placeholder = "用户名"; $0.textContentType = .username; $0.autocapitalizationType = .none }
        alert.addTextField { $0.placeholder = "密码"; $0.isSecureTextEntry = true; $0.textContentType = .password }
        alert.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in answer(nil, "") })
        alert.addAction(UIAlertAction(title: "登录", style: .default) { [weak alert] _ in
            answer(alert?.textFields?.first?.text ?? "", alert?.textFields?.last?.text ?? "")
        })
        if !ask(alert) { answer(nil, "") }
    }
}

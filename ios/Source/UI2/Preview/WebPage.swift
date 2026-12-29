import SwiftUI
import WebKit

/// What a tap on a link leads to. Equal links lead to the same page, which may
/// still be in memory.
struct PageLink: Hashable {
    var address: PageAddress
    /// A path is read from the folder of this session.
    var session: SessionID?

    init?(_ url: URL, session: SessionID?, hosts: [String]) {
        guard let address = PageAddress(url, hosts: hosts) else { return nil }
        self.init(address, session: session)
    }

    init(_ address: PageAddress, session: SessionID?) {
        self.address = address
        if case .file = address { self.session = session }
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
    /// A short sentence about something that did not open, while the page stays.
    private(set) var note: String?
    private(set) var isWide = false
    /// The address is being changed in the bar.
    var isEditing = false

    @ObservationIgnored let web: WKWebView
    @ObservationIgnored private unowned let pages: WebPages
    @ObservationIgnored private var watches: [NSKeyValueObservation] = []
    @ObservationIgnored private var work: Task<Void, Never>?
    @ObservationIgnored private var noteEnd: Task<Void, Never>?
    @ObservationIgnored private var sockets = 0
    @ObservationIgnored private var lostSockets = false
    @ObservationIgnored private var missingPort: UInt16?
    @ObservationIgnored private var extraPort: UInt16?
    @ObservationIgnored private var clippedText = false
    /// Where the page is going, or was going when something went wrong.
    private var goal: URL?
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

    /// After a link that led nowhere the page with that link is still there.
    private var isBelowProblem: Bool { problem != nil && hasPainted && (requestedFile != nil || goal != nil && goal != url) }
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
        let path = url.path(percentEncoded: true)
        guard path != mount.start else { return mount.file.path }
        // The part of the written path that the Mac serves is known by its end.
        let written = mount.file.path, start = mount.start.removingPercentEncoding ?? mount.start, now = url.path(percentEncoded: false)
        if written.hasSuffix(start) { return written.dropLast(start.count) + now }
        return written.hasPrefix("/") || written.hasPrefix("~") ? (written as NSString).deletingLastPathComponent + "/" + url.lastPathComponent : String(now.dropFirst())
    }

    var isFile: Bool {
        if requestedFile != nil { return true }
        if let url = goal ?? url { return mount(url) != nil }
        if case .file = link.address { return true }
        return false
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

    /// Goes there in this page. Everything that has to wait does so in `work`.
    func open(_ address: PageAddress) {
        work?.cancel()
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
        let answer = await pages.store.webFile(file.path, in: session)
        guard !Task.isCancelled else { return }
        switch answer {
        case .failure(let problem): fail(.file(problem, name: file.name))
        case .success(let page):
            guard let port = await pages.door(for: file, session, token: page.token), !Task.isCancelled,
                  let url = URL(string: "http://localhost:\(port)" + page.path + Self.encoded(file.tail)) else {
                if !Task.isCancelled { fail(.file(.failed, name: file.name)) }
                return
            }
            files[port] = Mount(file: file, session: session, start: page.path, name: page.name.isEmpty ? file.name : page.name,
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
        work?.cancel()
        requestedFile = nil
        web.stopLoading()
        isLoading = false
        // What is on the screen is still the page before.
        if hasPainted { goal = nil }
    }

    func goBack() {
        let staysHere = isBelowProblem
        work?.cancel()
        requestedFile = nil
        goal = nil
        problem = nil
        if !staysHere { web.goBack() }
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
        note = sentence
        UIAccessibility.post(notification: .announcement, argument: sentence)
        noteEnd?.cancel()
        noteEnd = Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            if !Task.isCancelled { self?.note = nil }
        }
    }

    // MARK: Following the Mac

    /// A new lease: what has failed is tried again.
    func leaseArrived() {
        nameFiles()
        switch problem?.kind {
        case .offline?, .old?, .unreachable?: again()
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
                let answer = await self.pages.store.webFile(mount.file.path, in: mount.session)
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
        if case .silent(let port)? = problem?.kind, ports.contains(port) { again() }
    }

    func connectionsEnded() {
        if sockets > 0 { lostSockets = true }
    }

    private func socket(_ event: String) {
        switch event {
        case "open": sockets += 1
        case "close": sockets = max(0, sockets - 1)
        default:
            guard let port = UInt16(event), port >= 1024, files[port] == nil, pages.shows(self),
                  missingPort != port, !pages.store.webPorts.contains(Int(LocalTunnel.remote(port))) else { return }
            missingPort = port
            say("没连上 Mac 的 \(port) 端口，刷新再试。")
        }
    }

    /// The page comes back to the screen.
    func returned() {
        if isCrashed || problem != nil { again() }
        else if lostSockets {
            lostSockets = false
            say("网页的连接已断开，刷新可重新连接。")
        }
    }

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
      const tell = event => { try { webkit.messageHandlers.localSocket.postMessage(event) } catch (_) {} };
      window.WebSocket = new Proxy(WebSocket, {
        construct(target, args, type) {
          const socket = Reflect.construct(target, args, type), url = new URL(socket.url);
          if (local(url.hostname)) {
            socket.addEventListener('open', () => {
              tell('open');
              socket.addEventListener('close', () => tell('close'), {once: true});
            }, {once: true});
            socket.addEventListener('error', () => tell(url.port), {once: true});
          }
          return socket;
        }
      });
    })();
    """, injectionTime: .atDocumentStart, forMainFrameOnly: true, in: .page)

    /// Tells when the first words or pictures of a page are on the screen.
    static let paintScript = WKUserScript(source: """
    (() => {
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
                    let event = message.body as? String { page?.socket(event) }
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
        if action.shouldPerformDownload {
            decisionHandler(.cancel, preferences)
            if !webView.isLoading { isLoading = false }
            say("手机上不能下载文件，请在 Mac 上下载。")
            return
        }
        let isMain = action.targetFrame?.isMainFrame ?? true
        let address = PageAddress(url, hosts: pages.store.webHosts)
        switch address {
        case .local(let own):
            if let port = url.port.flatMap(UInt16.init(exactly:)), files[port] != nil { decisionHandler(.allow, preferences); return }
            guard let port = address?.port else {
                decisionHandler(isMain ? .cancel : .allow, preferences)
                if isMain { goal = own; fail(.closedPort) }
                return
            }
            // Another name of the Mac: the same page under the name that works here.
            guard own == url else {
                decisionHandler(.cancel, preferences)
                if isMain { open(.local(own)) }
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
        if response.isForMainFrame {
            clippedText = response.response.url.flatMap(mount) != nil &&
                (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "X-Herdr-Truncated") == "1"
        }
        if response.isForMainFrame, let http = response.response as? HTTPURLResponse,
           let url = http.url, mount(url) != nil, http.statusCode >= 400 {
            decisionHandler(.cancel)
            goal = url
            fail(.file(http.statusCode == 404 ? .missing : http.statusCode == 403 ? .access : .failed, name: url.lastPathComponent))
            return
        }
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")?.lowercased() ?? ""
        guard response.canShowMIMEType, !(response.isForMainFrame && disposition.hasPrefix("attachment")) else {
            decisionHandler(.cancel)
            guard response.isForMainFrame else { return }
            isLoading = false
            if hasPainted {
                goal = nil
                say("这个文件不能在手机上显示。")
            } else { fail(.unsupported(response.response.url)) }
            return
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
        news = pages.news(of: self)
        isLoading = true
        problem = nil
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        guard !isEmpty(webView) else { return }
        sockets = 0
        lostSockets = false
        missingPort = nil
        goal = nil
        note = nil
        if clippedText { say("只显示前 1 MB，完整内容请在 Mac 上查看。") }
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
        isLoading = false
        painted()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { failed(error as NSError) }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(error as NSError)
    }

    private func failed(_ error: NSError) {
        // Cancelled by the next page, or by a decision above that has its own words.
        guard requestedFile == nil, error.code != NSURLErrorCancelled, !(error.domain == "WebKitErrorDomain" && [102, 204].contains(error.code)) else {
            return
        }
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
            if isFirst, url.path(percentEncoded: true) == mount.start { open(.file(mount.file)) }
            else { fail(.file(.failed, name: url.lastPathComponent)) }
        case .unreachable?:
            isLoading = true
            work = Task { [weak self] in
                guard let self else { return }
                let isBack = await self.pages.waitForLease(after: self.usedLease)
                guard !Task.isCancelled else { return }
                if isBack { self.again() } else { self.fail(self.pages.store.webLease == nil ? .offline : .unreachable) }
            }
        case .open?, nil: fail(.failure(error, at: url))
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        isCrashed = true
        // In the background the system takes the memory of pages. That is nobody's fault.
        guard pages.shows(self) else { return }
        let now = Date()
        defer { lastCrash = now }
        if let lastCrash, now.timeIntervalSince(lastCrash) < 20 { fail(.crashed) } else { again() }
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

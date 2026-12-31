import AppKit
import CFNetwork
import Foundation
import Security
import ServiceManagement
import SystemConfiguration

struct HerdrServer {
    static let program = "/opt/homebrew/bin/herdr"
    let home: String
    private var socketPath: String { home + "/.config/herdr/herdr.sock" }

    static func title(_ result: String) -> String {
        switch result {
        case "started": return "Herdr 已由 Herdr Link 启动"
        case "already there": return "Herdr 原本就在运行"
        default: return "未能启动 Herdr，请检查安装"
        }
    }

    // Only a missing path or a refused connection to our own socket means offline.
    private enum State { case offline, listening(pid_t), unknown }
    private func probe() -> State {
        var address = sockaddr_un()
        let bytes = socketPath.utf8
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return .unknown }
        var info = stat()
        guard lstat(socketPath, &info) == 0 else { return errno == ENOENT ? .offline : .unknown }
        guard info.st_mode & S_IFMT == S_IFSOCK, info.st_uid == getuid() else { return .unknown }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return .unknown }
        defer { close(fd) }
        guard fcntl(fd, F_SETFL, O_NONBLOCK) == 0 else { return .unknown }
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        let result = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        if result != 0 { return errno == ECONNREFUSED || errno == ENOENT ? .offline : .unknown }
        var peer: pid_t = 0
        var size = socklen_t(MemoryLayout.size(ofValue: peer))
        _ = getsockopt(fd, SOL_LOCAL, LOCAL_PEERPID, &peer, &size)
        return .listening(peer)
    }

    private func environment() -> [String: String] {
        let allowed = ["USER", "LOGNAME", "TMPDIR", "SHELL", "LANG", "SSH_AUTH_SOCK",
                       "COMMAND_MODE", "__CF_USER_TEXT_ENCODING"]
        var env = ProcessInfo.processInfo.environment.filter { allowed.contains($0.key) }
        env["HOME"] = home
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        if env["SHELL"] == nil, let login = getpwuid(getuid())?.pointee.pw_shell {
            env["SHELL"] = String(cString: login)
        }
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.mitchellh.ghostty"),
           let bundle = Bundle(url: url), let resources = bundle.resourcePath, let exe = bundle.executableURL {
            env["TERM"] = "xterm-ghostty"
            env["TERM_PROGRAM"] = "ghostty"
            env["TERM_PROGRAM_VERSION"] = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String
            env["TERMINFO"] = resources + "/terminfo"
            env["GHOSTTY_RESOURCES_DIR"] = resources + "/ghostty"
            env["GHOSTTY_BIN_DIR"] = exe.deletingLastPathComponent().path
            env["GHOSTTY_SHELL_FEATURES"] = "cursor:steady,path,ssh-env,ssh-terminfo,title"
            env["XDG_DATA_DIRS"] = "/usr/local/share:/usr/share:" + resources + "/ghostty/.."
            env["MANPATH"] = ":" + resources + "/ghostty/../man"
        }
        // These two hints are consumed by Herdr itself, as on a fresh client launch.
        env["HERDR_STARTUP_CWD"] = home
        env["HERDR_MACOS_SERVER_CONTEXT"] = "user"
        return env
    }

    func start() -> String {
        for attempt in 0...1 {
            if attempt == 1 { Thread.sleep(forTimeInterval: 1) }
            switch probe() {
            case .listening: return "already there"
            case .unknown: return "not possible (socket)"
            case .offline: break
            }
            guard FileManager.default.isExecutableFile(atPath: Self.program) else { return "not possible (missing)" }
        }
        let env = environment()
        guard let shell = env["SHELL"], shell.hasPrefix("/") else { return "not possible (shell)" }
        var pair: [Int32] = [-1, -1]
        guard socketpair(AF_UNIX, SOCK_STREAM, 0, &pair) == 0 else { return "not possible (pipe)" }
        defer { close(pair[0]) }
        let pid = spawn(shell, env, pair[1])
        close(pair[1])
        guard pid > 0 else { return "not possible (spawn)" }
        defer {
            let exit = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: .global())
            exit.setEventHandler { _ = waitpid(pid, nil, 0); exit.cancel() }
            exit.resume()
        }
        // The shell cannot exec Herdr until we reply. Never time out a slow session restore.
        var ready = pollfd(fd: pair[0], events: Int16(POLLIN), revents: 0)
        var byte: UInt8 = 0
        let result = poll(&ready, 1, 10000)
        guard result > 0, read(pair[0], &byte, 1) == 1, byte == UInt8(ascii: ".") else {
            kill(-pid, SIGKILL)
            return result == 0 ? "not possible (shell-timeout)" : "not possible (shell)"
        }
        // Login files can take seconds. Closing without a reply cancels the exec.
        switch probe() {
        case .listening: return "already there"
        case .unknown: return "not possible (socket)"
        case .offline: break
        }
        byte = UInt8(ascii: "\n")
        guard write(pair[0], &byte, 1) == 1 else { return "not possible (shell)" }
        // Herdr owns stale socket cleanup and arbitrates concurrent starts at bind.
        for _ in 0..<100 {
            Thread.sleep(forTimeInterval: 0.05)
            if case .listening(let peer) = probe() { return peer == pid ? "started" : "already there" }
        }
        return "not possible (no-listener)"
    }

    private func spawn(_ shell: String, _ env: [String: String], _ handshake: Int32) -> pid_t {
        var attr: posix_spawnattr_t?
        var files: posix_spawn_file_actions_t?
        guard posix_spawnattr_init(&attr) == 0 else { return -1 }
        defer { posix_spawnattr_destroy(&attr) }
        guard posix_spawn_file_actions_init(&files) == 0 else { return -1 }
        defer { posix_spawn_file_actions_destroy(&files) }
        let flags = POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK
        var mask = sigset_t()
        var signals = sigset_t()
        sigaddset(&signals, SIGPIPE)
        guard posix_spawnattr_setflags(&attr, Int16(flags)) == 0,
              posix_spawnattr_setsigmask(&attr, &mask) == 0,
              posix_spawnattr_setsigdefault(&attr, &signals) == 0,
              posix_spawn_file_actions_adddup2(&files, handshake, 3) == 0,
              posix_spawn_file_actions_addopen(&files, 0, "/dev/null", O_RDWR, 0) == 0,
              posix_spawn_file_actions_adddup2(&files, 0, 1) == 0,
              posix_spawn_file_actions_adddup2(&files, 0, 2) == 0 else { return -1 }
        if #available(macOS 26, *) {
            guard posix_spawn_file_actions_addchdir(&files, home) == 0 else { return -1 }
        } else {
            guard posix_spawn_file_actions_addchdir_np(&files, home) == 0 else { return -1 }
        }
        // This libSystem SPI gives the exec'd server its own responsibility chain.
        typealias Disclaim = @convention(c) (UnsafeMutablePointer<posix_spawnattr_t?>, Int32) -> Int32
        if let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "responsibility_spawnattrs_setdisclaim") {
            _ = unsafeBitCast(symbol, to: Disclaim.self)(&attr, 1)
        }
        let command = """
        if [ -n "${GHOSTTY_BIN_DIR:-}" ]; then export PATH="$PATH:$GHOSTTY_BIN_DIR"; fi
        printf . >&3 && read -r ready <&3 && exec '\(Self.program)' server 3>&-
        """
        let args = [shell, "-l", "-i", "-c", command]
        let argv = args.map { strdup($0) } + [nil]
        let envp = env.map { strdup("\($0.key)=\($0.value)") } + [nil]
        defer { (argv + envp).forEach { free($0) } }
        var pid: pid_t = 0
        return posix_spawn(&pid, shell, &files, &attr, argv, envp) == 0 ? pid : -1
    }
}

// Only decode fields the menu needs. Phone names and addresses stay in Herdr.
struct PeerStatus: Decodable {
    struct Phone: Decodable { let id: String }
    var phones: [Phone]?
    var second: Phone?
    var address: String?
    var state = "Starting"
    var url = ""
    var chosen = ""
    var enabled = false
    var attached = false
    var webKind = ""
    var phoneOnline = false
    var cols = 0
    var rows = 0
    var route = ""
    var rtt = 0
    var info = ""

    var canResume: Bool {
        !enabled && !chosen.isEmpty && state == "Running" && address?.isEmpty == false &&
            phones?.contains { $0.id == chosen || $0.id == second?.id } == true
    }

    var needsLogin: Bool {
        state == "NeedsLogin" || (state != "Running" && state != "NeedsMachineAuth" && auth != nil)
    }

    var auth: URL? {
        guard url.hasPrefix("https://login.tailscale.com/"),
              let u = URL(string: url), u.scheme == "https", u.host == "login.tailscale.com",
              u.user == nil, u.password == nil, u.port == nil else { return nil }
        return u
    }

    var title: String {
        if attached {
            let path = route == "direct" ? "直连" : (route == "relay" ? "中继" : "已连接")
            let client = webKind == "ios" ? "App" : (webKind == "safari" ? "Safari" : "Termius")
            return client + " " + path + (rtt > 0 ? " · \(rtt) ms" : "")
        }
        if enabled { return phoneOnline ? "等待手机接入" : "等待 iPhone 上线" }
        if state == "NeedsMachineAuth" { return "等待网络管理员批准" }
        if needsLogin { return "请登录 Tailscale" }
        if state == "Running" && address?.isEmpty == false {
            if chosen.isEmpty { return "待授权" }
            return canResume ? "已暂停" : "找不到原来的手机，请在 Herdr 的「手机」页检查连接"
        }
        return "连接私网中"
    }
}

// A login item has no custom arguments. Its open-application event can carry 'lgit'.
func prepareLaunch(_ args: [String], event: NSAppleEventDescriptor?, closed: String, quit: String) throws {
    let source = event?.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue
    guard !args.contains("--automatic"), source != keyAELaunchedAsLogInItem,
          source != keyAELaunchedAsServiceItem,
          event?.paramDescriptor(forKeyword: AEKeyword(keyAELaunchedAsLogInItem)) == nil else { return }
    func identity(_ path: String) throws -> String {
        var s = stat()
        guard lstat(path, &s) == 0 else {
            if errno == ENOENT { return "-" }
            throw CocoaError(.fileReadUnknown)
        }
        let changed = s.st_ctimespec.tv_sec * 1_000_000_000 + s.st_ctimespec.tv_nsec
        return "\(s.st_dev):\(s.st_ino):\(changed)"
    }
    // The home may only remove the persistent marker that it saw.
    var paths = [quit]
    if let index = args.firstIndex(of: "--requested") {
        let closeID = try identity(closed), quitID = try identity(quit)
        guard args.dropFirst(index + 1).first == closeID + "," + quitID else { return }
        if quitID == "-" { paths = [] }
        if closeID != "-" { paths.append(closed) }
    } else if !args.contains("--after-install") {
        // Somebody has opened the app. That is the other way to open the access again:
        // without it a click on the icon would do nothing at all.
        guard event?.eventID == kAEOpenApplication else { return }
        paths.append(closed)
    }
    for path in paths {
        if unlink(path) != 0 && errno != ENOENT { throw CocoaError(.fileWriteUnknown) }
    }
}

struct PhoneSignature: Decodable {
    let expiry: TimeInterval

    func reminder(at now: Date) -> String? {
        let left = expiry - now.timeIntervalSince1970
        guard left <= 172800 else { return nil }
        if left > 86400 { return "iPhone 签名还剩 1 天" }
        if left <= 0 { return "iPhone 签名已到期" }
        if left < 3600 { return "iPhone 签名将在一小时内到期" }
        return "iPhone 签名还剩 \(Int(left / 3600)) 小时"
    }
}

final class Controller: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let marker = NSHomeDirectory() + "/.config/herdr/iphone-net/closed"
    private let quitMarker = URL(fileURLWithPath: NSHomeDirectory() + "/.config/herdr/desk-state/phone-quit")
    private var signature: PhoneSignature? {
        let url = quitMarker.deletingLastPathComponent().appendingPathComponent("iphone-signature.json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(PhoneSignature.self, from: data)
    }
    private var bar: NSStatusItem!
    private var status = PeerStatus()
    private var serverTitle = "正在检查 Herdr…"
    private weak var serverItem: NSMenuItem?
    private var child: Process?
    private var input: Pipe?
    private var output: Pipe?
    private var buffer = Data()
    private var error = ""
    private var loginRequest: UUID?
    private var stopped = false
    private var closing = false
    private var restarts: [TimeInterval] = []
    private var retry: DispatchWorkItem?
    private var proxyStore: SCDynamicStore?

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        bar = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu()
        menu.delegate = self
        bar.menu = menu
        observeProxies()
        do {
            try prepareLaunch(CommandLine.arguments, event: NSAppleEventManager.shared().currentAppleEvent,
                              closed: marker, quit: quitMarker.path)
        } catch {
            self.error = "无法启动内置连接组件，请检查文件权限。"
            sync()
            return
        }
        start()
        guard !stopped else { return }
        let server = HerdrServer(home: NSHomeDirectory())
        DispatchQueue.global(qos: .utility).async {
            let result = server.start()
            NSLog("Herdr server %@", result)
            DispatchQueue.main.async {
                self.serverTitle = HerdrServer.title(result)
                self.serverItem?.title = self.serverTitle
            }
        }
    }

    private func observeProxies() {
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(proxyChanged(_:)),
                                                          name: NSWorkspace.didWakeNotification, object: nil)
        let key = SCDynamicStoreKeyCreateProxies(nil)
        guard let store = SCDynamicStoreCreate(nil, "Herdr Link" as CFString, { _, _, _ in
                  (NSApp.delegate as? Controller)?.proxyChanged(nil)
              }, nil),
              SCDynamicStoreSetNotificationKeys(store, [key] as CFArray, nil),
              SCDynamicStoreSetDispatchQueue(store, .main) else { return }
        proxyStore = store
    }

    @objc private func proxyChanged(_ notification: Notification?) {
        guard !stopped, !closing else { return }
        send("network.proxyChanged")
    }

    // A normal quit lasts for this login. A service close also survives a reboot.
    private var session: Data {
        var id: SecuritySessionId = 0
        var boot = [CChar](repeating: 0, count: 64)
        var size = boot.count
        guard SessionGetInfo(callerSecuritySession, &id, nil) == 0,
              sysctlbyname("kern.bootsessionuuid", &boot, &size, nil, 0) == 0 else { return Data() }
        return Data("\(id) \(String(cString: boot))".utf8)
    }

    private var ended: Bool {
        if FileManager.default.fileExists(atPath: marker) { return true }
        guard FileManager.default.fileExists(atPath: quitMarker.path) else { return false }
        guard let saved = try? Data(contentsOf: quitMarker), !saved.isEmpty else { return true }
        let current = session
        return current.isEmpty || current == saved
    }

    private var title: String {
        if closing { return "正在关闭接入…" }
        if !error.isEmpty { return error }
        if loginRequest != nil { return "正在获取登录地址…" }
        return status.title
    }

    private func sync() {
        bar.button?.image = NSImage(systemSymbolName: status.attached ? "iphone.radiowaves.left.and.right" : "link",
                                    accessibilityDescription: "Herdr Link")
        let size = status.attached && status.cols > 0 ? " · \(status.cols)×\(status.rows)" : ""
        bar.button?.toolTip = "Herdr Link · " + title + size
        bar.button?.title = status.attached ? " 1" : ""
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func item(_ title: String, _ action: Selector? = nil) -> NSMenuItem {
            let entry = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            entry.target = self
            return entry
        }
        _ = item(title)
        serverItem = item(serverTitle)
        if let signature, let text = signature.reminder(at: Date()) {
            item(text + " · 续签并安装", #selector(renew)).representedObject = signature.expiry
        }
        menu.addItem(.separator())
        _ = item("在 Herdr 里打开", #selector(openHome))
        _ = item("文件夹权限…", #selector(folderAccess))
        // Herdr belongs to nobody's window when this app is there before the terminal.
        item("登录时打开", #selector(toggleLogin)).state = SMAppService.mainApp.status == .enabled ? .on : .off
        if !closing {
            if child == nil {
                _ = item("重新连接", #selector(reconnect))
            } else if status.canResume || status.enabled && !status.chosen.isEmpty {
                // A menu held open across a state change cannot resume a different phone.
                let action = status.enabled ? #selector(pause) : #selector(resume)
                item(status.enabled ? "暂停接入" : "继续接入", action).representedObject = status.chosen
            }
            if status.needsLogin && loginRequest == nil {
                _ = item("登录 Tailscale…", #selector(login))
            }
        }
        menu.addItem(.separator())
        _ = item("退出", closing ? nil : #selector(closeService))
    }

    @objc private func renew(_ sender: NSMenuItem) {
        guard let signature, sender.representedObject as? TimeInterval == signature.expiry,
              signature.reminder(at: Date()) != nil else { return }
        let file = quitMarker.deletingLastPathComponent().appendingPathComponent("renew-iphone.command")
        let url = file.resolvingSymlinksInPath()
        guard url.lastPathComponent == "renew-iphone.command", FileManager.default.isExecutableFile(atPath: url.path),
              NSWorkspace.shared.open(url) else {
            error = "请在原工程运行 release/renew-iphone.command。"
            sync()
            return
        }
    }

    @objc private func folderAccess() {
        let workspace = NSWorkspace.shared
        let program = URL(fileURLWithPath: HerdrServer.program).resolvingSymlinksInPath()
        // This app opens the folder of a conversation before Herdr does, so macOS asks about both.
        var programs = [Bundle.main.bundleURL]
        if FileManager.default.isExecutableFile(atPath: program.path) { programs.append(program) }
        workspace.activateFileViewerSelecting(programs)
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles") {
            workspace.open(url)
        }
    }

    @objc private func toggleLogin() {
        let login = SMAppService.mainApp
        do {
            if login.status == .enabled { try login.unregister() } else { try login.register() }
        } catch { NSLog("Login item: %@", String(describing: (error as NSError).code)) }
        // Refused earlier, or managed: only the person can allow it, and only there.
        if login.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    }

    @objc private func openHome() {
        let workspace = NSWorkspace.shared
        if let app = workspace.urlForApplication(withBundleIdentifier: "com.mitchellh.ghostty") {
            let config = NSWorkspace.OpenConfiguration()
            config.activates = true
            workspace.openApplication(at: app, configuration: config)
        }
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/opt/homebrew/bin/python3")
        task.arguments = ["-I", NSHomeDirectory() + "/.config/herdr/desk/desk.py", "phone"]
        task.standardInput = FileHandle.nullDevice
        task.standardOutput = FileHandle.nullDevice
        task.standardError = FileHandle.nullDevice
        do { try task.run() } catch { self.error = "请先在 Ghostty 中打开 Herdr 首页。"; sync() }
    }

    @objc private func pause(_ sender: NSMenuItem) {
        if status.enabled && sender.representedObject as? String == status.chosen { send("pause") }
    }

    @objc private func resume(_ sender: NSMenuItem) {
        guard status.canResume,
              sender.representedObject as? String == status.chosen else { return }
        send("allow", status.chosen)
    }

    @objc private func login() {
        guard status.needsLogin else { return }
        if let url = status.auth { NSWorkspace.shared.open(url); return }
        let request = UUID()
        loginRequest = request
        send("login")
        sync()
        DispatchQueue.main.asyncAfter(deadline: .now() + 18) { [weak self] in
            guard let self, self.loginRequest == request else { return }
            self.loginRequest = nil
            self.error = "请检查网络或代理后重试。"
            self.sync()
        }
    }

    private func update(_ next: PeerStatus) {
        status = next
        error = ""
        if next.info.hasPrefix("无法保存关闭状态") {
            closing = false
            error = "未能关闭，请检查文件权限。"
        } else if next.info.contains("重启后授权可能恢复") {
            error = "未能保存更改，重启后授权可能恢复。"
        } else if next.info.hasPrefix("未能保存") {
            error = next.info
        }
        if next.state == "Running" || next.state == "NeedsMachineAuth" { loginRequest = nil }
        if loginRequest != nil, let url = next.auth {
            loginRequest = nil
            NSWorkspace.shared.open(url)
        }
        sync()
    }

    private func start() {
        guard child == nil, !stopped, !closing else { return }
        if ended {
            stopped = true
            NSApp.terminate(nil)
            return
        }
        retry?.cancel()
        retry = nil
        error = ""
        status = PeerStatus()
        buffer = Data()
        sync()
        guard let exe = Bundle.main.executableURL?.deletingLastPathComponent().appendingPathComponent("HerdrPeer") else {
            failed("无法启动内置连接组件，请检查文件权限。")
            return
        }
        let p = Process(), i = Pipe(), o = Pipe()
        p.executableURL = exe
        p.environment = ["LANG":"en_US.UTF-8","HOME":NSHomeDirectory(),"USER":NSUserName(),"LOGNAME":NSUserName(),"TMPDIR":NSTemporaryDirectory(),"PATH":"/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"]
        // Reuse an explicitly enabled macOS local proxy for the Tailscale child only.
        if let settings = CFNetworkCopySystemProxySettings()?.takeRetainedValue() as? [String:Any] {
            var env = p.environment ?? [:]
            for proto in ["HTTPS","HTTP"] {
                if let enabled = settings[proto+"Enable"] as? NSNumber, enabled.boolValue,
                   let server = settings[proto+"Proxy"] as? String, ["localhost","127.0.0.1","::1"].contains(server.lowercased()),
                   let port = settings[proto+"Port"] as? NSNumber, (1...65535).contains(port.intValue) {
                    let host = server == "::1" ? "[::1]" : server
                    env[proto+"_PROXY"] = "http://" + host + ":" + port.stringValue
                }
            }
            env["NO_PROXY"] = "localhost,127.0.0.1,::1"
            p.environment = env
        }
        p.standardOutput = o
        p.standardInput = i
        p.standardError = FileHandle.nullDevice
        o.fileHandleForReading.readabilityHandler = { [weak self, weak p] handle in
            let part = handle.availableData
            if part.isEmpty { handle.readabilityHandler = nil; return }
            DispatchQueue.main.async { [weak self, weak p] in
                guard let self, let p, self.child === p else { return }
                self.buffer.append(part)
                while let end = self.buffer.firstIndex(of: 10) {
                    if let msg = try? JSONDecoder().decode(PeerStatus.self, from: self.buffer[..<end]) {
                        self.update(msg)
                    }
                    self.buffer.removeSubrange(...end)
                }
            }
        }
        p.terminationHandler = { [weak self] process in
            DispatchQueue.main.async { [weak self] in
                guard let self, self.child === process, !self.stopped else { return }
                self.resetChild()
                if process.terminationReason == .exit && process.terminationStatus == 10 {
                    self.stopped = true
                    NSApp.terminate(nil)
                } else if self.closing {
                    self.closeService()
                } else {
                    self.failed(process.terminationStatus == 3 ? "另一个 Herdr Link 正在运行。" : "私网服务已停止。")
                }
            }
        }
        child = p
        input = i
        output = o
        do { try p.run() } catch {
            resetChild()
            failed("无法启动内置连接组件。")
        }
    }

    private func resetChild() {
        output?.fileHandleForReading.readabilityHandler = nil
        input = nil
        output = nil
        child = nil
        loginRequest = nil
        status = PeerStatus()
    }

    private func failed(_ message: String) {
        error = message
        sync()
        let now = ProcessInfo.processInfo.systemUptime
        restarts.removeAll { now - $0 >= 600 }
        let delay = restarts.count < 3 ? [1.0, 3, 10][restarts.count] : max(1, 600 - (now - restarts[0]))
        retry?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.stopped, !self.closing, self.child == nil else { return }
            self.restarts.append(ProcessInfo.processInfo.systemUptime)
            self.start()
        }
        retry = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    @objc private func reconnect() { start() }

    private func send(_ action: String, _ id: String = "") {
        var command = ["action":action, "id":id]
        if action == "allow" || action == "pause" {
            guard !status.chosen.isEmpty else { return }
            command["expected"] = status.chosen
        }
        guard child?.isRunning == true, let handle = input?.fileHandleForWriting,
              let data = try? JSONSerialization.data(withJSONObject: command) else { return }
        do { try handle.write(contentsOf: data + Data([10])) } catch {
            self.error = "本机组件连接已断开。"
            sync()
        }
    }

    @objc private func closeService() {
        closing = true
        loginRequest = nil
        retry?.cancel()
        sync()
        if child != nil {
            send("close") // Wait for the host to commit the marker and exit with 10.
            return
        }
        // The menu can still be used after the host has exhausted its retries.
        do {
            try Data().write(to: URL(fileURLWithPath: marker), options: .atomic)
            NSApp.terminate(nil)
        } catch {
            closing = false
            self.error = "未能关闭，请检查文件权限。"
            sync()
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if child == nil && retry == nil { start() }
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proxyStore { SCDynamicStoreSetDispatchQueue(proxyStore, nil) }
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        if !stopped {
            if closing {
                try? Data().write(to: URL(fileURLWithPath: marker), options: .atomic)
            } else {
                // The host can already be gone, leaving no pipe to tell the home.
                try? FileManager.default.createDirectory(at: quitMarker.deletingLastPathComponent(), withIntermediateDirectories: true)
                try? session.write(to: quitMarker, options: .atomic)
                send("quit")
            }
        }
        stopped = true
        retry?.cancel()
        try? input?.fileHandleForWriting.close()
    }
}

let app = NSApplication.shared
let controller = Controller()
app.delegate = controller
app.setActivationPolicy(.accessory)
app.run()

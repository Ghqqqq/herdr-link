import AppKit
import CFNetwork
import Foundation
import Security

// Only decode fields the menu needs. Device names and addresses stay in Herdr.
struct PeerStatus: Decodable {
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
        if state == "Running" { return chosen.isEmpty ? "待授权" : "已暂停" }
        return "连接私网中"
    }
}

final class Controller: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let marker = NSHomeDirectory() + "/.config/herdr/iphone-net/closed"
    private let quitMarker = URL(fileURLWithPath: NSHomeDirectory() + "/.config/herdr/desk-state/phone-quit")
    private var bar: NSStatusItem!
    private var status = PeerStatus()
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

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        bar = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu()
        menu.delegate = self
        bar.menu = menu
        let args = CommandLine.arguments
        if !args.contains("--automatic") {
            let requested = args.firstIndex(of: "--requested").map { Double(args.dropFirst($0+1).first ?? "") ?? 0 }
            guard reopen(requested) else { return }
        }
        start()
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

    private func reopen(_ requested: TimeInterval? = nil) -> Bool {
        for path in [quitMarker.path, marker] where FileManager.default.fileExists(atPath: path) {
            if let requested {
                let attrs = try? FileManager.default.attributesOfItem(atPath: path)
                guard let date = attrs?[.modificationDate] as? Date, date.timeIntervalSince1970 < requested else {
                    stopped = true
                    NSApp.terminate(nil)
                    return false
                }
            }
            guard unlink(path) == 0 || errno == ENOENT else {
                error = "无法启动内置连接组件，请检查文件权限。"
                sync()
                return false
            }
        }
        return true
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
        menu.addItem(.separator())
        _ = item("在 Herdr 里打开", #selector(openHome))
        if !closing {
            if child == nil {
                _ = item("重新连接", #selector(reconnect))
            } else if !status.chosen.isEmpty {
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
        guard !status.enabled, !status.chosen.isEmpty,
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

    @objc private func reconnect() { if reopen() { start() } }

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

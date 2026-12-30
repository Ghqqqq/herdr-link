import SwiftUI

/// `--demo --latency 600 --screen inbox|session|crew|terminal|newtask|history|settings|preferences|pairing|gallery
///  --session <id> --appearance dark|light`. Debug builds only.
/// `--state normal|calm|empty|full` chooses the content of the demo.
/// `--rehearse <name>`, simulator only, plays a Mac that is asleep, refuses, … see `Rehearsal`.
/// `--fixture-port <n>`, simulator only, talks to mac/qa/simhost.zsh instead of the demo.
/// `--web-offset <n>` with it: pages of the Mac run so many ports higher than their address
/// says. The simulator shares its loopback with the Mac, so only this proves the tunnel.
struct LaunchOptions: Equatable {
    enum Screen: String { case inbox, session, crew, terminal, newtask, history, settings, preferences, usage, pairing, gallery }

    var demo = false
    var latency = 300
    var state = DemoState.normal
    var screen: Screen?
    var session: SessionID?
    var appearance: ColorScheme?
    /// Logs the time from touch to picture, see `TapMeter`.
    var meter = false
    /// Writes the order of VoiceOver into the log, see `ReadingOrder`.
    var readingOrder = false
    /// Herdr on the Mac does not answer, in the demo.
    var silent = false
    /// `--snags`: hangs and delays are noted in a test as well.
    var keepsSnags = false
    #if DEBUG && targetEnvironment(simulator)
    var fixturePort: UInt16?
    var webOffset = 0
    /// `--second-port <n>`: one more test host, as a second Mac.
    var secondPort: UInt16?
    /// `--awake`: goes on behind other apps, and asks for notices like the real one.
    var staysAwake = false
    #endif

    init(_ arguments: [String] = []) {
        #if DEBUG
        func value(_ name: String) -> String? {
            guard let index = arguments.firstIndex(of: name), index + 1 < arguments.count else { return nil }
            return arguments[index + 1]
        }
        demo = arguments.contains("--demo")
        latency = value("--latency").flatMap(Int.init).map { min(5000, max(0, $0)) } ?? 300
        state = value("--state").flatMap(DemoState.init(rawValue:)) ?? .normal
        screen = value("--screen").flatMap(Screen.init(rawValue:))
        session = value("--session")
        meter = arguments.contains("--meter")
        readingOrder = arguments.contains("--reading-order")
        silent = arguments.contains("--silent")
        FloatingStyle.avoidsGlass = arguments.contains("--material")
        appearance = value("--appearance").flatMap { $0 == "dark" ? .dark : $0 == "light" ? .light : nil }
        #endif
        #if DEBUG && targetEnvironment(simulator)
        fixturePort = value("--fixture-port").flatMap(UInt16.init)
        webOffset = value("--web-offset").flatMap(Int.init) ?? 0
        secondPort = value("--second-port").flatMap(UInt16.init)
        staysAwake = arguments.contains("--awake")
        keepsSnags = arguments.contains("--snags")
        #endif
    }

    #if DEBUG && targetEnvironment(simulator)
    /// A store for the test host on this Mac. Every host has its own folder, so nothing
    /// mixes with the demo, with a real pairing or with what another test left unsent.
    @MainActor var fixtureMacs: Macs? {
        if let rehearsal = Rehearsal.current { return rehearsal.macs() }
        guard let port = fixturePort, PrivateSocket(fixturePort: port) != nil else { return nil }
        let root = URL.applicationSupportDirectory.appending(path: "fixture-\(port)", directoryHint: .isDirectory), phone = PhoneSettings(), second = secondPort
        // The settings are common to all hosts. A new one does not know where the last test has started something.
        if !FileManager.default.fileExists(atPath: root.path) { UserDefaults.standard.removeObject(forKey: Launches.placeKey) }
        // The address says which of the two hosts is meant.
        let store = Macs(.files(in: root) { disk, scope in
            AppStore(disk: disk, phone: phone, scope: scope, factory: { mac in PrivateSocket(fixturePort: mac.address == "100.64.0.2" ? second ?? port : port) ?? PrivateSocket(mac) })
        })
        try? store.pair("100.64.0.1")
        // It is there already when the test starts the app again.
        if second != nil, !store.several { _ = try? store.add("100.64.0.2") }
        if staysAwake { store.awake = AppModel.awake(phone) }
        WebPages.fixtureHost = "127.0.0.1"
        LocalTunnel.fixtureOffset = webOffset
        return store
    }
    #endif

    /// The session that a screen needs when none was named.
    var target: SessionID? {
        switch screen {
        case .session: return session ?? "term_done"
        case .crew: return session ?? "term_crew"
        case .terminal: return session ?? "term_shell"
        default: return session
        }
    }
}

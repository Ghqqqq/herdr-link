import Foundation
import SwiftUI

/// The disk and the socket both use this type. There is no place for a message, identifier or explanation.
struct Snag: Codable, Equatable {
    enum Kind: String, Codable { case hang, scroll, start, open, reconnect, send, act, tap }
    enum Stage: String, Codable {
        case main, tracking, drawn, fresh, cached, delivered, failed, unknown
        case address, disconnected, outdated, unavailable, timeout, storage
        case answer, stop, launch, close, engine, history
        case checking, answered, renewed, moving, repeated
    }
    enum Code: String, Codable {
        case gone, engine, stale, replaced, folder_gone, open, changed, draft, busy, prompt_pending, prompt_changed
        case unknown_command, ticks_changed, submit_uncertain, expired, invalid, too_long, full, offline, mismatch
        case not_running, unavailable, bottom, one_line, not_sent, dropped, at_work, close_unclear, still_open, unknown
    }
    enum Size: String, Codable { case s, m, l }
    enum Link: String, Codable { case terminal, backend }
    var at: Int64
    let kind: Kind
    let stage: Stage
    var ms: Int
    var n: Int = 1
    var agent: AgentKind?
    var size: Size?
    var code: Code?
    var link: Link?
}

@MainActor protocol SnagStore {
    func load(_ receive: @escaping @MainActor ([Snag]) -> Void)
    func save(_ notes: [Snag])
}

@MainActor final class SnagFile: SnagStore {
    private let queue = DispatchQueue(label: "HerdrLink.snags", qos: .utility)
    private let url = URL.applicationSupportDirectory.appending(path: "HerdrLink2-snags")

    nonisolated static func decode(_ bytes: Data) -> [Snag] {
        guard bytes.count <= 128 * 1024, let rows = try? JSONDecoder().decode([Snag].self, from: bytes),
              rows.count <= 400, rows.allSatisfy({ (0...86_400_000).contains($0.ms) && (1...999_999_999).contains($0.n) }) else { return [] }
        return rows
    }

    func load(_ receive: @escaping @MainActor ([Snag]) -> Void) {
        queue.async { [url] in
            let notes = (try? Data(contentsOf: url, options: .mappedIfSafe)).map(Self.decode) ?? []
            DispatchQueue.main.async { receive(notes) }
        }
    }

    func save(_ notes: [Snag]) {
        queue.async { [url] in
            if notes.isEmpty { try? FileManager.default.removeItem(at: url); return }
            do {
                var file = url
                try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
                try JSONEncoder().encode(notes).write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                var flags = URLResourceValues()
                flags.isExcludedFromBackup = true
                try file.setResourceValues(flags)
            } catch { /* Never interrupt a send for this. */ }
        }
    }
}

@MainActor final class Snags {
    private enum Limit {
        static let hang = 250, scroll = 34, passes = 5, cold = 1500, back = 400, fresh = 5000
        static let cached = 500, rows = 2000, reconnect = 5000, send = 10000, act = 5000, taps = 3, span = 2000
        static let minute: Int64 = 60_000, week = 7 * 86400 * Int64(1000)
        static let idle: TimeInterval = 3
        static let retries = 3
    }

    private let clock: LinkClock
    private let store: SnagStore
    private let rest: () -> TimeInterval
    weak var macs: Macs?
    private var now: Int64 { clock.now.linkMilliseconds }
    private var front = true
    private var away = false
    private var onlinePath = true
    private var paused: Int64?
    private var excluded: Int64 = 0
    private var networkTime: Int64 { (paused ?? now) - excluded }
    private var active: Bool { enabled && front && !demo }
    private var loaded = false
    private(set) var notes: [Snag] = []
    private var writeTimer: LinkTimer?
    private var expireTimer: LinkTimer?
    private var sendTimer: LinkTimer?
    private struct Batch {
        let owner: ObjectIdentifier
        let nonce = UUID().uuidString
        let count: Int
        let offset: Int64
        var waiting = false
        var busy = 0
        var retryAt: Int64?
    }
    private var batch: Batch?
    private var lastActivity: Date?

    var enabled: Bool {
        didSet {
            guard enabled != oldValue else { return }
            if !enabled {
                clearMeasurements()
                batch = nil
                writeTimer = nil
                sendTimer = nil
                expireTimer = nil
                notes = []
                loaded = true
                store.save([])
            }
        }
    }
    var demo = false {
        didSet {
            if demo { flush(); clearMeasurements(); sendTimer = nil }
            else { schedule() }
        }
    }

    init(clock: LinkClock, store: SnagStore, launchedAt: Int64? = nil, enabled: Bool = true,
         rest: @escaping () -> TimeInterval = { .infinity }) {
        self.clock = clock
        self.store = store
        self.rest = rest
        self.enabled = enabled
        guard enabled else { loaded = true; store.save([]); return }
        drawStart = launchedAt
        linkStart = launchedAt
        store.load { [weak self] saved in
            guard let self, !self.loaded else { return }
            self.loaded = true
            let early = self.notes
            self.notes = saved
            self.prune()
            for note in early { self.record(note) }
            self.schedule()
        }
    }

    static func processStart() -> Int64 {
        var info = kinfo_proc()
        var size = MemoryLayout.size(ofValue: info)
        var keys = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        guard sysctl(&keys, 4, &info, &size, nil, 0) == 0, size == MemoryLayout.size(ofValue: info) else {
            return Date().linkMilliseconds
        }
        let stamp = info.kp_proc.p_starttime
        return Int64(stamp.tv_sec) * 1000 + Int64(stamp.tv_usec) / 1000
    }

    func path(_ exists: Bool) {
        guard onlinePath != exists else { return }
        onlinePath = exists
        pauseClock()
        if exists { schedule() } else { sendTimer = nil }
    }

    private func pauseClock() {
        if front && onlinePath {
            if let paused { excluded += max(0, now - paused); self.paused = nil }
        } else if paused == nil { paused = now }
    }

    func scene(_ phase: ScenePhase) {
        if front && phase != .active { endGesture() }
        if phase == .background {
            if !away {
                send(leaving: true)
                flush()
                clearPresentation()
                away = true
            }
        } else if phase == .active, away {
            away = false
            cold = false
            firstPass = true
            if enabled && !demo && macs?.isPaired != false { drawStart = now; linkStart = networkTime }
        }
        front = phase == .active
        pauseClock()
        started = 0
        if front { prune(); schedule() } else { sendTimer = nil }
    }

    private func clearPresentation() {
        opening = nil
        selection = nil
        drawStart = nil
        linkStart = nil
        losses.removeAll()
        touches.removeAll()
        slow = 0
        longest = 0
    }

    private func clearMeasurements() {
        clearPresentation()
        requests.removeAll()
        started = 0
    }

    // Each observer knows its mode. Asking the run loop to copy its mode on each pass would cost a string.
    private var observers: [CFRunLoopObserver] = []
    private var started: UInt64 = 0
    private var firstPass = true
    private var slow = 0, longest = 0
    private var tracking = false
    private var drawing = false

    func observe() {
        guard observers.isEmpty else { return }
        for isTracking in [false, true] {
            let events = CFRunLoopActivity.afterWaiting.rawValue | CFRunLoopActivity.beforeWaiting.rawValue
            let observer = CFRunLoopObserverCreateWithHandler(nil, events, true, Int.max) { [weak self] _, event in
                guard let self, self.active else { return }
                if event == .afterWaiting {
                    self.started = clock_gettime_nsec_np(CLOCK_UPTIME_RAW)
                } else {
                    let elapsed = self.started == 0 ? 0 : clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - self.started
                    self.started = 0
                    self.pass(Double(elapsed) / 1_000_000, tracking: isTracking)
                }
            }!
            observers.append(observer)
            CFRunLoopAddObserver(CFRunLoopGetMain(), observer, isTracking ? CFRunLoopMode(RunLoop.Mode.tracking.rawValue as CFString) : .defaultMode)
        }
    }

    deinit { for observer in observers { CFRunLoopObserverInvalidate(observer) } }

    func pass(_ ms: Double, tracking: Bool = false) {
        guard active else { return }
        if selection != nil { selection = nil }
        if drawing { drawing = false; drawn() }
        if let open = opening, open.visible, let rows = open.rows, !open.painted {
            opening?.painted = true
            measure(.open, .cached, Int(now - open.start), Limit.cached, rows: rows)
            if open.fresh { opening = nil }
        }
        if !tracking && self.tracking { endGesture() }
        self.tracking = tracking
        guard !firstPass else { firstPass = false; return }
        if ms >= Double(Limit.hang) { measure(.hang, .main, Int(ms), Limit.hang) }
        if tracking && ms > Double(Limit.scroll) { slow += 1; longest = max(longest, Int(ms.rounded(.up))) }
    }

    private func endGesture() {
        if tracking { lastActivity = clock.now }
        if slow >= Limit.passes { measure(.scroll, .tracking, longest, Limit.scroll, n: slow) }
        slow = 0
        longest = 0
        tracking = false
    }

    private var cold = true
    private var drawStart: Int64?
    private var linkStart: Int64?
    private var losses: [ObjectIdentifier: (at: Int64, stage: Snag.Stage)] = [:]

    func drawingInbox() { drawing = true }
    func unpaired() { drawStart = nil; linkStart = nil }

    func drawn() {
        guard active, let drawStart else { return }
        self.drawStart = nil
        measure(.start, .drawn, Int(now - drawStart), cold ? Limit.cold : Limit.back)
    }

    func fresh(_ mac: AppStore) {
        guard active else { return }
        if let linkStart {
            self.linkStart = nil
            measure(.start, .fresh, Int(networkTime - linkStart), Limit.fresh)
        }
        if let loss = losses.removeValue(forKey: ObjectIdentifier(mac)) {
            measure(.reconnect, loss.stage, Int(networkTime - loss.at), Limit.reconnect)
        }
        schedule()
    }

    func lost(_ mac: AppStore, reason: LinkIssue) {
        let id = ObjectIdentifier(mac)
        guard active, losses[id] == nil else { return }
        let stage: Snag.Stage
        switch reason {
        case .address: stage = .address
        case .disconnected: stage = .disconnected
        case .outdated: stage = .outdated
        case .unavailable: stage = .unavailable
        case .timeout: stage = .timeout
        case .storage: stage = .storage
        }
        losses[id] = (networkTime, stage)
    }

    private struct Opening {
        let chat: ObjectIdentifier
        let start: Int64
        let network: Int64
        var visible = false, painted = false, fresh = false
        var rows: Int?
    }
    private var opening: Opening?
    private var selection: (key: Int, start: Int64, network: Int64)?

    // The router selects the Mac before it constructs a conversation from the cache.
    func selecting(_ id: SessionID) {
        guard active else { return }
        selection = (id.hashValue, now, networkTime)
        lastActivity = clock.now
    }

    func open(_ chat: Conversation) {
        guard active else { return }
        let tap = selection?.key == chat.id.hashValue ? selection : nil
        opening = Opening(chat: ObjectIdentifier(chat), start: tap?.start ?? now, network: tap?.network ?? networkTime)
        selection = nil
    }

    func close(_ chat: Conversation) {
        if opening?.chat == ObjectIdentifier(chat) { opening = nil }
    }

    func shown(_ chat: Conversation, rows: Int) {
        guard opening?.chat == ObjectIdentifier(chat) else { return }
        opening?.visible = true
        if rows > 0 || opening?.fresh == true { opening?.rows = rows }
    }

    func rows(_ chat: Conversation, count: Int) {
        guard let open = opening, open.chat == ObjectIdentifier(chat), !open.fresh else { return }
        opening?.fresh = true
        opening?.rows = count
        measure(.open, .fresh, Int(networkTime - open.network), Limit.rows, rows: count)
        if open.painted { opening = nil }
    }

    private struct Request {
        let at: Int64
        let action: Snag.Stage?
        let agent: AgentKind?
        let terminal: Bool
    }
    private var requests: [String: Request] = [:]

    func begin(_ nonce: String, action: Snag.Stage? = nil, agent: AgentKind? = nil, terminal: Bool = false) {
        guard active, requests[nonce] == nil else { return }
        lastActivity = clock.now
        if requests.count >= 512, let oldest = requests.min(by: { $0.value.at < $1.value.at }) { requests[oldest.key] = nil }
        requests[nonce] = Request(at: networkTime, action: action, agent: agent, terminal: terminal)
    }

    func cancel(_ nonce: String) { requests[nonce] = nil }
    func replace(_ nonce: String, with next: String) { requests[next] = requests.removeValue(forKey: nonce) }

    func finish(_ nonce: String, unknown: Bool = false, failed: Bool = false, code: String? = nil) {
        guard let request = requests.removeValue(forKey: nonce), active else { return }
        let ms = Int(networkTime - request.at)
        if let action = request.action {
            measure(.act, action, ms, unknown ? 0 : Limit.act, agent: request.agent)
        } else {
            let stage: Snag.Stage = unknown ? .unknown : failed ? .failed : .delivered
            let word = code.flatMap { $0.isEmpty ? nil : Snag.Code(rawValue: $0) ?? .unknown }
            measure(.send, stage, ms, stage == .delivered ? Limit.send : 0, agent: request.agent,
                    code: word, link: request.terminal ? .terminal : .backend)
        }
    }

    func delivery(_ item: OutgoingItem) {
        switch item.delivery {
        case .queued, .sending: return
        case .delivered: finish(item.nonce, code: item.deliveryCode)
        case .unknown: finish(item.nonce, unknown: true, code: item.deliveryCode)
        case .failed: finish(item.nonce, failed: true, code: item.deliveryCode)
        }
    }

    func tap(_ stage: Snag.Stage) { measure(.tap, stage, 0, 0) }

    // Only a process-local comparison. No button text, coordinates or hashes enter a note.
    private var touches: [Int: (first: Int64, last: Int64, count: Int)] = [:]
    func button(_ key: Int) {
        guard active else { return }
        lastActivity = clock.now
        let at = now
        if let t = touches[key], at - t.last <= Limit.span {
            let first = at - t.first <= Limit.span ? t.first : t.last
            let count = at - t.first <= Limit.span ? t.count + 1 : 2
            if count >= Limit.taps {
                measure(.tap, .repeated, Int(at - first), 0)
                touches[key] = nil
            } else { touches[key] = (first, at, count) }
        } else {
            if touches.count >= 32 { touches.removeAll(keepingCapacity: true) }
            touches[key] = (at, at, 1)
        }
    }

    private func measure(_ kind: Snag.Kind, _ stage: Snag.Stage, _ ms: Int, _ threshold: Int,
                         n: Int = 1, rows: Int? = nil, agent: AgentKind? = nil, code: Snag.Code? = nil, link: Snag.Link? = nil) {
        guard active, ms >= threshold else { return }
        let size: Snag.Size? = rows.map { $0 <= 40 ? .s : $0 <= 200 ? .m : .l }
        record(Snag(at: now, kind: kind, stage: stage, ms: min(ms, 86_400_000), n: min(n, 999_999_999),
                    agent: agent, size: size, code: code, link: link))
    }

    private func record(_ note: Snag) {
        // Never change the prefix whose acknowledgement can still arrive.
        let frozen = batch?.count ?? 0
        if let index = notes.dropFirst(frozen).lastIndex(where: {
            note.at >= $0.at && note.at - $0.at < Limit.minute && note.kind == $0.kind && note.stage == $0.stage
                && note.agent == $0.agent && note.code == $0.code
        }) {
            notes[index].n = min(999_999_999, notes[index].n + note.n)
            if note.ms > notes[index].ms {
                notes[index].ms = note.ms
                notes[index].size = note.size
                notes[index].link = note.link
            }
        } else {
            if notes.count == 400 { notes.remove(at: frozen) }
            notes.append(note)
        }
        changed()
    }

    private func prune() {
        guard loaded else { return }
        let at = now, before = notes.count
        let valid = (at - Limit.week + 1)...(at + 300_000)
        if let batch, notes.prefix(batch.count).contains(where: { !valid.contains($0.at) }) {
            self.batch = nil
            sendTimer = nil
        }
        notes.removeAll { !valid.contains($0.at) }
        if notes.count != before { changed() }
        else { expire() }
    }

    private func expire() {
        expireTimer = nil
        guard let at = notes.lazy.map(\.at).min() else { return }
        expireTimer = clock.after(Double(at + Limit.week - now) / 1000) { [weak self] in self?.prune() }
    }

    private func changed() {
        guard loaded else { return }
        expire()
        if writeTimer == nil { writeTimer = clock.after(10) { [weak self] in self?.flush() } }
        if notes.isEmpty { sendTimer = nil }
        else { schedule() }
    }

    private func flush() {
        guard writeTimer != nil else { return }
        writeTimer = nil
        store.save(notes)
    }

    private var recipient: AppStore? {
        guard let macs, !macs.isDemo else { return nil }
        if let batch { return macs.all.first { ObjectIdentifier($0) == batch.owner && $0.offersSnags } }
        return macs.all.first(where: \.offersSnags)
    }

    private var canSend: Bool {
        guard let batch else { return true }
        return !batch.waiting && batch.busy <= Limit.retries
    }

    private var retryDelay: TimeInterval {
        guard let retryAt = batch?.retryAt else { return 0 }
        return Double(max(0, retryAt - now)) / 1000
    }

    func schedule(after delay: TimeInterval = Limit.idle) {
        guard active, loaded, onlinePath, canSend, !notes.isEmpty, sendTimer == nil, recipient != nil else { return }
        sendTimer = clock.after(max(delay, retryDelay)) { [weak self] in self?.send() }
    }

    private func send(leaving: Bool = false) {
        sendTimer = nil
        guard enabled, !demo, loaded, onlinePath, canSend, !notes.isEmpty, let mac = recipient, mac.accepts else { return }
        if retryDelay > 0 { schedule(after: 0); return }
        if !leaving {
            guard front else { return }
            let idle = tracking ? 0 : min(rest(), lastActivity.map { max(0, clock.now.timeIntervalSince($0)) } ?? .infinity)
            if idle < Limit.idle { schedule(after: Limit.idle - idle); return }
        }
        // Keep the original offset on replay so the Mac can recognise the same rows.
        if batch == nil { batch = Batch(owner: ObjectIdentifier(mac), count: min(50, notes.count), offset: mac.clockOffset) }
        guard let batch else { return }
        var items = Array(notes.prefix(batch.count))
        for index in items.indices { items[index].at -= batch.offset }
        self.batch?.waiting = true
        let command = PhoneMessage(type: "trouble.put", nonce: batch.nonce, app: Self.version, items: items)
        if !mac.write(command) { self.batch?.waiting = false; schedule() }
    }

    func disconnected(_ mac: AppStore) {
        if batch?.owner == ObjectIdentifier(mac) {
            batch?.waiting = false
            batch?.busy = 0
            batch?.retryAt = nil
        }
        if recipient == nil { sendTimer = nil }
    }

    func forgotten(_ mac: AppStore) {
        losses[ObjectIdentifier(mac)] = nil
        if batch?.owner == ObjectIdentifier(mac) {
            batch = nil
            sendTimer = nil
            schedule()
        }
    }

    func reply(_ event: HostMessage, from mac: AppStore) -> Bool {
        guard let batch, batch.owner == ObjectIdentifier(mac), batch.nonce == event.nonce else { return false }
        guard batch.waiting else { return true }
        if event.status == "delivered" || (event.status == "rejected" && event.code == "invalid") {
            notes.removeFirst(batch.count)
            self.batch = nil
            changed()
        } else if event.code == "busy" {
            self.batch?.waiting = false
            self.batch?.busy += 1
            self.batch?.retryAt = now + Limit.minute
            schedule()
        }
        return true
    }

    private static let version: String = {
        let info = Bundle.main.infoDictionary
        guard let release = info?["CFBundleShortVersionString"] as? String, let build = info?["CFBundleVersion"] as? String,
              release.range(of: #"^[0-9]{1,5}(\.[0-9]{1,5}){1,2}\z"#, options: .regularExpression) != nil,
              build.range(of: #"^[0-9]{1,10}\z"#, options: .regularExpression) != nil else { return "unknown" }
        return "\(release) (\(build))"
    }()
}

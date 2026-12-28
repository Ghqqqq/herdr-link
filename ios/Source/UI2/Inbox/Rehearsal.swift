#if DEBUG && targetEnvironment(simulator)
import Foundation

/// Plays Macs that are hard to get otherwise: asleep, refusing, silent, or with
/// sixty untidy sessions. `--rehearse crowd|few|leftover|crowd-lost|asleep|refused|allowed-later|silent|new`,
/// add `,paired` to start with an address and `,no-tailscale` or `,no-network`
/// for the phone. `,second` begins with two Macs, and `100.88.12.36` can be added as one
/// more, which allows the phone at the third try. Simulator only, never in a release.
@MainActor final class Rehearsal {
    enum Mac: String { case crowd, few, leftover, lost = "crowd-lost", asleep, refused, later = "allowed-later", silent, new }

    static func unitStore() -> AppStore {
        let silent = Rehearsal(["--rehearse", "asleep"])!
        return AppStore(disk: MemoryDisk(), driver: DisabledNode(), factory: { _ in RehearsalSocket(silent) })
    }

    static let current = Rehearsal(ProcessInfo.processInfo.arguments)
    nonisolated static var phone: PhoneNetwork? {
        let words = ProcessInfo.processInfo.arguments
        guard let index = words.firstIndex(of: "--rehearse"), index + 1 < words.count else { return nil }
        let parts = words[index + 1].split(separator: ",")
        return parts.contains("no-tailscale") ? .noTailscale : parts.contains("no-network") ? .offline : .ready("100.99.99.99")
    }

    let mac: Mac
    private let paired: Bool
    /// How it calls itself. Nil: it does not say.
    fileprivate var name: String?
    private var others: [String: Rehearsal] = [:]
    private let second: Bool
    fileprivate var attempts = 0
    fileprivate var sessions: [SessionCard] = []

    private init?(_ words: [String]) {
        guard let index = words.firstIndex(of: "--rehearse"), index + 1 < words.count else { return nil }
        let parts = words[index + 1].split(separator: ",").map(String.init)
        guard let mac = parts.first.flatMap(Mac.init(rawValue:)) else { return nil }
        self.mac = mac
        paired = parts.contains("paired")
        second = parts.contains("second") || parts.contains("second-asleep")
        if second {
            name = "Studio-Mac"
            others["100.88.12.35"] = Rehearsal(parts.contains("second-asleep") ? .asleep : .few, name: "Reise-MacBook")
        }
        others["100.88.12.36"] = Rehearsal(.later, name: "Mini")
        sessions = Self.crowd(Date().linkMilliseconds)
        if mac == .few { sessions = [1, 3, 5, 10, 11].map { sessions[$0] } }
        if mac == .leftover {
            sessions = [3, 4, 5, 10, 11].map { sessions[$0] }
            // Two sessions in folders called the same, from a Mac that does not say more.
            for index in [3, 4] { sessions[index].folder = "api"; sessions[index].path = nil }
        }
    }

    /// Another Mac. Its sessions have the same ids as those of the first one.
    private init(_ mac: Mac, name: String) {
        self.mac = mac
        self.name = name
        paired = true
        second = false
        sessions = [0, 4, 6, 8].map { Self.crowd(Date().linkMilliseconds - 60_000)[$0] }
        let titles = ["Backup prüfen", "Fotos sortieren", "翻译说明书", "Blog aufräumen"]
        for index in sessions.indices { sessions[index].title = titles[index]; sessions[index].folder = ["fotos", "privat", "docs", "blog"][index] }
    }

    func macs() -> Macs {
        guard second || paired || mac == .few else { return Macs(store()) }
        let first = store()
        var made = 0
        let macs = Macs(MacShelf(folders: { [] }) { [unowned self] name in
            made += 1
            return made == 1 ? first : AppStore(disk: MemoryDisk(), scope: MacShelf.scope(name), factory: { RehearsalSocket(self.others[$0.address] ?? self) })
        })
        if second { _ = try? macs.add("100.88.12.35") }
        return macs
    }

    func store() -> AppStore {
        if ProcessInfo.processInfo.arguments.contains("--meter") { FrameMeter.shared.start() }
        let store = AppStore(disk: MemoryDisk(mac == .leftover ? Self.unsent : nil), factory: { [unowned self] _ in RehearsalSocket(self) })
        if paired || mac == .crowd || mac == .few || mac == .leftover || mac == .lost { try? store.pair("100.88.12.34") }
        return store
    }

    /// Written for a session that was closed, and for one in which only a shell is left.
    private static var unsent: PhoneRecord {
        var record = PhoneRecord(address: "100.88.12.34")
        record.setDraft("先别合并。\n把 `CachePolicy` 的上限改回 40，再跑一次离线测试，然后告诉我哪一项变慢了。", in: "gone",
                        for: DraftRecipient(agent: .claude, key: "old", title: "调整缓存"))
        // The Mac never said whether it has this one.
        record.outbox = [OutgoingItem(id: "unsure", text: "把版本号改成 3.0.1，然后打包。", mode: .submit, madeAt: Date().linkMilliseconds - 90_000,
                                      attemptedAt: Date().linkMilliseconds - 90_000, delivery: .unknown, agent: .codex, key: "old")]
        record.setDraft("Please also check the narrow layout.", in: "crowd_4", for: DraftRecipient(agent: .codex, key: "old", title: "codex"))
        return record
    }

    /// Titles, folders and answers as they really come.
    private static func crowd(_ now: Int64) -> [SessionCard] {
        let titles = ["-", "Fix flaky ProtectedDisk withdraw test on CI and explain why it only fails in release builds",
                      "魔改 ghostty 远程操控 app，加 iPhone Duo 布局", "帮我看看", "~/Documents/herdr-link/ios/Source/UI2/Inbox/InboxScreen.swift",
                      "🚀 release notes", "refactor", "plan", "把搜索缓存从 30 秒改成 60 秒，并且补上所有离线测试", "SUPERCALIFRAGILISTICEXPIALIDOCIOUS_MODULE_NAME_WITHOUT_ANY_SPACE", ""]
        let folders = ["herdr-link", "atlas", "Afterglow", "proj", "a-very-long-folder-name-that-somebody-really-uses-for-work", "lumen", "dotfiles", "",
                       "website", "api", "infra", "notes", "ghostty"]
        let answers = ["Understood. I'm stopping here: nothing was changed and the working tree is clean.", "**完成**。`InboxRow` 现在只更新变化的文字。",
                       "你的回答是 \"Haiku\"，这不是 Linux 或 macOS 的版本号。", "## Summary", "- 12 tests passed, 0 failed", nil]
        let doing = ["Bash: xcodebuild -scheme HerdrLink -destination 'platform=iOS Simulator,name=iPhone 17' test", "读取 Search.swift", "运行回归测试"]
        return (0..<60).map { index in
            let agent: AgentKind = [.claude, .codex, .agy, .claude, .shell][index % 5]
            let state: SessionCard.State = agent == .shell ? .shell : index < 3 ? .needsYou : index < 10 ? .working : [.done, .idle, .done, .stopped][index % 4]
            let age = Int64(index * index) * 150_000 + 20_000
            let title = titles[index % titles.count]
            var card = SessionCard(id: "crowd_\(index)", agent: agent, title: title == "-" ? (agent == .shell ? "zsh" : agent.rawValue) : title, folder: folders[index % folders.count], state: state,
                                   stateAt: now - age, activity: state == .working ? doing[index % 3] : nil, preview: answers[index % answers.count],
                                   lastItem: "i\(index)", lastAt: now - age, feed: agent == .shell ? .none : .ready)
            card.turn = agent == .shell ? nil : state == .working ? .working : .idle
            card.key = "k\(index)"
            card.path = card.folder.isEmpty ? nil : card.folder == "api" ? "~/work/\(index < 13 ? "shop" : "atlas")/api" : "~/Documents/\(card.folder)"
            if state == .needsYou {
                card.prompt = Prompt(id: "p\(index)", fp: "f", kind: .approval, title: "Bash command",
                                     detail: "rg -n \"needs_you\" --glob '!_build' ios/Source | head -40", options: [
                                        .init(id: "1", label: "Yes", role: .accept),
                                        .init(id: "2", label: "Yes, and don't ask again for: rg:*", role: .acceptMore), .init(id: "3", label: "No", role: .reject)
                                     ], freeText: false, assurance: .checked)
            }
            return card
        }
    }

    fileprivate var inbox: HostMessage {
        HostMessage(type: "inbox", sessions: mac == .new ? [] : sessions, usage: [
            Usage(label: "账号 1", active: false, week: 0, stale: true), Usage(label: "账号 2", active: true, week: 41, fiveHour: 11, stale: false)
        ], route: "relay", rtt: 420)
    }

    fileprivate func answer(_ message: PhoneMessage) -> [HostMessage] {
        guard let nonce = message.nonce else { return [] }
        var result = HostMessage(type: "result", id: message.id, nonce: nonce, status: "delivered")
        let index = sessions.firstIndex { $0.id == message.id }
        switch message.type {
        case "answer":
            if let index {
                sessions[index].prompt = nil
                sessions[index].state = .working
                sessions[index].turn = .working
                sessions[index].stateAt = Date().linkMilliseconds
                sessions[index].activity = "rg -n"
            }
        case "stop": if let index { sessions[index].state = .stopped; sessions[index].turn = .idle }
        case "close": if let index { sessions.remove(at: index) }
        case "rename": if let index { sessions[index].title = message.title ?? "" }
        case "launch":
            result.status = "rejected"
            // Says back how it was to start, so that a rehearsal shows what was sent.
            result.message = message.access == .ask ? "这台 Mac 上还没有装 Codex，也还不能每次询问。" : "这台 Mac 上还没有装 Codex。"
            if mac == .few, let ref = sessions.firstIndex(where: { $0.id == message.ref }) {
                // Somebody has changed the folder on the Mac in the meantime.
                sessions[ref].path = "~/work/other/\(sessions[ref].folder)"
                result.code = "changed"
                result.message = "终端中的助手或会话已变化，未发送。"
            }
        default: return []
        }
        return [result, inbox]
    }

    /// Something changes all the time, as with many agents.
    fileprivate func tick(_ round: Int) {
        let running = sessions.indices.filter { sessions[$0].state == .working }
        guard let index = running.isEmpty ? nil : running[round % running.count] else { return }
        sessions[index].activity = "运行第 \(round) 项检查"
        if round == 3, sessions.count > 14 { for index in [11, 12, 14] where sessions[index].agent != .shell { sessions[index].lastItem = "new\(index)" } }
    }
}

@MainActor private final class RehearsalSocket: LiveSocket {
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    private let host: Rehearsal
    private var work: [Task<Void, Never>] = []

    init(_ host: Rehearsal) { self.host = host }

    private func later(_ seconds: Double, _ action: @escaping @MainActor (RehearsalSocket) -> Void) {
        work.append(Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            if !Task.isCancelled, let self { action(self) }
        })
    }

    func start() {
        host.attempts += 1
        let attempt = host.attempts
        switch host.mac {
        case .asleep: break
        case .refused: later(0.5) { $0.closed?(403) }
        case .later where attempt < 3: later(0.5) { $0.closed?(403) }
        case .lost where attempt > 1: break
        case .lost:
            later(0.2) { $0.opened?() }
            later(3) { $0.closed?(nil) }
        case .crowd, .few, .leftover, .later, .silent, .new: later(0.2) { $0.opened?() }
        }
    }

    func write(_ message: PhoneMessage) {
        switch message.type {
        case "hello":
            if host.mac == .silent {
                later(0.4) { socket in
                    socket.received?(HostMessage(type: "welcome"))
                    socket.received?(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
                }
                return
            }
            later(0.4) { socket in
                socket.received?(HostMessage(type: "welcome", features: socket.host.name == nil ? nil : ["web"]))
                socket.received?(socket.host.inbox)
            }
            if host.mac == .crowd {
                work.append(Task { [weak self] in
                    var round = 0
                    while !Task.isCancelled {
                        try? await Task.sleep(for: .milliseconds(400))
                        guard !Task.isCancelled, let self else { return }
                        round += 1
                        self.host.tick(round)
                        self.received?(self.host.inbox)
                    }
                })
            }
        case "ping": later(0.4) { $0.received?(HostMessage(type: "pong", t: message.t)) }
        case "web.open":
            guard let name = host.name else { return }
            later(0.1) { $0.received?(HostMessage(type: "web.ready", nonce: message.nonce, port: 40000, ticket: String(repeating: "a", count: 48), hosts: [name + ".local"])) }
        case "feed.open": later(0.4) { $0.received?(HostMessage(type: "feed.none", id: message.id, reason: .noRecord)) }
        default:
            let answers = host.answer(message)
            later(0.4) { socket in for event in answers { socket.received?(event) } }
        }
    }

    func end() {
        work.forEach { $0.cancel() }
        opened = nil
        received = nil
        closed = nil
    }
}

@MainActor private final class MemoryDisk: CoreDisk {
    private var record: PhoneRecord?
    private var snapshot: InboxCache?
    init(_ record: PhoneRecord? = nil) { self.record = record }
    func load(_ receive: @escaping @MainActor (PhoneRecord?, InboxCache?) -> Void) {
        let record = record, snapshot = snapshot
        DispatchQueue.main.async { receive(record, snapshot) }
    }
    func save(_ record: PhoneRecord, completion: @escaping @MainActor (Bool) -> Void) {
        self.record = record
        DispatchQueue.main.async { completion(true) }
    }
    func withdraw(_ record: PhoneRecord) -> Bool { self.record = record; return true }
    func cache(_ snapshot: InboxCache) { self.snapshot = snapshot }
    func flush() {}
    func erase() throws { record = nil; snapshot = nil }
}
#endif

#if DEBUG && targetEnvironment(simulator)
import QuartzCore

/// `--meter` in a rehearsal: counts pictures that came late, once per second.
@MainActor final class FrameMeter: NSObject {
    static let shared = FrameMeter()
    private var link: CADisplayLink?
    private var last: CFTimeInterval = 0
    private var gaps: [Double] = []

    func start() {
        guard link == nil else { return }
        link = CADisplayLink(target: self, selector: #selector(tick))
        link?.add(to: .main, forMode: .common)
    }

    @objc private func tick(_ link: CADisplayLink) {
        if last > 0 { gaps.append((link.timestamp - last) * 1000) }
        last = link.timestamp
        guard gaps.count >= 60 else { return }
        let late = gaps.filter { $0 > link.duration * 1500 }.count
        NSLog("FRAMES %d late %d worst %.0f ms", gaps.count, late, gaps.max() ?? 0)
        gaps = []
    }
}
#endif

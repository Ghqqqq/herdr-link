import SwiftUI

/// Tasks on their way to becoming a session. They stand in the inbox at once
/// and open by themselves when the Mac has created them. What went wrong on the
/// Mac is kept by `AppStore.launchIssues`, because it must survive a restart.
@MainActor @Observable final class Launches {
    struct Item: Identifiable, Equatable {
        var id = UUID().uuidString
        /// The Mac it was meant for, see `AppStore.pairing`.
        var pairing: UUID
        var kind: AgentKind
        var like: SessionID?
        var folder: String
        var text: String
        /// Name of the old conversation that it goes on with.
        var title: String?
        /// Where it starts, when there are several Macs.
        var mac: String?
        var checking = false
    }

    /// Orders on their way. What went wrong with one is told by the core.
    private var items: [Item] = []
    /// Unsent text of the new task panel. The core keeps it: neither closing the
    /// panel nor the end of the app loses it, and forgetting the Mac deletes it.
    var draft: String {
        get { mac.taskDraft }
        set { if mac.taskDraft != newValue { mac.taskDraft = newValue } }
    }
    /// The draft for the bar at the bottom of the inbox.
    var draftLine: String? {
        let line = RowText.flat(draft)
        return line.isEmpty ? nil : line
    }
    @ObservationIgnored private let macs: Macs
    @ObservationIgnored private let defaults: UserDefaults

    convenience init(store: AppStore, defaults: UserDefaults = .standard) { self.init(store: Macs(store), defaults: defaults) }
    init(store: Macs, defaults: UserDefaults = .standard) {
        macs = store
        self.defaults = defaults
        target = defaults.string(forKey: Self.macKey)
        agent = defaults.string(forKey: "lastAgent").flatMap(AgentKind.init(rawValue:)) ?? .claude
        chosenAccess = defaults.string(forKey: Self.accessKey).flatMap(LaunchAccess.init(rawValue:))
    }

    // MARK: Which Mac

    private static let macKey = "lastTaskMac"
    /// The prefix of its sessions, which stays the same as long as the Mac is known.
    private var target: String? { didSet { defaults.set(target, forKey: Self.macKey) } }
    /// Where the next task starts: as chosen in the panel, or where the last one went.
    var mac: AppStore {
        let ready = macs.all.filter { !$0.isRestoring }
        return ready.first { $0.scope == target } ?? ready.first { $0 === macs.front } ?? ready.first ?? macs.front
    }

    /// The panel opens. `owner`: a text went back to its Mac, or there is another reason for this
    /// one. It counts before the session that is open. Otherwise a task from inside of a session begins on its Mac.
    func begin(on owner: AppStore?, from id: SessionID?) {
        if let owner { target = owner.scope }
        else if let id { turn(to: macs.of(id)) }
        // From now on it is this one, also when another session comes to the front meanwhile.
        else { target = mac.scope }
    }

    /// What was written goes along, unless something is waiting there already.
    func turn(to next: AppStore) {
        let old = mac, text = old.taskDraft
        guard !next.isRestoring else { return }
        target = next.scope
        guard old !== next else { return }
        choosesFor = nil
        guard !text.isEmpty, next.taskDraft.isEmpty || next.taskDraft == text else { return }
        // First it lies there, then it goes here. A crash in between leaves two, never none.
        guard next.keepTask(text) else { return }
        _ = old.keepTask("")
    }

    @ObservationIgnored private var lists: [ObjectIdentifier: Engines] = [:]
    /// Model and effort, for each assistant of a Mac.
    var engines: Engines { engines(of: mac) }
    func engines(of mac: AppStore) -> Engines {
        if let known = lists[ObjectIdentifier(mac)] { return known }
        let new = Engines(store: mac, defaults: defaults)
        lists[ObjectIdentifier(mac)] = new
        return new
    }

    /// Nothing of the open lists stays.
    func forget() {
        lists.values.forEach { $0.forget() }
        lists = [:]
    }

    /// The Mac is forgotten: not even the name of its folder is left.
    func leave(_ mac: AppStore) {
        defaults.removeObject(forKey: placeKey(mac))
        // The next one may take its place, and has nothing to do with what was chosen there.
        defaults.removeObject(forKey: engines(of: mac).key)
        lists[ObjectIdentifier(mac)] = nil
        if target == mac.scope { target = nil }
    }

    /// The assistant and the folder of the last task are the best guess for the next.
    var agent: AgentKind {
        didSet {
            defaults.set(agent.rawValue, forKey: "lastAgent")
            if agent != .shell { defaults.set(agent.rawValue, forKey: "lastAssistant") }
        }
    }

    /// How assistants start. One choice for all three, kept on this phone. Until there
    /// is one, and after going back to it, the default of the Mac counts.
    private var chosenAccess: LaunchAccess? { didSet { defaults.set(chosenAccess?.rawValue, forKey: Self.accessKey) } }
    var access: LaunchAccess {
        get { access(for: agent) }
        set { choose(newValue, for: agent) }
    }
    func access(for kind: AgentKind, on other: AppStore? = nil) -> LaunchAccess { chosenAccess ?? (other ?? mac).look?.start(kind).access ?? .full }
    func choose(_ access: LaunchAccess, for kind: AgentKind, on other: AppStore? = nil) {
        chosenAccess = access == (other ?? mac).look?.start(kind).access ?? .full ? nil : access
    }
    func commonAccess(on mac: AppStore) -> LaunchAccess? {
        let first = access(for: .claude, on: mac)
        return [.codex, .agy].allSatisfy { access(for: $0, on: mac) == first } ? first : nil
    }
    func changeCommonAccess(on mac: AppStore) {
        if let look = mac.look, [.codex, .agy].contains(where: { look.start($0).access != look.start(.claude).access }) {
            // With different defaults there are three choices, including following the Mac.
            switch chosenAccess {
            case nil: chosenAccess = .ask
            case .ask: chosenAccess = .full
            case .full: chosenAccess = nil
            }
        } else { choose(access(for: .claude, on: mac) == .full ? .ask : .full, for: .claude, on: mac) }
    }
    nonisolated static let accessKey = "launchAccess"

    nonisolated static func name(_ access: LaunchAccess) -> String { access == .full ? "完全放行" : "每次询问" }

    /// What the choice means, both facts of it. Pure, tested.
    nonisolated static func meaning(_ access: LaunchAccess, for kind: AgentKind) -> String {
        switch access {
        case .full: return kind == .codex ? "不再询问权限，不用沙盒，也信任这个文件夹" : "不再询问权限，也信任这个文件夹"
        case .ask: return "按 Mac 上的设置，需要时来问你"
        }
    }

    /// Where the last task started. Another Mac has other folders.
    private struct Place: Codable {
        var mac: String
        var name: String
        var like: SessionID?
        var path: String?
        var folderKey: String?
    }
    nonisolated static let placeKey = "lastTaskPlace"
    @ObservationIgnored private var demoFolder: Folder?
    var lastFolder: Folder? {
        let mac = mac
        if mac.isDemo { return demoFolder }
        guard let place = defaults.data(forKey: placeKey(mac)).flatMap({ try? JSONDecoder().decode(Place.self, from: $0) }),
              place.mac == mac.pairedAddress else { return nil }
        return place.like == nil ? .home : Folder(name: place.name, like: place.like, path: place.path, folderKey: place.folderKey)
    }

    /// Every Mac has its last folder.
    private func placeKey(_ mac: AppStore) -> String { mac.scope.isEmpty ? Self.placeKey : Self.placeKey + "." + mac.scope }

    private func remember(_ folder: Folder, on mac: AppStore) {
        if mac.isDemo { demoFolder = folder; return }
        target = mac.scope
        let place = Place(mac: mac.pairedAddress ?? "", name: folder.name, like: folder.like, path: folder.path, folderKey: folder.folderKey)
        defaults.set(try? JSONEncoder().encode(place), forKey: placeKey(mac))
    }

    struct FirstCommand: Equatable {
        let command: Command
        let text: String
        let kind: AgentKind
        let pairing: UUID
    }

    /// A new terminal has no command list yet. Keep the careful built-ins
    /// from builtin_commands.py also when this is the first window on a Mac.
    func question(_ kind: AgentKind, on mac: AppStore) -> FirstCommand? {
        let text = mac.taskDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard kind != .shell, text.hasPrefix("/") else { return nil }
        let common = "/clear /compact /config /exit /feedback /goal /hooks /logout /model /permissions /rename /theme"
        let extra: String
        switch kind {
        case .claude:
            extra = "/add-dir /auto-mode-setup /autocompact /autofix-pr /background /batch /bug /color /deep-research /design /design-sync /docs /effort /fast /fewer-permission-prompts /import-memory /init /loop /mcp /memory /plugin /rewind /sandbox /update-config"
        case .codex:
            extra = "/app /approve /archive /daemon /delete /experimental /fast /import /init /memories /new /persistent /plugins /presets /rc /stop"
        case .agy: extra = "/add-dir /boost /browser /effort /learn /mcp /plugin /rewind /thinking"
        case .shell: return nil
        }
        let names = (common + " " + extra).split(separator: " ")
        let notes = ["/exit": "结束这次会话", "/logout": "退出当前账号", "/clear": "清空当前对话，重新开始"]
        let items = names.map { Command(name: String($0), about: notes[String($0)] ?? "", careful: true) }
        guard let command = CommandSearch.called(text, in: items) else { return nil }
        return FirstCommand(command: command, text: mac.taskDraft, kind: kind, pairing: mac.pairing)
    }

    /// Returns why it was refused at once. The text is still in the panel then:
    /// the core takes it out only together with the lasting order.
    /// `column`: where the panel was open. It comes back there when the folder has moved.
    /// `usesDraft`: false leaves the text of the panel where it is and only opens a session.
    /// `on`: what was shown to the user. Without it the Mac of the panel.
    func start(_ kind: AgentKind, in folder: Folder, on shown: AppStore? = nil, from column: Column = .inbox, usesDraft: Bool = true,
               access said: LaunchAccess? = nil, engine: EngineChoice? = nil, confirmed: FirstCommand? = nil, app: AppModel) -> String? {
        let mac = shown ?? mac
        guard choosesFor != mac.pairing, Self.isThere(folder, mac.sessions) else {
            choosesFor = mac.pairing
            return Self.moved
        }
        // Without a task the session is only opened, and the first words follow there.
        let isBlank = !usesDraft || mac.taskDraft.allSatisfy(\.isWhitespace), text = kind == .shell || isBlank ? "" : mac.taskDraft
        if !text.isEmpty, let question = question(kind, on: mac), question != confirmed {
            return "请先确认是否发送 \(question.command.name)"
        }
        let before = app.router.route, era = app.era
        let pending = mac.launch(kind, like: folder.like, path: folder.sent, folderKey: folder.folderKey,
                                 text: text.isEmpty ? nil : text, access: said ?? access(for: kind, on: mac),
                                 engine: kind == .shell ? EngineChoice() : engine ?? engines(of: mac).choice(for: kind))
        if case .rejected(let reason) = pending.state {
            Haptic.failure.play()
            guard pending.code == "changed" else { return reason }
            choosesFor = mac.pairing
            return Self.moved
        }
        Haptic.send.play()
        if isBlank, usesDraft { mac.taskDraft = "" }
        remember(folder, on: mac)
        let item = Item(pairing: mac.pairing, kind: kind, like: folder.like, folder: folder.name, text: text, mac: macs.several ? macs.title(mac) : nil)
        items.append(item)
        Task {
            let outcome = await pending.outcome()
            items.removeAll { $0.id == item.id }
            // Nothing of a Mac that was forgotten meanwhile may come back.
            guard item.pairing == mac.pairing, era == app.era else { return }
            switch outcome {
            case .done, .sending:
                guard let id = pending.id else { return }
                // Only when the user has not gone somewhere else meanwhile.
                if app.router.route == before {
                    // Busy: no assistant came, only the terminal is there.
                    app.router.open(id, isShell: kind == .shell ? true : pending.code == "busy" ? nil : false)
                    if kind != .shell, text.isEmpty { await write(in: id, on: mac, app: app) }
                }
                await watch(pending, id: id, on: mac, app: app)
            case .rejected, .unknown:
                Haptic.failure.play()
                // The session stood in another folder. The core has put the text back
                // into the panel. Everything else has an issue in the inbox.
                guard outcome != .unknown, pending.code == "changed" else { return }
                choosesFor = mac.pairing
                // It opens again where it was, but not when the user has gone
                // somewhere else or has begun something else.
                if app.router.route == before {
                    ask(for: mac, in: column)
                    try? await Task.sleep(for: .milliseconds(80))
                    if comeback == nil { return }
                    comeback = nil
                }
                app.toaster.show(text.isEmpty ? "这个会话换了目录，没有新建" : "这个会话换了目录，任务没有开始。文字还在“新任务”里", symbol: "exclamationmark.triangle",
                                 in: app.router.route.session == nil ? .inbox : .session)
            }
        }
        return nil
    }

    /// What an assistant starts with when nothing is chosen here, in words.
    func macEngine(_ kind: AgentKind) -> String {
        guard let start = mac.look?.start(kind) else { return "用它在 Mac 上的设置" }
        let choice = EngineChoice(model: start.model, effort: start.effort).named(engines.models[kind])
        return choice.isEmpty ? "由 \(Words.agent(kind)) 自己决定" : "Mac 上定的是 \(choice.words("默认模型"))"
    }

    /// What holding the key of a new task starts: the last assistant in the last folder.
    /// Nil when it cannot start now, or when the folder has to be chosen again.
    var quick: QuickStart.Plan? {
        let mac = mac
        guard mac.accepts, !mustChoose else { return nil }
        let last = defaults.string(forKey: "lastAssistant").flatMap(AgentKind.init(rawValue:)) ?? .claude
        let folders = Self.folders(mac.sessions), folder = Self.start(folders, sessions: mac.sessions, here: nil, last: lastFolder)
        // Without looking, somebody means the folder of the last time. When that is not open any more, or
        // when nobody can say which one it is, the panel asks.
        guard !Self.isLost(lastFolder, folders), Self.unclear(folder, mac.sessions).isEmpty else { return nil }
        let kind = agent == .shell ? last : agent
        let choice = engines(of: mac).choice(for: kind)
        return QuickStart.Plan(kind: kind, folder: folder, access: access(for: kind, on: mac), engine: choice.words(), mac: macs.several ? macs.title(mac) : nil,
                               pairing: mac.pairing, choice: choice)
    }

    /// Goes on with an old conversation, and shows its session when the user has not
    /// gone somewhere else meanwhile. There is something to read first, so no keyboard.
    /// `access`: what the list said when the finger came down.
    func resume(_ chat: PastChat, on mac: AppStore, access: LaunchAccess, app: AppModel) async -> Pending {
        let before = app.router.route, era = app.era
        let pending = mac.resume(chat, access: access)
        Haptic.send.play()
        let item = Item(pairing: mac.pairing, kind: chat.agent, folder: chat.folder, text: "", title: chat.title, mac: macs.several ? macs.title(mac) : nil)
        items.append(item)
        let outcome = await pending.outcome()
        items.removeAll { $0.id == item.id }
        guard outcome == .done, item.pairing == mac.pairing, era == app.era, let id = pending.id, app.router.route == before else { return pending }
        // Busy: only the terminal is there. It says itself what is wrong.
        app.router.open(id, isShell: pending.code == "busy" ? nil : false)
        if pending.code == "busy" { app.toaster.show("\(Words.agent(chat.agent)) 没有启动，先开好了终端", symbol: "exclamationmark.triangle", in: .session) }
        return pending
    }

    /// The keyboard for the first words, once the inbox knows who gets them. Not
    /// when the user has gone somewhere else meanwhile.
    private func write(in id: SessionID, on mac: AppStore, app: AppModel) async {
        let pairing = mac.pairing, era = app.era
        for _ in 0..<100 {
            guard pairing == mac.pairing, era == app.era, app.router.route.session == id else { return }
            if mac.sessions.contains(where: { $0.id == id }) { app.router.wantsKeyboard = id; return }
            try? await Task.sleep(for: .milliseconds(50))
        }
    }

    /// The Mac may find out later that the assistant was not ready.
    private func watch(_ pending: Pending, id: SessionID, on mac: AppStore, app: AppModel) async {
        let pairing = mac.pairing, era = app.era
        for _ in 0..<80 {
            guard pairing == mac.pairing, era == app.era else { return }
            if pending.notSent {
                let asks = mac.sessions.first { $0.id == id }?.prompt?.options.isEmpty == false
                app.toaster.show(asks ? "先回答它的问题，你的话留在输入框里" : "助手还没准备好，文字留在输入框里。到终端看看它在等什么",
                                 in: app.router.route.session == id ? .session : .inbox)
                return
            }
            try? await Task.sleep(for: .milliseconds(500))
        }
    }

    nonisolated static let unclear = "没有收到 Mac 的回音。先看看列表里有没有它，免得做两遍"

    nonisolated static let closed = "那个目录的会话刚刚关掉了，换一个目录再发"
    nonisolated static let moved = "这个会话换了目录，请重新选"

    /// The Mac found another folder than the one on the screen. Nothing starts
    /// before the user has chosen again.
    var mustChoose: Bool { choosesFor == mac.pairing }
    func chose() { if choosesFor != nil { choosesFor = nil } }
    /// The next Mac has nothing to do with it.
    private var choosesFor: UUID?

    /// The column in which a panel is asked to open again.
    private(set) var comeback: Column?
    @ObservationIgnored private weak var asked: AppStore?
    private func ask(for mac: AppStore, in column: Column) {
        asked = mac
        comeback = column
    }
    /// It opens now, for this Mac.
    @discardableResult func resume() -> AppStore? {
        comeback = nil
        return asked
    }
    /// Opens the panel, from a place that does not have it.
    func openPanel(for kind: AgentKind, on mac: AppStore, in column: Column) {
        agent = kind
        ask(for: mac, in: column)
        Task {
            try? await Task.sleep(for: .milliseconds(80))
            comeback = nil
        }
    }

    /// Everything that did not become a session, with its text.
    var problems: [Problem] {
        macs.launchIssues.map { issue in
            var reason = Self.unclear
            if case .failed(let text) = issue.delivery { reason = text }
            // The task was to start next to a session that does not exist any more.
            if reason.contains("已不存在"), let ref = issue.ref, !macs.sessions.contains(where: { $0.id == ref }) { reason = Self.closed }
            return Problem(id: issue.id, kind: issue.kind, like: issue.ref, text: issue.text ?? "", reason: reason, access: issue.access, title: issue.title)
        }
    }

    struct Problem: Identifiable, Equatable {
        var id: String
        var kind: AgentKind
        var like: SessionID?
        var text: String
        var reason: String
        var access: LaunchAccess?
        /// Name of the old conversation that did not open.
        var title: String?
        /// The session may exist on the Mac all the same.
        var isUnclear: Bool { reason == Launches.unclear }
    }

    /// Only tasks for Macs that are still there.
    var running: [Item] {
        let kept = items.filter { item in macs.all.contains { $0.pairing == item.pairing } }
        return kept + macs.all.flatMap { mac in
            mac.restoredStarts.sorted { $0.value.madeAt < $1.value.madeAt }.map { nonce, launch in
                Item(id: nonce, pairing: mac.pairing, kind: launch.kind, like: launch.ref, folder: launch.path ?? "",
                     text: launch.text ?? "", title: launch.title, mac: macs.several ? macs.title(mac) : nil, checking: true)
            }
        }
    }

    func dismiss(_ problem: Problem) { macs.dismissLaunchIssue(problem.id) }

    /// Gives the text back to the panel, with the assistant and the way to start
    /// that were chosen for it. The core moves it in one step.
    /// The Mac that has the text now. Nil: it could not be moved and stands where it was.
    @discardableResult func take(_ problem: Problem) -> AppStore? {
        guard let mac = macs.recoverLaunchIssue(problem.id) else { return nil }
        target = mac.scope
        agent = problem.kind
        if let access = problem.access { self.access = access }
        return mac
    }

    func owner(of problem: Problem) -> AppStore? { macs.owner(ofIssue: problem.id) }

    // MARK: Folders

    struct Folder: Identifiable, Hashable {
        var name: String
        /// A session in that folder. nil means the home folder of the Mac.
        var like: SessionID?
        /// The whole way to it, home as “~”. nil when the Mac did not say it.
        var path: String?
        /// The same as the Mac sent it, also when it was cut. It goes back with the order.
        var sent: String?
        var folderKey: String?
        /// Written next to the name when several folders are called the same.
        var parent: String?
        var id: String { like ?? "home" }
        /// The Mac calls it the same.
        var title: String { like == nil || name == "~" ? "主目录" : name }
        /// The same where there is no second line: “shop/api”.
        var told: String { parent.map { "\($0)/\(title)" } ?? title }
        static let home = Folder(name: "默认目录", like: nil)

        init(name: String, like: SessionID?, path: String? = nil, folderKey: String? = nil, parent: String? = nil) {
            self.name = name
            self.like = like
            self.path = path
            self.folderKey = folderKey
            sent = path
            self.parent = parent
        }

        init(_ card: SessionCard) {
            // A way that was cut at the front could belong to two folders.
            self.init(name: card.folder, like: card.id, path: card.path.flatMap { $0.isEmpty || $0.hasPrefix("…") ? nil : $0 })
            sent = card.path
            folderKey = card.folderKey
        }

        func isSame(as other: Folder) -> Bool { name == other.name && path == other.path && folderKey == other.folderKey }
    }

    /// The folders of the sessions that exist, latest first. A task can only start
    /// where the Mac has a session, or at home. Pure, tested.
    nonisolated static func folders(_ sessions: [SessionCard]) -> [Folder] {
        var folders: [Folder] = []
        for card in sessions.sorted(by: { ($0.lastAt ?? $0.stateAt) > ($1.lastAt ?? $1.stateAt) }) where !card.folder.isEmpty && card.folder != "~" {
            let next = Folder(card)
            // Clipped folders still need the session submenu to tell them apart.
            if !folders.contains(where: { $0.name == next.name && $0.path == next.path }) { folders.append(next) }
        }
        for index in folders.indices {
            let equal = folders.indices.filter { $0 != index && folders[$0].name == folders[index].name }.compactMap { folders[$0].path }
            if !equal.isEmpty, let path = folders[index].path { folders[index].parent = parent(path, besides: equal) }
        }
        return folders + [.home]
    }

    /// The last task started in a folder that no session is in now. Pure, tested.
    nonisolated static func isLost(_ last: Folder?, _ folders: [Folder]) -> Bool { last.map { last in !folders.contains(where: last.isSame) } ?? false }

    /// As much of the way as it takes to tell it from the others: “a”, or “a/src”
    /// when both parents are called src.
    nonisolated static func parent(_ path: String, besides others: [String]) -> String {
        func ways(_ path: String) -> [Substring] { path.split(separator: "/").dropLast() }
        let own = ways(path), rest = others.map(ways)
        for count in 1..<max(2, own.count) where !rest.contains(where: { $0.suffix(count) == own.suffix(count) }) {
            return own.suffix(count).joined(separator: "/")
        }
        return own.joined(separator: "/")
    }

    /// Where the user is, then where the last task started, then the latest.
    /// Asked once, when the panel opens. Pure, tested.
    nonisolated static func start(_ folders: [Folder], sessions: [SessionCard], here: SessionID?, last: Folder?) -> Folder {
        func beside(_ id: SessionID?, _ isRight: (Folder) -> Bool) -> Folder? {
            guard let id, let card = sessions.first(where: { $0.id == id }), !card.folder.isEmpty else { return nil }
            var folder = Folder(card)
            guard isRight(folder) else { return nil }
            folder.parent = folders.first(where: folder.isSame)?.parent
            return folder
        }
        if let folder = beside(here, { _ in true }) { return folder }
        if let last {
            if let folder = beside(last.like, last.isSame) ?? folders.first(where: last.isSame) { return folder }
        }
        return folders.first ?? .home
    }

    /// Sessions that may stand in different folders of this name, latest first.
    /// Empty when the Mac says where they are, or when there is only one.
    /// The session then says which folder is meant. Pure, tested.
    nonisolated static func unclear(_ folder: Folder, _ sessions: [SessionCard]) -> [SessionCard] {
        guard folder.like != nil, folder.path == nil else { return [] }
        let equal = sessions.filter { $0.folder == folder.name && Folder($0).path == nil }
        return equal.count < 2 ? [] : equal.sorted { ($0.lastAt ?? $0.stateAt) > ($1.lastAt ?? $1.stateAt) }
    }

    /// False when the session was closed or went to another folder. The task would
    /// start somewhere else then. Pure, tested.
    nonisolated static func isThere(_ folder: Folder, _ sessions: [SessionCard]) -> Bool {
        guard let like = folder.like else { return true }
        return sessions.first { $0.id == like }.map { folder.isSame(as: Folder($0)) && folder.sent == $0.path } ?? false
    }

    /// Folders for typed letters: the beginning of a name counts more than its middle. Pure, tested.
    nonisolated static func find(_ text: String, in folders: [Folder]) -> [Folder] {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return folders }
        // Somebody may paste a whole path.
        let name = text.split(separator: "/").last.map(String.init) ?? text
        let options: String.CompareOptions = [.caseInsensitive, .diacriticInsensitive]
        let hits = folders.filter { $0.title.range(of: name, options: options) != nil }
        let first = hits.filter { $0.title.range(of: name, options: options.union(.anchored)) != nil }
        let list = first + hits.filter { hit in !first.contains(hit) }
        guard text.contains("/") else { return list }
        let way = text.hasSuffix("/") ? String(text.dropLast()) : text
        let exact = list.filter { $0.path?.range(of: way, options: options.union([.anchored, .backwards])) != nil }
        return exact.isEmpty ? list : exact
    }
}

/// A task that has no session yet, in the inbox.
struct LaunchRow: View {
    let launch: Launches.Item
    var body: some View {
        HStack(alignment: .top, spacing: Space.m) {
            AnimalView(kind: launch.kind, pose: .a)
            VStack(alignment: .leading, spacing: 1) {
                Text(launch.title ?? (launch.text.isEmpty ? Words.agent(launch.kind) : RowText.flat(launch.text))).role(.name).foregroundStyle(Tone.ink).lines(1)
                Text(launch.checking ? "正在向 \(launch.mac ?? "Mac") 核对" : "正在 \(launch.mac ?? "Mac") 上\(launch.title == nil ? "新建" : "打开")").role(.live).foregroundStyle(Tone.dim)
                if !launch.folder.isEmpty {
                    Text("\(Words.agent(launch.kind)) 在 \(launch.like == nil && launch.title == nil ? Launches.Folder.home.title : launch.folder)").role(.note).foregroundStyle(Tone.quiet).lines(1)
                }
            }
            Spacer(minLength: 0)
            MarkView(mark: .working).padding(.top, 3)
        }
        .padding(.vertical, Space.m).padding(.horizontal, Margin.text)
        .accessibilityElement(children: .combine).accessibilityIdentifier("launching")
    }
}

/// A task that did not become a session. Its text is never lost.
struct LaunchProblemCard: View {
    let problem: Launches.Problem
    let putBack: (AppStore) -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: problem.kind, pose: .rest)
                VStack(alignment: .leading, spacing: 2) {
                    if let title = problem.title {
                        Text(problem.isUnclear ? "不确定「\(title)」有没有打开" : "「\(title)」没有打开").role(.name).foregroundStyle(Tone.ink).lines(2)
                    } else {
                        Text(problem.isUnclear ? "不确定新任务有没有建好" : "新任务没有建好").role(.name).foregroundStyle(Tone.ink)
                    }
                    Text(problem.reason).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
                }
            }
            if !problem.text.isEmpty { Text(problem.text).role(.said).foregroundStyle(Tone.ink).lines(4) }
            HStack(spacing: Space.s) {
                Button("知道了") { Motion.move.run { app.launches.dismiss(problem) } }.buttonStyle(.pill(.raised)).accessibilityIdentifier("launchDismiss")
                if !problem.text.isEmpty {
                    Button("改一改再发") { if let mac = Motion.move.run({ app.launches.take(problem) }) { putBack(mac) } }.buttonStyle(.pill(.ink)).accessibilityIdentifier("launchPutBack")
                } else if problem.title != nil {
                    Button("再找找") {
                        let mac = app.launches.owner(of: problem)
                        Motion.move.run { app.launches.dismiss(problem) }
                        app.history.show(in: .inbox, of: mac)
                    }.buttonStyle(.pill(.ink)).accessibilityIdentifier("launchHistory")
                }
            }
        }
        .padding(Space.l)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.card))
        .accessibilityElement(children: .contain).accessibilityIdentifier("launchProblem")
    }
}

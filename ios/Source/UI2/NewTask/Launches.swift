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
        /// As it is called on the screen.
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
    /// The draft for the bar at the bottom of the inbox: the one with which the panel opens.
    var draftLine: String? {
        // Words for another assistant that nobody has touched are no draft yet.
        let isHanded = handed.map { $0.draft == mac.task?.id && $0.text == draft } ?? false
        let line = RowText.flat(isBlank(mac) || isHanded ? mac.otherTasks.first?.text ?? "" : draft)
        return line.isEmpty ? nil : line
    }
    private func isBlank(_ mac: AppStore) -> Bool { mac.taskDraft.allSatisfy(\.isWhitespace) }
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
    /// one. It counts before the session that is open. A text that waits stays on its Mac, with its folder and its
    /// assistant. Otherwise a task from inside of a session begins on its Mac.
    /// `isNamed`: the user has named this session for it. A text that was put aside is not brought back for that.
    func begin(on owner: AppStore?, from id: SessionID?, isNamed: Bool = false) {
        if let owner { target = owner.scope }
        else if let id, isBlank(mac) { turn(to: macs.of(id)) }
        // From now on it is this one, also when another session comes to the front meanwhile.
        else { target = mac.scope }
        if !isNamed, isBlank(mac), let next = mac.otherTasks.first { mac.changeTasks { $0.bringTask(next.id) } }
        takeUp()
    }

    // MARK: Drafts

    /// The assistant of the text that is in the panel now.
    private func takeUp() {
        if !isBlank(mac), let plan = mac.taskPlan { agent = plan.kind }
    }

    /// What the text is meant for now. Nil: no folder is chosen, and the one from before stays in mind.
    func mean(_ folder: Folder?) {
        let mac = mac, old = mac.taskPlan
        guard !isBlank(mac) else { if old != nil { mac.taskPlan = nil }; return }
        guard agent != .shell else { return }
        let plan = TaskPlan(kind: agent, place: folder?.place ?? old?.place, engine: engine(for: agent))
        if plan != old { mac.taskPlan = plan }
    }

    /// Model and effort for the text in the panel, as they were chosen for it. Else what this phone uses.
    func engine(for kind: AgentKind, on other: AppStore? = nil) -> EngineChoice {
        let mac = other ?? mac, engines = engines(of: mac)
        guard let plan = mac.taskPlan, plan.kind == kind, let own = plan.engine else { return engines.choice(for: kind) }
        return engines.fitting(own, for: kind)
    }
    func choose(_ engine: EngineChoice, for kind: AgentKind) {
        engines.choose(engine, for: kind)
        if mac.taskPlan?.kind == kind { mac.taskPlan?.engine = engine }
    }

    /// A text that waits beside the one in the panel.
    struct Other: Identifiable, Hashable {
        /// Nil: it stands in the panel of another Mac.
        var draft: TaskDraft.ID?
        var mac: String
        var line: String
        var note: String
        var id: String { mac + (draft ?? "now") }
    }
    var others: [Other] {
        let now = mac
        return macs.all.flatMap { one -> [Other] in
            let owner = macs.several ? macs.title(one) : nil
            func other(_ text: String, _ plan: TaskPlan?, _ id: String?) -> Other {
                let place = plan?.place.map { Folder($0).title }
                let note = [plan.map { Words.agent($0.kind) + (place.map { " 在 " + $0 } ?? "") }, owner]
                return Other(draft: id, mac: one.scope, line: RowText.flat(text), note: note.compactMap { $0 }.joined(separator: "，"))
            }
            return (one === now || isBlank(one) ? [] : [other(one.taskDraft, one.taskPlan, nil)]) + one.otherTasks.map { other($0.text, $0.plan, $0.id) }
        }
    }

    /// It stands in the panel now, and the one from there waits.
    func bring(_ other: Other) {
        guard let next = macs.all.first(where: { $0.scope == other.mac }), !next.isRestoring else { return }
        if let id = other.draft { guard next.changeTasks({ $0.bringTask(id) }) else { return } }
        target = next.scope
        chose()
        takeUp()
    }

    /// An empty panel, and the text waits.
    func putAside() { mac.changeTasks { $0.putTaskAside() } }

    /// The text goes to the Mac of the session that was named, whatever waits there.
    func move(to next: AppStore) {
        let old = mac
        guard old !== next, !next.isRestoring, let task = old.task, send(task, from: old, to: next) else { return }
        target = next.scope
        chose()
    }

    /// First it lies there, then it goes here. A crash in between leaves two, never none.
    /// The folder belongs to the other Mac, so what it was meant for does not go along.
    private func send(_ task: TaskDraft, from old: AppStore, to next: AppStore) -> Bool {
        guard next.changeTasks({
            if $0.task != task { $0.takeUpTask(TaskDraft(id: task.id, text: task.text)) }
        }) else { return false }
        old.changeTasks { $0.dropTask(task.id, saying: task.text) }
        if handed?.draft == task.id { handed?.mac = next.scope }
        return true
    }

    /// The words for another assistant as they were put there, the Mac where they lie now, and the own
    /// draft that had to make room for them, on its Mac.
    private struct Handed {
        let draft: TaskDraft.ID, text: String
        var mac: String
        let home: String, aside: TaskDraft.ID?
    }
    @ObservationIgnored private var handed: Handed?
    /// Where somebody was the last time while walking through the folders of a Mac.
    @ObservationIgnored var walked: [String: String] = [:]

    /// Somebody else is to go on with this session. The text stands in the panel, and nothing starts by itself.
    func handOn(_ text: String, from card: SessionCard) -> AppStore? {
        let mac = macs.of(card.id), last = defaults.string(forKey: "lastAssistant").flatMap(AgentKind.init(rawValue:))
        guard !mac.isRestoring, let kind = ([last] + [.claude, .codex, .agy]).compactMap({ $0 }).first(where: { $0 != card.agent && $0 != .shell }) else { return nil }
        let words = TaskDraft(text: text, plan: TaskPlan(kind: kind, place: Folder(card).place, engine: engines(of: mac).choice(for: kind))), own = mac.task?.id
        guard mac.changeTasks({ $0.takeUpTask(words) }) else { return nil }
        handed = Handed(draft: words.id, text: text, mac: mac.scope, home: mac.scope, aside: own)
        chose()
        return mac
    }

    /// The panel closes. A text for another assistant that nobody has touched leaves nothing behind.
    func end() {
        guard let handed else { return }
        self.handed = nil
        // Another Mac may be the one in the panel by now.
        func lies(on mac: AppStore) -> Bool { ([mac.task].compactMap { $0 } + mac.otherTasks).contains { $0.id == handed.draft && $0.text == handed.text } }
        if let mac = macs.all.first(where: { $0.scope == handed.mac }), lies(on: mac) { mac.changeTasks { $0.dropTask(handed.draft, saying: handed.text) } }
        if let own = handed.aside, let mac = macs.all.first(where: { $0.scope == handed.home }), isBlank(mac) { mac.changeTasks { $0.bringTask(own) } }
    }

    /// What was written goes along, unless something is waiting there already. That one comes with
    /// its own assistant, before anything of this one could be saved with it.
    func turn(to next: AppStore) {
        let old = mac
        guard !next.isRestoring else { return }
        target = next.scope
        guard old !== next else { return }
        choosesFor = nil
        guard let task = old.task else { return takeUp() }
        if let waiting = next.task, waiting != task {
            if waiting.id == task.id { next.changeTasks { $0.taskID = UUID().uuidString } }
            return takeUp()
        }
        _ = send(task, from: old, to: next)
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
        handed = nil
        walked = [:]
    }

    /// The Mac is forgotten: not even the name of its folder is left.
    func leave(_ mac: AppStore) {
        walked[mac.scope] = nil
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

    nonisolated static func name(_ access: LaunchAccess) -> String { access == .full ? "完全放行" : "按需询问" }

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
        return place.like == nil && place.path == nil ? .home : Folder(name: place.name, like: place.like, path: place.path, folderKey: place.folderKey)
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
    /// `again`: the second and last time, because the Mac had a new name for the same folder.
    func start(_ kind: AgentKind, in chosen: Folder, on shown: AppStore? = nil, from column: Column = .inbox, usesDraft: Bool = true,
               access said: LaunchAccess? = nil, engine: EngineChoice? = nil, confirmed: FirstCommand? = nil, again: Bool = false, app: AppModel) -> String? {
        let mac = shown ?? mac
        guard choosesFor != mac.pairing, let folder = Self.now(chosen, mac.sessions, recent: mac.recentFolders) else {
            mustChoose(on: mac, because: Self.moved)
            return Self.moved
        }
        // Without a task the session is only opened, and the first words follow there.
        let isBlank = !usesDraft || mac.taskDraft.allSatisfy(\.isWhitespace), text = kind == .shell || isBlank ? "" : mac.taskDraft
        if !text.isEmpty, let question = question(kind, on: mac), question != confirmed {
            return "请先确认是否发送 \(question.command.name)"
        }
        let before = app.router.route, era = app.era, since = ContinuousClock.now, line = mac.line, draft = text.isEmpty ? nil : mac.task?.id
        /// It is in the panel again, as it was ordered.
        func isBack() -> Bool { text.isEmpty || mac.task?.id == draft }
        let access = said ?? access(for: kind, on: mac), engine = kind == .shell ? EngineChoice() : engine ?? self.engine(for: kind, on: mac)
        let plan = TaskPlan(kind: kind, place: folder.place, engine: kind == .shell ? nil : engine), words = text.isEmpty ? nil : text
        let pending: Pending
        if let recent = folder.isRecent ? Self.recent(folder, in: mac.recentFolders) : nil {
            pending = mac.launch(kind, in: recent, text: words, access: access, engine: engine, plan: plan)
        } else {
            pending = mac.launch(kind, like: folder.like, path: folder.sent, folderKey: folder.folderKey, text: words, access: access, engine: engine, plan: plan)
        }
        if case .rejected(let reason) = pending.state {
            Haptic.failure.play()
            guard pending.code == "changed" else { return reason }
            mustChoose(on: mac, because: Self.moved)
            return Self.moved
        }
        if !again { Haptic.send.play() }
        // It is somebody's order now, and may come back.
        if let draft, handed?.draft == draft { handed = nil }
        if isBlank, usesDraft { mac.taskDraft = "" }
        remember(folder, on: mac)
        let item = Item(pairing: mac.pairing, kind: kind, folder: folder.title, text: text, mac: macs.several ? macs.title(mac) : nil)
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
                // The Mac has made new names for its folders, and nothing was created. The same one again, once,
                // and only at once and on the same connection: after a gap somebody may have gone on without it.
                if outcome != .unknown, pending.code == "gone", folder.isRecent, !again, line == mac.line, since.duration(to: .now) < .seconds(5), await mac.loadFolders(),
                   line == mac.line, item.pairing == mac.pairing, era == app.era, isBack(), text.isEmpty || mac.taskDraft == text,
                   start(kind, in: folder, on: mac, from: column, usesDraft: !text.isEmpty, access: access, engine: engine, confirmed: confirmed, again: true, app: app) == nil { return }
                Haptic.failure.play()
                // The session stood in another folder, or the folder is not there any more. The core has put
                // the text back. Everything else has an issue in the inbox.
                let isLost = folder.isRecent && ["folder_gone", "gone"].contains(pending.code)
                guard outcome != .unknown, pending.code == "changed" || isLost else { return }
                let what = !isLost ? "这个会话换了目录" : pending.code == "gone" ? "没有找到 \(folder.told) 这个目录" : "\(folder.told) 这个目录不在了"
                // A newer text in the panel has a folder of its own, and nothing is wrong with that one.
                if isBack() { mustChoose(on: mac, because: what + "，请重新选") } else { lostReason = what + "，请重新选" }
                // It opens again where it was, but not when the user has gone
                // somewhere else or has begun something else.
                if app.router.route == before {
                    ask(for: mac, in: column, with: draft)
                    try? await Task.sleep(for: .milliseconds(80))
                    if comeback == nil { return }
                    comeback = nil
                }
                app.toaster.show(text.isEmpty ? what + "，没有新建" : what + "，任务没有开始。文字还在“新任务”里", symbol: "exclamationmark.triangle",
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
        let folders = Self.folders(mac.sessions, recent: mac.knowsFolders ? mac.recentFolders : [])
        let folder = Self.start(folders, sessions: mac.sessions, here: nil, last: lastFolder)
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
                // They are in the editor, or beside it when somebody writes there already.
                app.toaster.show(asks ? "第一句还没发出，先回答它的问题" : "第一句还没发出，助手没准备好。到终端看看它在等什么",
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
    private func mustChoose(on mac: AppStore, because reason: String) {
        lostReason = reason
        choosesFor = mac.pairing
    }
    /// Why, in words.
    private(set) var lostReason = Launches.moved
    /// The next Mac has nothing to do with it.
    private var choosesFor: UUID?

    /// The column in which a panel is asked to open again.
    private(set) var comeback: Column?
    @ObservationIgnored private weak var asked: AppStore?
    @ObservationIgnored private var returned: TaskDraft.ID?
    private func ask(for mac: AppStore, in column: Column, with draft: TaskDraft.ID? = nil) {
        asked = mac
        returned = draft
        comeback = column
    }
    /// It opens now, for this Mac, with the text that came back.
    @discardableResult func resume() -> AppStore? {
        comeback = nil
        if let mac = asked, let returned, mac.otherTasks.contains(where: { $0.id == returned }),
           mac.changeTasks({ $0.bringTask(returned) }) { choosesFor = mac.pairing }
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
                Item(id: nonce, pairing: mac.pairing, kind: launch.kind,
                     folder: launch.plan?.place.map { Folder($0).title } ?? launch.path ?? (launch.ref == nil && launch.title == nil ? Folder.home.title : ""),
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
        /// The Mac's own word for one from before, on this connection. It is never kept.
        var ref: String?
        var id: String { like ?? ref ?? path ?? "home" }
        /// The same for every session in it, where that can be known.
        var key: String { path ?? id }
        var isHome: Bool { like == nil && path == nil }
        /// The Mac knows it from an old conversation. Nobody has to be there.
        var isRecent: Bool { like == nil && path != nil }
        /// The Mac calls it the same.
        var title: String { isHome || name == "~" ? "主目录" : name }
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

        init(_ recent: RecentFolder) {
            self.init(name: recent.name, like: nil, path: recent.path)
            ref = recent.ref
        }

        init(_ place: TaskPlan.Place) {
            self.init(name: place.name, like: place.like, path: place.path, folderKey: place.folderKey)
            sent = place.sent
        }
        var place: TaskPlan.Place { TaskPlan.Place(name: name, like: like, path: path, sent: sent, folderKey: folderKey) }

        /// Of a folder from before only the whole way is known.
        func isSame(as other: Folder) -> Bool {
            guard name == other.name, path == other.path else { return false }
            // A way that was cut can belong to two folders.
            if path?.hasPrefix("…") == true { return ref != nil && ref == other.ref }
            return folderKey == other.folderKey || isRecent || other.isRecent
        }

        /// This way as it is written, or only its end.
        fileprivate func isAt(_ way: String) -> Bool {
            guard let path else { return false }
            let isWhole = way.hasPrefix("~") || way.hasPrefix("/")
            return path.compare(way, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame
                || !isWhole && path.range(of: "/" + way, options: [.caseInsensitive, .diacriticInsensitive, .anchored, .backwards]) != nil
        }
    }

    /// The folders of the sessions that exist, latest first, then home, then those that
    /// the Mac knows from before. A task can only start there. Pure, tested.
    nonisolated static func folders(_ sessions: [SessionCard], recent: [RecentFolder] = []) -> [Folder] {
        var folders: [Folder] = []
        for card in sessions.sorted(by: { ($0.lastAt ?? $0.stateAt) > ($1.lastAt ?? $1.stateAt) }) where !card.folder.isEmpty && card.folder != "~" {
            let next = Folder(card)
            // Clipped folders still need the session submenu to tell them apart.
            if !folders.contains(where: { $0.name == next.name && $0.path == next.path }) { folders.append(next) }
        }
        let open = folders.count
        for one in recent where one.path != "~" && !one.name.isEmpty && !one.path.isEmpty {
            let next = Folder(one)
            // A session there may say only the end of its way.
            if !folders[..<open].contains(where: { $0.isSame(as: next) || one.open == true && $0.path == nil && $0.name == next.name }) { folders.append(next) }
        }
        for index in folders.indices {
            let equal = folders.indices.filter { $0 != index && folders[$0].name == folders[index].name }.compactMap { folders[$0].path }
            if !equal.isEmpty, let path = folders[index].path { folders[index].parent = parent(path, besides: equal) }
        }
        folders.insert(.home, at: open)
        return folders
    }

    /// The same folder as the Mac can be told of it now: by the session that was meant, by another one
    /// there, or by a conversation from before. Nil: nobody can say where it is. Pure, tested.
    nonisolated static func now(_ folder: Folder, _ sessions: [SessionCard], recent: [RecentFolder] = []) -> Folder? {
        if folder.isRecent ? self.recent(folder, in: recent) != nil : isThere(folder, sessions) { return folder }
        guard folder.path != nil else { return nil }
        return folders(sessions).first(where: folder.isSame) ?? self.recent(folder, in: recent).map { Folder($0) }
    }

    /// The Mac's word for it: the one that was chosen, or after a new start of the Mac the only one with
    /// this way. Two that look the same are not guessed between. Pure, tested.
    nonisolated static func recent(_ folder: Folder, in list: [RecentFolder]) -> RecentFolder? {
        let same = list.filter { $0.path == folder.path }
        return same.first { $0.ref == folder.ref } ?? (same.count == 1 && folder.path?.hasPrefix("…") == false ? same[0] : nil)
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
        var hits = folders.filter { $0.title.range(of: name, options: options) != nil }
        // “shop” finds the api that is in shop.
        if hits.isEmpty { hits = folders.filter { $0.parent?.range(of: name, options: options) != nil } }
        let first = hits.filter { $0.title.range(of: name, options: options.union(.anchored)) != nil }
        let list = first + hits.filter { hit in !first.contains(hit) }
        guard isWay(text) else { return list }
        let exact = at(text, in: list)
        return exact.isEmpty ? list : exact
    }

    /// The folders that a written or pasted way leads to. The home of the Mac is told as “~”, and nobody says
    /// here whose it is: “/Users/anna” stands for it only when nothing is called as it was written. Pure, tested.
    nonisolated static func at(_ text: String, in folders: [Folder]) -> [Folder] {
        var way = text.trimmingCharacters(in: .whitespacesAndNewlines)
        while way.count > 1, way.hasSuffix("/") { way.removeLast() }
        let written = folders.filter { $0.isAt(way) }
        let parts = way.split(separator: "/", omittingEmptySubsequences: false)
        guard written.isEmpty, parts.count > 2, parts[0].isEmpty, parts[1].lowercased() == "users", !parts[2].isEmpty, parts[2].lowercased() != "shared" else { return written }
        let home = (["~"] + parts.dropFirst(3)).joined(separator: "/")
        return folders.filter { $0.isAt(home) }
    }

    /// A path and not a name.
    nonisolated static func isWay(_ text: String) -> Bool { text.contains("/") }

    /// Which line Return may take: the only one, and for a path only the one that is there. A folder
    /// that is just called the same has to be tapped. Pure, tested.
    nonisolated static func certain(_ text: String, in lines: [Folder]) -> Folder? {
        let sure = isWay(text) ? at(text, in: lines) : lines
        return sure.count == 1 ? sure[0] : nil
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
                    Text("\(Words.agent(launch.kind)) \(Words.at(launch.folder))").role(.note).foregroundStyle(Tone.quiet).lines(1)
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
                // These words stand nowhere else. Putting the card away keeps them for the next task.
                Button(problem.text.isEmpty ? "知道了" : "存成草稿") {
                    Motion.move.run { if problem.text.isEmpty { app.launches.dismiss(problem) } else { app.launches.take(problem) } }
                }
                .buttonStyle(.pill(.raised)).accessibilityIdentifier("launchDismiss")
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

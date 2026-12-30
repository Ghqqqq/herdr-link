import SwiftUI

/// The page 设置: this phone, its Macs, what new sessions start with, and the look of a Mac.
struct SettingsPanel: View {
    let usage: () -> Void
    let link: (AppStore) -> Void
    let forget: (AppStore) -> Void
    let add: () -> Void
    @Environment(AppModel.self) private var app
    /// The page of one of several Macs.
    @State private var opened: AppStore?
    @State private var editing: Editing?
    @State private var editsPhrases = false
    @State private var isDenied = false

    private struct Editing: Equatable {
        var kind: AgentKind
        var mac: AppStore
        static func == (a: Editing, b: Editing) -> Bool { a.kind == b.kind && a.mac === b.mac }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Space.xxl) {
                phone
                if app.store.several { macs } else { single(app.store.all[0]) }
            }
            .padding(.bottom, Space.xl)
        }
        .scrollIndicators(.hidden)
        .motion(.strip, value: app.mac.isOffered)
        .accessibilityHidden(editing != nil || editsPhrases || opened != nil)
        .overlay {
            if editsPhrases {
                VStack(alignment: .leading, spacing: 0) {
                    BackLine(title: "常用语", id: "phrasesBack") { editsPhrases = false }
                    PhrasesEditor()
                }
                .background(Tone.surface).transition(.opacity)
            }
        }
        .motion(.strip, value: editsPhrases)
        .overlay {
            if let opened, app.store.all.contains(where: { $0 === opened }) {
                MacPage(mac: opened, link: { link(opened) }, forget: { forget(opened) }, edit: { editing = Editing(kind: $0, mac: opened) }) { self.opened = nil }
                    .accessibilityHidden(editing != nil).transition(.opacity)
            }
        }
        .motion(.strip, value: opened.map { ObjectIdentifier($0) })
        .overlay {
            if let editing, app.settings(of: editing.mac).isOffered { StartPage(kind: editing.kind, mac: editing.mac) { self.editing = nil }.transition(.opacity) }
        }
        .motion(.strip, value: editing)
        .task(id: app.store.all.map(\.accepts)) {
            for mac in app.store.all where mac.accepts {
                await mac.askLook()
                for kind in [AgentKind.claude, .codex, .agy] { await app.launches.engines(of: mac).load(kind) }
            }
        }
    }

    private var phone: some View {
        @Bindable var phone = app.phone
        return SettingsGroup(title: "这台手机") {
            ChoiceRow(name: "外观", value: phone.look.rawValue, choices: PhoneSettings.Look.allCases.map { .init(id: $0.rawValue, label: $0.name) }, id: "look") {
                phone.look = .init(rawValue: $0) ?? .system
            }
            ChoiceRow(name: "壁纸", value: phone.paper.rawValue, choices: Wallpaper.Choice.allCases.map { .init(id: $0.rawValue, label: $0.name) }, id: "paper") {
                phone.paper = .init(rawValue: $0) ?? .mac
            }
            ChoiceRow(name: "天空", value: phone.sky.rawValue, choices: SceneModel.Choice.allCases.map { .init(id: $0.rawValue, label: $0.name) }, id: "sky") {
                phone.sky = .init(rawValue: $0) ?? .sessions
            }
            WayRow(name: "常用语", value: Phrases.summary(app.phone.phrases), id: "settingsPhrases") { editsPhrases = true }
            ChoiceRow(name: "通知", note: phone.notices.about, value: phone.notices.rawValue, choices: Herald.Choice.allCases.map { .init(id: $0.rawValue, label: $0.name) }, id: "notices") {
                phone.notices = .init(rawValue: $0) ?? .trouble
                Task { await app.herald.ask(); isDenied = await app.herald.isDenied() }
            }
            .task(id: app.isBehind) { isDenied = await app.herald.isDenied() }
            if isDenied {
                WayRow(name: "系统关掉了通知", value: "去打开", id: "noticesDenied") {
                    if let url = URL(string: UIApplication.openNotificationSettingsURLString) { UIApplication.shared.open(url) }
                }
            }
            Toggle(isOn: $phone.staysAwake) {
                VStack(alignment: .leading, spacing: 0) {
                    Text("后台保持最新").role(.nameRead).foregroundStyle(Tone.ink)
                    Text("有活在跑时，切走也一直连着，多用一点电").role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, Space.xs)
            }
                .tint(Tone.tint).padding(.trailing, 2).frame(minHeight: Size.bar).hairline().accessibilityIdentifier("staysAwake")
            Toggle(isOn: $phone.recordsSnags) {
                VStack(alignment: .leading, spacing: 0) {
                    Text("记录卡顿").role(.nameRead).foregroundStyle(Tone.ink)
                    Text("只记时间和环节，不含对话内容，只存在这台手机和你的 Mac 上。").role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, Space.xs)
            }
                .tint(Tone.tint).padding(.trailing, 2).frame(minHeight: Size.bar).hairline().accessibilityIdentifier("recordsSnags")
            Toggle(isOn: $phone.touches) { Text("触感").role(.nameRead).foregroundStyle(Tone.ink) }
                .tint(Tone.tint).padding(.trailing, 2).frame(minHeight: Size.bar).hairline().accessibilityIdentifier("touches")
        }
    }

    @ViewBuilder private func single(_ mac: AppStore) -> some View {
        let story = LinkStory(link: mac.steadyLink, waitingReason: mac.waitingReason, phone: .now, isDemo: mac.isDemo, embedded: mac.attemptingWay == .builtIn)
        VStack(spacing: 0) {
            WayRow(name: "连接", value: mac.usingWay?.label ?? story.title, id: "settingsLink") { link(mac) }
            WayRow(name: "额度", id: "settingsUsage", act: usage)
            if app.store.canAdd { WayRow(name: "添加一台 Mac", id: "settingsAdd", act: add) }
            if !mac.isDemo { WayRow(name: "忘记这台 Mac", id: "settingsForget") { forget(mac) } }
        }
        // Only what the Mac can take now. They stand last, so that nothing jumps when they go.
        if app.settings(of: mac).isOffered { MacDefaults(mac: mac) { editing = Editing(kind: $0, mac: mac) } }
    }

    private var macs: some View {
        SettingsGroup(title: "我的 Mac") {
            ForEach(Array(app.store.all.enumerated()), id: \.element.scope) { index, mac in
                WayRow(name: app.store.title(mac), value: MacWords.state(mac), id: "settingsMac-\(index)") { opened = mac }
            }
            if app.store.canAdd { WayRow(name: "添加一台 Mac", id: "settingsAdd", act: add) }
            WayRow(name: "额度", id: "settingsUsage", act: usage)
        }
    }
}

/// One of several Macs: its name, its connection, and what can be set there.
private struct MacPage: View {
    let mac: AppStore
    let link: () -> Void
    let forget: () -> Void
    let edit: (AgentKind) -> Void
    let done: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            BackLine(title: app.store.title(mac), id: "macBack", act: done)
            ScrollView {
                VStack(alignment: .leading, spacing: Space.xxl) {
                    VStack(spacing: 0) {
                        MacNameField(mac: mac)
                        WayRow(name: "连接", value: mac.usingWay?.label ?? MacWords.state(mac), id: "macLink", act: link)
                        WayRow(name: "忘记这台 Mac", id: "macForget", act: forget)
                    }
                    if app.settings(of: mac).isOffered { MacDefaults(mac: mac, edit: edit) }
                }
                .padding(.bottom, Space.xl)
            }
            .scrollIndicators(.hidden).scrollDismissesKeyboard(.interactively)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
        .motion(.strip, value: app.settings(of: mac).isOffered)
    }
}

/// What new sessions start with on this Mac, and how it looks.
private struct MacDefaults: View {
    let mac: AppStore
    let edit: (AgentKind) -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        let settings = app.settings(of: mac)
        SettingsGroup(title: "新会话", note: "在 Mac 上新开的也这样开始。新任务里另外选过的，按那里的来。") {
            ForEach([AgentKind.claude, .codex, .agy], id: \.self) { kind in
                let start = settings.start(kind)
                WayRow(kind: kind, name: Words.agent(kind), value: engine(start, kind).words("跟随助手") + "，" + Launches.name(start.access ?? .full), id: "start-\(kind.rawValue)") { edit(kind) }
            }
        }
        SettingsGroup(title: app.store.several ? "外观" : "Mac", note: settings.issue ?? (settings.needsReload ? "已经存好。回到 Mac 上按 ⌘⇧, 生效" : nil), isWrong: settings.issue != nil) {
            ForEach(mac.look?.items ?? []) { item in
                ChoiceRow(name: item.label, value: settings.value(item), choices: item.choices, id: "mac-\(item.key)") { settings.set([(item.key, $0)]) }
            }
        }
    }

    private func engine(_ start: MacLook.Start, _ kind: AgentKind) -> EngineChoice {
        EngineChoice(model: start.model, effort: start.effort).named(app.launches.engines(of: mac).models[kind])
    }
}

/// Rows under a title, and one sentence below them.
private struct SettingsGroup<Content: View>: View {
    let title: String
    var note: String?
    var isWrong = false
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(title).role(.section).foregroundStyle(Tone.ink).padding(.bottom, Space.xs).accessibilityAddTraits(.isHeader)
            content
            if let note {
                Text(note).role(.note).foregroundStyle(isWrong ? Tone.bad : Tone.dim).fixedSize(horizontal: false, vertical: true)
                    .padding(.top, Space.s).accessibilityIdentifier("note-\(title)")
            }
        }
    }
}

/// A setting with a few values. The list of them opens in place.
private struct ChoiceRow: View {
    let name: String
    /// What the chosen value means.
    var note: String?
    let value: String
    let choices: [MacLook.Choice]
    let id: String
    let choose: (String) -> Void

    var body: some View {
        let label = choices.first { $0.id == value }?.label ?? value
        StillMenu(state: [value, choices, note]) {
            Picker(name, selection: Binding { value } set: { if $0 != value { choose($0); Haptic.tick.play() } }) {
                ForEach(choices) { Text($0.label).tag($0.id) }
            }
        } face: { RowFace(name: name, note: note, value: label, sign: "chevron.up.chevron.down") }
            .equatable().hairline()
            .accessibilityLabel(name).accessibilityValue(label).accessibilityHint(note ?? "").accessibilityIdentifier("setting-\(id)")
    }
}

/// Leads somewhere else.
private struct WayRow: View {
    var kind: AgentKind?
    let name: String
    var value = ""
    let id: String
    let act: () -> Void

    var body: some View {
        Button(action: act) { RowFace(kind: kind, name: name, value: value, sign: "chevron.right") }
            .buttonStyle(.fade).hairline()
            .accessibilityElement(children: .ignore).accessibilityLabel(name).accessibilityValue(value).accessibilityAddTraits(.isButton)
            .accessibilityIdentifier(id)
    }
}

private struct RowFace: View {
    var kind: AgentKind?
    let name: String
    var note: String?
    let value: String
    let sign: String

    var body: some View {
        HStack(spacing: Space.m) {
            if let kind { AnimalView(kind: kind, pose: .rest, cell: 2) }
            VStack(alignment: .leading, spacing: 0) {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: Space.m) { title; Spacer(minLength: 0); worth }
                    VStack(alignment: .leading, spacing: 0) { title; worth }.frame(maxWidth: .infinity, alignment: .leading)
                }
                if let note { Text(note).role(.note).foregroundStyle(Tone.dim).multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true) }
            }
            Image(systemName: sign).font(.system(size: 13, weight: .semibold)).foregroundStyle(Tone.dim)
        }
        .padding(.vertical, Space.xs).frame(minHeight: Size.bar).contentShape(Rectangle())
    }

    private var title: some View { Text(name).role(.nameRead).foregroundStyle(Tone.ink) }
    private var worth: some View { Text(value).role(.live).foregroundStyle(Tone.dim).multilineTextAlignment(.leading) }
}

/// What new sessions of one assistant start with, on the Mac and from the phone.
private struct StartPage: View {
    let kind: AgentKind
    let mac: AppStore
    let done: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        let engines = app.launches.engines(of: mac), settings = app.settings(of: mac), start = settings.start(kind), models = engines.models[kind]
        VStack(alignment: .leading, spacing: 0) {
            BackLine(title: Words.agent(kind), id: "startBack", act: done)
            ScrollView {
                VStack(alignment: .leading, spacing: Space.l) {
                    AccessRow(access: Binding { start.access ?? .full } set: { settings.set($0, for: kind) }, agent: kind)
                    if mac.abilities.contains("engine") {
                        EnginePicker(models: models, current: EngineChoice(model: start.model, effort: start.effort).named(models),
                                     follow: .init(name: "跟随助手", note: "由 \(Words.agent(kind)) 自己决定"),
                                     issue: settings.issue ?? (models == nil && engines.failed.contains(kind) ? "没有收到 Mac 的回音" : nil),
                                     retry: models == nil ? { Task { await engines.load(kind) } } : nil) { settings.set($0, for: kind) }
                    }
                }
                .padding(.bottom, Space.xl)
            }
            .scrollIndicators(.hidden)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
    }
}

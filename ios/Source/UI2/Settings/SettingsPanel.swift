import SwiftUI

/// The page 设置: this phone, what new sessions start with, and the look of the Mac.
struct SettingsPanel: View {
    let usage: () -> Void
    let link: () -> Void
    let forget: () -> Void
    @Environment(AppModel.self) private var app
    @State private var editing: AgentKind?
    @State private var editsPhrases = false

    var body: some View {
        let story = LinkStory(link: app.store.steadyLink, waitingReason: app.store.waitingReason, phone: .now, isDemo: app.store.isDemo, embedded: app.store.attemptingWay == .builtIn)
        ScrollView {
            VStack(alignment: .leading, spacing: Space.xxl) {
                phone
                VStack(spacing: 0) {
                    WayRow(name: "连接", value: app.store.usingWay?.label ?? story.title, id: "settingsLink", act: link)
                    WayRow(name: "额度", id: "settingsUsage", act: usage)
                    if !app.store.isDemo { WayRow(name: "忘记这台 Mac", id: "settingsForget", act: forget) }
                }
                // Only what the Mac can take now. They stand last, so that nothing jumps when they go.
                if app.mac.isOffered {
                    starts
                    look
                }
            }
            .padding(.bottom, Space.xl)
        }
        .scrollIndicators(.hidden)
        .motion(.strip, value: app.mac.isOffered)
        .accessibilityHidden(editing != nil || editsPhrases)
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
            if let kind = editing, app.mac.isOffered { StartPage(kind: kind) { editing = nil }.transition(.opacity) }
        }
        .motion(.strip, value: editing)
        .task(id: app.store.accepts) {
            await app.store.askLook()
            for kind in [AgentKind.claude, .codex, .agy] { await app.launches.engines.load(kind) }
        }
    }

    private var phone: some View {
        @Bindable var phone = app.phone
        return Group(title: "这台手机") {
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
            Toggle(isOn: $phone.touches) { Text("触感").role(.nameRead).foregroundStyle(Tone.ink) }
                .tint(Tone.tint).padding(.trailing, 2).frame(minHeight: Size.bar).hairline().accessibilityIdentifier("touches")
        }
    }

    private var starts: some View {
        Group(title: "新会话", note: "在 Mac 上新开的也这样开始。新任务里另外选过的，按那里的来。") {
            ForEach([AgentKind.claude, .codex, .agy], id: \.self) { kind in
                let start = app.mac.start(kind)
                WayRow(kind: kind, name: Words.agent(kind), value: engine(kind).words("跟随助手") + "，" + Launches.name(start.access ?? .full), id: "start-\(kind.rawValue)") { editing = kind }
            }
        }
    }

    private func engine(_ kind: AgentKind) -> EngineChoice {
        let start = app.mac.start(kind)
        return EngineChoice(model: start.model, effort: start.effort).named(app.launches.engines.models[kind])
    }

    private var look: some View {
        Group(title: "Mac", note: app.mac.issue ?? (app.mac.needsReload ? "已经存好。回到 Mac 上按 ⌘⇧, 生效" : nil), isWrong: app.mac.issue != nil) {
            ForEach(app.store.look?.items ?? []) { item in
                ChoiceRow(name: item.label, value: app.mac.value(item), choices: item.choices, id: "mac-\(item.key)") { app.mac.set([(item.key, $0)]) }
            }
        }
    }

    /// Rows under a title, and one sentence below them.
    private struct Group<Content: View>: View {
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
}

/// A setting with a few values. The list of them opens in place.
private struct ChoiceRow: View {
    let name: String
    let value: String
    let choices: [MacLook.Choice]
    let id: String
    let choose: (String) -> Void

    var body: some View {
        let label = choices.first { $0.id == value }?.label ?? value
        StillMenu(state: [value, choices]) {
            Picker(name, selection: Binding { value } set: { if $0 != value { choose($0); Haptic.tick.play() } }) {
                ForEach(choices) { Text($0.label).tag($0.id) }
            }
        } face: { RowFace(name: name, value: label, sign: "chevron.up.chevron.down") }
            .equatable().hairline()
            .accessibilityLabel(name).accessibilityValue(label).accessibilityIdentifier("setting-\(id)")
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
    let value: String
    let sign: String

    var body: some View {
        HStack(spacing: Space.m) {
            if let kind { AnimalView(kind: kind, pose: .rest, cell: 2) }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Space.m) { title; Spacer(minLength: 0); worth }
                VStack(alignment: .leading, spacing: 0) { title; worth }.frame(maxWidth: .infinity, alignment: .leading)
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
    let done: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        let engines = app.launches.engines, start = app.mac.start(kind), models = engines.models[kind]
        VStack(alignment: .leading, spacing: 0) {
            BackLine(title: Words.agent(kind), id: "startBack", act: done)
            ScrollView {
                VStack(alignment: .leading, spacing: Space.l) {
                    AccessRow(access: Binding { start.access ?? .full } set: { app.mac.set($0, for: kind) }, agent: kind)
                    if app.store.abilities.contains("engine") {
                        EnginePicker(models: models, current: EngineChoice(model: start.model, effort: start.effort).named(models),
                                     follow: .init(name: "跟随助手", note: "由 \(Words.agent(kind)) 自己决定"),
                                     issue: app.mac.issue ?? (models == nil && engines.failed.contains(kind) ? "没有收到 Mac 的回音" : nil),
                                     retry: models == nil ? { Task { await engines.load(kind) } } : nil) { app.mac.set($0, for: kind) }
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

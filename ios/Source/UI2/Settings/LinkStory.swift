import SwiftUI

/// The connection in plain words: what is wrong and what helps. Used by the
/// first connection and by the panel. Pure, tested.
struct LinkStory: Equatable {
    enum Kind: Equatable {
        case demo, good, connecting
        case phoneOffline, tailscaleOff, unreachable, notAllowed, herdrSilent
    }

    var kind: Kind
    var title: String
    var text: String
    /// What to look at, the most likely reason first.
    var steps: [String] = []

    var isTrouble: Bool { kind != .demo && kind != .good && kind != .connecting }

    private static let phonePage = "在 Mac 菜单栏的 Herdr Link 里选「在 Herdr 里打开」，进入「手机」"
    private static let allow = "选中这台 iPhone，按 Enter，核对后按 Y 允许"
    private static let resume = "如果已暂停，选「继续接入」"
    static let setup = phonePage + "。" + allow + "。按 C 复制 100 开头的地址，填到这里。"

    init(_ kind: Kind, _ title: String, _ text: String, _ steps: [String] = []) {
        self.kind = kind
        self.title = title
        self.text = text
        self.steps = steps
    }

    init(link: AppStore.Link, waitingReason: String? = nil, phone: PhoneNetwork, isDemo: Bool = false, isFirst: Bool = false, embedded: Bool = false) {
        switch link {
        case .online where isDemo:
            self.init(.demo, "这是演示", "内容都是假的，也不会执行任何命令。")
        case .online(let route):
            self.init(.good, "已连接", Self.speed(route))
        case .none, .connecting:
            self.init(.connecting, isFirst ? "正在连接你的 Mac" : "正在连接 Mac", "一般几秒就好。")
        case .refused:
            self.init(.notAllowed, "等 Mac 允许", "允许后，这里会自己再试。",
                      [Self.phonePage, Self.resume, Self.allow])
        case .waiting where waitingReason != nil:
            self.init(.herdrSilent, "Mac 连上了，Herdr 没有回应", "Herdr 恢复后，这里会自己跟上。",
                      ["在 Mac 上看看 Herdr 是不是开着", "关掉了就重新打开它"])
        case .waiting where isDemo:
            self.init(.unreachable, "演示的连接断开了", "几秒后会自己恢复。")
        case .waiting:
            let checks = ["唤醒 Mac，确认它已联网。用这台手机的个人热点也可以", Self.phonePage, Self.resume, "还没允许过？" + Self.allow]
                + (isFirst ? ["按 C 复制 Mac 的地址，和这里核对"] : [])
            switch phone {
            case .offline:
                self.init(.phoneOffline, "手机没有联网", "连上无线局域网或蜂窝网络后，这里会自己恢复。")
            case .noTailscale where embedded:
                self.init(.unreachable, "内置连接还没连上 Mac", "请检查内置连接的登录和授权。这里会自己再试。", checks)
            case .noTailscale:
                self.init(.tailscaleOff, "Tailscale 没有连接", "手机上还没看到 Tailscale 的连接。",
                          ["打开 Tailscale，把开关打开", "用和 Mac 一样的账号登录", "回到这里，会自己连上"])
            case .ready:
                self.init(.unreachable, "找不到 Mac", "请确认手机和 Mac 已登录同一个 Tailscale 账号。这里会自己再试。", checks)
            }
        }
    }

    /// Route and round trip as something a person can feel.
    static func speed(_ route: AppStore.Route) -> String {
        let way = route.kind == .direct ? "手机和 Mac 直接相连" : route.kind == .relay ? "经过中转站" : nil
        let pace: String?
        switch route.rtt {
        case ..<1: pace = nil
        case ..<120: pace = "很快"
        case ..<300: pace = "速度正常"
        case ..<700: pace = "有点慢，结果会晚一点到"
        default: pace = "很慢，结果会晚几秒到"
        }
        let parts = [way, pace].compactMap { $0 }
        return parts.isEmpty ? "一切正常。" : parts.joined(separator: "，") + "。"
    }

    /// 0.1 秒
    static func seconds(_ rtt: Int) -> String {
        rtt < 95 ? String(format: "%.2f 秒", Double(max(1, rtt)) / 1000) : String(format: "%.1f 秒", Double(rtt) / 1000)
    }

    /// While it tries again by itself, the advice stays and does not flicker.
    static func next(_ old: LinkStory?, _ new: LinkStory) -> LinkStory {
        guard let old, old.isTrouble, new.kind == .connecting else { return new }
        return old
    }
}

extension AppModel {
    func reconnect(_ mac: AppStore) { mac.refresh() }

    func reconnect() { for mac in store.all { reconnect(mac) } }
}

/// Follows the connection while it is on the screen: keeps the advice still,
/// looks at the network of the phone, and asks again after a refusal.
struct LinkGuide<Content: View>: View {
    let mac: AppStore
    var isFirst = false
    @ViewBuilder let content: (LinkStory) -> Content
    @Environment(AppModel.self) private var app
    @State private var phone = PhoneNetwork.now
    @State private var shown: LinkStory?

    private var current: LinkStory {
        var story = LinkStory(link: mac.link, waitingReason: mac.waitingReason, phone: phone, isDemo: mac.isDemo, isFirst: isFirst, embedded: mac.attemptingWay == .builtIn)
        guard !story.isTrouble, !mac.isDemo else { return story }
        if story.kind == .connecting { story.title = isFirst ? "连接你的 Mac" : "连接 Mac" }
        if let progress = LinkNotice.progress(app.store, current: mac) {
            if mac.linkWait == .checking { story.title = "检查连接" }
            story.text = progress.text
        }
        return story
    }

    var body: some View {
        let store = mac, story = current
        content(LinkStory.next(shown, story))
            .onChange(of: story, initial: true) { _, new in shown = LinkStory.next(shown, new) }
            .task(id: app.isBehind) {
                var round = 0
                while !Task.isCancelled, !app.isBehind {
                    try? await Task.sleep(for: .seconds(1))
                    guard !Task.isCancelled, !app.isBehind else { return }
                    let now = PhoneNetwork.now
                    // Tailscale was just switched on: no need to wait for the next attempt.
                    if now != phone {
                        phone = now
                        if case .ready = now, case .waiting = store.link { app.reconnect(store) }
                    }
                    round += 1
                    if round.isMultiple(of: 4), case .refused = store.link { app.reconnect(store) }
                }
            }
    }
}

struct RetryLink: View {
    let mac: AppStore
    @Environment(AppModel.self) private var app

    var body: some View {
        let dialing = mac.isDialing
        Button(dialing && mac.linkWait == .connecting ? "正在尝试连接" : "现在再试一次") { app.reconnect(mac) }
            .buttonStyle(.pill(.ink)).disabled(dialing).accessibilityIdentifier("retryLink")
    }
}

/// Mark, sentence and steps.
struct LinkStoryView: View {
    let story: LinkStory
    var isLarge = false

    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            VStack(alignment: .leading, spacing: Space.xs) {
                HStack(spacing: Space.s) {
                    if !isLarge { MarkView(mark: mark) }
                    Text(story.title).role(isLarge ? .hero : .section).foregroundStyle(Tone.ink)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityAddTraits(.isHeader).accessibilityIdentifier("linkTitle")
                }
                HStack(spacing: Space.s) {
                    if isLarge, story.kind == .connecting { MarkView(mark: .working) }
                    Text(story.text).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                }
            }
            if !story.steps.isEmpty {
                VStack(alignment: .leading, spacing: Space.s) {
                    ForEach(Array(story.steps.enumerated()), id: \.offset) { index, step in
                        HStack(alignment: .firstTextBaseline, spacing: Space.m) {
                            Text("\(index + 1)").role(.liveStrong).monospacedDigit().foregroundStyle(Tone.dim)
                            Text(step).role(.live).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
                .padding(Space.l).frame(maxWidth: .infinity, alignment: .leading)
                .background(isLarge ? Tone.surface : Tone.raised.opacity(0.6), in: RoundedRectangle.soft(Radius.option))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var mark: Mark {
        switch story.kind {
        case .good, .demo: return .fresh
        case .connecting: return .working
        default: return .failed
        }
    }
}

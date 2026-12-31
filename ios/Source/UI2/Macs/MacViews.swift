import SwiftUI

/// Where a session runs. Only there when the phone knows several Macs.
struct MacTag: View {
    let name: String
    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: "desktopcomputer").imageScale(.small)
            Text(name).lineLimit(1)
        }
        .role(.note).foregroundStyle(Tone.quiet)
        .accessibilityElement(children: .ignore).accessibilityLabel("在 \(name) 上")
    }
}

/// One of several Macs, side by side. Used where only one at a time can be meant.
struct MacPills: View {
    let chosen: AppStore
    var isLocked = false
    let choose: (AppStore) -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: Space.xs) {
                ForEach(Array(app.store.all.enumerated()), id: \.element.scope) { index, mac in
                    let isChosen = mac === chosen, name = app.store.title(mac)
                    Button { if !isChosen { choose(mac); Haptic.tick.play() } } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "desktopcomputer").font(.system(.footnote, weight: .medium))
                            Text(name).role(.liveStrong).lineLimit(1)
                        }
                        .foregroundStyle(isChosen ? Tone.ink : Tone.dim)
                        // One that cannot be reached can be chosen all the same. The key below says why it waits.
                        .opacity(mac.isAway ? 0.6 : 1)
                        .padding(.horizontal, 14).frame(minHeight: Size.touch)
                        .background(isChosen ? Tone.raised : .clear, in: Capsule())
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.fade).disabled(isLocked || mac.isRestoring)
                    .accessibilityLabel(name).accessibilityValue(MacWords.state(mac))
                    .accessibilityAddTraits(isChosen ? .isSelected : []).accessibilityIdentifier("onMac-\(index)")
                }
            }
        }
        .scrollIndicators(.hidden).scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .dynamicTypeSize(...DynamicTypeSize.accessibility2)
    }
}

/// The connection of one Mac in a few words. Pure, tested.
@MainActor enum MacWords {
    static func state(_ mac: AppStore) -> String {
        if mac.linkWait == .checking { return "正在检查连接" }
        if mac.linkWait == .sessions { return "正在更新会话" }
        return state(mac.steadyLink, waits: mac.waitingReason != nil)
    }

    nonisolated static func state(_ link: AppStore.Link, waits: Bool) -> String {
        switch link {
        case .online: return "已连接"
        case .connecting: return "正在连接"
        case .refused: return "等它允许"
        case .waiting: return waits ? "Herdr 没有回应" : "连不上"
        case .none: return "没有连接"
        }
    }

    nonisolated static func lastCheck(_ date: Date, now: Date = Date(), calendar: Calendar = .current) -> String {
        let clock = Words.clock(date, calendar: calendar)
        if calendar.isDate(date, inSameDayAs: now) { return "截至 " + clock }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now), calendar.isDate(date, inSameDayAs: yesterday) {
            return "截至昨天 " + clock
        }
        return "截至" + Words.stamp(date.linkMilliseconds, now: now, calendar: calendar) + " " + clock
    }

    /// What stands above the list about one of several. Nil: nothing to say. A short outage is no news.
    nonisolated static func trouble(_ name: String, _ link: AppStore.Link, waits: Bool, isLate: Bool, at: Date?, storage: String?, dated: Bool = false) -> String? {
        if case .refused = link { return "\(name) 还没有允许这台手机" }
        if let storage { return "\(name)：\(storage)" }
        guard case .waiting = link, isLate || waits else { return nil }
        let time = at.map { "，内容" + (dated ? lastCheck($0) : "截至 " + Words.clock($0)) } ?? ""
        return (waits ? "\(name) 上的 Herdr 没有回应" : "\(name) 连不上") + time
    }
}

/// A Mac that cannot be reached, while the others go on.
struct MacStrip: View {
    let mac: AppStore
    var dated = false
    let details: () -> Void
    @Environment(AppModel.self) private var app
    @State private var isLate = false

    var body: some View {
        let words = MacWords.trouble(app.store.title(mac), mac.steadyLink, waits: mac.waitingReason != nil, isLate: isLate, at: mac.inboxAt, storage: mac.storageIssue, dated: dated)
        VStack(spacing: 0) {
            if let words {
                HStack(spacing: Space.s) {
                    MarkView(mark: isWaiting ? .working : .failed)
                    Text(words).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Button("怎么办", action: details).role(.note).fontWeight(.semibold).foregroundStyle(Tone.ink)
                        .frame(minHeight: Size.touch).padding(.vertical, -7).buttonStyle(.link)
                        .accessibilityIdentifier("macDetails-\(mac.scope)")
                }
                .frame(minHeight: Size.strip)
                .accessibilityElement(children: .contain).accessibilityIdentifier("macProblem-\(mac.scope)")
                .transition(.opacity)
            }
        }
        .motion(.strip, value: words)
        .task(id: mac.steadyLink) {
            guard case .waiting(let since) = mac.steadyLink else { isLate = false; return }
            try? await Task.sleep(for: .seconds(max(0, 8 - Date().timeIntervalSince(since))))
            if !Task.isCancelled { isLate = true }
        }
    }

    private var isWaiting: Bool { if case .waiting = mac.steadyLink { return true } else { return false } }
}

/// How this Mac is called on the phone. Empty: as it calls itself.
struct MacNameField: View {
    let mac: AppStore
    @State private var name = ""
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: Space.m) {
            Text("名称").role(.nameRead).foregroundStyle(Tone.ink)
            TextField("名称", text: $name, prompt: Text(mac.host == nil ? "给它起个名字" : mac.ownTitle).foregroundStyle(Tone.quiet))
                .role(.live).foregroundStyle(Tone.ink).multilineTextAlignment(.trailing).submitLabel(.done).focused($focused)
                .onSubmit { focused = false }
                .onChange(of: name) { _, value in if value.count > 40 { name = String(value.prefix(40)) } }
                .onChange(of: focused) { _, isOn in if !isOn { mac.rename(to: name) } }
                .accessibilityIdentifier("macName")
        }
        .frame(minHeight: Size.bar).contentShape(Rectangle()).onTapGesture { focused = true }.hairline()
        .onAppear { name = mac.name ?? "" }
        .onDisappear { if name != mac.name ?? "" { mac.rename(to: name) } }
    }
}

/// One more Mac: its address, then the way to its first answer. The others go on meanwhile.
struct AddMacPanel: View {
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @State private var address = ""
    @State private var problem: String?
    @State private var added: AppStore?
    @FocusState private var focused: Bool

    var body: some View {
        ViewThatFits(in: .vertical) {
            content
            ScrollView { content }.scrollBounceBehavior(.basedOnSize).scrollDismissesKeyboard(.interactively)
        }
        .motion(.strip, value: added == nil)
    }

    @ViewBuilder private var content: some View {
        if let added { contact(added) } else { form }
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            Text(LinkStory.setup)
                .role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            MacAddressField(address: $address, problem: problem, focused: $focused, connect: connect)
                .onChange(of: address) { problem = nil }
            Button("添加", action: connect).buttonStyle(.pill(.ink)).disabled(PairingInput.now(address).address == nil).accessibilityIdentifier("addMac")
            Text("先打开手机上的 Tailscale App，和那台 Mac 登录同一个账号。它的会话会和现在的排在一起。").role(.note).foregroundStyle(Tone.quiet)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func contact(_ mac: AppStore) -> some View {
        LinkGuide(mac: mac, isFirst: true) { story in
            VStack(alignment: .leading, spacing: Space.l) {
                LinkStoryView(story: story)
                if story.kind == .good || mac.hasInbox {
                    MacNameField(mac: mac)
                    if mac.phone.connectionWay == .builtIn {
                        NodeSignIn(store: mac, macs: app.store, adding: true)
                    }
                    Button("好", action: done).buttonStyle(.pill(.ink)).accessibilityIdentifier("addDone")
                } else {
                    if mac.phone.connectionWay == .builtIn, case .noTailscale = PhoneNetwork.now {
                        Text("第一次要通过 Tailscale App 连上，在那台 Mac 上允许过，以后才能用内置连接。").role(.live).foregroundStyle(Tone.dim)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    HStack(spacing: Space.s) {
                        Button("改地址") { change(mac) }.buttonStyle(.pill(.raised)).accessibilityIdentifier("addChange")
                        if story.isTrouble { Button("以后再说", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("addLater") }
                    }
                }
            }
            .motion(.strip, value: story)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func connect() {
        let input = PairingInput.now(address)
        guard let goal = input.address else { return }
        guard !app.store.all.contains(where: { $0.goal == goal }) else { problem = "这台 Mac 已经在了。"; return }
        focused = false
        do { added = try app.store.add(goal) } catch { problem = error.localizedDescription }
    }

    /// Nothing was said with it yet, so nothing is lost.
    private func change(_ mac: AppStore) {
        address = mac.pairedAddress ?? address
        added = nil
        // Also when its empty folder is still being looked at.
        if mac.isRestoring || app.isNew(mac) { app.withdraw(mac) }
    }
}

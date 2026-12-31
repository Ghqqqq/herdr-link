import SwiftUI

/// Pure, tested.
enum UsageLevel {
    static let tight = 15.0

    static func percent(_ value: Double?) -> Int? {
        guard let value, value.isFinite, (0...100).contains(value) else { return nil }
        return value > 0 ? max(1, Int(value.rounded())) : 0
    }

    static func left(_ value: Double?) -> String {
        guard let value, let rounded = percent(value) else { return "还不知道" }
        if value == 0 { return "用完了" }
        return value < 1 ? "还剩不到 1%" : "还剩 \(rounded)%"
    }

    private struct Reading {
        var name: String, window: String, value: Double, reset: Int64?

        var detail: String {
            [name, window + left(value), back(reset, left: value)].compactMap { $0 }.joined(separator: "，")
        }
    }

    private static func lowest(_ usage: [Usage], now: Int64) -> Reading? {
        var result: Reading?
        for (name, _, account) in rows(usage) where account.active && !account.stale {
            let current = account.current(at: now)
            for (window, amount, at) in [("一周", current.week, current.weekAt), ("5 小时", current.fiveHour, current.fiveHourAt)] {
                guard let amount, percent(amount) != nil, amount < (result?.value ?? .infinity) else { continue }
                result = Reading(name: name, window: window, value: amount, reset: at)
            }
        }
        return result
    }

    @MainActor static func alarm(_ macs: Macs) -> (badge: String, detail: String)? {
        let now = Date().linkMilliseconds
        var least: Reading?
        for mac in macs.all where mac.hasFreshInbox {
            guard var row = lowest(mac.usage, now: now), row.value < (least?.value ?? tight) else { continue }
            if macs.several { row.name = macs.title(mac) + " · " + row.name }
            least = row
        }
        guard let least, let rounded = percent(least.value) else { return nil }
        return (least.value > 0 && least.value < 1 ? "<1%" : "\(rounded)%", least.detail)
    }

    static let claude = "这里看不到 Claude Code 的额度，在对话里输入 /usage 查看"

    private static func group(_ model: String?) -> String? {
        guard let model else { return nil }
        if model.hasPrefix("gemini-") { return "Antigravity · Gemini" }
        if model.hasPrefix("claude-") || model.hasPrefix("gpt-") { return "Antigravity · Claude 和 GPT" }
        return nil
    }

    private static func matches(_ row: Usage, _ kind: AgentKind, group: String?) -> Bool {
        switch kind {
        case .codex: return row.kind == nil || row.kind == "codex"
        case .agy: return row.kind == "agy" && (group == nil || row.label == group)
        case .claude, .shell: return false
        }
    }

    static func spent(_ kind: AgentKind, model: String?, usage: [Usage], now: Int64) -> Bool {
        let group = group(model)
        guard kind != .agy || group != nil else { return false }
        return usage.contains { row in
            guard row.active, !row.stale, matches(row, kind, group: group) else { return false }
            let current = row.current(at: now)
            return current.week == 0 || current.fiveHour == 0
        }
    }

    static func launch(_ kind: AgentKind, model: String?, usage: [Usage]) -> String {
        guard kind == .codex || kind == .agy else { return "" }
        let group = group(model)
        let relevant = usage.filter { matches($0, kind, group: group) }
        return lowest(relevant, now: Date().linkMilliseconds)?.detail ?? ""
    }

    /// The lowest value of the accounts in use, once it is getting tight.
    static func low(_ usage: [Usage], now: Int64 = Date().linkMilliseconds) -> Int? {
        guard let row = lowest(usage, now: now), row.value < tight else { return nil }
        return percent(row.value)
    }

    /// What the numbers mean for the next task, in one sentence.
    static func verdict(_ account: Usage, now: Int64 = Date().linkMilliseconds) -> String? {
        guard !account.stale else { return nil }
        let account = account.current(at: now)
        let hours = percent(account.fiveHour), week = percent(account.week)
        guard hours != nil || week != nil else { return nil }
        if week == 0 { return "一周的限额用完了，要等它恢复" }
        if hours == 0 { return "5 小时的限额用完了，过几小时会恢复" }
        if let value = account.week, week != nil, value < 1 { return "一周的限额还剩不到 1%" }
        if let value = account.fiveHour, hours != nil, value < 1 { return "5 小时的限额还剩不到 1%" }
        if let week, Double(week) < tight { return "一周的限额快用完了，大任务先等等" }
        if let hours, Double(hours) < tight { return "5 小时的限额快用完了，过几小时会恢复" }
        return nil
    }

    /// The account in use first, the others in their order. Codex with one account needs no number.
    static func rows(_ usage: [Usage]) -> [(name: String, note: String?, usage: Usage)] {
        let codex = usage.filter { $0.kind != "agy" }, others = usage.filter { $0.kind == "agy" }
        return (codex.filter(\.active) + codex.filter { !$0.active }).map { account in
            let name = account.kind == nil ? account.label : codex.count > 1 ? "Codex · \(account.label)" : "Codex"
            return (name, codex.count > 1 ? account.active ? "正在用" : "备用" : nil, account)
        } + others.map { ($0.label, nil, $0) }
    }

    /// When the limit starts anew: 今天 16:03, 周六 10:48, 1月12日. Nothing when nothing is used, or when it is over.
    static func back(_ at: Int64?, left: Double?, now: Date = Date(), calendar: Calendar = .current) -> String? {
        guard let at, percent(left).map({ $0 < 100 }) ?? false else { return nil }
        let date = Date(timeIntervalSince1970: Double(at) / 1000)
        guard date > now else { return nil }
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now), to: calendar.startOfDay(for: date)).day ?? 0
        switch days {
        case 0: return "今天 \(Words.clock(date, calendar: calendar)) 恢复"
        case 1: return "明天 \(Words.clock(date, calendar: calendar)) 恢复"
        case 2..<8:
            let names = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]
            return "\(names[calendar.component(.weekday, from: date) - 1]) \(Words.clock(date, calendar: calendar)) 恢复"
        default:
            let parts = calendar.dateComponents([.month, .day], from: date)
            return "\(parts.month ?? 1)月\(parts.day ?? 1)日 恢复"
        }
    }

    /// How old the values are that are in use. The spare ones say it themselves.
    static func age(_ usage: [Usage], now: Int64) -> String? {
        guard let at = usage.filter(\.active).compactMap(\.at).min() else { return nil }
        return now - at < 60_000 ? "刚刚更新" : "\(Words.elapsed(from: at, to: now))前更新"
    }

    static func needsReading(_ usage: [Usage], now: Int64) -> Bool { usage.filter(\.active).compactMap(\.at).min().map { now - $0 > 60_000 } ?? true }
}

/// What is left for Codex and Antigravity. Only what the Mac knows.
struct UsagePanel: View {
    @Environment(AppModel.self) private var app

    var body: some View {
        ViewThatFits(in: .vertical) {
            content
            ScrollView { content }.scrollBounceBehavior(.basedOnSize)
        }
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: Space.xl) {
            if let alarm = UsageLevel.alarm(app.store) {
                Text(alarm.detail).role(.liveStrong).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("usageLow")
            }
            ForEach(app.store.all, id: \.scope) { mac in
                if app.store.several { MacTag(name: app.store.title(mac)) }
                MacUsage(mac: mac)
            }
            Text(UsageLevel.claude).role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.bottom, Space.s)
    }
}

/// The inbox shows all Macs together. From a conversation only its own accounts belong here.
struct SessionUsage: View {
    let mac: AppStore
    let agent: AgentKind?
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: Space.xl) {
            if app.store.several { MacTag(name: app.store.title(mac)) }
            if agent == .claude {
                Text(UsageLevel.claude).role(.live).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
            }
            if agent != .claude || !mac.usage.isEmpty { MacUsage(mac: mac) }
        }
    }
}

private struct MacUsage: View {
    let mac: AppStore
    @Environment(AppModel.self) private var app
    @State private var reads = false
    @State private var failed = false
    @Environment(\.dynamicTypeSize) private var size

    var body: some View {
        VStack(alignment: .leading, spacing: Space.xl) {
            if mac.usage.isEmpty {
                Text(mac.inboxAt == nil ? "连上 Mac 后才能看到。" : reads ? "Mac 正在读取。" : "Mac 还没有用量数据。").role(.said).foregroundStyle(Tone.dim).padding(.vertical, Space.s)
            }
            ForEach(Array(UsageLevel.rows(mac.usage).enumerated()), id: \.offset) { _, row in account(row.name, row.note, row.usage) }
            if mac.readsUsage { state }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // Whoever opens this wants to know it now.
        .task(id: mac.accepts) { if mac.accepts, UsageLevel.needsReading(mac.usage, now: now) { await read() } }
    }

    private var now: Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    private func read() async {
        guard !reads else { return }
        (reads, failed) = (true, false)
        failed = await !mac.refreshUsage()
        reads = false
    }

    /// The line stays where it is, whatever it says.
    private var state: some View {
        let stands = size.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: Space.s)) : AnyLayout(HStackLayout(spacing: Space.m))
        return stands {
            TimelineView(.periodic(from: .now, by: 30)) { _ in
                Text(reads ? "正在读取最新的数值" : failed ? "这次没读到，数值还是之前的" : UsageLevel.age(mac.usage, now: now) ?? "还没有读过").role(.note).foregroundStyle(Tone.dim)
            }
            if !size.isAccessibilitySize { Spacer(minLength: 0) }
            Button("刷新") { Haptic.tick.play(); Task { await read() } }
                .buttonStyle(.link).disabled(reads || !mac.accepts).opacity(reads ? 0.4 : 1).frame(minHeight: Size.touch).accessibilityIdentifier("usageRefresh")
        }
    }

    private func account(_ name: String, _ note: String?, _ account: Usage) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                Text(name).role(.name).foregroundStyle(Tone.ink)
                Spacer(minLength: 0)
                if let note { Text(note).role(.note).foregroundStyle(Tone.dim) }
            }
            .accessibilityElement(children: .combine)
            if account.fiveHour != nil { UsageBar(label: "5 小时", value: account.fiveHour, back: UsageLevel.back(account.fiveHourAt, left: account.fiveHour)) }
            UsageBar(label: "本周", value: account.week, back: UsageLevel.back(account.weekAt, left: account.week))
            if mac.hasFreshInbox, account.active, let verdict = UsageLevel.verdict(account) {
                Text(verdict).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
            }
            if account.stale {
                Text(account.at.map { "\(Words.elapsed(from: $0, to: now))前的数值" } ?? "这是一阵子前的数值，Mac 还没有更新").role(.note).foregroundStyle(Tone.dim)
            }
        }
    }
}

private struct UsageBar: View {
    let label: String
    let value: Double?
    let back: String?
    @ScaledMetric(relativeTo: .subheadline) private var name: CGFloat = 52
    @Environment(\.dynamicTypeSize) private var size

    private var percent: Int? { UsageLevel.percent(value) }
    private var tight: Bool { (percent.map(Double.init) ?? 100) < UsageLevel.tight }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            if size.isAccessibilitySize {
                // Side by side nothing would be left for the bar.
                Text(label).role(.live).foregroundStyle(Tone.dim)
                left
                bar
            } else {
                HStack(spacing: Space.m) {
                    Text(label).role(.live).foregroundStyle(Tone.dim).frame(minWidth: name, alignment: .leading)
                    bar
                    left.frame(minWidth: 78, alignment: .trailing)
                }
            }
            if let back {
                Text(back).role(.note).monospacedDigit().foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, size.isAccessibilitySize ? 0 : name + Space.m)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var left: some View {
        Text(UsageLevel.left(value)).role(.live).monospacedDigit().foregroundStyle(tight ? Tone.bad : Tone.ink)
    }

    private var bar: some View {
        Capsule().fill(Tone.raised).frame(height: 8)
            .overlay(alignment: .leading) {
                GeometryReader { proxy in
                    // An empty bar has no rest of a circle in it.
                    if let percent, percent > 0 {
                        Capsule().fill(tight ? Tone.bad : Tone.ink.opacity(0.72)).frame(width: max(8, proxy.size.width * CGFloat(percent) / 100))
                    }
                }
            }
    }
}

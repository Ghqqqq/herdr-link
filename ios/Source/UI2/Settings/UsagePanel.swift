import SwiftUI

/// Pure, tested.
enum UsageLevel {
    static let tight = 15.0

    static func percent(_ value: Double?) -> Int? {
        guard let value, value.isFinite, (0...100).contains(value) else { return nil }
        return Int(value.rounded())
    }

    /// The lowest value of the accounts in use, once it is getting tight.
    static func low(_ usage: [Usage], now: Int64 = Date().linkMilliseconds) -> Int? {
        usage.filter { $0.active && !$0.stale }.map { $0.current(at: now) }
            .flatMap { [$0.week, $0.fiveHour] }.compactMap(percent).filter { Double($0) < tight }.min()
    }

    /// What the numbers mean for the next task, in one sentence.
    static func verdict(_ account: Usage, now: Int64 = Date().linkMilliseconds) -> String? {
        guard !account.stale else { return nil }
        let account = account.current(at: now)
        let hours = percent(account.fiveHour), week = percent(account.week)
        guard hours != nil || week != nil else { return nil }
        if week == 0 { return "一周的限额用完了，要等它恢复" }
        if hours == 0 { return "5 小时的限额用完了，过几小时会恢复" }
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
            ForEach(app.store.all, id: \.scope) { mac in
                if app.store.several { MacTag(name: app.store.title(mac)) }
                MacUsage(mac: mac)
            }
            Text("两个限额分开计算，哪个先用完，助手就停到它恢复。").role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.bottom, Space.s)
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
        Text(percent.map { $0 == 0 ? "用完了" : "还剩 \($0)%" } ?? "还不知道").role(.live).monospacedDigit().foregroundStyle(tight ? Tone.bad : Tone.ink)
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

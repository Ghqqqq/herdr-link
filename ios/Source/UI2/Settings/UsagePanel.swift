import SwiftUI

/// Pure, tested.
enum UsageLevel {
    static let tight = 15.0

    static func percent(_ value: Double?) -> Int? {
        guard let value, value.isFinite, (0...100).contains(value) else { return nil }
        return Int(value.rounded())
    }

    /// The lowest value of the accounts in use, once it is getting tight.
    static func low(_ usage: [Usage]) -> Int? {
        usage.filter(\.active).flatMap { [$0.week, $0.fiveHour] }.compactMap(percent).filter { Double($0) < tight }.min()
    }

    /// What the numbers mean for the next task, in one sentence.
    static func verdict(_ account: Usage) -> String? {
        let hours = percent(account.fiveHour), week = percent(account.week)
        guard hours != nil || week != nil else { return nil }
        if week == 0 { return "一周的限额用完了，要等它恢复" }
        if hours == 0 { return "5 小时的限额用完了，过几小时会恢复" }
        if let week, Double(week) < tight { return "一周的限额快用完了，大任务先等等" }
        if let hours, Double(hours) < tight { return "5 小时的限额快用完了，过几小时会恢复" }
        return nil
    }
}

/// What is left for Codex. Only what the Mac knows.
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
                accounts(mac)
            }
            Text("这里是 Codex 账号还剩多少。两个限额分开计算，哪个先用完，Codex 就停到它恢复。恢复的时间在 Mac 首页按 U 能看到。")
                .role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.bottom, Space.s)
    }

    private func accounts(_ mac: AppStore) -> some View {
        // The account in use comes first, the others keep their order.
        let usage = mac.usage.filter(\.active) + mac.usage.filter { !$0.active }
        return VStack(alignment: .leading, spacing: Space.xl) {
            if usage.isEmpty {
                Text(mac.inboxAt == nil ? "连上 Mac 后才能看到。" : "Mac 还没有 Codex 的用量数据。").role(.said).foregroundStyle(Tone.dim)
                    .padding(.vertical, Space.s)
            }
            ForEach(Array(usage.enumerated()), id: \.offset) { _, account in
                VStack(alignment: .leading, spacing: Space.m) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(account.label).role(.name).foregroundStyle(Tone.ink)
                        Spacer(minLength: 0)
                        Text(account.active ? "正在用" : "备用").role(.note).foregroundStyle(Tone.dim)
                    }
                    .accessibilityElement(children: .combine)
                    if account.fiveHour != nil { UsageBar(label: "5 小时", value: account.fiveHour) }
                    UsageBar(label: "本周", value: account.week)
                    if account.active, let verdict = UsageLevel.verdict(account) {
                        Text(verdict).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
                    }
                    if account.stale { Text("这是一阵子前的数值，Mac 还没有更新").role(.note).foregroundStyle(Tone.dim) }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct UsageBar: View {
    let label: String
    let value: Double?
    var body: some View {
        let percent = UsageLevel.percent(value)
        let tight = (percent.map(Double.init) ?? 100) < UsageLevel.tight
        HStack(spacing: Space.m) {
            Text(label).role(.live).foregroundStyle(Tone.dim).frame(minWidth: 52, alignment: .leading)
            Capsule().fill(Tone.raised).frame(height: 8)
                .overlay(alignment: .leading) {
                    GeometryReader { proxy in
                        // An empty bar has no rest of a circle in it.
                        if let percent, percent > 0 {
                            Capsule().fill(tight ? Tone.bad : Tone.ink.opacity(0.72)).frame(width: max(8, proxy.size.width * CGFloat(percent) / 100))
                        }
                    }
                }
            Text(percent.map { $0 == 0 ? "用完了" : "还剩 \($0)%" } ?? "还不知道").role(.live).monospacedDigit().foregroundStyle(tight ? Tone.bad : Tone.ink)
                .frame(minWidth: 78, alignment: .trailing)
        }
        .accessibilityElement(children: .combine)
    }
}

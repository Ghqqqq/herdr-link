import SwiftUI

/// Every sentence that more than one screen needs. Pure functions, tested.
enum Words {
    static func macBuild(_ build: MacBuild, newest: Int) -> String {
        let older = "版本较旧，在那台 Mac 上更新后功能才齐"
        if build == .legacy { return older }
        return "Herdr Link \(build.version)" + (build.number < newest ? " · " + older : "")
    }

    static func agent(_ kind: AgentKind) -> String {
        switch kind {
        case .codex: return "Codex"
        case .claude: return "Claude Code"
        case .agy: return "Antigravity"
        case .shell: return "终端"
        }
    }

    /// “Claude Code 在 lumen”
    static func place(_ card: SessionCard) -> String {
        if card.unsupportedAgent == true { return card.folder.isEmpty ? "只能在终端里用" : "\(at(card.folder))，只能在终端里用" }
        if card.agent == .shell { return card.folder.isEmpty ? "终端" : at(card.folder) }
        return card.folder.isEmpty ? agent(card.agent) : "\(agent(card.agent)) \(at(card.folder))"
    }

    /// “~” is a word of the shell.
    static func at(_ folder: String) -> String { folder == "~" || folder == "主目录" ? "在主目录" : "在 \(folder)" }

    /// Where only one session is on the screen: with several Macs also on which one.
    static func whole(_ card: SessionCard) -> String { [place(card), card.mac].compactMap { $0 }.joined(separator: "，") }

    static func state(_ card: SessionCard) -> String {
        if card.state == .done || card.state == .idle || card.mainTrouble, let outcome = card.outcome {
            switch outcome {
            case .failed: return card.mainTrouble ? "没做完" : "出错了"
            case .limit: return card.quotaSpent ? "额度用完了" : "请求受限"
            case .stopped: return "已停止"
            }
        }
        switch card.state {
        case .needsYou:
            if card.hasOptionalQuestion { return "问你，可稍后答" }
            switch card.prompt?.kind {
            case .choice, .text, .menu: return "问你"
            default: return "等你确认"
            }
        case .working: return "进行中"
        case .done: return "已完成"
        case .idle: return "空闲"
        case .stopped: return "已停止"
        case .shell: return card.unsupportedAgent == true ? "其他助手" : "终端"
        }
    }

    /// What a session is doing right now, in one line.
    static func activity(_ card: SessionCard) -> String? {
        if card.waitsForTask, let activity = card.activity { return activity }
        if let count = card.background { return background(count) }
        if card.state == .working, let crew = card.crew, crew.running + crew.waiting > 0 { return self.crew(crew) }
        if card.outcome != nil { return nil }
        return card.state == .working ? card.activity : card.preview
    }

    static func terminalQuestion(_ card: SessionCard) -> String {
        card.hasOptionalQuestion ? "可稍后答，请到终端查看。" : "它在等你，要到终端里处理。"
    }

    static func background(_ count: Int) -> String { "后台还有 \(count) 个任务" }

    /// A session whose message did not arrive, or may not have.
    static func stuck(_ stuck: Stuck) -> String { stuck.failed > 0 ? "有消息没发出去" : "送达待核对" }

    /// The same for the whole inbox. Nil: everything has arrived.
    static func stuck(_ all: [Stuck]) -> String? {
        let failed = all.reduce(0) { $0 + $1.failed }, uncertain = all.reduce(0) { $0 + $1.uncertain }
        return failed > 0 ? "\(failed) 条消息没发出去" : uncertain > 0 ? "\(uncertain) 条消息待核对" : nil
    }

    static func crew(_ counts: CrewCounts) -> String {
        var parts: [String] = []
        if counts.running > 0 { parts.append("\(counts.running) 个 worker 在跑") }
        if counts.waiting > 0 { parts.append(parts.isEmpty ? "\(counts.waiting) 个 worker 在等主会话" : "\(counts.waiting) 个在等主会话") }
        if parts.isEmpty, counts.done > 0 { parts.append("\(counts.done) 个 worker 已完成") }
        if counts.failed > 0 { parts.append(parts.isEmpty ? "\(counts.failed) 个 worker 没做完" : "\(counts.failed) 个没做完") }
        return parts.joined(separator: "，")
    }

    static func elapsed(from start: Int64, to end: Int64) -> String {
        let minutes = max(0, end - start) / 60_000
        if minutes < 1 { return "不到 1 分钟" }
        if minutes < 60 { return "\(minutes) 分钟" }
        if minutes < 24 * 60 { return "\(minutes / 60) 小时" }
        return "\(minutes / (24 * 60)) 天"
    }

    /// Today or within twelve hours: at one in the morning, 23:50 is not “昨天” yet.
    static func isRecent(_ at: Int64, now: Date = Date(), calendar: Calendar = .current) -> Bool {
        let date = Date(timeIntervalSince1970: Double(at) / 1000)
        return calendar.isDate(date, inSameDayAs: now) || now.timeIntervalSince(date) < 12 * 3600
    }

    /// 22:36 today, 昨天, then the date.
    static func stamp(_ at: Int64, now: Date = Date(), calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: Double(at) / 1000)
        if isRecent(at, now: now, calendar: calendar) { return clock(date, calendar: calendar) }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
           calendar.isDate(date, inSameDayAs: yesterday) { return "昨天" }
        let parts = calendar.dateComponents([.month, .day], from: date)
        return "\(parts.month ?? 1)月\(parts.day ?? 1)日"
    }

    static func clock(_ date: Date, calendar: Calendar = .current) -> String {
        let parts = calendar.dateComponents([.hour, .minute], from: date)
        return String(format: "%d:%02d", parts.hour ?? 0, parts.minute ?? 0)
    }

    /// A command breaks only at spaces, so that `--force` is never cut in half.
    /// Use it for display. Copying and VoiceOver get the original.
    static func command(_ text: String) -> String {
        var result = ""
        result.reserveCapacity(text.count + 16)
        for character in text {
            if character == "-" || character == "/" || character == "." {
                result += "\u{2060}\(character)\u{2060}"
            } else { result.append(character) }
        }
        return result
    }
}

extension EnvironmentValues {
    /// In a mixed inbox, the time of the last confirmed list replaces elapsed time.
    @Entry var inboxStamp: String? = nil
}

/// Counts minutes since `start` without redrawing its row. Pass `frozen` while
/// the phone is offline: it does not know how the work is going then.
struct ElapsedText: View {
    @Environment(\.inboxStamp) private var stamp
    let start: Int64
    var frozen: Date? = nil
    /// “已用 ”, “等了 ”. The first minute always reads “刚刚”.
    var prefix = ""
    var movedAt: Int64?

    func words(_ end: Int64) -> String {
        let elapsed = end - start < 60_000 ? "刚刚" : prefix + Words.elapsed(from: start, to: end)
        guard let movedAt, movedAt <= end else { return elapsed }
        if end - movedAt < 60_000 { return end - start < 60_000 ? elapsed : elapsed + " · 刚有动作" }
        return elapsed + " · " + Words.elapsed(from: movedAt, to: end) + "前有动作"
    }

    var body: some View {
        if let stamp {
            Text(stamp).lineLimit(1).minimumScaleFactor(0.75)
        } else if let frozen {
            Text(words(frozen.linkMilliseconds))
        } else {
            TimelineView(.periodic(from: Date(timeIntervalSince1970: Double(start) / 1000), by: 60)) { tick in
                Text(words(max(tick.date, Date()).linkMilliseconds))
            }
        }
    }
}

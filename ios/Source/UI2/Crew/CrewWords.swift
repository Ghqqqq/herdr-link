import Foundation

/// Words for a worker, the same as on the Mac home. Pure, tested. A worker never
/// waits for the user, so nothing here is warm and nothing can be answered.
enum CrewWords {
    static func headline(_ crew: CrewState) -> String {
        var parts: [String] = []
        if !crew.running.isEmpty { parts.append("\(crew.running.count) 个在跑") }
        if !crew.waiting.isEmpty { parts.append("\(crew.waiting.count) 个在等") }
        for (state, label) in [(Worker.State.failed, "没做完"), (.stopped, "已停止"), (.done, "已完成"), (.unknown, "状态未知")] {
            let count = crew.workers.filter { $0.state == state }.count
            if count > 0 { parts.append("\(count) 个\(label)") }
        }
        return parts.joined(separator: "，")
    }

    /// What is still going on, and what went wrong. The animals next to it show the rest.
    static func brief(_ crew: CrewState) -> String {
        guard !crew.running.isEmpty || !crew.waiting.isEmpty else { return headline(crew) }
        var crew = crew
        crew.workers.removeAll { ![.running, .waiting, .failed].contains($0.state) }
        return headline(crew)
    }

    /// What stands at the right edge instead of a time, when there is something to say.
    static func state(_ worker: Worker) -> String? {
        switch worker.state {
        case .waiting: return "在等主会话"
        case .failed: return "没做完"
        case .stopped: return "已停止"
        case .done:
            switch worker.verdict {
            case .accepted: return "已验收"
            case .rework: return "等返工"
            case .reassigned: return "已转交"
            default: return "已交回"
            }
        case .running:
            if worker.verdict == .rework { return "返工中" }
            return worker.round > 1 ? "第 \(worker.round) 轮" : nil
        case .unknown: return "状态未知"
        }
    }

    static func line(_ worker: Worker) -> String {
        switch worker.state {
        case .waiting: return worker.question.map { "问主会话：\($0)" } ?? "等主会话回复"
        case .running: return PathWords.home(worker.activity ?? "正在处理")
        default: return firstLine(worker.summary) ?? worker.activity.map(PathWords.home) ?? ""
        }
    }

    static func mark(_ worker: Worker) -> Mark {
        switch worker.state {
        case .running: return .working
        case .waiting, .unknown: return .idle
        case .done: return .seen
        case .failed: return .failed
        case .stopped: return .stopped
        }
    }

    private static func waiting(_ crew: CrewState) -> [Worker] {
        crew.waiting.sorted { ($0.asking?.at ?? $0.movement ?? .max) < ($1.asking?.at ?? $1.movement ?? .max) }
    }

    /// The oldest open question takes precedence over recent activity.
    static func latest(_ crew: CrewState) -> String? {
        let waits = waiting(crew)
        let latest = crew.running.max { ($0.movement ?? $0.activityAt ?? 0) < ($1.movement ?? $1.activityAt ?? 0) }
        return (waits.first { $0.question != nil } ?? waits.first ?? latest).map { worker in
            // A worker without a name is called by its whole order.
            let name = worker.name.count > 18 ? worker.name.prefix(14).trimmingCharacters(in: .whitespaces) + "…" : worker.name
            return "\(name)：\(line(worker))"
        }
    }

    static func progress(_ run: CrewRun) -> String {
        var parts = ["验收条件 \(run.criteria) 项"]
        switch run.closed {
        case .passed: parts.append("已通过")
        case .blocked: parts.append("受阻")
        case .abandoned: parts.append("已放弃")
        default: break
        }
        return parts.joined(separator: "，")
    }

    static func usage(_ crew: CrewState) -> String? {
        let tokens = crew.workers.compactMap(\.tokens)
        guard !tokens.isEmpty else { return nil }
        return "已记录 \(amount(tokens.reduce(0, +))) token（\(tokens.count)/\(crew.workers.count) 个）"
    }

    /// Eight digits in a row say nothing at a glance.
    static func amount(_ count: Int) -> String {
        if count < 10_000 { return "\(count)" }
        let (value, unit) = count < 100_000_000 ? (Double(count) / 10_000, "万") : (Double(count) / 100_000_000, "亿")
        return value.formatted(.number.precision(.fractionLength(0...(value < 10 ? 1 : 0))).grouping(.never).locale(Locale(identifier: "zh_CN"))) + " " + unit
    }

    /// `earlier`: those that the Mac only counts are hidden too, and so many of all hidden ones have failed.
    static func hidden(_ all: CrewState, listed: CrewState, earlier: Int? = nil) -> String? {
        let count = all.workers.count - listed.workers.count
        guard count > 0 else { return nil }
        let failed = earlier ?? all.workers.filter { $0.state == .failed }.count - listed.workers.filter { $0.state == .failed }.count
        return "已隐藏 \(count) 个" + (earlier == nil ? "" : "和更早的") + (failed > 0 ? "，含 \(failed) 个没做完" : "")
    }

    // MARK: Lists

    struct Group: Equatable, Identifiable {
        enum Kind: String { case running, waiting, failed, stopped, finished, unknown }
        var kind: Kind
        var workers: [Worker]
        var id: String { kind.rawValue }
        var title: String {
            switch kind {
            case .running: return "在跑"
            case .waiting: return "在等主会话"
            case .failed: return "没做完"
            case .stopped: return "已停止"
            case .finished: return "已完成"
            case .unknown: return "状态未知"
            }
        }
    }

    /// What still goes on first, then what went wrong, then what is done. Work
    /// that nobody has accepted yet stands above work that is settled.
    static func groups(_ crew: CrewState) -> [Group] {
        func open(_ worker: Worker) -> Int { worker.verdict == .rework ? 0 : worker.verdict == .accepted || worker.verdict == .reassigned ? 2 : 1 }
        let done = crew.workers.filter { $0.state == .done }
        let sorted = done.enumerated().sorted { (open($0.element), $0.offset) < (open($1.element), $1.offset) }.map(\.element)
        return [Group(kind: .waiting, workers: waiting(crew)), Group(kind: .running, workers: crew.running),
                Group(kind: .unknown, workers: crew.workers.filter { $0.state == .unknown }),
                Group(kind: .failed, workers: crew.workers.filter { $0.state == .failed }),
                Group(kind: .stopped, workers: crew.workers.filter { $0.state == .stopped }),
                Group(kind: .finished, workers: sorted)].filter { !$0.workers.isEmpty }
    }

    // MARK: The feed

    /// A worker asks the main session. Its message has no first line of an order.
    static func isQuestion(_ item: FeedItem) -> Bool { item.worker?.event == .message && (item.sub ?? "").isEmpty && item.text?.isEmpty == false }

    static func event(_ item: FeedItem) -> String {
        let name = item.label ?? item.worker?.name ?? "worker", sub = item.sub.flatMap { $0.isEmpty || $0 == name ? nil : $0 }
        switch item.worker?.event {
        case .started: return "派出 \(name)" + (sub.map { "：\($0)" } ?? "")
        case .finished: return (firstLine(item.text) ?? sub).map { "\(name) 交回：\($0)" } ?? "\(name) 交回了结果"
        case .message where isQuestion(item): return "\(name) 问主会话：\(firstLine(item.text) ?? "")"
        case .message: return "补充给 \(name)" + (sub.map { "：\($0)" } ?? "")
        default: return name + (sub.map { "：\($0)" } ?? "")
        }
    }

    /// The first words of a text, without the signs of Markdown.
    static func firstLine(_ text: String?) -> String? {
        guard let text else { return nil }
        for line in Markdown.spoken(text).split(separator: "\n") {
            let words = line.drop { "#>*-+ \t".contains($0) }.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "`", with: "")
            if words.contains(where: { $0.isLetter || $0.isNumber }) { return PathWords.home(words.trimmingCharacters(in: .whitespaces)) }
        }
        return nil
    }
}

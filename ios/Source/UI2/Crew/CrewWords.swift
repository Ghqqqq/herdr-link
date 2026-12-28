import Foundation

/// Words for a worker, the same as on the Mac home. Pure, tested. A worker never
/// waits for the user, so nothing here is warm and nothing can be answered.
enum CrewWords {
    static func headline(_ crew: CrewState) -> String {
        var parts: [String] = []
        if !crew.running.isEmpty { parts.append("\(crew.running.count) 个在跑") }
        if !crew.waiting.isEmpty { parts.append("\(crew.waiting.count) 个在等") }
        let failed = crew.workers.filter { $0.state == .failed }.count
        let done = crew.finished.count - failed
        if done > 0 { parts.append("\(done) 个已完成") }
        if failed > 0 { parts.append("\(failed) 个没做完") }
        return parts.joined(separator: "，")
    }

    /// Only what is still going on. The animals next to it show the rest.
    static func brief(_ crew: CrewState) -> String {
        let parts = [crew.running.isEmpty ? nil : "\(crew.running.count) 个在跑", crew.waiting.isEmpty ? nil : "\(crew.waiting.count) 个在等"]
        let text = parts.compactMap { $0 }.joined(separator: "，")
        return text.isEmpty ? headline(crew) : text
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
        case .running: return worker.verdict == .rework || worker.round > 1 ? "返工中" : nil
        case .unknown: return nil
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

    /// The newest movement, for the second line of the strip.
    static func latest(_ crew: CrewState) -> String? {
        (crew.running.max { ($0.activityAt ?? 0) < ($1.activityAt ?? 0) } ?? crew.waiting.first).map { worker in
            // A worker without a name is called by its whole order.
            let name = worker.name.count > 18 ? worker.name.prefix(14).trimmingCharacters(in: .whitespaces) + "…" : worker.name
            return "\(name)：\(line(worker))"
        }
    }

    // MARK: Lists

    struct Group: Equatable, Identifiable {
        enum Kind: String { case running, waiting, failed, finished }
        var kind: Kind
        var workers: [Worker]
        var id: String { kind.rawValue }
        var title: String {
            switch kind {
            case .running: return "在跑"
            case .waiting: return "在等主会话"
            case .failed: return "没做完"
            case .finished: return "已完成"
            }
        }
    }

    /// What still goes on first, then what went wrong, then what is done. Work
    /// that nobody has accepted yet stands above work that is settled.
    static func groups(_ crew: CrewState) -> [Group] {
        func open(_ worker: Worker) -> Int { worker.verdict == .rework ? 0 : worker.verdict == .accepted || worker.verdict == .reassigned ? 2 : 1 }
        let done = crew.finished.filter { $0.state != .failed && $0.state != .stopped }
        let sorted = done.enumerated().sorted { (open($0.element), $0.offset) < (open($1.element), $1.offset) }.map(\.element)
        return [Group(kind: .running, workers: crew.running), Group(kind: .waiting, workers: crew.waiting),
                Group(kind: .failed, workers: crew.finished.filter { $0.state == .failed || $0.state == .stopped }),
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
        for line in text.split(separator: "\n") {
            let words = line.drop { "#>*-+ \t".contains($0) }.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "`", with: "")
            if words.contains(where: { $0.isLetter || $0.isNumber }) { return PathWords.home(words.trimmingCharacters(in: .whitespaces)) }
        }
        return nil
    }
}

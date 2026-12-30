import Foundation

/// What another assistant needs to go on: what was asked last, and what came of it. Marked, short, and
/// only a beginning: it stands in the panel of a new task and can be changed there. Pure, tested.
enum HandOn {
    /// Characters of each of the two.
    static let most = 1200

    static func text(_ items: [FeedItem], from agent: AgentKind) -> String? {
        // Only what the record of this conversation shows. A message that waits or was refused may even be
        // from another one that was in this terminal before.
        let items = items.filter { !$0.isLocal }
        guard let index = items.lastIndex(where: isRequest), let request = items[index].text else { return nil }
        // An answer from before the request belongs to another one.
        let answer = items[index...].last { $0.kind == .assistant && $0.text?.allSatisfy(\.isWhitespace) == false }?.text
        let name = Words.agent(agent)
        return ["接着做这件事。之前是 \(name) 在这个目录里做的。",
                "【我最后的要求】\n" + short(request),
                answer.map { "【\(name) 最后的回答】\n" + short($0) } ?? "【\(name) 还没有回答】"].joined(separator: "\n\n")
    }

    /// A command is no request.
    private static func isRequest(_ item: FeedItem) -> Bool {
        guard item.kind == .user, let text = item.text?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return false }
        return !(text.hasPrefix("/") && !text.contains("\n") && text.dropFirst().prefix { !$0.isWhitespace }.allSatisfy { $0.isLetter || $0 == "-" || $0 == ":" })
    }

    /// The beginning says what it is about, the end how it stands. Without signs that no message may carry.
    static func short(_ text: String, most: Int = most) -> String {
        let clean = PastedText.clean(text).trimmingCharacters(in: .whitespacesAndNewlines)
        guard clean.count > most else { return clean }
        let tail = most / 3
        return clean.prefix(most - tail).trimmingCharacters(in: .whitespacesAndNewlines) + "\n……（中间省略）……\n"
            + clean.suffix(tail).trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

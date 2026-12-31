import Foundation

/// One conversation that an assistant keeps on the Mac, open or not.
struct PastChat: Codable, Equatable, Identifiable {
    /// Made by the Mac, valid until its worker starts anew.
    var ref: String
    var agent: AgentKind
    var title: String
    var at: Int64
    var folder: String
    var path: String?
    var last: String?
    /// The session in which it is open now.
    var open: SessionID?
    var openKey: String?
    /// Its folder is missing, so nobody can go on there.
    var gone: Bool?
    struct Match: Codable, Equatable { var field: String, text: String }
    var match: Match?
    var id: String { ref }

    /// Include the parent from the first page, even if its twin comes much later.
    var place: String {
        guard folder != "~" else { return "主目录" }
        guard let parent = path?.split(separator: "/").dropLast().last, parent != "~" else { return folder }
        return "\(parent)/\(folder)"
    }

    var preview: String {
        guard let match, !match.text.isEmpty else { return last ?? "" }
        switch match.field {
        case "first": return "开头 · " + match.text
        case "last": return "结尾 · " + match.text
        case "title": return "原标题 · " + match.text
        case "name": return "取的名字 · " + match.text
        default: return last ?? ""
        }
    }

    /// The same conversation in a newer list, where it may have another `ref`.
    func isSame(as other: PastChat) -> Bool {
        agent == other.agent && title == other.title && path?.isEmpty == false && path == other.path &&
            at > 0 && at == other.at && last?.isEmpty == false && last == other.last
    }

    /// The rule of the Mac, for what is on the phone already: every word has to occur. Pure, tested.
    func matches(_ query: String, _ agent: AgentKind?) -> Bool {
        let text = [title, path ?? folder, last ?? ""].joined(separator: "\n")
        return (agent == nil || agent == self.agent) && query.split(whereSeparator: \.isWhitespace).allSatisfy { text.localizedCaseInsensitiveContains($0) }
    }

    /// A line that cannot be read does not cost the others.
    static func page(_ data: Data) -> HostMessage? {
        struct Line: Decodable {
            var chat: PastChat?
            init(from decoder: Decoder) throws { chat = try? PastChat(from: decoder) }
        }
        struct Page: Decodable { var type: String, nonce: String?, items: [Line]?, after: String? }
        guard let page = try? JSONDecoder().decode(Page.self, from: data), page.type == "history" else { return nil }
        // An assistant that this version does not know would come out as a shell.
        return HostMessage(type: page.type, chats: (page.items ?? []).compactMap(\.chat).filter { $0.agent != .shell }, after: page.after, nonce: page.nonce)
    }
}

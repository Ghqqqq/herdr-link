import Foundation

/// A picture or a file chosen for a message. Each copy has its own folder, also after delivery.
struct Attachment: Codable, Equatable, Identifiable {
    var id: String
    var name: String
    /// What the Mac is told, for example image/jpeg.
    var kind: String
    var size: Int
    /// Width by height of a picture, so that its place is right before it is read.
    var shape: Double?
    /// When it was chosen.
    var at: Int64
    /// The word of the Mac for it, once it is there. Good for one message and one day.
    var token: String?
    var tokenAt: Int64?

    /// What can be shown small. The assistants take the same four.
    static let pictures: Set = ["image/jpeg", "image/png", "image/gif", "image/webp"]
    var isPicture: Bool { Self.pictures.contains(kind) }
    var isPDF: Bool { kind == "application/pdf" || name.lowercased().hasSuffix(".pdf") }
    func isThere(_ now: Int64) -> Bool { token != nil && now - (tokenAt ?? 0) < 20 * 3_600_000 }

    /// A message that is sent once more needs new words.
    var withoutToken: Self {
        var file = self
        (file.token, file.tokenAt) = (nil, nil)
        return file
    }
}

/// The files of a message that has left. Its nonce identifies the copies in the conversation.
struct SentFiles: Codable, Equatable {
    var id: SessionID
    var files: [Attachment]
    /// Its line in the record of the Mac, once that has been seen.
    var row: String?
    var rowAt: Int64?
}

extension SessionCard {
    /// Closing an open page and writing into the terminal both use paths.
    var messageLimit: Int? { fallback == nil && !isPage ? inlineLimit : nil }
    var nextMessageLimit: Int? { isPage ? nil : inlineLimitAfterTurn ?? messageLimit }
}

/// What one message can take, in words for the user. Pure, tested.
enum FileRules {
    static let most = 10, each = 25 << 20, together = 200 << 20
    static let days: Int64 = 14 * 86_400_000
    static let empty = "空文件发不了"

    /// nil: it fits beside the others.
    static func refusal(_ name: String, _ size: Int, beside files: [Attachment]) -> String? {
        if size == 0 { return empty }
        if files.count >= most { return "一条消息最多带 \(most) 个文件" }
        if size > each { return "\(name) 有 \(words(size))，一个文件最多 25 MB" }
        if files.reduce(size, { $0 + $1.size }) > together { return "加上 \(name) 就超过 200 MB 了，请分两次发" }
        return nil
    }

    /// Files that came back from a message can be too many together with new ones.
    static func issue(_ files: [Attachment], text: String = "", limit: Int? = nil) -> String? {
        if files.count > most { return "一条消息最多带 \(most) 个文件，请先去掉 \(files.count - most) 个" }
        if files.reduce(0, { $0 + $1.size }) > together { return "这些文件超过 200 MB 了，请去掉几个" }
        return inlineIssue(files, text: text, limit: limit)
    }

    static func inlineIssue(_ files: [Attachment], text: String, limit: Int?) -> String? {
        if files.contains(where: { $0.size == 0 }) { return empty }
        guard let limit, !files.isEmpty else { return nil }
        // Leave room for the ids and delivery strategy, and each MIME header.
        // Each file is padded separately. JSON escapes quotes, backslashes and line feeds.
        let bytes = files.reduce(1024) { $0 + 256 + 4 * (($1.size + 2) / 3) }
        if bytes + 2 * text.utf8.count <= limit { return nil }
        let caption = text.utf8.reduce(0) { $0 + ($1 == 34 || $1 == 92 || $1 == 10 ? 2 : 1) }
        return bytes + caption > limit ? "这条消息太大了，请分两次发" : nil
    }

    /// Never less than it is, so that nobody reads “25 MB, at most 25 MB”.
    static func words(_ size: Int) -> String {
        let kb = Double(size) / 1024
        if kb < 1000 { return "\(max(1, Int(kb.rounded(.up)))) KB" }
        let mb = (kb / 1024 * 10).rounded(.up) / 10
        return mb < 10 ? String(format: "%.1f MB", mb) : "\(Int(mb.rounded(.up))) MB"
    }

    /// One component of a path. The Mac makes it safe and unique once more.
    static func name(_ raw: String, ext: String? = nil) -> String {
        let clean = String(raw.map { "/:\\\"".contains($0) || $0.isNewline ? "_" : $0 }).trimmingCharacters(in: CharacterSet(charactersIn: ". "))
        let whole = clean.isEmpty ? "file" : clean
        let old = (whole as NSString).pathExtension
        let stem = old.isEmpty ? whole : String(whole.dropLast(old.count + 1)), end = ext ?? old
        return String(stem.prefix(60)) + (end.isEmpty ? "" : "." + end.prefix(16))
    }
}

/// How the record of an assistant speaks of files: “[Image #1]” for a picture, and
/// the path in quotes for everything else. Pure, tested.
enum FileMarks {
    /// A newer attachment can outlive another one in the same message. Missing
    /// names come last, so a name from the Mac can never select a local copy.
    static func names(_ recorded: [String], beside files: [Attachment]) -> [String] {
        let local = files.filter { !$0.isPicture }.map(\.name)
        guard recorded.count > local.count else { return local }
        var missing = recorded
        for file in files {
            if let index = missing.firstIndex(of: file.name) { missing.remove(at: index) }
        }
        return local + missing
    }

    /// `text` still has the marks of pictures, see `FeedWords.ask`.
    static func split(_ text: String) -> (names: [String], text: String) {
        guard text.contains("/link-files/") else { return ([], text) }
        var names: [String] = []
        let rest = text.replacing(#/"[^"\n]*/link-files/\d{4}-\d{2}-\d{2}/([^"/\n]+)" ?/#) { match in
            // The Mac has put twelve signs behind the name, so that it is the only one.
            names.append(String(match.1).replacing(#/-[0-9a-f]{12}(?=\.|$)/#, with: ""))
            return ""
        }
        return (names, rest)
    }

    /// The words of the user alone.
    static func words(_ text: String) -> String { FeedWords.ask(split(text).text).text }
}

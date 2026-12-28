import Foundation

/// How a path is shown. The file name is what people look for, so it always
/// stays whole for as long as possible. The original text is what gets copied.
/// Pure, tested.
enum PathWords {
    /// “/Users/anna/work” becomes “~/work”, everywhere in a text.
    static func home(_ text: String) -> String {
        guard text.contains("/Users/") else { return text }
        var result = ""
        result.reserveCapacity(text.count)
        var rest = Substring(text)
        while let hit = rest.range(of: "/Users/") {
            let before = hit.lowerBound > rest.startIndex ? rest[rest.index(before: hit.lowerBound)] : result.last
            let name = rest[hit.upperBound...].prefix { $0.isLetter || $0.isNumber || $0 == "." || $0 == "_" || $0 == "-" }
            // “/Volumes/Old/Users/anna” is not this home, and “Shared” is nobody's.
            let starts = before.map { !($0.isLetter || $0.isNumber || "/._~-".contains($0)) } ?? true
            if starts, !name.isEmpty, name != "Shared" {
                result += rest[..<hit.lowerBound]
                result += "~"
            } else {
                result += rest[..<name.endIndex]
            }
            rest = rest[name.endIndex...]
        }
        return result + rest
    }

    struct Parts: Equatable {
        var name: String
        /// Without the closing slash. Empty for a bare file name.
        var folder: String
    }

    static func parts(_ path: String) -> Parts {
        var path = Substring(home(path.trimmingCharacters(in: .whitespacesAndNewlines)))
        while path.count > 1, path.hasSuffix("/") { path = path.dropLast() }
        if path.hasPrefix("./") { path = path.dropFirst(2) }
        guard let slash = path.lastIndex(of: "/"), path.count > 1 else { return Parts(name: String(path), folder: "") }
        let folder = path[..<slash]
        return Parts(name: String(path[path.index(after: slash)...]), folder: folder.isEmpty ? "/" : String(folder))
    }

    /// The folder in three lengths, longest first. The nearest folders say the most.
    static func folders(_ folder: String) -> [String] {
        let steps = folder.split(separator: "/")
        var result = [folder]
        for count in [3, 2, 1] where steps.count > count { result.append("…/" + steps.suffix(count).joined(separator: "/")) }
        return result
    }

    /// One path inside of a sentence. Longer ones lose folders from the left,
    /// then the middle of the name, never the ending.
    static func short(_ path: String, limit: Int = 30) -> String {
        let path = home(path)
        guard path.count > limit else { return path }
        let parts = self.parts(path)
        for candidate in folders(parts.folder).dropFirst() {
            let text = candidate + "/" + parts.name
            if text.count <= limit { return text }
        }
        guard parts.name.count > limit else { return parts.name }
        let tail = limit / 2, head = limit - tail - 1
        return parts.name.prefix(head) + "…" + parts.name.suffix(tail)
    }

    /// True for text that is one path and nothing else.
    static func isPath(_ text: String) -> Bool {
        guard text.count > 2, text.contains("/"), !text.contains("://"), !text.contains("\n"), !text.hasPrefix("//") else { return false }
        guard !text.contains(where: { "*{}|<>$\"'`;&=\\,()[]".contains($0) }) else { return false }
        let rooted = text.hasPrefix("/") || text.hasPrefix("~/") || text.hasPrefix("./") || text.hasPrefix("../")
        if text.contains(" ") {
            // “Application Support” is a folder, “swift test ~/x” is a command.
            return rooted && ![" -", " /", " ~", " ."].contains(where: text.contains)
        }
        if rooted { return true }
        guard let name = text.split(separator: "/").last, let dot = name.lastIndex(of: "."), dot > name.startIndex else { return false }
        return name[name.index(after: dot)...].contains(where: \.isLetter)
    }

    /// The picture in front of a file that was read.
    static func isPicture(_ path: String) -> Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "svg", "pdf"].contains((path as NSString).pathExtension.lowercased())
    }
}

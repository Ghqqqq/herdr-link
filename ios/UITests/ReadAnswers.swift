import Foundation

/// How the test Mac answers `feed.find`, `feed.around` and pages, by section 17 of docs/protocol-v2.md.
enum ReadAnswers {
    typealias Message = [String: Any]

    /// `rests`: so many answers come without a hit first, as in a very long record.
    static func find(_ message: Message, in rows: [Message], rests: Int) -> Message {
        let words = (message["query"] as? String ?? "").split(separator: " ").map(String.init)
        let step = Int(message["after"] as? String ?? "0") ?? 0
        if step < rests { return ["hits": [Message](), "next": String(step + 1)] }
        let options: String.CompareOptions = [.caseInsensitive, .widthInsensitive]
        let found = rows.reversed().filter { row in
            guard ["user", "assistant"].contains(row["kind"] as? String ?? ""), let text = row["text"] as? String else { return false }
            return !words.isEmpty && words.allSatisfy { text.range(of: $0, options: options) != nil }
        }
        let start = (step - rests) * 20, page = found.dropFirst(start).prefix(20)
        let hits = page.map { row -> Message in
            let text = (row["text"] as? String ?? "").replacingOccurrences(of: "\n", with: " ")
            let first = words.compactMap { text.range(of: $0, options: options)?.lowerBound }.min() ?? text.startIndex
            let from = text.index(first, offsetBy: -30, limitedBy: text.startIndex) ?? text.startIndex
            let shown = String(text[from...].prefix(150))
            let marks = words.compactMap { shown.range(of: $0, options: options) }.map { range -> [Int] in
                let place = NSRange(range, in: shown)
                return [place.location, place.length]
            }
            return ["item": row["id"] ?? "", "role": row["kind"] ?? "", "at": row["at"] ?? 0, "text": shown, "marks": marks]
        }
        return ["hits": Array(hits)].merging(found.count > start + 20 ? ["next": String(step + 1)] : [:]) { $1 }
    }

    static func around(_ item: String, in rows: [Message]) -> [Message]? {
        guard let place = rows.firstIndex(where: { $0["id"] as? String == item }) else { return nil }
        return Array(rows[max(0, place - 2)...min(rows.count - 1, place + 2)])
    }

    /// Complete lines, at most `size` bytes. `after` is the number of lines before the page.
    static func page(_ body: String, diff: Bool, isPart: Bool, after: String?, size: Int) -> Message {
        let lines = body.split(separator: "\n", omittingEmptySubsequences: false).map(String.init), start = Int(after ?? "0") ?? 0
        var end = start, bytes = 0
        while end < lines.count, end == start || bytes + lines[end].utf8.count < size { bytes += lines[end].utf8.count + 1; end += 1 }
        var from: Message = ["line": start + 1]
        if diff {
            var file = "", old = 0, new = 0
            for line in lines[..<start] {
                if line.hasPrefix("+++ ") { file = String(line.dropFirst(6)) } else if line.hasPrefix("--- ") { continue }
                else if line.hasPrefix("@@"), let range = line.firstMatch(of: #/-(\d+)[^+]*\+(\d+)/#) { (old, new) = (Int(range.1) ?? 0, Int(range.2) ?? 0) }
                else if line.hasPrefix(" ") { old += 1; new += 1 } else if line.hasPrefix("-") { old += 1 } else if line.hasPrefix("+") { new += 1 }
            }
            from.merge(["file": file, "old": old, "new": new]) { $1 }
        }
        let more = end < lines.count
        var answer: Message = ["body": lines[start..<end].joined(separator: "\n") + (more ? "\n" : ""), "diff": diff, "truncated": isPart && !more, "from": from]
        if more { answer["next"] = String(end) }
        if more, after == nil, !diff, !isPart { answer["tail"] = lines.suffix(40).joined(separator: "\n") }
        return answer
    }
}

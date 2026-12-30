import Foundation

/// What a command wrote, as a person would have seen it at the end: without
/// colour codes, with progress lines that replaced each other. Pure, tested.
enum OutputText {
    /// `isPage`: a part of something longer. Empty lines at its ends belong to it, only its last line end does not.
    static func clean(_ raw: String, isPage: Bool = false) -> String {
        func done(_ text: String) -> String { isPage ? text.hasSuffix("\n") ? String(text.dropLast()) : text : trimmed(text) }
        var bytes = Array(raw.utf8)
        guard bytes.contains(where: { $0 < 32 && $0 != 10 }) || bytes.contains(127) || raw.unicodeScalars.contains("\u{9b}") else { return done(raw) }
        if raw.unicodeScalars.contains("\u{9b}") { bytes = Array(raw.replacingOccurrences(of: "\u{9b}", with: "\u{1b}[").utf8) }
        var out: [UInt8] = []
        out.reserveCapacity(bytes.count)
        var line = 0
        /// Set by a carriage return: the next character starts the line again.
        var restarts = false
        var i = 0
        while i < bytes.count {
            let byte = bytes[i]
            i += 1
            switch byte {
            case 27: i = end(ofEscape: bytes, from: i)
            case 10:
                restarts = false
                out.append(10)
                line = out.count
            case 13: restarts = true
            case 8:
                // One character back, which can be several bytes long.
                while out.count > line, let last = out.popLast(), last & 0xC0 == 0x80 {}
            case 9:
                if restarts { out.removeSubrange(line...); restarts = false }
                out.append(contentsOf: [UInt8](repeating: 32, count: 8 - (out.count - line) % 8))
            case 0..<32, 127: break
            default:
                if restarts { out.removeSubrange(line...); restarts = false }
                out.append(byte)
            }
        }
        return done(String(decoding: out, as: UTF8.self))
    }

    /// Index after an escape sequence that begins before `start`.
    private static func end(ofEscape bytes: [UInt8], from start: Int) -> Int {
        guard start < bytes.count else { return start }
        var i = start + 1
        switch bytes[start] {
        case 91: // [ … letter
            while i < bytes.count, !(64...126).contains(bytes[i]) { i += 1 }
            return min(bytes.count, i + 1)
        case 93, 80, 95, 94: // ] P _ ^ … BEL or ESC \
            while i < bytes.count, bytes[i] != 7, bytes[i] != 27, bytes[i] != 10 { i += 1 }
            if i < bytes.count, bytes[i] == 27 { return min(bytes.count, i + 2) }
            return i < bytes.count && bytes[i] == 7 ? i + 1 : i
        case 40, 41, 35: return min(bytes.count, start + 2)
        default: return start + 1
        }
    }

    /// Empty lines at both ends say nothing. Leading spaces of the first line stay.
    private static func trimmed(_ text: String) -> String {
        var lines = text.split(separator: "\n", omittingEmptySubsequences: false)[...]
        func blank(_ line: Substring?) -> Bool { line.map { $0.allSatisfy(\.isWhitespace) } ?? false }
        guard blank(lines.first) || blank(lines.last) else { return text }
        while blank(lines.first) { lines = lines.dropFirst() }
        while blank(lines.last) { lines = lines.dropLast() }
        return lines.joined(separator: "\n")
    }

    /// The first lines say what it was, the last ones how it ended.
    struct Preview: Equatable, Sendable {
        var head = ""
        /// Lines between the two parts.
        var hidden = 0
        var tail = ""
        var lines = 0
        /// Something is cut: lines, or the end of very long ones.
        var isCut = false
        /// Nobody has counted the lines between the two parts.
        var isLong = false

        /// The first page of an output, and its true end.
        init(_ page: String, end: String?) {
            self.init(page, head: end == nil ? 12 : 3, tail: 0)
            let last = end.map { Preview($0, head: 0, tail: 9) }
            tail = last.map { $0.tail.isEmpty ? $0.head : $0.tail } ?? ""
            hidden = 0
            (isCut, isLong) = (true, true)
        }

        init(_ text: String, head first: Int = 3, tail last: Int = 9, columns: Int = 220) {
            let all = text.split(separator: "\n", omittingEmptySubsequences: false)
            lines = text.isEmpty ? 0 : all.count
            var cut = false
            func join(_ part: ArraySlice<Substring>) -> String {
                part.map { line in
                    guard line.utf8.count > columns, line.count > columns else { return String(line) }
                    cut = true
                    return line.prefix(columns) + "…"
                }.joined(separator: "\n")
            }
            // Two or three hidden lines are not worth a gap.
            if all.count <= first + last + 3 { head = join(all[...]) }
            else {
                head = join(all.prefix(first))
                tail = join(all.suffix(last))
                hidden = all.count - first - last
            }
            isCut = cut || hidden > 0
        }
    }
}

extension OutputText {
    /// Width in monospaced columns. Chinese characters count for more.
    static func columns<Text: StringProtocol>(_ line: Text) -> Double {
        line.unicodeScalars.reduce(0) { $0 + ($1.value > 0x2E7F ? 1.7 : 1) }
    }
}

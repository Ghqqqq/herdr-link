import Foundation

/// Unified diffs, including Git's extended file headers. All IDs are offsets
/// in the original UTF-8 buffer. The sign column is represented by Line.kind.
enum Diff {
    struct File: Identifiable, Equatable, Sendable {
        enum Kind: Sendable { case modified, created, deleted, renamed }
        let id: Int
        var oldPath: String?
        var newPath: String?
        var kind: Kind = .modified
        var hunks: [Hunk] = []
        var additions = 0
        var deletions = 0
        var path: String { newPath ?? oldPath ?? "" }
    }

    struct Hunk: Identifiable, Equatable, Sendable {
        let id: Int
        let header: String
        let oldStart: Int
        let oldCount: Int
        let newStart: Int
        let newCount: Int
        var lines: [Line] = []
        var additions = 0
        var deletions = 0
        var isTruncated = false
    }

    struct Line: Identifiable, Equatable, Sendable {
        enum Kind: Sendable { case context, addition, deletion }
        let id: Int
        let kind: Kind
        let oldNumber: Int?
        let newNumber: Int?
        let text: String
        var noNewline = false
    }

    /// `start`: a page from the middle of a longer diff. Its first lines have no header, they go on here.
    static func parse(_ source: String, from start: BodyPage.Start? = nil) -> [File] {
        var input = source
        var parser = Parser()
        if let start, let old = start.old, let new = start.new { parser.goOn(in: start.file, old, new, id: source.utf8.count) }
        input.withUTF8 { (bytes: UnsafeBufferPointer<UInt8>) -> Void in
            guard let base = bytes.baseAddress else { return }
            var start = 0
            while start < bytes.count {
                let lf = memchr(base + start, 10, bytes.count - start)
                let end = lf.map { UnsafeRawPointer(base).distance(to: UnsafeRawPointer($0)) } ?? bytes.count
                let count = end - start - (end > start && bytes[end - 1] == 13 ? 1 : 0)
                if count > 0 {
                    if parser.isOpen, Self.isHeader(bytes, start, end + 1, first: parser.isFresh) {
                        if parser.isFresh { parser.finishHunk() } else { parser.finishFile() }
                    }
                    parser.read(UnsafeBufferPointer(start: base + start, count: count), at: start)
                }
                start = end + 1
            }
        }
        parser.finishFile()
        return parser.files
    }

    /// In a hunk of unknown length “--- a/x” can also be a deleted line. The two lines below it tell.
    private static func isHeader(_ bytes: UnsafeBufferPointer<UInt8>, _ start: Int, _ next: Int, first: Bool) -> Bool {
        func begins(_ place: Int, _ word: StaticString) -> Bool {
            place + word.utf8CodeUnitCount <= bytes.count && memcmp(bytes.baseAddress! + place, word.utf8Start, word.utf8CodeUnitCount) == 0
        }
        if begins(start, "--- ") {
            // The page may end between them.
            guard next < bytes.count else { return begins(start, "--- a/") || begins(start, "--- /") }
            guard begins(next, "+++ ") else { return false }
            guard let lf = memchr(bytes.baseAddress! + next, 10, bytes.count - next) else { return true }
            let third = UnsafeRawPointer(bytes.baseAddress!).distance(to: UnsafeRawPointer(lf)) + 1
            return third < bytes.count ? begins(third, "@@ ") : begins(start, "--- a/") || begins(start, "--- /")
        }
        return first && begins(start, "+++ ") && (next < bytes.count ? begins(next, "@@ ") : begins(start, "+++ b/") || begins(start, "+++ /"))
    }

    private struct Parser {
        /// The page began inside of a hunk, and nobody knows how long that one is.
        var isOpen = false
        var isFresh: Bool { hunk?.lines.isEmpty == true }
        var files: [File] = []
        var file = File(id: 0)
        var hunk: Hunk?
        var oldNumber = 0
        var newNumber = 0
        var oldLeft = 0
        var newLeft = 0
        var hasFile = false
        var sawOldPath = false

        mutating func goOn(in path: String?, _ old: Int, _ new: Int, id: Int) {
            beginFile(id)
            (file.oldPath, file.newPath) = (path, path)
            (oldNumber, newNumber, oldLeft, newLeft) = (old, new, .max, .max)
            hunk = Hunk(id: id, header: "", oldStart: old, oldCount: 0, newStart: new, newCount: 0)
            isOpen = true
        }

        mutating func finishHunk() {
            if isOpen { (isOpen, oldLeft, newLeft) = (false, 0, 0) }
            // A page can begin right at a header.
            if hunk?.header.isEmpty == true, hunk?.lines.isEmpty == true { hunk = nil }
            guard var complete = hunk else { return }
            complete.isTruncated = oldLeft != 0 || newLeft != 0
            file.additions += complete.additions
            file.deletions += complete.deletions
            file.hunks.append(complete)
            hunk = nil
        }

        mutating func finishFile() {
            let isEmpty = isOpen && isFresh
            finishHunk()
            if hasFile, !isEmpty { files.append(file) }
            hasFile = false
            sawOldPath = false
        }

        mutating func beginFile(_ offset: Int) {
            finishFile()
            file = File(id: offset)
            hasFile = true
        }

        mutating func read(_ bytes: UnsafeBufferPointer<UInt8>, at offset: Int) {
            let first = bytes[0]
            if hunk != nil {
                if first == 92 { // A backslash line annotates the preceding line on either side.
                    if let n = hunk?.lines.count, n > 0,
                       String(decoding: bytes, as: UTF8.self).hasPrefix("\\ No newline at end of file") {
                        hunk?.lines[n - 1].noNewline = true
                    }
                    return
                }
                if oldLeft > 0 || newLeft > 0 {
                    let kind: Line.Kind
                    switch first {
                    case 32: kind = .context
                    case 43: kind = .addition
                    case 45: kind = .deletion
                    default: return readHeader(String(decoding: bytes, as: UTF8.self), at: offset)
                    }
                    let body = UnsafeBufferPointer(start: bytes.baseAddress?.advanced(by: 1), count: bytes.count - 1)
                    hunk?.lines.append(Line(id: offset, kind: kind, oldNumber: kind == .addition ? nil : oldNumber,
                                            newNumber: kind == .deletion ? nil : newNumber,
                                            text: String(decoding: body, as: UTF8.self)))
                    if kind == .addition { hunk?.additions += 1 }
                    else { oldNumber += 1; oldLeft -= 1 }
                    if kind == .deletion { hunk?.deletions += 1 }
                    else { newNumber += 1; newLeft -= 1 }
                    return
                }
            }
            readHeader(String(decoding: bytes, as: UTF8.self), at: offset)
        }

        mutating func readHeader(_ text: String, at offset: Int) {
            if text.hasPrefix("diff --git ") {
                beginFile(offset)
                let paths = text.dropFirst(11)
                if let split = paths.range(of: " b/") ?? paths.range(of: " \"b/") {
                    file.oldPath = Self.path(paths[..<split.lowerBound])
                    file.newPath = Self.path(paths[paths.index(after: split.lowerBound)...])
                }
            } else if text.hasPrefix("--- ") {
                if sawOldPath || hunk != nil || !hasFile { beginFile(offset) }
                sawOldPath = true
                file.oldPath = Self.path(text.dropFirst(4))
                if file.oldPath == nil { file.kind = .created }
            } else if text.hasPrefix("+++ ") {
                if !hasFile { beginFile(offset) }
                file.newPath = Self.path(text.dropFirst(4))
                if file.newPath == nil { file.kind = .deleted }
            } else if text.hasPrefix("@@ ") {
                finishHunk()
                let fields = text.split(separator: " ", maxSplits: 3)
                guard fields.count >= 3, fields[1].first == "-", fields[2].first == "+",
                      let old = Self.range(fields[1].dropFirst()), let new = Self.range(fields[2].dropFirst()) else { return }
                if !hasFile { beginFile(offset) }
                oldNumber = old.start
                newNumber = new.start
                oldLeft = old.count
                newLeft = new.count
                hunk = Hunk(id: offset, header: text, oldStart: old.start, oldCount: old.count,
                            newStart: new.start, newCount: new.count)
            } else if text.hasPrefix("rename from ") || text.hasPrefix("rename to ") {
                if !hasFile { beginFile(offset) }
                file.kind = .renamed
                if text.hasPrefix("rename from ") { file.oldPath = Self.unquote(text.dropFirst(12)) }
                else { file.newPath = Self.unquote(text.dropFirst(10)) }
            } else if text.hasPrefix("new file mode ") {
                if !hasFile { beginFile(offset) }
                file.kind = .created
                file.oldPath = nil
            } else if text.hasPrefix("deleted file mode ") {
                if !hasFile { beginFile(offset) }
                file.kind = .deleted
                file.newPath = nil
            }
        }

        private static func range(_ field: Substring) -> (start: Int, count: Int)? {
            let parts = field.split(separator: ",", maxSplits: 1, omittingEmptySubsequences: false)
            guard let first = parts.first, let start = Int(first), start >= 0, start <= Int32.max,
                  let count = parts.count == 1 ? 1 : Int(parts[1]), count >= 0, count <= Int32.max else { return nil }
            return (start, count)
        }

        private static func path(_ raw: Substring) -> String? {
            let path = unquote(raw.prefix { $0 != "\t" })
            if path == "/dev/null" { return nil }
            if path.hasPrefix("a/") || path.hasPrefix("b/") { return String(path.dropFirst(2)) }
            return path
        }

        // Git quotes non-ASCII paths as octal UTF-8 bytes by default.
        private static func unquote(_ path: Substring) -> String {
            guard path.first == "\"" else { return String(path) }
            let bytes = Array(path.utf8)
            var output: [UInt8] = []
            var i = 1
            while i < bytes.count, bytes[i] != 34 {
                if bytes[i] == 92, i + 1 < bytes.count {
                    i += 1
                    if i + 2 < bytes.count, (48...51).contains(bytes[i]),
                       (48...55).contains(bytes[i + 1]), (48...55).contains(bytes[i + 2]) {
                        output.append((bytes[i] - 48) << 6 | (bytes[i + 1] - 48) << 3 | (bytes[i + 2] - 48))
                        i += 3
                        continue
                    }
                    switch bytes[i] {
                    case 110: output.append(10)
                    case 116: output.append(9)
                    case 114: output.append(13)
                    default: output.append(bytes[i])
                    }
                } else { output.append(bytes[i]) }
                i += 1
            }
            return String(decoding: output, as: UTF8.self)
        }
    }
}

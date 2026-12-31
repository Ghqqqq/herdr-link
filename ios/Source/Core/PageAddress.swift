import Foundation

/// What an address leads to. A page of the Mac keeps the address that it has
/// there, because origin, cookies and secure context hang on it. Pure, tested.
enum PageAddress: Hashable, Sendable {
    /// `http://localhost:5173/…`, also with 127.0.0.1, [::1] and app.localhost.
    case local(URL)
    case file(MacFile)
    case web(URL)

    /// `hosts`: other names of the Mac. A page under one of them is the same page.
    init?(_ url: URL, hosts: [String] = []) {
        if let file = MacFile(url: url) { self = .file(file); return }
        guard let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme), var name = url.host?.lowercased(), !name.isEmpty else { return nil }
        while name.hasSuffix(".") { name.removeLast() }
        name = name.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        if ["localhost", "127.0.0.1", "::1"].contains(name) || name.hasSuffix(".localhost") { self = .local(url); return }
        guard ["0.0.0.0", "::"].contains(name) || hosts.contains(where: { $0.lowercased() == name }) else { self = .web(url); return }
        guard var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        parts.host = "localhost"
        guard let url = parts.url else { return nil }
        self = .local(url)
    }

    /// What somebody typed: a port, an address with or without its beginning, a path.
    static func typed(_ text: String, hosts: [String] = [], beside path: String? = nil) -> PageAddress? {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.utf8.count <= 4096, !text.contains(where: \.isNewline) else { return nil }
        if text.allSatisfy({ $0.isASCII && $0.isNumber }) {
            return UInt16(text).flatMap { URL(string: "http://localhost:\($0)/") }.map(PageAddress.local)
        }
        if ["/", "~/", "./", "../", "file:"].contains(where: text.lowercased().hasPrefix) { return MacFile(link: text).map(PageAddress.file) }
        if let range = text.range(of: "://") {
            guard ["http", "https"].contains(text[..<range.lowerBound].lowercased()) else { return nil }
            return URL(string: text).flatMap { PageAddress($0, hosts: hosts) }
        }
        if let path, let file = MacFile(link: text), !MacFile.looksLikeHost(text, hosts: hosts) {
            // A name alone replaces the name in the field. A written folder
            // still starts at the session, as it does in a message.
            if !file.path.contains("/"), let slash = path.lastIndex(of: "/") {
                let folder = String(path[...slash])
                let joined: String
                if folder.lowercased().hasPrefix("file:") {
                    let safe = CharacterSet.urlPathAllowed.subtracting(CharacterSet(charactersIn: "?#%"))
                    guard let part = file.path.addingPercentEncoding(withAllowedCharacters: safe) else { return nil }
                    joined = folder + part
                } else {
                    joined = folder + file.path
                }
                return MacFile(path: joined, tail: file.tail, line: file.line, column: file.column).map(PageAddress.file)
            }
            return .file(file)
        }
        let host = text.prefix { !"/?#".contains($0) }
        guard !host.isEmpty, !host.contains(where: \.isWhitespace), !host.contains("@") else { return nil }
        // Names without a dot are machines at home. They rarely have a certificate.
        let isLocal = host.lowercased().hasPrefix("localhost") || host.contains(":") || host.first?.isNumber == true
        guard isLocal || host.contains(".") else { return nil }
        if let url = URL(string: "http://" + text), case .local(let local)? = PageAddress(url, hosts: hosts) { return .local(local) }
        return URL(string: (isLocal ? "http://" : "https://") + text).flatMap { PageAddress($0, hosts: hosts) }
    }

    /// The port on the Mac. Nil when the phone cannot stand in for it.
    var port: UInt16? {
        guard case .local(let url) = self, let port = url.port, (1024...65535).contains(port) else { return nil }
        return UInt16(port)
    }

    /// Only these may show a certificate that nobody has signed.
    static func isLoopback(_ host: String) -> Bool {
        let host = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        return ["localhost", "127.0.0.1", "::1"].contains(host) || host.hasSuffix(".localhost")
    }

    /// One line for the bar: where the page is, not how it got there.
    static func label(_ url: URL) -> String {
        let host = url.host ?? ""
        guard isLoopback(host) else { return host.hasPrefix("www.") ? String(host.dropFirst(4)) : host }
        let path = url.path(percentEncoded: false)
        let name = host.contains(":") && !host.hasPrefix("[") ? "[\(host)]" : host
        return name + (url.port.map { ":\($0)" } ?? "") + (path == "/" ? "" : path)
    }
}

/// A page or a picture in a file on the Mac, written by an assistant as a link
/// or as code. The Mac finds it: absolute, from the home folder, or from the
/// folder of the session.
struct MacFile: Hashable, Sendable {
    static let kinds: Set<String> = ["html", "htm", "xhtml", "svg", "pdf", "png", "jpg", "jpeg", "gif", "webp", "avif", "heic"]
    static let text: Set<String> = [
        "txt", "log", "md", "csv", "json", "jsonl", "yaml", "yml", "toml", "xml", "css", "js", "jsx", "ts", "tsx", "py",
        "swift", "m", "mm", "c", "h", "cc", "cpp", "hpp", "go", "rs", "rb", "java", "kt", "sh", "bash", "zsh", "sql"
    ]
    private static let scheme = "macfile"

    /// HTML and SVG can run scripts and ask for other ports on the Mac.
    static func needsWebPorts(_ ext: String) -> Bool {
        let ext = ext.lowercased()
        return !text.contains(ext) && (!kinds.contains(ext) || ["html", "htm", "xhtml", "svg"].contains(ext))
    }

    /// Keep the written path for the bar. Text needs an explicit path on
    /// the Mac, which alone knows the session's folder and checks its bounds.
    let path: String
    var requestPath: String {
        if Self.text.contains((name as NSString).pathExtension.lowercased()),
           !["/", "~/", "./", "../", "file:"].contains(where: path.lowercased().hasPrefix) { return "./" + path }
        return path
    }
    let line: Int?
    let column: Int?
    /// Query and anchor, for the page itself.
    let tail: String

    var name: String {
        let name = path.split(separator: "/").last.map(String.init) ?? path
        return path.lowercased().hasPrefix("file:") ? name.removingPercentEncoding ?? name : name
    }

    /// The target of a link: `docs/a.html`, `</My Site/a.html>`, `file:///…/a.html#top`.
    init?(link: String) {
        var text = link.trimmingCharacters(in: .whitespaces)
        if text.hasPrefix("<"), text.hasSuffix(">") { text = String(text.dropFirst().dropLast()) }
        let isURL = text.lowercased().hasPrefix("file:")
        let cut = text.firstIndex { $0 == "?" || $0 == "#" } ?? text.endIndex
        var path = String(text[..<cut])
        var tail = String(text[cut...])
        var line: Int?, column: Int?
        // Looking for a pattern is slow, and a long answer can hold hundreds of links.
        if path.utf8.last.map({ $0 >= 48 && $0 <= 57 }) == true, path.utf8.contains(58), let match = path.firstMatch(of: #/:([0-9]+)(?::([0-9]+))?$/#) {
            guard let number = Int(match.1), number > 0 else { return nil }
            line = number
            if let col = match.2 {
                guard let number = Int(col), number > 0 else { return nil }
                column = number
            }
            path.removeSubrange(match.range)
        } else if tail.hasPrefix("#L"), let match = tail.wholeMatch(of: #/#L([0-9]+)(?:C([0-9]+))?(?:-L?[0-9]+(?:C[0-9]+)?)?/#) {
            guard let number = Int(match.1), number > 0 else { return nil }
            line = number
            if let col = match.2 {
                guard let number = Int(col), number > 0 else { return nil }
                column = number
            }
            tail = ""
        }
        if isURL {
            guard path.lowercased().hasPrefix("file:///") || path.lowercased().hasPrefix("file://localhost/") else { return nil }
        } else {
            path = path.removingPercentEncoding ?? path
            guard !path.contains(":") else { return nil }
        }
        self.init(path: path, tail: tail, line: line, column: column)
    }

    private static let commandDirs: Set<String> = [
        "bin", "sbin", ".bin", "libexec", "scripts", "script", "tools",
        "debug", "release", "node_modules", ".venv", "venv"
    ]
    private static let programs: Set<String> = [
        "python", "python3", "pytest", "node", "npm", "npx", "pnpm", "yarn", "bun", "deno", "tsc",
        "go", "cargo", "rustc", "swift", "swiftc", "ruby", "perl", "php", "java", "gcc", "clang",
        "make", "git", "rg", "fd", "jq", "sed", "awk", "grep", "cat", "head", "tail", "open",
        "bash", "zsh", "sh", "env", "uv", "pip", "pip3", "lint", "app", "cli", "tool", "run",
        "build", "check", "test"
    ]

    /// Resolve a relative file path against the folder of an open file.
    func resolved(beside base: String) -> MacFile? {
        let lowerPath = path.lowercased()
        if lowerPath.hasPrefix("/") || lowerPath.hasPrefix("~/") || lowerPath.hasPrefix("file:") { return self }
        enum Base { case relative, home, absolute, fileURL(String) }
        let lowerBase = base.lowercased()
        let kind: Base
        let rawBase: Substring
        if lowerBase.hasPrefix("file:///") {
            kind = .fileURL("file:///")
            rawBase = base.dropFirst(8)
        } else if lowerBase.hasPrefix("file://localhost/") {
            kind = .fileURL("file://localhost/")
            rawBase = base.dropFirst(17)
        } else if base.hasPrefix("~/") {
            kind = .home
            rawBase = base.dropFirst(2)
        } else if base.hasPrefix("/") {
            kind = .absolute
            rawBase = base.dropFirst(1)
        } else {
            kind = .relative
            rawBase = Substring(base)
        }

        let parentRaw: [Substring]
        if let slash = rawBase.lastIndex(of: "/") {
            parentRaw = rawBase[..<slash].split(separator: "/")
        } else {
            parentRaw = []
        }

        var parts: [String] = []
        let canEscape: Bool
        switch kind {
        case .relative, .home: canEscape = true
        case .absolute, .fileURL: canEscape = false
        }
        func push(_ segment: String) {
            if segment.isEmpty || segment == "." { return }
            if segment == ".." {
                if let last = parts.last, last != ".." { parts.removeLast() }
                else if canEscape { parts.append("..") }
                return
            }
            parts.append(segment)
        }

        for part in parentRaw { push(String(part)) }

        let safe = CharacterSet.urlPathAllowed.subtracting(CharacterSet(charactersIn: "/?#%"))
        for part in path.split(separator: "/") {
            let segment = String(part)
            if segment.isEmpty || segment == "." || segment == ".." {
                push(segment)
            } else if case .fileURL = kind {
                guard let encoded = segment.addingPercentEncoding(withAllowedCharacters: safe) else { return nil }
                parts.append(encoded)
            } else {
                parts.append(segment)
            }
        }
        guard !parts.isEmpty else { return nil }

        let joined: String
        switch kind {
        case .relative: joined = parts.joined(separator: "/")
        case .home: joined = "~/" + parts.joined(separator: "/")
        case .absolute: joined = "/" + parts.joined(separator: "/")
        case .fileURL(let prefix): joined = prefix + parts.joined(separator: "/")
        }
        return MacFile(path: joined, tail: tail, line: line, column: column)
    }

    /// Code that is one path and nothing else. A command that ends in a file is not.
    init?(code: String) {
        // Most code is a word. A file has a folder or an ending.
        guard code.utf8.contains(where: { $0 == 47 || $0 == 46 }) else { return nil }
        guard code.count > 4, !code.contains(where: { "*{}|<>$\"'`;&=\\,[]!?".contains($0) }) || code.lowercased().hasPrefix("file://") else { return nil }
        let lower = code.lowercased()
        let isRooted = ["/", "~/", "./", "../", "file:"].contains(where: lower.hasPrefix)
        if code.contains(" ") {
            guard isRooted, !code.contains("  "),
                  ![" -", " /", " ~", " ."].contains(where: code.contains) else { return nil }
            let first = code.prefix { $0 != " " }
            // “./build.sh index.html”
            guard first.firstMatch(of: #/\.[A-Za-z0-9]{1,6}$/#) == nil else { return nil }
            if Self.looksLikeProgram(first) { return nil }
        }
        guard isRooted || !Self.looksLikeHost(code) else { return nil }
        let literal = lower.hasPrefix("file:") ? code : code.replacingOccurrences(of: "%", with: "%25")
        guard let file = MacFile(link: literal) else { return nil }
        let ext = (file.name as NSString).pathExtension.lowercased()
        let isKind = Self.kinds.contains(ext)
        if !file.path.contains("/") {
            // Bare host:port stays code; only known media/page kinds or explicit #L / :line:col qualify.
            guard isKind || (file.line != nil && (file.column != nil || code.contains("#L"))) else { return nil }
        } else if !isRooted && file.line == nil && !isKind {
            let parts = file.path.split(separator: "/")
            if parts.count == 2 {
                let first = parts[0]
                let stem = file.name.lastIndex(of: ".").map { file.name[..<$0] } ?? Substring(file.name)
                if (first.contains(".") && !first.hasPrefix(".")) || ext.count == 1 ||
                    (first.count <= 2 && stem.count <= 2) {
                    return nil
                }
            }
        }
        self = file
    }

    private static func looksLikeProgram(_ first: Substring) -> Bool {
        let lower = first.lowercased()
        if ["/bin/", "/sbin/", "/usr/", "/opt/"].contains(where: lower.hasPrefix) { return true }
        let parts = lower.split(separator: "/")
        if parts.dropLast().contains(where: { Self.commandDirs.contains(String($0)) }) { return true }
        guard let last = parts.last.map(String.init) else { return false }
        if Self.programs.contains(last) { return true }
        if (first.hasPrefix("./") || first.hasPrefix("../")), parts.count >= 2,
           let rawLast = first.split(separator: "/").last,
           rawLast.contains(where: \.isLowercase),
           rawLast.allSatisfy({ $0.isASCII && ($0.isLowercase || $0.isNumber || $0 == "_" || $0 == "-") }) {
            return true
        }
        return false
    }

    fileprivate static func looksLikeHost(_ path: String, hosts: [String] = []) -> Bool {
        guard path.contains("/") else { return false }
        let first = path.prefix { $0 != "/" }
        guard !first.isEmpty, !first.contains(where: \.isWhitespace), !first.contains("@") else { return false }
        let lower = first.lowercased()
        let host: String
        if let colon = lower.lastIndex(of: ":") {
            let port = lower[lower.index(after: colon)...]
            guard !port.isEmpty, port.allSatisfy({ $0.isASCII && $0.isNumber }) else { return false }
            host = String(lower[..<colon])
        } else {
            host = lower
        }
        guard !host.isEmpty, !host.hasPrefix("."), !host.hasSuffix(".") else { return false }
        if hosts.contains(where: { $0.lowercased() == host }) { return true }
        if host == "localhost" || host.hasSuffix(".localhost") { return true }
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.count >= 2, labels.allSatisfy({ !$0.isEmpty && !$0.hasPrefix("-") && !$0.hasSuffix("-") &&
                $0.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }) }) else { return false }
        if labels.count == 4, labels.allSatisfy({ UInt8($0) != nil }) { return true }
        guard let tld = labels.last else { return false }
        return (tld.count >= 2 && tld.allSatisfy(\.isLetter)) || (tld.hasPrefix("xn--") && tld.count > 4)
    }

    fileprivate init?(path: String, tail: String, line: Int?, column: Int?) {
        guard !path.isEmpty, path.utf8.count <= 2048, !path.unicodeScalars.contains(where: { $0.properties.generalCategory == .control }), !path.contains("\\") else { return nil }
        guard !path.hasPrefix("//"), tail.wholeMatch(of: #/#L\d+.*/#) == nil else { return nil }
        guard let name = path.split(separator: "/", omittingEmptySubsequences: false).last, let dot = name.lastIndex(of: "."),
              dot > name.startIndex, name.first != "." else { return nil }
        let ext = name[name.index(after: dot)...].lowercased()
        guard Self.text.contains(ext) || (line == nil && Self.kinds.contains(ext)),
              line.map({ $0 > 0 }) ?? true, column.map({ $0 > 0 && line != nil }) ?? true else { return nil }
        self.line = line
        self.column = column
        self.path = path
        self.tail = tail
    }

    /// Travels through attributed text and `openURL` as an address of its own.
    var url: URL? {
        var parts = URLComponents()
        parts.scheme = Self.scheme
        parts.host = "page"
        parts.queryItems = [URLQueryItem(name: "path", value: path)] + (tail.isEmpty ? [] : [URLQueryItem(name: "tail", value: tail)])
        if let line { parts.queryItems?.append(URLQueryItem(name: "line", value: String(line))) }
        if let column { parts.queryItems?.append(URLQueryItem(name: "column", value: String(column))) }
        return parts.url
    }

    init?(url: URL) {
        switch url.scheme?.lowercased() {
        case Self.scheme:
            let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            guard let path = items.first(where: { $0.name == "path" })?.value else { return nil }
            let line = items.first { $0.name == "line" }?.value
            let column = items.first { $0.name == "column" }?.value
            self.init(path: path, tail: items.first { $0.name == "tail" }?.value ?? "",
                      line: line.map { Int($0) ?? 0 }, column: column.map { Int($0) ?? 0 })
        case "file": self.init(link: url.absoluteString)
        default: return nil
        }
    }
}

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
    static func typed(_ text: String, hosts: [String] = []) -> PageAddress? {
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
    private static let text: Set<String> = [
        "txt", "log", "md", "csv", "json", "jsonl", "yaml", "yml", "toml", "xml", "css", "js", "jsx", "ts", "tsx", "py",
        "swift", "m", "mm", "c", "h", "cc", "cpp", "hpp", "go", "rs", "rb", "java", "kt", "sh", "bash", "zsh", "sql"
    ]
    private static let scheme = "macfile"

    /// What the Mac is asked for.
    let path: String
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
        let tail = String(text[cut...])
        if isURL {
            guard path.lowercased().hasPrefix("file:///") || path.lowercased().hasPrefix("file://localhost/") else { return nil }
        } else {
            // “javascript:…”, “C:\…” and “index.html:42”, which is a place in the source.
            guard !path.contains(":") else { return nil }
            path = path.removingPercentEncoding ?? path
        }
        self.init(path: path, tail: tail)
    }

    /// Code that is one path and nothing else. A command that ends in a file is not.
    init?(code: String) {
        guard code.count > 4, !code.contains(where: { "*{}|<>$\"'`;&=\\,[]!?:%".contains($0) }) || code.lowercased().hasPrefix("file://") else { return nil }
        let isRooted = ["/", "~/", "./", "../", "file:"].contains(where: code.lowercased().hasPrefix)
        if code.contains(" ") {
            guard isRooted, ![" -", " /", " ~", " ."].contains(where: code.contains) else { return nil }
            // “./build.sh index.html”
            guard code.firstMatch(of: #/\.[A-Za-z0-9]{1,6} /#) == nil else { return nil }
        }
        if !isRooted, let first = code.split(separator: "/").first, code.contains("/"),
           // “example.com/a.html”. Hidden folders such as “.dev” are folders.
           first.lowercased().firstMatch(of: #/[^.]\.(com|org|net|io|dev|app|ai|cn|edu|gov)$/#) != nil { return nil }
        self.init(link: code)
    }

    private init?(path: String, tail: String) {
        guard !path.isEmpty, path.utf8.count <= 2048, !path.unicodeScalars.contains(where: { $0.properties.generalCategory == .control }), !path.contains("\\") else { return nil }
        guard !path.hasPrefix("//"), tail.wholeMatch(of: #/#L\d+.*/#) == nil else { return nil }
        guard let name = path.split(separator: "/", omittingEmptySubsequences: false).last, let dot = name.lastIndex(of: "."),
              dot > name.startIndex, name.first != "." else { return nil }
        let ext = name[name.index(after: dot)...].lowercased()
        // An unqualified name in source code need not be a file.
        guard Self.kinds.contains(ext) || Self.text.contains(ext) && ["/", "~/", "./", "file:"].contains(where: path.lowercased().hasPrefix) else { return nil }
        self.path = path
        self.tail = tail
    }

    /// Travels through attributed text and `openURL` as an address of its own.
    var url: URL? {
        var parts = URLComponents()
        parts.scheme = Self.scheme
        parts.host = "page"
        parts.queryItems = [URLQueryItem(name: "path", value: path)] + (tail.isEmpty ? [] : [URLQueryItem(name: "tail", value: tail)])
        return parts.url
    }

    init?(url: URL) {
        switch url.scheme?.lowercased() {
        case Self.scheme:
            let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            guard let path = items.first(where: { $0.name == "path" })?.value else { return nil }
            self.init(path: path, tail: items.first { $0.name == "tail" }?.value ?? "")
        case "file": self.init(link: url.absoluteString)
        default: return nil
        }
    }
}

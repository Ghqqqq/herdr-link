import Foundation

/// Only a canonical Tailscale IPv4 literal can produce a production endpoint.
/// No user-supplied URL, port, DNS name, path, proxy or query string is accepted.
struct PrivateMac: Equatable {
    let address: String
    init?(_ candidate: String) {
        let parts = candidate.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 4, candidate.utf8.count <= 15 else { return nil }
        var bytes: [UInt8] = []
        for part in parts {
            guard !part.isEmpty, part.utf8.allSatisfy({ (48...57).contains($0) }),
                  let byte = UInt8(part), String(byte) == part else { return nil }
            bytes.append(byte)
        }
        guard bytes[0] == 100, (64...127).contains(bytes[1]) else { return nil }
        address = candidate
    }
}

/// Size of a terminal in cells, inside of what the Mac accepts.
struct Viewport: Equatable, Hashable {
    var cols: Int
    var rows: Int

    init(cols: Int, rows: Int) {
        self.cols = min(200, max(24, cols))
        self.rows = min(90, max(6, rows))
    }
}

enum InputRule {
    static let capacity = 16_384
    static func issue(_ text: String, submit: Bool) -> String? {
        guard !text.isEmpty else { return "请输入内容" }
        guard text.utf8.count <= capacity else { return "内容超过 16 KB，请分段发送" }
        for scalar in text.unicodeScalars {
            if scalar.value == 10 {
                if !submit { return "仅填入只支持单行文字" }
            } else if scalar.properties.generalCategory == .control {
                return "草稿包含控制字符，请移除制表符等特殊按键"
            }
        }
        return nil
    }
}

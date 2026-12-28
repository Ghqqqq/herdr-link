import Foundation

/// Reads the address that somebody typed or pasted. The field keeps the text as
/// it is; only what it means is decided here. Pure, tested.
struct PairingInput: Equatable {
    enum Problem: Equatable { case incomplete, outside, localNetwork, thisPhone }

    /// The address that will be used.
    var address: String?
    var problem: Problem?
    /// A port or a path was written too. It is not needed.
    var hasExtra = false

    init(_ text: String, phone: String? = nil) {
        let text = Self.plain(text)
        guard let found = text.range(of: #"(?<![\d.])\d{1,3}(\.\d{1,3}){3}(?![\d]|\.\d)"#, options: .regularExpression) else {
            problem = .incomplete
            return
        }
        let ip = String(text[found])
        let rest = (text[..<found.lowerBound] + text[found.upperBound...]).filter { !$0.isWhitespace }
        if let mac = PrivateMac(ip) {
            hasExtra = !rest.isEmpty
            if ip == phone { problem = .thisPhone } else { address = mac.address }
        } else {
            let parts = ip.split(separator: ".").compactMap { Int($0) }
            let isLocal = parts[0] == 10 || parts[0] == 192 && parts[1] == 168 || parts[0] == 172 && (16...31).contains(parts[1])
            problem = isLocal ? .localNetwork : .outside
        }
    }

    /// Full-width digits and points, and the comma that some keyboards offer.
    static func plain(_ text: String) -> String {
        var result = text.applyingTransform(.fullwidthToHalfwidth, reverse: false) ?? text
        for mark in [",", "。", "、", "｡", "､"] { result = result.replacingOccurrences(of: mark, with: ".") }
        return result
    }

    /// Said only when it helps: not while the address is still being typed.
    func remark(for text: String) -> String? {
        switch problem {
        case .thisPhone: return "这是手机自己的地址，要填 Mac 的那一个。"
        case .localNetwork: return "这是家里网络的地址。请填 Herdr Link 面板上 100 开头的那个。"
        case .outside: return "地址不对。Mac 的地址以 100 开头，第二段在 64 到 127 之间。"
        case .incomplete:
            let digits = Self.plain(text).trimmingCharacters(in: .whitespacesAndNewlines)
            let head = digits.prefix { $0.isNumber }
            // “10” can still become “100”.
            return !digits.isEmpty && !"100".hasPrefix(head) && !head.hasPrefix("100") ? "Mac 的地址以 100 开头。" : nil
        case nil: return hasExtra ? "会连接 \(address ?? "")，其余的不需要。" : nil
        }
    }
}

/// Version 1.2 kept the address of the Mac in the preferences.
enum EarlierPairing {
    static let key = "privateMac"

    static func address(_ defaults: UserDefaults = .standard) -> String? {
        defaults.string(forKey: key).flatMap(PrivateMac.init)?.address
    }

    /// After forgetting the Mac it must not come back with the next start, and the
    /// name of its last folder goes with it.
    static func clear(_ defaults: UserDefaults = .standard) {
        for key in [key, Launches.placeKey, "lastFolder"] { defaults.removeObject(forKey: key) }
    }
}

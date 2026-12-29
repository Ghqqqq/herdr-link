import Foundation

/// A key of the terminal by the name that the Mac knows (mac/bridge/terminal.py).
struct ControlKey: RawRepresentable, Hashable {
    let rawValue: String
    init(rawValue: String) { self.rawValue = rawValue }

    static let enter = ControlKey(rawValue: "enter"), esc = ControlKey(rawValue: "esc"), tab = ControlKey(rawValue: "tab")
    static let up = ControlKey(rawValue: "up"), down = ControlKey(rawValue: "down"), left = ControlKey(rawValue: "left"), right = ControlKey(rawValue: "right")
    static let backspace = ControlKey(rawValue: "backspace"), delete = ControlKey(rawValue: "delete"), space = ControlKey(rawValue: "space")
    static let home = ControlKey(rawValue: "home"), end = ControlKey(rawValue: "end")
    static let pageup = ControlKey(rawValue: "pageup"), pagedown = ControlKey(rawValue: "pagedown")
    static let backtab = ControlKey(rawValue: "shift-tab")
    static let newline = ControlKey(rawValue: "ctrl-j")
    static let shiftLeft = ControlKey(rawValue: "shift-left"), shiftRight = ControlKey(rawValue: "shift-right")
    static let interrupt = ControlKey(rawValue: "ctrl-c"), clear = ControlKey(rawValue: "ctrl-u")

    var isModifiedArrow: Bool {
        rawValue.hasSuffix("-left") || rawValue.hasSuffix("-right") || rawValue.hasSuffix("-up") || rawValue.hasSuffix("-down")
    }

    /// Ctrl with a letter, or nil when there is no such key.
    init?(control letter: Character) {
        guard let value = letter.lowercased().unicodeScalars.first, letter.isASCII, ("a"..."z").contains(value) else { return nil }
        switch value {
        // The same byte as these keys, which have their own meaning in the app.
        case "m": self = .enter
        case "i": self = .tab
        case "h": self = .backspace
        default: rawValue = "ctrl-\(value)"
        }
    }

    var label: String {
        switch self {
        case .enter: return "回车"
        case .esc: return "Esc"
        case .tab: return "Tab"
        case .backtab: return "Shift+Tab"
        case .shiftLeft: return "Shift+左"
        case .shiftRight: return "Shift+右"
        case .up: return "上"
        case .down: return "下"
        case .left: return "左"
        case .right: return "右"
        case .backspace: return "退格"
        case .delete: return "向后删除"
        case .space: return "空格"
        case .home: return "行首"
        case .end: return "行尾"
        case .pageup: return "上翻页"
        case .pagedown: return "下翻页"
        default: return rawValue.replacingOccurrences(of: "ctrl-", with: "Ctrl+").uppercased().replacingOccurrences(of: "CTRL", with: "Ctrl")
        }
    }
}

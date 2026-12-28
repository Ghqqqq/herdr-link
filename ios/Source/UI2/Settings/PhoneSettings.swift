import SwiftUI

/// How the app looks and feels on this phone, the same for every Mac.
@MainActor @Observable final class PhoneSettings {
    enum Look: String, CaseIterable {
        case system, dark, light

        var name: String { self == .system ? "跟随系统" : self == .dark ? "深色" : "浅色" }
        var scheme: ColorScheme? { self == .system ? nil : self == .dark ? .dark : .light }
    }

    @ObservationIgnored var wayChanged: (() -> Void)?
    var connectionWay: ConnectionWay {
        didSet {
            guard oldValue != connectionWay else { return }
            defaults.set(connectionWay.rawValue, forKey: "connectionWay")
            wayChanged?()
        }
    }

    var look: Look { didSet { defaults.set(look.rawValue, forKey: "look") } }
    var sky: SceneModel.Choice { didSet { defaults.set(sky.rawValue, forKey: "sky") } }
    var paper: Wallpaper.Choice { didSet { defaults.set(paper.rawValue, forKey: "paper") } }
    var touches: Bool { didSet { defaults.set(touches, forKey: Haptic.key); Haptic.isOn = touches } }
    /// What is said again and again, in the order of the user.
    var phrases: [String] { didSet { defaults.set(phrases, forKey: Phrases.key) } }
    @ObservationIgnored private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        connectionWay = defaults.string(forKey: "connectionWay").flatMap(ConnectionWay.init(rawValue:)) ?? .external
        look = defaults.string(forKey: "look").flatMap(Look.init(rawValue:)) ?? .system
        sky = defaults.string(forKey: "sky").flatMap(SceneModel.Choice.init(rawValue:)) ?? .sessions
        paper = defaults.string(forKey: "paper").flatMap(Wallpaper.Choice.init(rawValue:)) ?? .mac
        touches = defaults.object(forKey: Haptic.key) as? Bool ?? true
        phrases = defaults.stringArray(forKey: Phrases.key) ?? Phrases.first
    }
}

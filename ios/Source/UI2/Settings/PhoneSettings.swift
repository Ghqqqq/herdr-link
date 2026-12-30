import SwiftUI

/// How the app looks and feels on this phone, the same for every Mac.
@MainActor @Observable final class PhoneSettings {
    enum Look: String, CaseIterable {
        case system, dark, light

        var name: String { self == .system ? "跟随系统" : self == .dark ? "深色" : "浅色" }
        var scheme: ColorScheme? { self == .system ? nil : self == .dark ? .dark : .light }
    }

    @ObservationIgnored private var followers: [(owner: () -> AnyObject?, act: () -> Void)] = []
    /// Every Mac has a connection of its own, and all of them take the same way.
    func follow(_ owner: AnyObject, _ act: @escaping () -> Void) {
        followers.removeAll { $0.owner() == nil }
        followers.append(({ [weak owner] in owner }, act))
    }

    var connectionWay: ConnectionWay {
        didSet {
            guard oldValue != connectionWay else { return }
            defaults.set(connectionWay.rawValue, forKey: "connectionWay")
            for follower in followers where follower.owner() != nil { follower.act() }
        }
    }

    @ObservationIgnored weak var snags: Snags?
    var recordsSnags: Bool {
        didSet {
            guard recordsSnags != oldValue else { return }
            defaults.set(recordsSnags, forKey: "recordsSnags")
            snags?.enabled = recordsSnags
        }
    }
    var look: Look { didSet { defaults.set(look.rawValue, forKey: "look") } }
    var sky: SceneModel.Choice { didSet { defaults.set(sky.rawValue, forKey: "sky") } }
    var paper: Wallpaper.Choice { didSet { defaults.set(paper.rawValue, forKey: "paper") } }
    var touches: Bool { didSet { defaults.set(touches, forKey: Haptic.key); Haptic.isOn = touches } }
    /// Goes on behind other apps while something runs, see `Awake`.
    var staysAwake: Bool { didSet { defaults.set(staysAwake, forKey: "staysAwake") } }
    var notices: Herald.Choice { didSet { defaults.set(notices.rawValue, forKey: "notices") } }
    /// What was read about lost abilities, by program, version and what is missing. The latest ones.
    private(set) var healthRead: [String] { didSet { defaults.set(healthRead, forKey: "healthRead") } }
    func readHealth(_ key: String) {
        guard !healthRead.contains(key) else { return }
        healthRead = healthRead.suffix(39) + [key]
    }
    /// What is said again and again, in the order of the user.
    var phrases: [String] { didSet { defaults.set(phrases, forKey: Phrases.key) } }
    @ObservationIgnored private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        recordsSnags = defaults.object(forKey: "recordsSnags") as? Bool ?? true
        connectionWay = defaults.string(forKey: "connectionWay").flatMap(ConnectionWay.init(rawValue:)) ?? .external
        look = defaults.string(forKey: "look").flatMap(Look.init(rawValue:)) ?? .system
        sky = defaults.string(forKey: "sky").flatMap(SceneModel.Choice.init(rawValue:)) ?? .sessions
        paper = defaults.string(forKey: "paper").flatMap(Wallpaper.Choice.init(rawValue:)) ?? .mac
        touches = defaults.object(forKey: Haptic.key) as? Bool ?? true
        staysAwake = defaults.object(forKey: "staysAwake") == nil || defaults.bool(forKey: "staysAwake")
        notices = defaults.string(forKey: "notices").flatMap(Herald.Choice.init(rawValue:)) ?? .trouble
        healthRead = defaults.stringArray(forKey: "healthRead") ?? []
        phrases = defaults.stringArray(forKey: Phrases.key) ?? Phrases.first
    }
}

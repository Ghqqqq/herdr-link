import Foundation

/// Where the app starts, or goes on. After a short break the user finds the same screen,
/// also when the system ended the app meanwhile. After a long one the question
/// is what happened, and the inbox answers it. Pure rule, tested.
struct ReturnPoint: Codable, Equatable {
    static let patience: TimeInterval = 4 * 60 * 60

    var session: String?
    var terminal: Bool
    var at: Date
    /// How high the terminal stood.
    var share: CGFloat?

    func isFresh(_ now: Date) -> Bool { session != nil && isRecent(now) }

    /// Only the time. The clock may have been changed meanwhile.
    func isRecent(_ now: Date) -> Bool {
        let age = now.timeIntervalSince(at)
        return age >= -60 && age < Self.patience
    }

    // MARK: Memory

    private static let key = "returnPoint"

    static func load(_ defaults: UserDefaults = .standard) -> ReturnPoint? {
        defaults.data(forKey: key).flatMap { try? JSONDecoder().decode(ReturnPoint.self, from: $0) }
    }

    func save(_ defaults: UserDefaults = .standard) {
        if let data = try? JSONEncoder().encode(self) { defaults.set(data, forKey: Self.key) }
    }

    static func clear(_ defaults: UserDefaults = .standard) { defaults.removeObject(forKey: key) }
}

import Foundation

/// Text of a Mac that is kept in memory leaves with that Mac: on forgetting it,
/// on a new pairing and when the demo begins or ends.
///
/// Every process-wide cache that can hold such text registers where it is made:
///
///     private static let cache: NSCache<NSString, Box> = {
///         let cache = NSCache<NSString, Box>()
///         Purge.register("markdown") { cache.removeAllObjects() }
///         return cache
///     }()
///
/// Work in the background can finish after the purge. It remembers `Purge.epoch`
/// when it begins and stores nothing when the number has changed:
///
///     let epoch = Purge.epoch
///     let blocks = parse(text)
///     if epoch == Purge.epoch { cache.setObject(...) }
///
/// Things that belong to `AppModel` are not registered, it empties them itself.
enum Purge {
    typealias Action = @MainActor @Sendable () -> Void

    private static let lock = NSLock()
    nonisolated(unsafe) private static var actions: [String: Action] = [:]
    nonisolated(unsafe) private static var number = 0

    /// From any thread. The same name again replaces the earlier action, so a
    /// cache that is made twice is not kept alive by its first registration.
    static func register(_ name: String, _ action: @escaping Action) {
        lock.withLock { actions[name] = action }
    }

    /// Changes with every purge. From any thread.
    static var epoch: Int { lock.withLock { number } }

    /// Only `AppModel.purge()` calls this.
    @MainActor static func run() {
        // The number first: what finishes from now on belongs to the old Mac.
        let waiting = lock.withLock { () -> [Action] in
            number += 1
            return Array(actions.values)
        }
        for action in waiting { action() }
    }
}

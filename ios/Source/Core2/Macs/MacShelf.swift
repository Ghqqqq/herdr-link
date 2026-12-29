import Foundation

/// Where the Macs of this phone lie. Each has a folder of its own with everything that was said
/// and written there. The first one keeps the folder that it always had, so nothing is moved.
@MainActor struct MacShelf {
    nonisolated static let first = "HerdrLink2"
    nonisolated private static let mark = "HerdrLink2-mac-"

    /// The names of the folders, in the order in which the Macs came.
    var folders: () -> [String]
    var discover: ((@escaping @MainActor ([String]) -> Void) -> Void)?
    var make: (String) -> AppStore
    /// Something lies there, also when the list of folders could not be read.
    var isTaken: (String) -> Bool = { _ in false }
    var now: () -> Date = Date.init

    /// Never the same twice: the time is part of it, and a folder that is there is not taken.
    func next(besides taken: Set<String>) throws -> String {
        let taken = taken.union(folders())
        func isFree(_ name: String) -> Bool { !taken.contains(name) && !isTaken(name) }
        if isFree(Self.first) { return Self.first }
        let time = Int(now().timeIntervalSince1970)
        guard let free = (time..<time + 1000).lazy.map({ Self.mark + String($0, radix: 16) }).first(where: isFree) else { throw LinkIssue.storage }
        return free
    }

    /// Stands before every session of that Mac. The first one has none, like all its drafts from before.
    static func scope(_ folder: String) -> String {
        folder.hasPrefix(mark) ? "m" + folder.dropFirst(mark.count) + "." : ""
    }

    /// Only those of this app, whatever else lies there. A time as text sorts like the time.
    nonisolated static func sorted(_ names: [String]) -> [String] {
        names.filter { $0 == first } + names.filter { name in
            let time = name.dropFirst(mark.count)
            return name.hasPrefix(mark) && (1...16).contains(time.count) && time.allSatisfy { $0.isHexDigit && !$0.isUppercase }
        }.sorted { ($0.count, $0) < ($1.count, $1) }
    }

    static func files(in root: URL = .applicationSupportDirectory, make: @escaping (CoreDisk, String) -> AppStore) -> MacShelf {
        let names: @Sendable () -> [String] = { sorted((try? FileManager.default.contentsOfDirectory(atPath: root.path)) ?? []) }
        return MacShelf(folders: names, discover: { receive in
            DispatchQueue.global(qos: .userInitiated).async {
                let folders = names()
                DispatchQueue.main.async { receive(folders) }
            }
        }, make: { make(ProtectedDisk(directory: root.appending(path: $0, directoryHint: .isDirectory)), scope($0)) },
           isTaken: { ProtectedDisk.mayExist(root.appending(path: $0)) })
    }
}

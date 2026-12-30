import Foundation

/// The lines of the finder: one for each folder, or one for each session when the Mac does not say whether
/// equal names are one folder. As long as it is open every line keeps its place, whoever reports something,
/// and what is new joins at the end. Pure, tested.
struct FolderRows: Equatable {
    struct Row: Identifiable, Equatable {
        /// The same for whatever session stands for the folder at the moment.
        var id: String
        var folder: Launches.Folder
        /// The session that says which folder it is.
        var session: SessionID?
    }

    private(set) var all: [Row] = []
    /// Above this line “最近用过” begins. It stays there, also when somebody opens that folder.
    private(set) var older: Row.ID?

    init(_ folders: [Launches.Folder], _ sessions: [SessionCard]) { take(Self.rows(folders, sessions)) }

    static func rows(_ folders: [Launches.Folder], _ sessions: [SessionCard]) -> [Row] {
        var used = Set<String>()
        func named(_ id: String, _ other: String) -> String { used.insert(id).inserted ? id : other }
        return folders.flatMap { folder -> [Row] in
            let unclear = Launches.unclear(folder, sessions)
            // Two folders can be told in the same way. Then the word of the Mac names them.
            let isCut = folder.isRecent && folder.path?.hasPrefix("…") == true
            if unclear.isEmpty { return [Row(id: named(isCut ? folder.id : folder.key, folder.id), folder: folder)] }
            return unclear.map { Row(id: named($0.id, $0.id), folder: Launches.Folder($0), session: $0.id) }
        }
    }

    mutating func take(_ now: [Row]) {
        let known = Dictionary(now.map { ($0.id, $0) }) { first, _ in first }, had = Set(all.map(\.id))
        all = all.compactMap { known[$0.id] } + now.filter { !had.contains($0.id) }
        if !all.contains(where: { $0.id == older }) { older = all.first { $0.folder.isRecent }?.id }
    }

    func found(_ text: String) -> [Row] {
        let rows = Dictionary(all.map { ($0.folder.id, $0) }) { first, _ in first }
        return Launches.find(text, in: all.map(\.folder)).compactMap { rows[$0.id] }
    }
}

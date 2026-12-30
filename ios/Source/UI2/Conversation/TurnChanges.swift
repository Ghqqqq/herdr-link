import Foundation

/// The files that one turn has changed, each once, with every step that changed it.
/// Only what really happened counts. Pure, tested.
struct TurnChanges: Equatable {
    struct Step: Equatable, Identifiable {
        var item: FeedItem
        var file: FeedItem.File
        var id: String { item.id + "/" + file.path }
    }

    struct File: Equatable, Identifiable {
        /// The whole path, because two files can have the same name.
        var id: String
        /// As the Mac calls it.
        var path: String
        var steps: [Step]
        var added: Int { steps.reduce(0) { $0 + $1.file.add } }
        var deleted: Int { steps.reduce(0) { $0 + $1.file.del } }
        var isGone: Bool { steps.last?.file.op == .delete }

        /// What became of it, seen from the end of the turn.
        var remark: String? {
            if isGone { return "已删除" }
            if steps.contains(where: { $0.file.op == .create }) { return "新文件" }
            return steps.last?.file.op == .move ? "已移动" : nil
        }

        /// As a page of the Mac, when the app can show this kind of file.
        var page: MacFile? {
            guard !isGone else { return nil }
            let isRooted = ["/", "~/"].contains(where: path.hasPrefix)
            // A name can hold what means something else in a link.
            let link = path.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? path
            return MacFile(link: isRooted || path.hasPrefix("./") || path.hasPrefix("../") ? link : "./" + link)
        }
    }

    var files: [File] = []
    /// False: earlier steps of this turn are still on the Mac.
    var isWhole = true

    /// `last`: any item of the turn, everything up to it is looked at.
    init(_ items: [FeedItem], through last: String, hasMore: Bool) {
        guard let end = items.lastIndex(where: { $0.id == last }) else { return }
        let ask = items[...end].lastIndex { $0.beginsTurn }
        isWhole = ask != nil || !hasMore
        var places: [String: Int] = [:]
        for item in items[(ask ?? -1) + 1..<max(end + 1, (ask ?? -1) + 1)] where Self.counts(item) {
            for file in item.files ?? [] {
                let key = Self.path(file.path), step = Step(item: item, file: file)
                if let place = places[key] { files[place].steps.append(step) } else {
                    places[key] = files.count
                    files.append(File(id: key, path: file.path, steps: [step]))
                }
            }
        }
    }

    /// Older records can omit the state.
    static func counts(_ item: FeedItem) -> Bool { item.kind == .edit && (item.state == nil || item.state == .ok) }

    static func path(_ path: String) -> String {
        let path = PathWords.home(path)
        return path.hasPrefix("./") ? String(path.dropFirst(2)) : path
    }

    // MARK: Words

    static func key(_ end: TurnEnd, hasMore: Bool) -> String { (end.isWhole || !hasMore ? "改了 " : "至少改了 ") + "\(end.files) 个文件" }

    var facts: String {
        let added = files.reduce(0) { $0 + $1.added }, deleted = files.reduce(0) { $0 + $1.deleted }
        return "\(files.count) 个文件，新增 \(added) 行，删除 \(deleted) 行"
    }

    static let missing = "这一轮更早的步骤还没取来，可能还有别的文件"
    static let scope = "只算助手自己改成功的，命令改动的文件不在里面"
}

import Foundation

/// What a text for a new task is meant for. Kept with the text, and with the order that takes it along.
struct TaskPlan: Codable, Equatable {
    /// A folder as it was chosen. Whether it is still there is asked again each time.
    struct Place: Codable, Equatable {
        var name: String
        /// A session in it, at that time.
        var like: SessionID?
        var path: String?
        var sent: String?
        var folderKey: String?
    }

    var kind: AgentKind
    var place: Place?
    /// As it stood there. Empty: the Mac decides. Nil: nothing was said about it.
    var engine: EngineChoice?
}

/// A text for a new task. It is itself and not its words: the id stays through the panel, the list of those
/// that wait, an order and its failure. Two may say the same for two folders.
struct TaskDraft: Codable, Equatable, Identifiable {
    var id = UUID().uuidString
    var text: String
    var plan: TaskPlan?
}

/// A folder of old conversations, from the Mac. A task can start there although nobody is.
struct RecentFolder: Codable, Equatable {
    /// Made by the Mac, valid until its worker starts anew.
    var ref: String
    var name: String
    var path: String
    var at: Int64
    var open: Bool?

    init(ref: String, name: String, path: String, at: Int64, open: Bool? = nil) {
        (self.ref, self.name, self.path, self.at, self.open) = (ref, name, path, at, open)
    }

    init(_ spot: FolderSpot) { self.init(ref: spot.ref, name: spot.name, path: spot.path, at: 0) }

    /// A line that cannot be read does not cost the others.
    static func page(_ data: Data) -> HostMessage? {
        struct Line: Decodable {
            var folder: RecentFolder?
            init(from decoder: Decoder) throws { folder = try? RecentFolder(from: decoder) }
        }
        struct Page: Decodable { var type: String, nonce: String?, items: [Line]? }
        guard let page = try? JSONDecoder().decode(Page.self, from: data), page.type == "folders" else { return nil }
        return HostMessage(type: page.type, folders: (page.items ?? []).compactMap(\.folder), nonce: page.nonce)
    }
}

/// A text that comes back is never joined to a newer one. The other ones wait, the newest first.
extension PhoneRecord {
    /// The one in the panel.
    var task: TaskDraft? {
        guard let text = taskDraft, !text.allSatisfy(\.isWhitespace) else { return nil }
        return TaskDraft(id: taskID ?? UUID().uuidString, text: text, plan: taskPlan)
    }

    private mutating func show(_ draft: TaskDraft?) {
        taskDraft = draft?.text
        taskPlan = draft?.plan
        taskID = draft?.id
    }

    /// Records from before drafts had one.
    mutating func nameTask() {
        if taskDraft?.isEmpty == false, taskID == nil { taskID = UUID().uuidString }
    }

    /// The text in the panel makes room.
    mutating func putTaskAside() {
        if let task { otherTasks = [task] + (otherTasks ?? []) }
        show(nil)
    }

    /// Somebody asks for this text: it stands in the panel now.
    mutating func takeUpTask(_ draft: TaskDraft) {
        guard !draft.text.isEmpty else { return }
        // A move interrupted between the two journals can leave independently edited copies.
        if taskID == draft.id, task != draft { taskID = UUID().uuidString }
        if let index = otherTasks?.firstIndex(where: { $0.id == draft.id }) {
            otherTasks?[index].id = UUID().uuidString
        }
        if taskID != draft.id { putTaskAside() }
        show(draft)
    }

    /// A start did not work out. What is being written now stays where it is.
    mutating func giveBackTask(_ draft: TaskDraft) {
        guard !draft.text.isEmpty, taskID != draft.id, otherTasks?.contains(where: { $0.id == draft.id }) != true else { return }
        if task == nil { show(draft) } else { otherTasks = [draft] + (otherTasks ?? []) }
    }

    mutating func bringTask(_ id: TaskDraft.ID) {
        guard let other = otherTasks?.first(where: { $0.id == id }) else { return }
        otherTasks?.removeAll { $0.id == id }
        takeUpTask(other)
        if otherTasks?.isEmpty == true { otherTasks = nil }
    }

    /// Gone, but only as long as it still says this.
    mutating func dropTask(_ id: TaskDraft.ID, saying text: String) {
        if taskID == id, taskDraft == text { show(nil) }
        otherTasks?.removeAll { $0.id == id && $0.text == text }
        if otherTasks?.isEmpty == true { otherTasks = nil }
    }
}

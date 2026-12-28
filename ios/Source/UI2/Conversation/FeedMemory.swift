import SwiftUI

/// What the user opened in one conversation, and what was fetched for it. Lives
/// as long as the screen, so scrolling a row away does not close or reload it.
@MainActor @Observable final class FeedMemory {
    enum Detail: Equatable {
        case loading
        case output(String, OutputText.Preview, isPart: Bool)
        case diff(DiffRows, isPart: Bool)
        case failed(String)
    }

    private(set) var open: Set<String> = []
    /// By generation and item: a new generation may use the same id for
    /// something else.
    private var details: [String: Detail] = [:]
    private var generation: String?
    /// Something long that is open over the conversation.
    var reading: Reading?
    /// Worker whose panel is open.
    var worker: String?
    var crewOpen = false
    var editsPhrases = false
    /// Height of the bar at the bottom. The open crew ends above it.
    var barHeight: CGFloat = Size.bar
    /// Newest item when the reader left the end. What came later is new.
    var mark: String?
    /// Counted up by “跳到我上一句”.
    var jump = 0
    let keeper = FeedKeeper()
    let focus = EditorFocus()
    @ObservationIgnored let dealer = FeedDealer()

    func isOpen(_ id: String) -> Bool { open.contains(id) }

    func toggle(_ id: String) {
        keeper.hold()
        Motion.expand.run { if open.remove(id) == nil { open.insert(id) } }
    }

    /// Puts words in front of the reply, ready to go on writing.
    func quote(_ text: String, into chat: Conversation) {
        focus.commit()
        chat.draft = Self.quoted(text, before: chat.draft)
        Haptic.tick.play()
        reading = nil
        // After the menu or the panel has gone, or it takes the focus back.
        Task { try? await Task.sleep(for: .milliseconds(350)); focus.focus() }
    }

    /// Twelve lines are enough to say what is meant.
    nonisolated static func quoted(_ text: String, before draft: String) -> String {
        let lines = text.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: "\n", omittingEmptySubsequences: false)
        let quote = lines.prefix(12).map { $0.isEmpty ? ">" : "> " + $0 }.joined(separator: "\n") + (lines.count > 12 ? "\n> …" : "")
        let start = draft.isEmpty || draft.hasSuffix("\n") ? draft : draft + "\n"
        return start + quote + "\n"
    }

    static func key(_ item: FeedItem, in chat: Conversation) -> String { (chat.request.gen ?? "") + "/" + item.id }

    func detail(_ item: FeedItem, in chat: Conversation) -> Detail? { details[Self.key(item, in: chat)] }

    /// Drops what was fetched from an earlier record. Rows that are open fetch
    /// their content again.
    func follow(_ gen: String?) {
        guard gen != generation else { return }
        generation = gen
        let prefix = (gen ?? "") + "/"
        details = details.filter { $0.key.hasPrefix(prefix) }
    }

    /// Fetches output or diff the first time. Shows the row open at once.
    func load(_ item: FeedItem, from chat: Conversation) {
        guard item.more == true else { return }
        // Before anything is awaited: the answer can come after the Mac was forgotten.
        let gen = chat.request.gen, key = Self.key(item, in: chat), epoch = Purge.epoch
        follow(gen)
        switch details[key] {
        case .loading, .output, .diff: return
        case .failed, nil: break
        }
        details[key] = .loading
        Task {
            do {
                let detail = try await chat.detail(item)
                // A quarter of a megabyte is not prepared while a finger moves.
                let shown = await Task.detached(priority: .userInitiated) { () -> Detail in
                    if detail.diff { return .diff(DiffRows.parsed(detail.body, since: epoch), isPart: detail.truncated) }
                    let text = OutputText.clean(detail.body)
                    return .output(text, OutputText.Preview(text), isPart: detail.truncated)
                }.value
                // The record can be a new one by now.
                guard chat.request.gen == gen else { return }
                Motion.expand.run { details[key] = shown }
            } catch {
                guard chat.request.gen == gen else { return }
                details[key] = .failed(error.localizedDescription)
            }
        }
    }
}

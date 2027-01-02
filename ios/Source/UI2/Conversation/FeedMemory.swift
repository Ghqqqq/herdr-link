import SwiftUI

/// Where somebody was reading in a conversation. It is good for this record only.
struct ReadingPlace: Equatable {
    var gen: String?
    /// First item of the row.
    var item: String
    var spot: FeedKeeper.Spot
    /// Newest item when the reader left the end.
    var mark: String?
}

/// What the user opened in one conversation, and what was fetched for it. Lives
/// as long as the screen, so scrolling a row away does not close or reload it.
@MainActor @Observable final class FeedMemory {
    enum Detail: Equatable {
        case loading
        case output(String, OutputText.Preview, isPart: Bool)
        case diff(DiffRows, isPart: Bool)
        /// The first page of something longer.
        case long(ShownPage)
        case failed(String)

        var isShown: Bool {
            switch self {
            case .output, .diff, .long: true
            case .loading, .failed: false
            }
        }
    }

    @ObservationIgnored private(set) var open: Set<String> = []
    /// Keep only the latest version of each item, even through repeated updates.
    struct DetailKey: Equatable { var gen: String?; var id: String; var revision: Int }
    @ObservationIgnored private var details: [String: (key: DetailKey, value: Detail)] = [:]
    /// Asked for anew while the former words are still shown.
    @ObservationIgnored private var renewed: [String: DetailKey] = [:]
    private var generation: String?
    /// Something long that is open over the conversation.
    var reading: Reading?
    var usage: AppStore?
    /// Opening a worker from the list always leaves the selected receipt.
    var selection: WorkerSelection?
    var worker: String? {
        get { selection?.id }
        set { selection = newValue.map { WorkerSelection(id: $0) } }
    }
    var crewOpen = false
    /// Workers were hidden just now. The way back stands in their place until this screen goes, then in the menu.
    var crewCleared = false
    /// The last item of the turn whose changed files are listed.
    var changes: String?
    /// The search in this conversation. It stays while the screen lives, so that the way back leads to the same list.
    let find = ChatFind()
    /// Set by a tap on something that was found, taken by the feed.
    var found: FoundPlace?
    var editsPhrases = false
    /// Something is written in the editor. Here so that the menus of all messages do not follow every letter.
    var hasDraft = false
    /// Height of the bar at the bottom. The open crew ends above it.
    var barHeight: CGFloat = Size.bar
    /// Newest item when the reader left the end. What came later is new.
    var mark: String?
    /// Counted up by “跳到我上一句”.
    var jump = 0
    let keeper = FeedKeeper()
    let focus = EditorFocus()
    @ObservationIgnored let dealer = FeedDealer()
    /// Where the reader was when another conversation took the place of this one.
    @ObservationIgnored let place: ReadingPlace?

    init(_ place: ReadingPlace? = nil) {
        self.place = place
        mark = place?.mark
        if let place { keeper.restore(place.spot) }
    }

    // Observe just this row, without keeping an object for every row ever read.
    private subscript(open id: String) -> Bool { open.contains(id) }

    func isOpen(_ id: String) -> Bool {
        access(keyPath: \.[open: id])
        return open.contains(id)
    }

    func toggle(_ id: String) {
        keeper.hold(expanding: true)
        Motion.expand.run {
            withMutation(keyPath: \.[open: id]) { if open.remove(id) == nil { open.insert(id) } }
        }
    }

    /// First step that an open group shows, by the key of the group.
    @ObservationIgnored private var starts: [String: String] = [:]
    private subscript(start key: String) -> String? { starts[key] }

    func start(of group: String) -> String? {
        access(keyPath: \.[start: group])
        return starts[group]
    }

    /// A group of steps opens with the last ones, and stands still while more come. When a step stands
    /// alone, it is what opens. It stays open, or closed, once others have joined it.
    func toggle(_ group: String, steps: [FeedItem]) {
        let opens = !open.contains(group)
        if opens { starts[group] = StepWindow.start(steps) }
        toggle(group)
        if steps.count == 1 { set("step-" + steps[0].id, isOpen: opens) }
        // Lines that have become one were opened each by itself, and close together.
        if !opens { for step in steps { set(step.id, isOpen: false) } }
    }

    private func set(_ id: String, isOpen: Bool) {
        guard open.contains(id) != isOpen else { return }
        withMutation(keyPath: \.[open: id]) { if isOpen { open.insert(id) } else { open.remove(id) } }
    }

    func showEarlier(_ group: String, steps: [FeedItem]) {
        // Always more than a few lines, so the page stays where the finger is.
        keeper.hold()
        Motion.expand.run {
            withMutation(keyPath: \.[start: group]) { starts[group] = StepWindow.start(steps, before: starts[group]) }
        }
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

    static func key(_ item: FeedItem, in chat: Conversation) -> DetailKey {
        DetailKey(gen: chat.request.gen, id: item.id, revision: chat[detail: item.id])
    }

    private subscript(detail key: String) -> (key: DetailKey, value: Detail)? {
        get { access(keyPath: \.[detail: key]); return details[key] }
        set { withMutation(keyPath: \.[detail: key]) { details[key] = newValue } }
    }

    func detail(_ item: FeedItem, in chat: Conversation) -> Detail? {
        guard let saved = self[detail: item.id] else { return nil }
        let key = Self.key(item, in: chat)
        // A command that still runs says more every second. What it said before stays until the next is here.
        return saved.key == key || saved.key.gen == key.gen && saved.value.isShown ? saved.value : nil
    }

    /// Drops what was fetched from an earlier record. Rows that are open fetch
    /// their content again.
    func follow(_ gen: String?) {
        guard gen != generation else { return }
        generation = gen
        for (id, saved) in details where saved.key.gen != gen { self[detail: id] = nil }
    }

    /// Fetches output or diff the first time. Shows the row open at once.
    /// A command that runs writes on. What is shown stays until there is more.
    func refresh(_ item: FeedItem, from chat: Conversation) async {
        let key = Self.key(item, in: chat), epoch = Purge.epoch
        guard let saved = details[item.id], saved.key == key, case .output(let before, _, _) = saved.value,
              let detail = try? await chat.detail(item), !detail.diff else { return }
        let text = await Task.detached(priority: .utility) { OutputText.clean(detail.body) }.value
        guard text != before, epoch == Purge.epoch, Self.key(item, in: chat) == key, details[item.id]?.key == key else { return }
        keeper.willMoveRows()
        self[detail: item.id] = (key, .output(text, OutputText.Preview(text), isPart: detail.truncated))
    }

    func load(_ item: FeedItem, from chat: Conversation) {
        guard item.more == true else { return }
        // Before anything is awaited: the answer can come after the Mac was forgotten.
        let key = Self.key(item, in: chat), epoch = Purge.epoch
        follow(key.gen)
        let saved = details[item.id]
        if saved?.key == key {
            if case .failed = saved?.value {} else { return }
        } else if renewed[item.id] == key { return }
        if saved?.value.isShown == true { renewed[item.id] = key } else { self[detail: item.id] = (key, .loading) }
        Task {
            do {
                // The pages of a text that still grows do not fit together.
                let first = chat.pagesBodies && item.state != .running ? try await chat.page(of: item) : nil
                let detail = if let first { ItemDetail(body: first.body, diff: first.diff, truncated: first.truncated) } else { try await chat.detail(item) }
                // A quarter of a megabyte is not prepared while a finger moves.
                let shown = await Task.detached(priority: .userInitiated) { () -> Detail in
                    if let first, first.next != nil { return .long(ShownPage(first, number: 1)) }
                    if detail.diff { return .diff(DiffRows.parsed(detail.body, since: epoch), isPart: detail.truncated) }
                    let text = OutputText.clean(detail.body)
                    return .output(text, OutputText.Preview(text), isPart: detail.truncated)
                }.value
                guard Self.key(item, in: chat) == key else { return }
                renewed[item.id] = nil
                Motion.expand.run { self[detail: item.id] = (key, shown) }
            } catch {
                guard Self.key(item, in: chat) == key else { return }
                renewed[item.id] = nil
                self[detail: item.id] = (key, .failed(error.localizedDescription))
            }
        }
    }
}

import SwiftUI

/// Where the feed should go: a message, and how far down in it the words are, from 0 to 1.
/// That is only a guess, for when none of its texts has them.
struct FoundPlace: Equatable {
    var item: String
    var depth: Double
    var words: [String] = []
}

/// Words in messages, by the rules of the Mac: without case and width, and all of them
/// in one message. For what is on the phone already. Pure, tested.
enum FindText {
    static func words(_ query: String) -> [String] { query.split(whereSeparator: \.isWhitespace).map(String.init) }

    static func first(_ word: String, in text: Substring) -> Range<Substring.Index>? {
        text.range(of: word, options: [.caseInsensitive, .widthInsensitive])
    }

    /// nil: not all of the words are in it.
    static func hit(_ item: FeedItem, _ words: [String]) -> FoundText? {
        guard !words.isEmpty, item.kind == .user || item.kind == .assistant, let text = item.text else { return nil }
        let places = words.compactMap { first($0, in: text[...])?.lowerBound }
        guard places.count == words.count, let start = places.min() else { return nil }
        // Some words before the first place, the rest behind it.
        let from = text.index(start, offsetBy: -40, limitedBy: text.startIndex) ?? text.startIndex
        let line = String(text[from...].prefix(400)).split(whereSeparator: \.isWhitespace).joined(separator: " ")
        let shown = (from > text.startIndex ? "…" : "") + line.prefix(from > text.startIndex ? 158 : 159) + (line.count > 159 || text[from...].count > 400 ? "…" : "")
        return FoundText(item: item.id, role: item.kind.rawValue, at: item.at, text: shown, marks: marks(words, in: shown))
    }

    private static func marks(_ words: [String], in text: String) -> [[Int]] {
        var found: [NSRange] = []
        for word in words {
            var rest = text[...]
            while let range = first(word, in: rest) {
                found.append(NSRange(range, in: text))
                rest = text[range.upperBound...]
            }
        }
        // Two words can overlap.
        var result: [NSRange] = []
        for range in found.sorted(by: { ($0.location, $0.length) < ($1.location, $1.length) }) {
            if let last = result.last, last.upperBound >= range.location { result[result.count - 1] = last.union(range) } else { result.append(range) }
        }
        return result.map { [$0.location, $0.length] }
    }

    /// The line as it is shown. A mark that does not fit the text is left out.
    static func shown(_ hit: FoundText) -> AttributedString {
        var text = AttributedString(hit.text)
        text.foregroundColor = Tone.dim
        for mark in hit.marks ?? [] where mark.count == 2 && mark[0] >= 0 && mark[1] > 0 {
            guard mark[1] <= hit.text.utf16.count, mark[0] <= hit.text.utf16.count - mark[1],
                  let range = Range(NSRange(location: mark[0], length: mark[1]), in: hit.text), let place = Range(range, in: text) else { continue }
            text[place].foregroundColor = Tone.ink
            text[place].backgroundColor = Tone.raised
            text[place].inlinePresentationIntent = .stronglyEmphasized
        }
        return text
    }

    /// How far down in a long message the words are, by its letters.
    static func depth(_ words: [String], in text: String) -> Double {
        guard text.utf16.count > 0, let start = words.compactMap({ first($0, in: text[...])?.lowerBound }).min() else { return 0 }
        return Double(text.utf16.distance(from: text.startIndex, to: start)) / Double(text.utf16.count)
    }
}

/// The search in one conversation: what is looked for, what was found so far, and how far it got.
@MainActor @Observable final class ChatFind {
    enum Phase: Equatable {
        /// Nothing is looked for.
        case resting
        case searching
        /// There is older text, but enough was found for now.
        case enough
        /// Somebody has ended it.
        case stopped
        case done
        /// The Mac is away. It goes on when it is back.
        case away
        case failed
    }

    /// So many more before it waits for the reader.
    static let page = 20

    var isOpen = false { didSet { if oldValue, !isOpen { pause() } } }
    /// The hits of other words are gone at once: nobody can touch one of them, and none is among those that come. A mere blank asks for nothing else.
    var query = "" { didSet { if FindText.words(query) != FindText.words(oldValue) { typed() } } }
    /// One that is not on the phone, with what was said around it.
    var around: FoundText?
    private(set) var hits: [FoundText] = []
    private(set) var phase = Phase.resting
    /// Only what is on the phone was looked through.
    private(set) var isLocal = false
    /// The Mac has answered, and there is older text that it has not looked through yet.
    private(set) var isGoingBack = false
    /// Counts the searches, so that a new list begins at its top.
    private(set) var searches = 0
    /// The record that the hits belong to.
    @ObservationIgnored private var gen: String?
    /// Where the Mac goes on.
    @ObservationIgnored private var next: String?
    @ObservationIgnored private var isAsking = false
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored weak var chat: Conversation?

    var words: [String] { FindText.words(query) }

    private func typed() {
        (next, hits, isLocal, around) = (nil, [], false, nil)
        guard !words.isEmpty else {
            end()
            phase = .resting
            return
        }
        search(after: .milliseconds(300))
    }

    /// The return key does not wait for more letters.
    func now() { if !words.isEmpty { next = nil; search() } }

    /// Older text, from where it stopped.
    func more() { if !words.isEmpty, phase != .searching, phase != .done || isLocal { search(from: next) } }

    /// The row close to the end came into sight.
    func reached(_ hit: FoundText) {
        if phase == .enough, hits.suffix(5).contains(where: { $0.item == hit.item }) { more() }
    }

    /// The answer that is on its way may still come, and then it goes on from there.
    func stop() { if phase == .searching { phase = .stopped } }

    /// The panel has gone. A search that still runs ends on the Mac as well. What was found stays.
    private func pause() {
        if phase == .searching { phase = .stopped }
        end()
    }

    private func end() {
        task?.cancel()
        if isAsking { chat?.endFind() }
        isAsking = false
    }

    /// The panel opens, or the Mac is there again.
    func returned() {
        guard let chat else { return }
        if phase != .resting, chat.request.gen != nil, gen != chat.request.gen { renewed() }
        else if phase == .away, chat.canAsk { search(from: next) }
    }

    /// Another record. The ids of these messages mean nothing any more.
    func renewed() {
        gen = chat?.request.gen
        next = nil
        around = nil
        guard !hits.isEmpty || phase != .resting else { return }
        hits = []
        if isOpen { now() } else { end(); phase = .stopped }
    }

    /// `again`: from the newest, but these are the same words in the same record. What was found stays in sight.
    private func search(from start: String? = nil, again: Bool = false, after pause: Duration = .zero) {
        task?.cancel()
        phase = .searching
        isGoingBack = start != nil || again
        if start == nil, !again { searches += 1 }
        task = Task { [query = words.joined(separator: " ")] in
            if pause > .zero { try? await Task.sleep(for: pause) }
            guard !Task.isCancelled, let chat else { return }
            gen = chat.request.gen
            guard chat.canFind else { await look(query, in: chat); return }
            guard chat.canAsk else {
                if start == nil { await look(query, in: chat) }
                if !Task.isCancelled { phase = .away }
                return
            }
            var list = start == nil ? [] : hits, after = start
            let known = again ? hits : [], enough = max(list.count, known.count) + Self.page
            isAsking = true
            defer { if !Task.isCancelled { isAsking = false } }
            do {
                repeat {
                    let found = try await chat.find(query, after: after)
                    guard !Task.isCancelled else { return }
                    for hit in found.hits where !list.contains(where: { $0.item == hit.item }) { list.append(hit) }
                    // What the phone has found by itself stays until there is something to say.
                    if !list.isEmpty || found.next == nil {
                        hits = list + (found.next == nil ? [] : known.filter { old in !list.contains { $0.item == old.item } })
                        isLocal = false
                    }
                    after = found.next
                    next = after
                    isGoingBack = after != nil
                    if phase == .stopped, after != nil { return }
                } while after != nil && list.count < enough
                if list.isEmpty { (hits, isLocal) = ([], false) }
                phase = after == nil ? .done : .enough
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                // The Mac has forgotten this place, after a stop or a new connection.
                if case LinkIssue.outdated = error, start != nil { next = nil; return search(again: true) }
                if start == nil, list.isEmpty { hits = [] }
                // Somebody has stopped it before. Nothing is missing then.
                if phase == .searching { phase = chat.canAsk ? .failed : .away }
            }
        }
    }

    /// Without the Mac, or with one that cannot do it yet.
    private func look(_ query: String, in chat: Conversation) async {
        let items = chat.items, words = FindText.words(query)
        // All of it, however much that is: below the list it says so.
        let work = Task.detached(priority: .userInitiated) { () -> [FoundText] in
            var list: [FoundText] = []
            for item in items.reversed() {
                if Task.isCancelled { break }
                if let hit = FindText.hit(item, words) { list.append(hit) }
            }
            return list
        }
        let found = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
        guard !Task.isCancelled else { return }
        (hits, isLocal, phase) = (found, true, .done)
    }
}

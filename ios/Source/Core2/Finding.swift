import Foundation

/// Finding something that was said, and long bodies in pages: section 17 of docs/protocol-v2.md.
extension Conversation {
    struct Found: Equatable {
        var hits: [FoundText]
        /// Where older text begins that was not looked through. nil: all of it was.
        var next: String?
    }

    /// A shell and a session without a record have nothing to look through.
    var canFind: Bool { unavailable == nil && offers("feed.find") }

    /// Newest first. A new question ends the one before it on the Mac as well.
    func find(_ query: String, after: String? = nil) async throws -> Found {
        guard canFind else { throw LinkIssue.unavailable }
        let answer = try await ask(PhoneMessage(type: "feed.find", query: query, after: after), answer: "feed.found")
        return Found(hits: answer.hits ?? [], next: answer.next)
    }

    /// Nobody waits for the rest any more.
    func endFind() { if canFind { tell(PhoneMessage(type: "feed.find", query: "")) } }

    /// A message and at most two items on each side of it.
    func around(_ item: String) async throws -> [FeedItem] {
        guard canFind else { throw LinkIssue.unavailable }
        let answer = try await ask(PhoneMessage(type: "feed.around", item: item), answer: "feed.around")
        guard let items = answer.items, items.count <= 5, items.contains(where: { $0.id == item }) else { throw LinkIssue.unavailable }
        return items
    }

    var pagesBodies: Bool { offers("feed.detail.pages") }

    /// `after`: the `next` of the page before it. nil: from the beginning.
    func page(of item: FeedItem, after: String? = nil) async throws -> BodyPage {
        guard pagesBodies else { throw LinkIssue.unavailable }
        guard item.more == true, item.delivery == nil else { throw LinkIssue.unavailable }
        let answer = try await ask(PhoneMessage(type: "feed.detail", item: item.id, after: after, page: true), answer: "feed.detail")
        guard let body = answer.body, body.utf8.count <= 256 * 1024, let diff = answer.diff else { throw LinkIssue.unavailable }
        return BodyPage(body: body, diff: diff, truncated: answer.truncated == true, next: answer.next, from: answer.from,
                        tail: answer.tail, cut: answer.cut == true)
    }

    /// Fetches older pages until the turn of this item has its beginning, five at most. False: one did not come.
    func loadTurn(of item: String) async -> Bool {
        for _ in 0..<5 {
            guard hasMore, let end = items.lastIndex(where: { $0.id == item }), !items[...end].contains(where: \.beginsTurn) else { return true }
            let first = items.first { !$0.isLocal }?.id
            guard await loadOlder(), !Task.isCancelled else { return false }
            if hasMore, first == items.first(where: { !$0.isLocal })?.id { return false }
        }
        return true
    }
}

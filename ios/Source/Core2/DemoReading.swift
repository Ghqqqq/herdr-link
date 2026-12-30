import Foundation

/// Finding and long outputs in the demo, by the same rules as a Mac.
enum DemoReading {
    static func answer(_ request: PhoneMessage, in rows: [FeedItem]) -> [HostMessage] {
        var message = HostMessage(type: request.type == "feed.find" ? "feed.found" : "feed.around", id: request.id, gen: "demo", nonce: request.nonce, item: request.item)
        if request.type == "feed.find" {
            let words = FindText.words(request.query ?? "")
            guard !words.isEmpty else { return [] }
            let hits = rows.reversed().compactMap { FindText.hit($0, words) }, start = Int(request.after ?? "0") ?? 0
            message.hits = Array(hits.dropFirst(start).prefix(20))
            message.next = hits.count > start + 20 ? String(start + 20) : nil
        } else {
            guard let place = rows.firstIndex(where: { $0.id == request.item }) else { return [HostMessage(type: "error", nonce: request.nonce, code: "gone")] }
            message.items = Array(rows[max(0, place - 2)...min(rows.count - 1, place + 2)])
        }
        return [message]
    }

    /// The test run of the demo as it was written, in pages of four hundred lines.
    static func page(_ request: PhoneMessage) -> HostMessage {
        let size = 400, start = Int(request.after ?? "0") ?? 0, end = min(log.count, start + size)
        var message = HostMessage(type: "feed.detail", id: request.id, gen: "demo", nonce: request.nonce, item: request.item,
                                  body: log[min(start, end)..<end].joined(separator: "\n") + "\n", diff: false, truncated: false)
        message.next = end < log.count ? String(end) : nil
        message.from = .init(line: start + 1)
        if start == 0 { message.tail = log.suffix(30).joined(separator: "\n") }
        return message
    }

    private static let log: [String] = {
        let steps = ["读取索引", "写入缓存", "清空缓存", "断网后再搜", "回到前台", "连续输入"]
        return ["Building for testing..."] + (1...640).map { "[\($0)/640] Compiling Atlas Part\($0).swift" } +
            (1...300).flatMap { ["Test Case 'SearchTests.test\($0)' started.", "  \(steps[$0 % steps.count])", "Test Case 'SearchTests.test\($0)' passed (0.0\($0 % 9 + 1) seconds)"] } +
            ["", "12 tests passed"]
    }()
}

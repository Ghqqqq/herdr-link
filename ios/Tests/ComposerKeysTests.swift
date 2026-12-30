import CoreGraphics
import XCTest
@testable import HerdrLink

final class ComposerKeysTests: XCTestCase {
    private let paper = Attachment(id: "one", name: "one.pdf", kind: "application/pdf", size: 20, at: 0)

    // The same zero-spacing row of 44 × 50 touch targets as the bar.
    private func frames(_ keys: [ComposerRules.Key], width: CGFloat) -> [ComposerRules.Key: CGRect] {
        let edge = width - Margin.bar - 3
        return Dictionary(uniqueKeysWithValues: keys.enumerated().map { index, key in
            (key, CGRect(x: edge - CGFloat(keys.count - index) * Size.touch, y: 0, width: Size.touch, height: Size.bar))
        })
    }

    func testWorkingKeysAndTheirFrames() {
        // Uploads and reads can be queued. Once that tap is waiting for a read, a second tap must do nothing.
        for bits in 0..<1024 {
            func on(_ bit: Int) -> Bool { bits & (1 << bit) != 0 }
            let working = on(0), stopping = on(1), marked = on(2), written = on(3)
            let attached = on(4), reading = on(5), online = on(6), preparing = on(7) && reading, commands = on(9)
            var file = paper
            if !on(8) { file.token = "ready" }
            let rules = ComposerRules(card: nil, turn: working ? .working : .idle, draft: written ? "字" : "", online: online,
                                      marked: marked, files: attached ? [file] : [], reading: reading, preparing: preparing, stopping: stopping)
            let hasDraft = marked || written || attached || reading
            let keys = rules.keys(hasCommands: commands)
            var expected: [ComposerRules.Key] = working && online ? [.stop, .send] : [.send]
            if commands && !hasDraft && (!working || online) { expected.insert(.slash, at: 0) }
            XCTAssertEqual(keys, expected, "case \(bits)")
            XCTAssertEqual(rules.canStop, working && online && !stopping)
            XCTAssertEqual(rules.send, hasDraft && !marked && !preparing ? .message : nil)

            // Equal to the same edge frame in every case, hence in every pair of successive cases.
            for width: CGFloat in [320, 382, 430, Size.reading] {
                let placed = frames(keys, width: width)
                let send = CGRect(x: width - Margin.bar - 3 - Size.touch, y: 0, width: Size.touch, height: Size.bar)
                XCTAssertEqual(placed[.send], send)
                if let stop = placed[.stop] {
                    XCTAssertEqual(stop.maxX, send.minX)
                    XCTAssertFalse(stop.intersects(send))
                }
            }
        }
    }

    func testSendStaysPutFromTheFirstTapThroughTheNextTurn() {
        func rules(_ text: String, working: Bool = true, online: Bool = true, marked: Bool = false, files: [Attachment] = []) -> ComposerRules {
            ComposerRules(card: nil, turn: working ? .working : .idle, draft: text, online: online, marked: marked, files: files)
        }
        let states = [rules("", working: false), rules("a", working: false), rules(""), rules("", marked: true),
                      rules("ni", marked: true), rules("你"), rules("你hao", marked: true), rules("你好"),
                      rules(String(repeating: "x", count: InputRule.capacity + 1)), rules(" "),
                      rules("", files: Array(repeating: paper, count: FileRules.most + 1)), rules("", files: [paper]),
                      rules("", online: false), rules("b", online: false), rules("b"), rules("b", working: false)]
        XCTAssertEqual(states.map(\.send), [nil, .message, nil, nil, nil, .message, nil, .message, nil, nil, nil, .message, nil, .message, .message, .message])
        let positions = states.map { frames($0.keys(hasCommands: true), width: 382) }
        for (before, after) in zip(positions, positions.dropFirst()) {
            XCTAssertEqual(before[.send], after[.send])
            if let stop = after[.stop], let send = before[.send] { XCTAssertFalse(stop.intersects(send)) }
            if let stop = before[.stop], let send = after[.send] { XCTAssertFalse(stop.intersects(send)) }
        }
    }
}

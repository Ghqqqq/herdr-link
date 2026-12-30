import SwiftUI
import XCTest
@testable import HerdrLink

/// What an update has taken away is said once and calmly, and a question that can wait looks like one.
@MainActor final class HealthTests: XCTestCase {
    private func inbox(_ health: String?, agent: String = "codex", herdr: String? = nil) throws -> HostMessage {
        try XCTUnwrap(HostMessage.decode(#"""
        {"type":"inbox","sessions":[{"id":"term_a","agent":"\#(agent)","key":"k","title":"测试","folder":"Atlas","state":"done","stateAt":1000,"feed":"ready"\#(health.map { #","health":"# + $0 } ?? "")}],
         "usage":[]\#(herdr.map { #","health":"# + $0 } ?? "")}
        """#))
    }

    private func words(_ lost: String, agent: String = "codex") throws -> String? {
        HealthNote(try inbox(#"{"version":"0.181.0","lost":\#(lost)}"#, agent: agent).sessions?.first)?.text
    }

    func testEveryLossHasItsWords() throws {
        XCTAssertEqual(try words(#"["send"]"#), "Codex 更新后，发送改走终端；历史正常。")
        XCTAssertEqual(try words(#"["model","ask","send"]"#), "Codex 更新后，发送、回答和换模型改走终端；历史正常。")
        XCTAssertEqual(try words(#"["queue"]"#), "Codex 更新后，暂时不能排队；发送和历史正常。")
        XCTAssertEqual(try words(#"["ask","queue"]"#, agent: "claude"), "Claude Code 更新后，回答改走终端，暂时不能排队；发送和历史正常。")
        XCTAssertEqual(try words(#"["history"]"#, agent: "agy"), "Antigravity 更新后，新回复可能显示不全；发送正常。")
        XCTAssertEqual(try words(#"["history","send"]"#, agent: "agy"), "Antigravity 更新后，发送改走终端，新回复可能显示不全；看终端最准。")
        for loss in [HerdrLoss.sessions, .events, .screen] {
            XCTAssertEqual(HealthNote(loss)?.text.hasPrefix("Herdr 更新后，"), true)
            XCTAssertEqual(HealthNote(loss, on: "Studio")?.text.hasPrefix("Studio 上的 Herdr 更新后，"), true)
            XCTAssertEqual(HealthNote(loss)?.key, HealthNote(loss, on: "Studio")?.key)
        }
        XCTAssertNil(HealthNote(nil))
    }

    /// A later Mac can name what this phone does not know. Never a reason to lose the inbox.
    func testUnknownAndBrokenCodesSayNothing() throws {
        XCTAssertEqual(try words(#"["send","voice"]"#), "Codex 更新后，发送改走终端；历史正常。")
        for lost in [#"["voice"]"#, "[]", "null", #""send""#, "[1]"] { XCTAssertNil(try words(lost), lost) }
        XCTAssertNil(HealthNote(try inbox("7").sessions?.first))
        for herdr in [#"{"herdr":"colours"}"#, "{}", "null", "7", #"{"herdr":3}"#] {
            let event = try inbox(nil, herdr: herdr)
            XCTAssertEqual(event.sessions?.count, 1, herdr)
            XCTAssertNil(event.health?.herdr, herdr)
        }
        XCTAssertNil(HealthNote(try inbox(#"{"version":"1","lost":["send"]}"#, agent: "shell").sessions?.first))
    }

    /// Once for each program, version and set, also after a new start.
    func testItIsSaidOnceForExactlyThis() throws {
        func key(_ version: String, _ lost: String, _ agent: String = "codex") throws -> String {
            try XCTUnwrap(HealthNote(try inbox(#"{"version":"\#(version)","lost":\#(lost)}"#, agent: agent).sessions?.first)).key
        }
        let name = "health-" + UUID().uuidString, defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let phone = PhoneSettings(defaults: defaults), first = try key("0.181.0", #"["send","ask"]"#)
        phone.readHealth(first)
        let seen = PhoneSettings(defaults: defaults).healthRead
        XCTAssertTrue(seen.contains(try key("0.181.0", #"["ask","send"]"#)), "The order means nothing")
        for other in [try key("0.182.0", #"["send","ask"]"#), try key("0.181.0", #"["send"]"#), try key("0.181.0", #"["send","ask"]"#, "agy")] { XCTAssertFalse(seen.contains(other)) }
        for n in 0..<60 { phone.readHealth("v\(n)") }
        XCTAssertEqual(phone.healthRead.count, 40)
        XCTAssertEqual(phone.healthRead.last, "v59")
    }

    func testItGoesWhenTheAbilityIsBack() throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(try inbox(#"{"version":"0.181.0","lost":["send"]}"#, herdr: #"{"herdr":"events"}"#))
        XCTAssertEqual(store.herdrLoss, .events)
        XCTAssertNotNil(HealthNote(store.card(rig.id)))
        rig.current.emit(HostMessage(type: "inbox", stale: true))
        XCTAssertEqual(store.herdrLoss, .events, "It does not answer, and nothing is known to be back")
        rig.current.emit(try inbox(nil))
        XCTAssertNil(store.herdrLoss)
        XCTAssertNil(HealthNote(store.card(rig.id)))
    }

    // MARK: A question that can wait

    private func asks(_ optional: Bool, turn: Turn = .working) -> SessionCard {
        var card = SessionCard(id: "a", agent: .codex, title: "测试", folder: "Atlas", state: .needsYou, stateAt: 1, feed: .ready, key: "k",
                               prompt: Prompt(id: "p", fp: "f", kind: .choice, title: "?", options: [], freeText: false, assurance: .bound, optional: optional ? true : nil))
        card.turn = turn
        return card
    }

    func testAQuestionThatCanWaitSaysSo() {
        XCTAssertEqual(Words.state(asks(true)), "问你，可稍后答")
        XCTAssertEqual(Words.state(asks(false)), "问你")
        XCTAssertTrue(asks(true).worksMeanwhile)
        XCTAssertFalse(asks(true, turn: .idle).worksMeanwhile)
        XCTAssertFalse(asks(false).worksMeanwhile)
        XCTAssertEqual(SceneModel.pose(asks(true)), .a, "It goes on")
        XCTAssertEqual(SceneModel.pose(asks(true, turn: .idle)), .look)
        XCTAssertEqual(SceneModel.pose(asks(false)), .look)
    }
}

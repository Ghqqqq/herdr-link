import XCTest
@testable import HerdrLink

/// How an assistant starts: asked for nothing, or as the Mac is set up.
@MainActor final class AccessTests: XCTestCase {
    private var defaults: UserDefaults!

    override func setUp() async throws {
        defaults = try XCTUnwrap(UserDefaults(suiteName: "AccessTests"))
        defaults.removePersistentDomain(forName: "AccessTests")
    }

    private func turn() async { try? await Task.sleep(for: .milliseconds(30)) }

    func testTheMessageForEachKindAndValue() throws {
        for kind in AgentKind.allCases { for access in LaunchAccess.allCases {
            let rig = Rig(), store = try rig.online()
            _ = store.launch(kind, like: nil, text: kind == .shell ? nil : "go", access: access)
            let sent = try XCTUnwrap(rig.current.sent("launch").first)
            let text = try XCTUnwrap(sent.encoded())
            let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
            XCTAssertEqual(json["access"] as? String, kind == .shell ? nil : access.rawValue, "\(kind) \(access)")
            XCTAssertEqual(json["kind"] as? String, kind.rawValue)
        } }
    }

    func testNothingIsAskedByDefaultAndTheChoiceIsKept() throws {
        let store = try Rig().online()
        let first = Launches(store: store, defaults: defaults)
        XCTAssertEqual(first.access, .full)
        first.access = .ask
        // The same for all three, also after another start.
        for kind in [AgentKind.claude, .codex, .agy] {
            let next = Launches(store: store, defaults: defaults)
            next.agent = kind
            XCTAssertEqual(next.access, .ask)
        }
        defaults.set("later", forKey: Launches.accessKey)
        XCTAssertEqual(Launches(store: store, defaults: defaults).access, .full)
    }

    func testTheWordsSayBothFacts() {
        XCTAssertEqual(Launches.name(.ask), "按需询问")
        for kind in [AgentKind.claude, .codex, .agy] {
            let full = Launches.meaning(.full, for: kind)
            XCTAssertTrue(full.contains("不再询问权限"))
            XCTAssertTrue(full.contains("信任这个文件夹"))
            XCTAssertEqual(full.contains("不用沙盒"), kind == .codex)
            XCTAssertFalse(Launches.meaning(.ask, for: kind).contains("信任"))
        }
    }

    /// The order lasts longer than the app, and so does what it said.
    func testARestoredOrderKeepsWhatTheUserSaw() async throws {
        let rig = Rig(), store = try rig.online()
        _ = store.launch(.codex, like: nil, text: "go", access: .ask)
        let nonce = try XCTUnwrap(rig.current.sent("launch").first?.nonce)
        XCTAssertEqual(rig.disk.record?.launches?[nonce]?.access, .ask)
        let data = try JSONEncoder().encode(try XCTUnwrap(rig.disk.record))
        XCTAssertEqual(try JSONDecoder().decode(PhoneRecord.self, from: data).launches?[nonce]?.access, .ask)

        // A new start of the app asks for the outcome. The Mac has refused it.
        let again = rig.make()
        rig.current.welcome()
        rig.current.inbox([rig.card()])
        XCTAssertTrue(rig.current.sent("launch").isEmpty)
        rig.current.emit(HostMessage(type: "result", nonce: nonce, status: "rejected", code: "unavailable", message: "没有装 Codex。"))
        await turn()
        XCTAssertEqual(again.launchIssues.first?.access, .ask)
        let launches = Launches(store: again, defaults: defaults)
        XCTAssertEqual(launches.access, .full, "Chosen for something else meanwhile")
        _ = launches.take(try XCTUnwrap(launches.problems.first))
        XCTAssertEqual(launches.access, .ask)
        XCTAssertEqual(launches.agent, .codex)
        XCTAssertEqual(launches.draft, "go")
    }

    func testAnOlderRecordCanStillBeRead() throws {
        let old = #"{"kind":"claude","madeAt":5,"created":false,"text":"go"}"#
        XCTAssertNil(try JSONDecoder().decode(LaunchIntent.self, from: Data(old.utf8)).access)
        let issue = #"{"id":"n","kind":"claude","text":"go","delivery":{"unknown":{}}}"#
        XCTAssertNil(try JSONDecoder().decode(LaunchIssue.self, from: Data(issue.utf8)).access)
    }

    func testTheDemoAsksAboutTheFolderOnlyWhenItShould() async throws {
        for access in LaunchAccess.allCases {
            let app = AppModel(options: LaunchOptions(["--demo", "--latency", "0"]))
            for _ in 0..<100 where app.store.sessions.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
            let pending = app.store.front.launch(.claude, like: nil, text: "go", access: access)
            for _ in 0..<100 where pending.id == nil { try await Task.sleep(for: .milliseconds(20)) }
            let card = try XCTUnwrap(app.store.sessions.first { $0.id == pending.id })
            XCTAssertEqual(card.state, access == .ask ? .needsYou : .working)
            guard let prompt = card.prompt else { continue }
            let ask = Ask(prompt, agent: .claude)
            XCTAssertEqual(ask.lead, "信任这个文件夹吗？")
            XCTAssertEqual(ask.body, prompt.detail, "The whole path")
            XCTAssertEqual(ask.warning, "这里的文件可以直接运行代码。")
        }
    }
}

import XCTest
@testable import HerdrLink

/// A session that is opened before anybody knows what it is to do.
@MainActor final class EmptyStartTests: XCTestCase {
    private func turn(_ milliseconds: Int = 40) async { try? await Task.sleep(for: .milliseconds(milliseconds)) }

    private func start(_ draft: String, _ kind: AgentKind = .claude) throws -> (Rig, AppModel, PhoneMessage) {
        let rig = Rig(), store = try rig.online()
        let app = AppModel(store: store)
        app.launches.access = .full
        app.launches.draft = draft
        XCTAssertNil(app.launches.start(kind, in: .home, app: app))
        return (rig, app, try XCTUnwrap(rig.current.sent("launch").first))
    }

    func testTheMessageHasNoText() throws {
        for kind in [AgentKind.claude, .codex, .agy] {
            for draft in ["", " \n "] {
                let (_, app, message) = try start(draft, kind)
                XCTAssertNil(message.text)
                let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(try XCTUnwrap(message.encoded()).utf8)) as? [String: Any])
                XCTAssertNil(json["text"])
                XCTAssertEqual(json["kind"] as? String, kind.rawValue)
                XCTAssertEqual(json["access"] as? String, "full")
                XCTAssertEqual(app.launches.draft, "")
            }
        }
        XCTAssertEqual(try start("go").2.text, "go")
    }

    func testTheKeyboardComesWithTheSession() async throws {
        let (rig, app, message) = try start("")
        rig.current.emit(HostMessage(type: "result", id: "term_new", nonce: message.nonce, status: "delivered"))
        await turn()
        XCTAssertEqual(app.router.route.session, "term_new")
        XCTAssertNil(app.router.wantsKeyboard, "Nobody knows yet who would get the words")
        var card = rig.card("term_new")
        card.agent = .claude
        rig.current.inbox([rig.card(), card])
        await turn(150)
        XCTAssertEqual(app.router.wantsKeyboard, "term_new")
        // The first words go to it, under its name.
        let chat = app.store.conversation("term_new")
        chat.draft = "tidy up"
        XCTAssertEqual(chat.draftTarget, .same)
        XCTAssertTrue(chat.send(.submit))
        XCTAssertEqual(rig.current.sent("send").map(\.text), ["tidy up"])
        XCTAssertEqual(rig.current.sent("send").first?.agent, .claude)
        // It is not ready yet. The message waits and is asked about again, never lost.
        rig.current.emit(HostMessage(type: "error", nonce: rig.current.sent("send")[0].nonce, code: "busy"))
        rig.clock.advance(60_000)
        XCTAssertTrue(chat.items.contains { $0.text == "tidy up" })
        // Also over the next connection, which may ask about it but not send another one.
        XCTAssertEqual(Set(rig.sockets.flatMap { $0.sent("send") }.map(\.nonce)).count, 1, "Under the same number, so it can only arrive once")
    }

    func testNoKeyboardForThoseWhoWentElsewhere() async throws {
        let (rig, app, message) = try start("")
        rig.current.emit(HostMessage(type: "result", id: "term_new", nonce: message.nonce, status: "delivered"))
        await turn()
        app.router.back()
        rig.current.inbox([rig.card(), rig.card("term_new")])
        await turn(150)
        XCTAssertNil(app.router.wantsKeyboard)
        // With a task there is nothing to write yet, and for a shell it is the terminal.
        for (draft, kind) in [("go", AgentKind.claude), ("", .shell)] {
            let (rig, app, message) = try start(draft, kind)
            rig.current.inbox([rig.card(), rig.card("term_new")])
            rig.current.emit(HostMessage(type: "result", id: "term_new", nonce: message.nonce, status: "delivered"))
            await turn(150)
            XCTAssertEqual(app.router.route.session, "term_new")
            XCTAssertNil(app.router.wantsKeyboard)
        }
    }
}

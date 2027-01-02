import XCTest
@testable import HerdrLink

/// One frame per line, written by mac/bridge/tests/run_wire_contract.py.
final class WireContractTests: XCTestCase {
    func testCrewDetailRequest() throws {
        let request = PhoneMessage(type: "crew.detail", id: "term_a", worker: "leaf", logRev: "version1", nonce: "same_log")
        let text = try XCTUnwrap(request.encoded())
        let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
        XCTAssertEqual(raw["logRev"] as? String, "version1")
        XCTAssertNil(raw["rev"])
    }

    func testHostMessages() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "HostMessages", withExtension: "jsonl"))
        let lines = try String(contentsOf: url, encoding: .utf8).split(separator: "\n")
        var seen = Set<String>(), actions = Set<String>(), pages = Set<Int>()
        var fullLog: String?, unchangedLog: String?
        for (index, line) in lines.enumerated() {
            let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any])
            let type = try XCTUnwrap(raw["type"] as? String)
            let name = "\(type) at line \(index + 1)"
            guard let message = HostMessage.decode(String(line)) else {
                XCTFail("Could not decode \(name)")
                continue
            }
            XCTAssertEqual(message.type, type, name)
            seen.insert(type)
            switch type {
            case "welcome":
                XCTAssertEqual(message.build?.number, 7)
                XCTAssertTrue(message.features?.contains("crew.detail.rev") == true)
            case "inbox":
                XCTAssertEqual(raw["rev"] as? Int, 1)
                try checkInbox(message)
            case "feed.snapshot", "feed.peek", "feed.page", "feed.delta", "feed.around":
                XCTAssertEqual(message.items?.first?.id, (raw["items"] as? [[String: Any]])?.first?["id"] as? String, name)
                XCTAssertFalse(try XCTUnwrap(message.items).isEmpty, name)
                XCTAssertNotNil(message.gen, name)
            case "feed.detail":
                XCTAssertEqual(message.body, try XCTUnwrap(raw["body"] as? String), name)
                if let from = raw["from"] as? [String: Int] {
                    XCTAssertEqual(message.from?.line, from["line"])
                    pages.insert(try XCTUnwrap(message.from?.line))
                    if from["line"] == 1 {
                        XCTAssertNotNil(message.next)
                        XCTAssertTrue(message.tail?.hasSuffix("second line\n") == true)
                    }
                }
            case "feed.found": XCTAssertEqual(message.hits?.first?.marks, [[0, 7]])
            case "feed.picture", "web.file.error":
                if let reason = raw["reason"] as? String { XCTAssertEqual(message.fileReason, reason) }
                else { XCTAssertNotNil(message.jpeg) }
            case "feed.none": XCTAssertEqual(message.reason, .ambiguous)
            case "live":
                XCTAssertEqual(message.lines, raw["lines"] as? [String])
                XCTAssertEqual(message.waits, raw["waits"] as? Bool)
                if raw["steps"] != nil { XCTAssertEqual(message.steps?.map(\.state), [.done, .running, .pending]) }
            case "crew":
                XCTAssertEqual(message.run?.criteria, 1)
                XCTAssertEqual(message.workers?.first?.movedAt, 1_767_225_600)
                XCTAssertEqual(message.workers?.first?.asking?.options, ["Oak", "Ash"])
            case "crew.detail":
                XCTAssertNil(raw["rev"])
                let revision = try XCTUnwrap(message.logRev, name)
                if raw["unchanged"] as? Bool == true {
                    unchangedLog = revision
                    XCTAssertEqual(message.unchanged, true)
                    XCTAssertNil(message.log)
                    XCTAssertNil(message.report)
                } else {
                    fullLog = revision
                    XCTAssertEqual(message.log?.first?.text, "Reading")
                    XCTAssertEqual(message.report?.summary, "Checked")
                }
            case "commands":
                XCTAssertEqual(message.commandsRev, raw["rev"] as? String)
                XCTAssertEqual(message.commands?.first?.name, "/compact")
            case "history": XCTAssertEqual(message.chats?.first?.last, "Oak")
            case "folders": XCTAssertEqual(message.folders?.first?.path, "~/orchard")
            case "folders.list":
                let walk = try XCTUnwrap(message.walk, name)
                XCTAssertEqual(walk.here?.path, message.nonce == "walk_into" ? "~/orchard" : nil)
                XCTAssertEqual(walk.up?.path, message.nonce == "walk_into" ? "~" : nil)
                XCTAssertEqual(walk.items.map(\.title), message.nonce == "walk_into" ? ["apples"] : ["主目录"])
                XCTAssertEqual(walk.items.first?.repo, message.nonce == "walk_into" ? true : nil)
            case "usage": XCTAssertEqual(message.usage?.first?.fiveHour, 60)
            case "engine":
                XCTAssertEqual(message.models?.first?.model, "sun")
                XCTAssertEqual(message.current?.effort, "low")
            case "look": XCTAssertEqual(message.look?.items.first?.key, "wallpaper")
            case "look.picture": XCTAssertEqual(message.stamp, "stamp1")
            case "result":
                let nonce = try XCTUnwrap(message.nonce)
                XCTAssertEqual(message.status, try XCTUnwrap(raw["status"] as? String), name)
                if nonce.hasPrefix("act_") { actions.insert(nonce) }
                switch nonce {
                case "act_send": XCTAssertEqual(message.into, "turn")
                case "act_engine_set": XCTAssertEqual(message.engine?.model, "sun")
                case "act_launch": XCTAssertEqual(message.key, "garden")
                case "act_look_set": XCTAssertEqual(message.reload, true)
                case "walk_gone": XCTAssertEqual(FolderWalk.trouble(message), .gone)
                case "walk_make": XCTAssertEqual(message.folder?.path, "~/orchard/pears")
                case "send_busy": XCTAssertEqual(message.canClose, true)
                case "send_lost": XCTAssertEqual(message.draft, "Draft")
                default: break
                }
            case "error": XCTAssertEqual(message.code, "busy")
            case "term.ready": XCTAssertEqual(message.features, ["term.keys"])
            case "term.frame": XCTAssertEqual(message.bytes, Data("Hi".utf8))
            case "term.echo":
                XCTAssertEqual(message.echo, false)
                XCTAssertEqual(message.dropped, true)
            case "term.history": XCTAssertEqual(message.lines, ["Earlier"])
            case "term.closed": XCTAssertEqual(message.code, "closed")
            case "links": XCTAssertEqual(message.id, "term_a")
            case "node.allowed", "node.error": XCTAssertEqual(message.stableID, raw["stableID"] as? String)
            case "file.ready", "file.done": XCTAssertTrue(message.token?.hasPrefix("f_") == true)
            case "file.error": XCTAssertEqual(message.code, "too_large")
            case "web.ready": XCTAssertEqual(message.port, 8090)
            case "web.error": XCTAssertNotNil(message.message)
            case "web.ports": XCTAssertEqual(message.ports, [8080])
            case "web.file.ready": XCTAssertEqual(message.path, "/page.html")
            case "pong": XCTAssertEqual(message.t, 1_767_225_600_000)
            default: XCTFail("Missing field check for \(name)")
            }
        }
        XCTAssertEqual(pages, [1, 2])
        XCTAssertEqual(try XCTUnwrap(fullLog), unchangedLog)
        XCTAssertEqual(seen, ["welcome", "inbox", "feed.snapshot", "feed.peek", "feed.page", "feed.delta", "feed.around",
                              "feed.detail", "feed.found", "feed.picture", "feed.none", "live", "crew", "crew.detail",
                              "commands", "history", "folders", "folders.list", "usage", "engine", "look", "look.picture", "result", "error",
                              "term.ready", "term.frame", "term.echo", "term.history", "term.closed", "links", "node.allowed",
                              "node.error", "file.ready", "file.done", "file.error", "web.ready", "web.error", "web.ports",
                              "web.file.ready", "web.file.error", "pong"])
        XCTAssertEqual(actions, ["act_answer", "act_close", "act_engine_set", "act_launch", "act_look_set", "act_rename",
                                 "act_send", "act_send_cancel", "act_stop"])
    }

    private func checkInbox(_ message: HostMessage) throws {
        let cards = try XCTUnwrap(message.sessions)
        let working = try XCTUnwrap(cards.first { $0.id == "term_a" })
        XCTAssertEqual(working.path, "~/orchard")
        XCTAssertEqual(working.activity, "Reading")
        XCTAssertNotNil(working.key)
        XCTAssertEqual(working.was, "earlier")
        XCTAssertEqual(working.turn, .working)
        XCTAssertEqual(working.crew?.waiting, 1)
        XCTAssertEqual(working.engine?.model, "sun")
        XCTAssertEqual(working.inlineLimit, 64000)
        XCTAssertEqual(working.health?.lost, [.ask])
        XCTAssertEqual(cards.first { $0.id == "term_b" }?.prompt?.options.first?.label, "Oak")
        let done = try XCTUnwrap(cards.first { $0.id == "term_c" })
        XCTAssertNotNil(done.folderKey)
        XCTAssertEqual(done.preview, "Paused")
        XCTAssertEqual(done.lastItem, "a3")
        XCTAssertNotNil(done.lastAt)
        XCTAssertEqual(done.menu, true)
        XCTAssertEqual(done.screen, ["Settings"])
        XCTAssertEqual(done.page, "page1")
        XCTAssertEqual(done.fallback, .terminal)
        XCTAssertEqual(done.outcome, .stopped)
        XCTAssertNotNil(done.end)
        XCTAssertEqual(done.background, 1)
        XCTAssertEqual(message.usage?.first?.week, 37.9)
        XCTAssertEqual(message.nonce, "fresh_box")
        XCTAssertEqual(message.health?.herdr, .events)
    }
}

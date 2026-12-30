import XCTest
@testable import HerdrLink

final class CrewReportTests: XCTestCase {
    @MainActor func testCommandsAndClaims() throws {
        func report(_ fields: String) throws -> WorkerDetail.Report {
            let json = #"{"summary":"Done.","files":[],"checks":0,"failedChecks":0"# + fields + "}"
            return try JSONDecoder().decode(WorkerDetail.Report.self, from: Data(json.utf8))
        }
        let mixed = try report(#","commands":4,"failedCommands":2,"unresolvedCommands":1,"verification":["pytest failed"]"#)
        XCTAssertEqual(WorkerPanel.checks(mixed), "跑了 4 条命令，2 条失败，1 条没有结果")
        XCTAssertEqual(WorkerPanel.claim(mixed), "它说验证过：pytest failed")
        let old = WorkerDetail.Report(summary: "Done.", files: [], checks: 4, failedChecks: 1)
        XCTAssertEqual(WorkerPanel.checks(old), "旧记录共 4 项（命令或自述），1 项失败")
        XCTAssertNil(WorkerPanel.claim(old))
        XCTAssertEqual(WorkerPanel.checks(try report(#","commands":2,"failedCommands":1,"unresolvedCommands":0,"cumulative":true"#)),
                       "累计跑了 2 条命令，1 条失败")
        XCTAssertEqual(WorkerPanel.checks(try report(#","commands":1,"failedCommands":0,"unresolvedCommands":0"#)), "跑了 1 条命令")
        XCTAssertEqual(WorkerPanel.checks(try report(#","commands":0,"failedCommands":0,"unresolvedCommands":0"#)), "没有记录")
        let only = try report(#","verification":["手动核对","未做测试"]"#)
        XCTAssertEqual(WorkerPanel.claim(only), "它说验证过：手动核对\n未做测试")
        XCTAssertEqual(WorkerPanel.checks(only), "没有记录")
        XCTAssertEqual(WorkerPanel.checks(try report("")), "没有记录")
        XCTAssertNil(WorkerPanel.claim(try report("")))
        var edited = only
        XCTAssertEqual(WorkerPanel.changes(edited), "没有记录")
        edited.files = ["tree.py"]
        XCTAssertEqual(WorkerPanel.changes(edited), "1 个文件")
        edited.cumulative = true
        XCTAssertEqual(WorkerPanel.changes(edited), "累计 1 个文件")
    }

    @MainActor func testFirstReportDuringFollowUpAfterCompletionAndWithoutJob() async throws {
        let rig = Rig(), memory = FeedMemory()
        let store = try rig.online()
        let socket = rig.current, chat = store.conversation(rig.id)
        chat.open()
        let first = FeedItem(id: "a", kind: .worker, text: "First", more: true,
                             worker: .init(id: "w", name: "Oak", event: .finished, round: 1))
        let second = FeedItem(id: "b", kind: .worker, text: "Second", more: true,
                              worker: .init(id: "w", name: "Oak", event: .finished, round: 2))
        let worker = Worker(id: "w", name: "Oak", backend: .claude, task: "Review",
                            state: .running, startedAt: 1, roundAt: 2, round: 2, summary: "New activity")
        socket.onWrite = { [weak socket] message in
            guard message.type == "feed.detail" else { return }
            socket?.emit(HostMessage(type: "feed.detail", id: message.id, gen: message.gen, nonce: message.nonce,
                                     item: message.item, body: message.item == "a" ? "First in full" : "Second in full",
                                     diff: false, truncated: false))
        }
        for state: Worker.State? in [.running, .done, nil] {
            var current = worker
            current.state = state ?? .done
            socket.snapshot(rig.id, items: state == .running ? [first] : [first, second], more: true)
            memory.follow(chat.request.gen)
            socket.emit(HostMessage(type: "crew", id: rig.id, workers: state == nil ? [] : [current]))
            memory.openWorker(first, in: chat)
            let selected = try XCTUnwrap(memory.selection)
            XCTAssertEqual(selected.title(in: chat), "第 1 轮报告 · Oak")
            XCTAssertEqual(selected.current(in: chat), state == nil ? nil : current)
            let detail = await selected.load(in: chat)
            XCTAssertEqual(detail?.body, "First in full")
            XCTAssertEqual(socket.sent("feed.detail").last?.item, "a")
            memory.worker = selected.id
            XCTAssertNil(memory.selection?.item)
            memory.worker = nil
        }
        memory.openWorker(second, in: chat)
        let result = await memory.selection?.load(in: chat)
        XCTAssertEqual(result?.body, "Second in full")
        XCTAssertEqual(memory.selection?.title(in: chat), "第 2 轮报告 · Oak")
        XCTAssertTrue(socket.sent("crew.detail").isEmpty)
    }

    @MainActor func testOlderReceiptsAndReplacementFeedKeepTheTappedText() async throws {
        let rig = Rig(), memory = FeedMemory()
        let store = try rig.online()
        let chat = store.conversation(rig.id)
        chat.open()
        let start = FeedItem(id: "s", kind: .worker, worker: .init(id: "w", name: "Oak", event: .started))
        let item = FeedItem(id: "r", kind: .worker, text: "Saved", more: true,
                            worker: .init(id: "w", name: "Oak", event: .finished))
        rig.current.snapshot(rig.id, items: [start, item])
        memory.follow(chat.request.gen)
        memory.openWorker(start, in: chat)
        XCTAssertEqual(memory.worker, "w")
        XCTAssertNil(memory.selection?.item)
        memory.openWorker(item, in: chat)
        let selected = try XCTUnwrap(memory.selection)
        XCTAssertEqual(selected.title(in: chat), "第 1 轮报告 · Oak")
        var replacement = item
        replacement.text = "Unrelated"
        rig.current.snapshot(rig.id, items: [replacement], gen: "g2")
        let detail = await selected.load(in: chat)
        XCTAssertNil(detail)
        XCTAssertEqual(selected.item?.text, "Saved")
        XCTAssertTrue(rig.current.sent("feed.detail").isEmpty)
    }
}

import XCTest
@testable import HerdrLink

final class CrewReportTests: XCTestCase {
    @MainActor func testNineWorkersAndTwoWaiters() throws {
        let row = #"{"id":"leaf","name":"叶","task":"检查","backend":"codex","state":"running","round":1,"startedAt":1000,"roundAt":1000,"movedAt":61}"#
        let quiet = try JSONDecoder().decode(Worker.self, from: Data(row.utf8))
        XCTAssertEqual(quiet.movement, 61_000)
        XCTAssertEqual(try JSONDecoder().decode(Worker.self, from: JSONEncoder().encode(quiet)), quiet)
        var all = (0..<9).map { n in
            var value = quiet
            value.id = "w\(n)"
            value.movedAt = n == 3 ? 61 : 3650
            return value
        }
        let times = all.map { ElapsedText(start: $0.roundAt, movedAt: $0.movement).words(3_661_000) }
        XCTAssertEqual(times.filter { $0.contains("1 小时前有动作") }.count, 1)
        XCTAssertEqual(times[3], "1 小时 · 1 小时前有动作")
        for n in [4, 6] {
            all[n].state = .waiting
            all[n].question = "问题 \(n)"
            all[n].asking = .init(at: n == 6 ? 500 : 700, expiresAt: 900, options: ["甲", "乙"])
        }
        let crew = CrewState(run: nil, workers: all, confirmedAt: Date())
        XCTAssertEqual(CrewWords.latest(crew), "叶：问主会话：问题 6")
        XCTAssertEqual(CrewWords.groups(crew).first?.workers.map(\.id), ["w6", "w4"])
        let log: [WorkerDetail.Entry] = [.init(at: 1, kind: .question, text: "问题 6", resolution: "answered"),
                                         .init(at: 2, kind: .answer, text: "甲"),
                                         .init(at: 3, kind: .question, text: "问题 6", resolution: "expired"),
                                         .init(at: 500, kind: .question, text: "问题 6")]
        XCTAssertEqual(WorkerPanel.entries(log, for: all[6]), Array(log.prefix(3)))
        XCTAssertEqual(WorkerPanel.prefix(log[0]), "已回答：")
        XCTAssertEqual(WorkerPanel.prefix(log[2]), "已超时：")
    }

    @MainActor func testAnOpenQuestionLongerThanTheRosterStaysInTheLog() {
        var worker = Worker(id: "w", name: "叶", backend: .claude, task: "检查", state: .waiting, startedAt: 1, roundAt: 1, round: 1)
        let beginning = String(repeating: "甲", count: 500)
        worker.question = beginning
        let log = [WorkerDetail.Entry(at: 2, kind: .question, text: beginning + "只改这一处吗？")]
        XCTAssertEqual(WorkerPanel.entries(log, for: worker), log)
        worker.question = log[0].text
        XCTAssertTrue(WorkerPanel.entries(log, for: worker).isEmpty)
    }

    @MainActor func testProgressAndPartialUsage() {
        let run = CrewRun(goal: "核对", startedAt: 1, criteria: 3, closed: .blocked)
        var crew = CrewState(run: run, workers: [Worker.Backend.codex, .gemini, .claude].enumerated().map { n, backend in
            Worker(id: "\(n)", name: "叶", backend: backend, task: "检查", state: .running, startedAt: 1, roundAt: 1, round: 1)
        }, confirmedAt: Date())
        XCTAssertEqual(CrewWords.progress(run), "验收条件 3 项，受阻")
        XCTAssertNil(CrewWords.usage(crew))
        crew.workers[0].speed = .fast
        crew.workers[0].tokens = 125
        crew.workers[1].tokens = 0
        XCTAssertEqual(CrewWords.usage(crew), "已记录 125 token（2/3 个）")
        XCTAssertEqual(WorkerPanel.facts(crew.workers[0]), "快速，125 token")
        for (count, words) in [(0, "0"), (9_999, "9999"), (10_000, "1 万"), (47_700, "4.8 万"), (20_206_923, "2021 万"), (123_000_000, "1.2 亿")] {
            XCTAssertEqual(CrewWords.amount(count), words)
        }
        XCTAssertEqual(WorkerPanel.facts(crew.workers[2]), "Claude")
    }

    @MainActor func testLogRevisionAndOlderBridge() async throws {
        for supported in [true, false] {
            let rig = Rig(), store = rig.make()
            try store.pair(rig.address)
            let socket = rig.current
            socket.emit(HostMessage(type: "welcome", features: supported ? ["crew", "crew.detail.rev"] : ["crew"]))
            socket.inbox([rig.card()])
            let chat = store.conversation(rig.id)
            chat.open()
            socket.snapshot(chat.id)
            let worker = Worker(id: "w", name: "叶", backend: .claude, task: "检查", state: .running, startedAt: 1, roundAt: 1, round: 1)
            socket.emit(HostMessage(type: "crew", id: chat.id, workers: [worker]))
            socket.onWrite = { [weak socket] cmd in
                guard cmd.type == "crew.detail" else { return }
                socket?.emit(HostMessage(type: "crew.detail", id: cmd.id, nonce: cmd.nonce, worker: cmd.worker, logRev: "r1",
                                         unchanged: cmd.logRev == nil ? nil : true,
                                         log: cmd.logRev == nil ? [.init(at: 1, kind: .command, text: "test")] : nil))
            }
            let first = try await chat.workerDetail(worker.id)
            let same = try await chat.workerDetail(worker.id, since: first)
            XCTAssertEqual(first.log.first?.text, "test")
            XCTAssertEqual(same, first)
            XCTAssertEqual(socket.sent("crew.detail").last?.logRev, supported ? "r1" : nil)
            socket.onWrite = { [weak socket] cmd in
                guard cmd.type == "crew.detail" else { return }
                socket?.emit(HostMessage(type: "crew.detail", id: cmd.id, nonce: cmd.nonce, worker: cmd.worker, logRev: "r2", unchanged: true))
            }
            do {
                _ = try await chat.workerDetail(worker.id, since: first)
                XCTFail("A different revision cannot stand for this log")
            } catch { XCTAssertEqual(error as? LinkIssue, .unavailable) }
        }
    }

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

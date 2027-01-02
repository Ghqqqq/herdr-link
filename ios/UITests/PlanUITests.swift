import XCTest

/// The list of an assistant at work, its live output, and the time in which it waits for a command.
final class PlanUITests: WalkCase {
    private var host: TalkHost!
    private let a = "term_a" + UUID().uuidString.prefix(6)
    private var look = "dark"
    private let titles = ["编写双引擎 Worker 与跨模型双盲裁判脚本", "挖掘三大结构缺口优先队列并生成批次清单，写进数据目录", "执行单样本双引擎真机冒烟校验", "启动后台长驻双引擎守护进程并同步私有仓库"]

    override func setUpWithError() throws {
        try super.setUpWithError()
        if hasHinge, ProcessInfo.processInfo.environment["HL_POSE"] == "wide" { pose(.wide) }
        host = try TalkHost()
        look = ProcessInfo.processInfo.environment["HL_LOOK"] ?? "dark"
        host.add(a, agent: "agy", title: "合成数据", state: "working", items: [
            TalkHost.item("u", "user", ["text": "所以最后合成了多少数据？"]),
            TalkHost.item("2:steps", "plan", ["text": "- [x] A", "state": "ok", "steps": list("running", "pending", "pending", "pending").map { ["title": $0.0, "state": $0.1] }]),
            TalkHost.item("t", "assistant", ["text": "先核对 19 个模块的清单，再补缺口。"]),
            TalkHost.item("run", "tool", ["tool": "run", "label": "Refresh and strictly verify 19-module V1 manifest", "sub": "python3 tools/verify.py --strict", "state": "running", "more": true])
        ])
        host.body("run", "checked 3 of 19\nchecked 4 of 19")
    }

    override func tearDownWithError() throws {
        try super.tearDownWithError()
        host.stop()
    }

    private func list(_ states: String...) -> [(String, String)] { zip(titles, states).map { ($0, $1) } }

    private func says(_ id: String, _ text: String, line: UInt = #line) {
        XCTAssertTrue(item(id).matches(NSPredicate(format: "label CONTAINS %@", text), within: 6), "“\(text)” is missing in “\(item(id).exists ? item(id).label : "nothing")”", line: line)
    }

    func testTheListFollowsTheWork() {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look]
        app.launch()
        host.change(a, ["turn": "working", "activity": "1/4 " + titles[0]])
        tap("session-\(a)")
        wait("sessionTitle")
        host.push(a, [], turn: "working")
        host.live(a, ["正在运行命令 3 秒"], steps: list("running", "pending", "pending", "pending"))
        says("livePlan", titles[0])
        says("livePlan", "0/4")
        host.live(a, ["正在运行命令 9 秒", "checked 4 of 19"], steps: list("done", "running", "pending", "pending"))
        says("livePlan", "1/4")
        says("liveRow", "checked 4 of 19")
        settle()
        capture("plan-working-\(look)")

        // What the command has written can be read while it runs, and it goes on.
        let row = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'activity-'")).firstMatch
        row.tapAtRest()
        XCTAssertTrue(labelled("输出，2 行").appears(within: 5))
        host.body("run", "checked 3 of 19\nchecked 4 of 19\nchecked 11 of 19")
        XCTAssertTrue(labelled("输出，3 行").appears(within: 6), "The output stands still")
        settle()
        capture("plan-output-\(look)")
        row.tapAtRest()

        // The run is over, and it waits for the command. That is not done.
        host.change(a, ["turn": "idle", "background": 1, "activity": "在等：Refresh and verify"])
        host.push(a, [])
        host.live(a, ["checked 12 of 19"], steps: list("done", "running", "pending", "pending"), waits: true)
        says("liveRow", "checked 12 of 19")
        says("sessionTitle", "进行中")
        XCTAssertFalse(item("stop").exists)
        tap("liveRow")
        says("liveRow", "在等：Refresh and verify")
        settle()
        capture("plan-waiting-\(look)")
        tap("liveRow")

        tap("livePlan")
        settle()
        says("livePlan", titles[1])
        XCTAssertFalse(item("livePlan").label.contains(titles[2]), "It is folded")
        capture("plan-folded-\(look)")
        tap("livePlan")

        // Done: the list is a line of the conversation again.
        host.live(a, [])
        host.finish(a, TalkHost.item("end", "assistant", ["text": "一共 1,284 条。"]))
        host.change(a, ["turn": "idle", "background": NSNull(), "activity": NSNull()])
        gone("livePlan")
        gone("liveRow")
        tap("plan-2:steps")
        XCTAssertTrue(labelled(titles[3]).appears(within: 3))
        settle()
        capture("plan-done-\(look)")
    }

    func testOverTheTerminal() {
        app.launchArguments = ["--fixture-port", String(host.port), "--appearance", look]
        app.launch()
        host.change(a, ["turn": "working"])
        tap("session-\(a)")
        wait("sessionTitle")
        host.push(a, [], turn: "working")
        host.live(a, ["正在运行命令 9 秒"], steps: list("done", "running", "pending", "pending"))
        says("livePlan", titles[2])
        tap("openTerminal")
        settle()
        says("livePlan", titles[1])
        XCTAssertFalse(item("livePlan").label.contains(titles[2]), "There is no room for all of it")
        capture("plan-terminal-\(look)")
    }
}

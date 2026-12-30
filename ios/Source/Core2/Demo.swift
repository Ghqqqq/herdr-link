import UIKit

enum DemoState: String, CaseIterable { case normal, calm, empty, full }

/// An in-memory worker. State and recorded outcomes outlive its sockets, so
/// the same queue and reconnect paths run in the demo and on a real device.
@MainActor final class DemoHost {
    private let clock: LinkClock
    private let delay: TimeInterval
    private var sessions: [SessionCard] = []
    private var feeds: [String: [FeedItem]] = [:]
    private var team: DemoCrew
    private var workStep = 0
    private var ledger: [String: HostMessage] = [:]
    private var rejectedOnce = false
    private var delayedFirstOpen = false
    private var recovering = false
    private var past: [PastChat] = []
    private var look = DemoHost.look
    private var stale = false
    private weak var current: DemoSocket?

    init(clock: LinkClock, latency: Duration, state: DemoState = .normal) {
        self.clock = clock
        let parts = latency.components
        delay = max(0, Double(parts.seconds) + Double(parts.attoseconds) / 1e18)
        let now = clock.now.linkMilliseconds
        team = DemoCrew(now: now)
        past = Self.past(now)
        guard state != .empty else { return }
        let approve = Prompt.Option(id: "yes", label: "允许这一次", role: .accept)
        let always = Prompt.Option(id: "always", label: "始终允许", hint: "同类操作将不再询问", role: .acceptMore)
        let decline = Prompt.Option(id: "no", label: "拒绝", role: .reject)
        let diff = Self.diff
        let prompts = [
            Prompt(id: "p1", fp: "build", kind: .approval, title: "允许运行构建检查？", detail: "swift test",
                   note: "我把搜索缓存时间从 30 秒改成了 60 秒，想跑一遍测试，确认结果仍会按时刷新。",
                   diff: diff, options: [approve, always, decline], freeText: false, assurance: .checked),
            Prompt(id: "p2", fp: "theme", kind: .choice, title: "选择默认外观", step: "2/3", options: [
                .init(id: "auto", label: "跟随系统", role: .neutral), .init(id: "dark", label: "深色", role: .neutral)
            ], freeText: false, assurance: .checked),
            Prompt(id: "p3", fp: "plan", kind: .plan, title: "按这个计划继续？", detail: "1. 更新索引\n2. 检查搜索结果",
                   options: [.init(id: "go", label: "开始执行", role: .accept), decline], freeText: true, assurance: .checked),
            Prompt(id: "p4", fp: "name", kind: .text, title: "这次发布叫什么名字？", detail: "第一次回答将演示问题更新",
                   options: [], freeText: true, assurance: .checked)
        ]
        for (index, prompt) in prompts.enumerated() {
            sessions.append(SessionCard(id: "term_" + prompt.id, agent: [.claude, .codex, .agy, .claude][index],
                                        title: ["构建检查", "主题设置", "搜索优化", "准备发布"][index],
                                        folder: "Afterglow", state: .needsYou, stateAt: now - 68_000,
                                        activity: prompt.title, feed: .ready, prompt: prompt))
        }
        sessions += [
            SessionCard(id: "term_work", agent: .codex, title: "缩短搜索响应时间", folder: "Atlas",
                        state: .working, stateAt: now - 90_000, activity: "运行回归测试", feed: .ready),
            SessionCard(id: DemoCrew.id, agent: .claude, title: "准备离线搜索版本", folder: "Atlas",
                        state: .working, stateAt: team.run.startedAt, activity: team.activity,
                        lastAt: now - 15_000, feed: .ready, crew: team.counts),
            SessionCard(id: "term_done", agent: .claude, title: "核对发布说明", folder: "Afterglow",
                        state: .done, stateAt: now - 320_000, preview: "发布说明已更新，检查全部通过。",
                        lastItem: "summary", lastAt: now - 320_000, feed: .ready),
            SessionCard(id: "term_slow", agent: .agy, title: "复查历史构建", folder: "Atlas",
                        state: .idle, stateAt: now - 480_000, preview: "首次打开时，Mac 需要一点时间核对记录。",
                        feed: .ready),
            SessionCard(id: "term_shell", agent: .shell, title: "本地终端", folder: "Atlas",
                        state: .shell, stateAt: now - 600_000, feed: .none)
        ]
        if state == .full {
            let multi = Prompt(id: "multi", fp: "checks", kind: .choice, title: "发布前要做哪些检查？", options: [
                .init(id: "1", label: "[ ] 代码格式", hint: "swift-format lint", role: .neutral, checked: false),
                .init(id: "2", label: "[✔] 单元测试", hint: "包括离线和断线恢复", role: .neutral, checked: true),
                .init(id: "3", label: "[ ] 无障碍检查", role: .neutral, checked: false),
                .init(id: "4", label: "[ ] 在窄屏和双栏布局下对比中英文界面截图", role: .neutral, checked: false)
            ], freeText: false, assurance: .checked, multi: true)
            let command = Prompt(id: "command", fp: "benchmark", kind: .approval, title: "运行离线搜索性能测试？",
                                 detail: Self.command, note: "我会用中文和英文样本各跑 50 次，比较离线搜索的响应时间。",
                                 options: [approve, decline], freeText: false, assurance: .checked)
            let patch = Prompt(id: "diff", fp: "limits", kind: .approval, title: "更新各类索引的缓存上限？",
                               detail: "Sources/Atlas/Search/CachePolicy.swift",
                               warning: "缓存上限将翻倍，可能占用更多内存。", diff: Self.longDiff,
                               options: [approve, decline], freeText: false, assurance: .checked)
            let plan = Prompt(id: "plan", fp: "migration", kind: .plan, title: "按这个计划迁移离线索引？",
                              detail: Self.plan, options: [.init(id: "go", label: "开始执行", role: .accept), decline],
                              freeText: true, assurance: .checked)
            for (title, prompt) in [("发布前检查", multi), ("搜索性能", command), ("调整缓存", patch), ("迁移索引", plan)] {
                sessions.append(SessionCard(id: "term_" + prompt.id, agent: .claude, title: title, folder: "Atlas",
                                            state: .needsYou, stateAt: now - 40_000, activity: prompt.title,
                                            feed: .ready, prompt: prompt))
            }
        }
        if state == .full || state == .calm {
            if state == .calm { sessions = sessions.filter { $0.state == .done } }
            sessions.append(SessionCard(id: "term_long", agent: .codex, title: "验证离线搜索", folder: "Atlas",
                                        state: .done, stateAt: now - 120_000, preview: "30 组搜索样例已复核。",
                                        lastAt: now - 120_000, feed: .ready))
        }
        let earlier = (0..<64).map { index in
            FeedItem(id: "older-\(index)", kind: index.isMultiple(of: 2) ? .user : .assistant,
                     at: now - Int64(100 - index) * 60_000, text: "第 \(index + 1) 条历史记录")
        }
        let examples = [
            FeedItem(id: "input", kind: .user, at: now - 500_000, text: "检查搜索页的改动，补齐测试。"),
            FeedItem(id: "plan", kind: .plan, text: "1. 核对索引\n2. 更新缓存\n3. 运行测试"),
            FeedItem(id: "read", kind: .tool, state: .ok, label: "读取 Search.swift", tool: .read),
            FeedItem(id: "edit", kind: .edit, state: .ok, label: "Search.swift",
                     files: [.init(path: "Sources/Search.swift", add: 1, del: 1, op: .update)], more: true),
            FeedItem(id: "question", kind: .question, questions: [
                .init(title: "缓存多久？", options: ["30 秒", "60 秒"], multi: false, answer: "60 秒")
            ]),
            FeedItem(id: "notice", kind: .notice, text: "已整理较早的上下文", notice: .compacted),
            FeedItem(id: "test", kind: .tool, state: .ok, label: "运行测试", sub: "swift test", tool: .run, more: true),
            FeedItem(id: "look", kind: .tool, state: .ok, label: "截取搜索页", tool: .other, pictures: DemoPicture.sizes),
            FeedItem(id: "summary", kind: .assistant, at: now - 320_000,
                     text: "已更新 **搜索缓存**。\n\n- 减少重复读取\n- 12 项检查全部通过")
        ]
        for card in sessions where card.feed == .ready { feeds[card.id] = earlier + examples }
        if state == .full || state == .calm { feeds["term_long"] = Self.history(endingAt: now - 120_000) }
        if state != .calm { feeds[DemoCrew.id] = team.timeline }
        feeds["term_work"]?.append(FeedItem(id: "review", kind: .worker, text: "搜索测试已经补齐。", label: "测试审查",
                                            sub: "检查回归测试", worker: .init(id: "reviewer", name: "测试审查", event: .finished)))
        feeds["term_work"]?.append(FeedItem(id: "running", kind: .tool, state: .running,
                                            label: "运行回归测试", sub: "swift test", tool: .run))
        for index in sessions.indices {
            if state == .full {
                let root = sessions[index].id == "term_slow" ? "~/Archive" : "~/Projects"
                sessions[index].path = root + "/" + sessions[index].folder
            }
            sessions[index].key = "demo-" + sessions[index].id
            sessions[index].lastItem = feeds[sessions[index].id]?.last?.id
            if sessions[index].agent != .shell {
                sessions[index].turn = sessions[index].id == "term_work" ? .working : .idle
            }
        }
    }

    private static let diff = "--- a/Sources/Search.swift\n+++ b/Sources/Search.swift\n@@ -1 +1 @@\n-let ttl = 30\n+let ttl = 60"

    func makeSocket() -> LiveSocket {
        let socket = DemoSocket(host: self, clock: clock, delay: delay, recovery: recovering ? 2.6 : 0)
        current = socket
        recovering = false
        return socket
    }

    func disconnect() {
        recovering = true
        current?.closed?(nil)
    }

    func setStale(_ stale: Bool) {
        self.stale = stale
        current?.deliver([inbox])
    }

    /// When the demo “read” it last.
    private lazy var usageAt = clock.now.linkMilliseconds - 180_000

    private var inbox: HostMessage {
        if stale { return HostMessage(type: "inbox", sessions: [], usage: [], stale: true) }
        settleEngines()
        return HostMessage(type: "inbox", sessions: sessions, usage: [
            Usage(label: "工作账号", active: true, week: 72, fiveHour: 48, stale: false, kind: "codex", at: usageAt, weekAt: usageAt + 5 * 86_400_000, fiveHourAt: usageAt + 7_200_000),
            Usage(label: "个人账号", active: false, week: 13, stale: true, kind: "codex", at: usageAt - 2 * 86_400_000, weekAt: usageAt + 3 * 86_400_000),
            Usage(label: "Antigravity · Gemini", active: true, week: 91, fiveHour: 100, stale: false, kind: "agy", at: usageAt, weekAt: usageAt + 4 * 86_400_000),
            Usage(label: "Antigravity · Claude 和 GPT", active: true, week: 100, fiveHour: 100, stale: false, kind: "agy", at: usageAt)
        ], route: delay > 0.25 ? "relay" : "direct", rtt: Int((delay * 1000).rounded()))
    }

    private func mainIsWorking(_ id: String) -> Bool {
        sessions.first { $0.id == id }?.turn == .working
    }

    fileprivate func advanceCrew() -> HostMessage {
        team.advance(now: clock.now.linkMilliseconds)
        return team.message
    }

    private var workLines: [String] {
        let next = Self.samples[workStep % Self.samples.count]
        return ["正在检查\(next.name)的搜索结果", "搜索「\(next.query)」", "已通过 \(workStep) 项检查"]
    }

    fileprivate func advanceWork() -> [HostMessage] {
        let id = "term_work"
        guard !stale, let index = sessions.firstIndex(where: { $0.id == id && $0.turn == .working }) else { return [] }
        let sample = Self.samples[workStep % Self.samples.count]
        let pass = workStep / Self.samples.count + 1
        workStep += 1
        let now = clock.now.linkMilliseconds
        let text = "第 \(pass) 轮，\(sample.name)通过。输入「\(sample.query)」时，第一条结果是「\(sample.hit)」。"
        let row = FeedItem(id: "work-\(workStep)", kind: .assistant, at: now, text: text)
        feeds[id, default: []].append(row)
        let lines = workLines
        sessions[index].activity = lines.first
        sessions[index].lastAt = now
        sessions[index].lastItem = row.id
        sessions[index].preview = text
        return [HostMessage(type: "feed.delta", id: id, gen: "demo", cursor: String(feeds[id]?.count ?? 0),
                            items: [row], turn: .working),
                HostMessage(type: "live", id: id, lines: lines),
                inbox]
    }

    private func snapshot(_ id: String, socket: DemoSocket) -> [HostMessage] {
        socket.feed = id
        if id == "term_slow", !delayedFirstOpen {
            delayedFirstOpen = true
            socket.delayFirstFeed { [weak self] channel in
                self?.snapshot(id, socket: channel) ?? []
            }
            return []
        }
        guard let rows = feeds[id] else { return [HostMessage(type: "feed.none", id: id, reason: .unsupported)] }
        let working = mainIsWorking(id)
        var batch = [HostMessage(type: "feed.snapshot", id: id, gen: "demo", cursor: String(rows.count),
                                 items: Array(rows.suffix(60)), hasMore: rows.count > 60, turn: working ? .working : .idle)]
        if working {
            let activity = sessions.first { $0.id == id }?.activity ?? "正在处理消息"
            batch.append(HostMessage(type: "live", id: id, lines: id == "term_work" ? workLines : [activity]))
        }
        if id == DemoCrew.id { batch.append(team.message) }
        return batch
    }

    fileprivate func handle(_ message: PhoneMessage, socket: DemoSocket) -> [HostMessage] {
        let id = message.id ?? ""
        switch message.type {
        case "hello":
            var batch = [HostMessage(type: "welcome", features: ["commands", "files"]), inbox]
            if let open = message.open { batch += snapshot(open.id, socket: socket) }
            batch[0].features = (batch[0].features ?? []) + ["history", "engine", "look", "usage.refresh", "feed.find", "feed.detail.pages"]
            return batch
        case "history.list": return [pastChats(message)]
        case "usage.refresh":
            usageAt = clock.now.linkMilliseconds
            return [HostMessage(type: "usage", usage: inbox.usage, nonce: message.nonce)]
        case "engine.list":
            let card = sessions.first { $0.id == message.id }
            return [HostMessage(type: "engine", models: (message.kind ?? card?.agent).flatMap { Self.models[$0] } ?? [], current: card?.engine,
                                shared: card?.agent == .agy, nonce: message.nonce)]
        case "engine.set": return changeEngine(message)
        case "look.get": return [HostMessage(type: "look", look: look, nonce: message.nonce)]
        case "look.set": return [changeLook(message)]
        case "ping": return [HostMessage(type: "pong", t: message.t)]
        // The bytes stay on the phone, see `FileDesk.pretend`.
        case "file.put": return [HostMessage(type: "file.ready", nonce: message.nonce, token: "f_" + (message.nonce ?? ""))]
        case "feed.peek":
            let limit = min(40, max(1, message.limit ?? 30))
            return (message.ids ?? []).prefix(8).compactMap { target in
                guard target != socket.feed, let rows = feeds[target] else { return nil }
                let working = mainIsWorking(target)
                return HostMessage(type: "feed.peek", id: target, gen: "demo", cursor: String(rows.count),
                                   items: Array(rows.suffix(limit)), hasMore: rows.count > limit,
                                   turn: working ? .working : .idle, nonce: message.nonce)
            }
        case "feed.open": return snapshot(id, socket: socket)
        case "feed.close": socket.feed = nil
        case "feed.before":
            let rows = feeds[id] ?? []
            let end = rows.firstIndex { $0.id == message.before } ?? 0
            return [HostMessage(type: "feed.page", id: id, gen: "demo", items: Array(rows[..<end].suffix(60)),
                                hasMore: end > 60, nonce: message.nonce)]
        case "feed.find", "feed.around": return DemoReading.answer(message, in: feeds[id] ?? [])
        case "feed.detail" where message.page == true && message.item == "test": return [DemoReading.page(message)]
        case "feed.detail":
            let diff = message.item == "edit"
            return [HostMessage(type: "feed.detail", id: id, gen: "demo", nonce: message.nonce, item: message.item,
                                body: diff ? Self.diff : "12 tests passed", diff: diff, truncated: false)]
        case "feed.picture":
            if message.path != nil {
                var answer = HostMessage(type: "feed.picture", id: id, nonce: message.nonce)
                answer.fileReason = "missing"
                return [answer]
            }
            guard let number = message.n, DemoPicture.sizes.indices.contains(number) else { return [HostMessage(type: "error", nonce: message.nonce, code: "gone")] }
            return [HostMessage(type: "feed.picture", id: id, nonce: message.nonce, jpeg: DemoPicture.jpeg(number, message.size ?? .small))]
        case "crew.detail":
            guard let worker = message.worker, socket.feed == id else { return [] }
            if id == "term_work", worker == "reviewer" {
                let report = WorkerDetail.Report(summary: "搜索测试已经补齐。", files: ["Tests/SearchTests.swift"],
                                                 checks: 12, failedChecks: 0)
                return [HostMessage(type: "crew.detail", id: id, nonce: message.nonce, worker: worker,
                                    log: [.init(at: team.run.startedAt, kind: .report, text: report.summary)], report: report)]
            }
            guard id == DemoCrew.id, let detail = team.detail(worker) else {
                return [HostMessage(type: "error", nonce: message.nonce, code: "gone")]
            }
            return [HostMessage(type: "crew.detail", id: id, nonce: message.nonce, worker: worker,
                                log: detail.log, report: detail.report)]
        case "outcome":
            return (message.nonces ?? []).map {
                ledger[$0] ?? HostMessage(type: "result", nonce: $0, status: "rejected", code: "gone", message: "操作未送达")
            }
        case "commands.list":
            var reply = HostMessage(type: "commands", id: id, nonce: message.nonce)
            reply.commandsRev = "demo"
            reply.commands = DemoPages.commands
            return [reply]
        case "send", "launch", "stop", "rename", "answer", "close": return pageAction(message) ?? action(message, socket: socket)
        case "term.open", "term.size", "term.key", "term.text", "term.history", "term.scroll", "term.close":
            return socket.terminal(message, shell: sessions.first { $0.id == id }?.agent == .shell).map {
                var event = $0
                event.view = message.view
                return event
            }
        default: break
        }
        return []
    }

    private func action(_ request: PhoneMessage, socket: DemoSocket) -> [HostMessage] {
        guard let nonce = request.nonce else { return [] }
        if let result = ledger[nonce] { return [result] }
        if let ref = request.resume { return resume(ref, nonce) }
        let now = clock.now.linkMilliseconds
        var result = HostMessage(type: "result", id: request.id, nonce: nonce, status: "delivered")
        var updates: [HostMessage] = []
        if request.type == "launch", let kind = request.kind {
            let id = "term_" + nonce
            result.id = id
            let shell = kind == .shell
            sessions.insert(SessionCard(id: id, agent: kind, title: "新会话", folder: "Atlas",
                                        state: shell ? .shell : .idle, stateAt: now, feed: shell ? .none : .ready,
                                        key: "demo-" + id, turn: shell ? nil : .idle), at: 0)
            if let text = request.text, !shell {
                let first = FeedItem(id: "user-" + nonce, kind: .user, at: now, text: text, nonce: nonce)
                feeds[id] = [first]
                sessions[0].state = .working
                sessions[0].turn = .working
                sessions[0].activity = "正在处理消息"
                sessions[0].lastItem = first.id
                sessions[0].lastAt = now
            } else if !shell { feeds[id] = [] }
            if request.access == .ask, !shell {
                // The one question that every assistant has at its start.
                sessions[0].state = .needsYou
                sessions[0].turn = .idle
                sessions[0].activity = nil
                sessions[0].prompt = Prompt(id: "trust-" + nonce, fp: nonce, kind: .approval, title: "信任这个文件夹吗？",
                                            detail: "/Users/anna/work/clients/northern-harbor/2026-relaunch/apps/web-frontend",
                                            warning: "这里的文件可以直接运行代码。", options: [
                                                .init(id: "1", label: "信任并继续", role: .accept), .init(id: "2", label: "退出", role: .reject)
                                            ], freeText: false, assurance: .checked)
            }
        } else if let id = request.id, let index = sessions.firstIndex(where: { $0.id == id }) {
            var card = sessions[index]
            switch request.type {
            case "rename": card.title = request.title ?? card.title
            case "answer":
                let forceRejection = card.prompt?.kind == .text && !rejectedOnce
                if forceRejection || card.prompt?.id != request.prompt || card.prompt?.fp != request.fp {
                    if forceRejection {
                        rejectedOnce = true
                        card.prompt?.id = "p4-revised"
                        card.prompt?.fp = "revision"
                        card.prompt?.detail = "请按最新提示重新回答"
                    }
                    result.status = "rejected"
                    result.code = "prompt_changed"
                    result.message = "问题已更新，请重新核对后回答"
                } else if var prompt = card.prompt, prompt.multi == true, let option = request.option,
                          let slot = prompt.options.firstIndex(where: { $0.id == option }),
                          let checked = prompt.options[slot].checked {
                    let text = prompt.options[slot].text
                    prompt.options[slot].checked = !checked
                    prompt.options[slot].label = (checked ? "[ ] " : "[✔] ") + text
                    prompt.id = "multi-" + nonce
                    prompt.fp = nonce
                    card.prompt = prompt
                } else {
                    if let prompt = card.prompt, let ids = request.options {
                        let selected = prompt.options.filter { ids.contains($0.id) }.map(\.text)
                        let question = FeedItem.Question(title: prompt.title, options: prompt.options.map(\.text),
                                                         multi: true, answer: selected.joined(separator: "、"))
                        let row = FeedItem(id: "answer-" + nonce, kind: .question, at: now, questions: [question])
                        feeds[id, default: []].append(row)
                        card.lastItem = row.id
                        card.lastAt = now
                    }
                    card.prompt = nil
                    card.state = .working
                    card.turn = .working
                    card.stateAt = now
                    card.activity = "正在处理你的回答"
                }
            case "stop":
                if mainIsWorking(id), request.turnAt == card.stateAt {
                    card.turn = .idle
                    card.state = id == DemoCrew.id ? .working : .stopped
                    card.stateAt = now
                    card.activity = id == DemoCrew.id ? team.activity : nil
                } else {
                    result.status = "rejected"
                    result.message = "当前没有正在运行的任务"
                }
            case "close":
                if request.agent != card.agent || request.key != card.key {
                    result.status = "rejected"
                    result.code = "changed"
                    result.message = "会话已改变，没有关闭"
                } else if card.isBusy, request.working != true {
                    result.status = "rejected"
                    result.code = "busy"
                    result.message = "它刚刚又开始工作了，没有关闭"
                } else {
                    sessions.remove(at: index)
                    feeds[id] = nil
                    if socket.feed == id { socket.feed = nil }
                    ledger[nonce] = result
                    return [result, inbox]
                }
            case "send":
                if request.agent != card.agent || request.key != card.key {
                    result.status = "rejected"
                    result.code = "changed"
                    result.message = "会话已改变，请核对后再发送"
                } else if card.prompt != nil {
                    result.status = "rejected"
                    result.message = "请先回答当前问题"
                } else if request.mode == .submit, card.agent != .shell {
                    card.turn = .working
                    let row = FeedItem(id: "user-" + nonce, kind: .user, at: now, text: request.text, nonce: nonce)
                    card.lastItem = row.id
                    card.lastAt = now
                    card.state = .working
                    card.stateAt = now
                    card.activity = "正在处理消息"
                    feeds[id, default: []].append(row)
                    if socket.feed == id {
                        updates.append(HostMessage(type: "feed.delta", id: id, gen: "demo",
                                                   cursor: String(feeds[id]?.count ?? 0), items: [row], turn: .working))
                        updates.append(HostMessage(type: "live", id: id, lines: ["正在检查改动"]))
                    }
                }
            default: break
            }
            sessions[index] = card
            if socket.feed == id, ["answer", "stop"].contains(request.type) {
                updates += snapshot(id, socket: socket)
            }
        } else {
            result.status = "rejected"
            result.message = "会话已结束"
        }
        ledger[nonce] = result
        return [result, inbox] + updates
    }
}

// MARK: - Commands, lists and pages

extension DemoHost {
    /// Nil: an ordinary message or answer.
    private func pageAction(_ request: PhoneMessage) -> [HostMessage]? {
        guard let nonce = request.nonce, ledger[nonce] == nil,
              let index = sessions.firstIndex(where: { $0.id == request.id }), sessions[index].agent != .shell else { return nil }
        var card = sessions[index]
        if request.type == "answer", let list = card.list, list.id == request.prompt, let way = request.option, list.flip?.contains(way) == true {
            card.prompt = DemoPages.skills(way == "next" ? 1 : -1, from: list, id: "page-" + nonce)
            sessions[index] = card
            let result = HostMessage(type: "result", id: request.id, nonce: nonce, status: "delivered")
            ledger[nonce] = result
            return [result, inbox]
        }
        if request.type == "answer" {
            guard card.isPage, card.list?.id == request.prompt else { return nil }
        } else {
            guard request.type == "send", card.isPage || card.prompt == nil else { return nil }
        }
        (card.menu, card.prompt, card.screen, card.page) = (nil, nil, nil, nil)
        let isPage = request.type == "send" && DemoPages.open(request.text, "page-" + nonce, on: &card)
        sessions[index] = card
        guard isPage || request.type == "answer" else { return nil }
        let result = HostMessage(type: "result", id: request.id, nonce: nonce, status: "delivered")
        ledger[nonce] = result
        return [result, inbox]
    }
}

private enum DemoPages {
    static let commands = [
        Command(name: "/resume", about: "选一个以前的会话接着聊", asks: true),
        Command(name: "/model", about: "换一个模型", asks: true),
        Command(name: "/compact", hint: "[要点]", about: "把前面的对话压缩成摘要"),
        Command(name: "/permissions", about: "查看和调整助手能做的事", asks: true),
        Command(name: "/skills", about: "看看有哪些技能", asks: true),
        Command(name: "/status", about: "查看版本、账号和连接状态", asks: true),
        Command(name: "/clear", about: "清空当前对话，重新开始", careful: true),
        Command(name: "/release-notes", hint: "<版本>", about: "按团队的格式写发布说明"),
        Command(name: "/code-review", hint: "[范围]", about: "检查代码，找出值得修正的问题"),
        Command(name: "/context", about: "看看哪些内容占用了上下文"),
        Command(name: "/exit", about: "结束这次会话", careful: true),
        Command(name: "/export", hint: "[文件名]", about: "把对话保存到文件"),
        Command(name: "/rename", hint: "[新名字]", about: "给这段会话换个名字")
    ]

    /// A list that is longer than its page.
    static func skills(_ step: Int = 0, from old: Prompt? = nil, id: String) -> Prompt {
        let names = ["发布说明", "离线测试", "图标", "翻译", "整理导入", "性能", "截图", "数据表", "依赖", "文案", "迁移", "日志", "接口文档"], all = 37
        let first = max(0, (old?.range?.split(separator: "-").first.flatMap { Int($0) } ?? 1) - 1 + step * 10), last = min(all, first + 10)
        return Prompt(id: id, fp: id, kind: .menu, title: "Skills", options: (first..<last).map {
            .init(id: "\($0 - first + 1)", label: "\(names[$0 % names.count]) \($0 + 1)", role: .neutral, note: "项目里的技能", current: false)
        }, freeText: false, assurance: .checked, keys: [], more: true, flip: [first > 0 ? "prev" : nil, last < all ? "next" : nil].compactMap { $0 },
                      range: "\(first + 1)-\(last) / \(all)")
    }

    static func open(_ text: String?, _ id: String, on card: inout SessionCard) -> Bool {
        switch text {
        case "/skills": card.prompt = skills(id: id)
        case "/model":
            card.prompt = Prompt(id: id, fp: id, kind: .menu, title: "Select model", note: "Switch between models. Applies to this session.", options: [
                .init(id: "1", label: "Default (recommended)", role: .neutral, note: "Opus, most capable for complex work", current: true),
                .init(id: "2", label: "Sonnet", role: .neutral, note: "Best for everyday tasks", current: false),
                .init(id: "3", label: "Haiku", role: .neutral, note: "Fastest for quick answers", current: false)
            ], freeText: false, assurance: .checked, keys: ["←/→"], more: false)
        case "/resume":
            card.prompt = Prompt(id: id, fp: id, kind: .menu, title: "Resume session", options: (1...12).map {
                .init(id: "\($0)", label: "搜索缓存的第 \($0) 次检查", role: .neutral, note: "\($0) 天前", current: false)
            }, freeText: false, assurance: .checked, keys: [], more: true)
        case "/status":
            card.screen = ["Settings  Status   Config   Usage", "Version: 2.1", "Session name: 核对发布说明", "cwd: ~/work/Afterglow", "Model: Default (Opus)",
                           "MCP servers: 2 connected", "Memory: project (CLAUDE.md)", "Esc to cancel"]
            card.page = id
        default: return false
        }
        card.menu = true
        return true
    }
}

@MainActor private final class DemoSocket: LiveSocket {
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    var feed: String? { didSet { delayedFeed = nil; activityTimer = nil } }
    private var delayedFeed: LinkTimer?
    private var activityTimer: LinkTimer?
    private let host: DemoHost
    private let clock: LinkClock
    private let delay: TimeInterval
    private let recovery: TimeInterval
    private var timers: [UUID: LinkTimer] = [:]
    private var viewport = Viewport(cols: 48, rows: 30)
    private var transcript = ""

    init(host: DemoHost, clock: LinkClock, delay: TimeInterval, recovery: TimeInterval) {
        self.host = host
        self.clock = clock
        self.delay = delay
        self.recovery = recovery
    }

    func start() {
        if recovery == 0 { opened?() }
        else { later(recovery) { $0.opened?() } }
    }

    private func later(_ delay: TimeInterval, _ block: @escaping (DemoSocket) -> Void) {
        let id = UUID()
        timers[id] = clock.after(delay) { [weak self] in
            guard let self else { return }
            self.timers[id] = nil
            block(self)
        }
    }

    func write(_ command: PhoneMessage) {
        deliver(host.handle(command, socket: self))
    }

    func deliver(_ batch: [HostMessage]) {
        later(delay) { socket in
            for event in batch {
                socket.received?(event)
                let working = event.id == "term_work" && event.turn == .working
                    && (event.type == "feed.snapshot" || event.type == "feed.delta")
                if event.id == socket.feed, event.type == "crew" || working {
                    socket.scheduleActivity()
                }
            }
        }
    }

    private func scheduleActivity() {
        guard let id = feed else { return }
        activityTimer = clock.after(id == DemoCrew.id ? 1.5 : 3) { [weak self] in
            guard let self, self.feed == id else { return }
            let events = id == DemoCrew.id ? [self.host.advanceCrew()] : self.host.advanceWork()
            for event in events { self.received?(event) }
            if self.feed == id { self.scheduleActivity() }
        }
    }

    // Hold only the first live snapshot. Peeks, input and heartbeats stay fast.
    func delayFirstFeed(_ response: @escaping (DemoSocket) -> [HostMessage]) {
        delayedFeed = clock.after(delay + 1.5) { [weak self] in
            guard let self else { return }
            for event in response(self) { self.received?(event) }
        }
    }

    func end() {
        feed = nil
        timers.removeAll()
        opened = nil
        closed = nil
        received = nil
    }

    func terminal(_ command: PhoneMessage, shell: Bool) -> [HostMessage] {
        let id = command.id
        if let cols = command.cols, let rows = command.rows { viewport = Viewport(cols: cols, rows: rows) }
        var output: [HostMessage] = []
        switch command.type {
        case "term.open": output.append(HostMessage(type: "term.ready", id: id))
        case "term.close": return [HostMessage(type: "term.closed", id: id, code: "closed")]
        case "term.history":
            let history = (1...160).map { "\($0)  ·  Herdr Link 演示输出" }
            let length = command.lines ?? 160
            return [HostMessage(type: "term.history", id: id, hasMore: length < history.count,
                                lines: Array(history.suffix(length)))]
        case "term.text", "term.key":
            if let text = command.text { transcript += text }
            if command.key == "enter" { transcript += "\r\n❯ " }
            if command.key == "backspace", !transcript.isEmpty { transcript.removeLast() }
            output.append(HostMessage(type: "term.echo", id: id, n: command.n, echo: shell))
        default: break
        }
        let content = "\u{1b}[2J\u{1b}[H本地演示 · 不会执行命令\r\n\r\n❯ " + transcript.suffix(4000)
        output.append(HostMessage(type: "term.frame", id: id, cols: viewport.cols, rows: viewport.rows,
                                  full: true, bytes: Data(content.utf8)))
        return output
    }
}

private struct DemoCrew {
    static let id = "term_crew"
    let run: CrewRun
    private var workers: [Worker]
    private var step = 0
    private let progress = ["检查首次索引的耗时", "对比冷启动和热启动", "回放弱网下的搜索记录", "复核索引命中率"]

    init(now: Int64) {
        let start = now - 420_000
        run = CrewRun(goal: "断网时也能搜索最近的项目", startedAt: start, criteria: 6, mode: .ultra)
        workers = [
            Worker(id: "index", name: "Goudsmit", backend: .codex, task: "测量索引性能",
                   model: "gpt-6.3-astra", effort: "xhigh", speed: .normal, state: .running,
                   startedAt: start, roundAt: start, round: 1, activity: progress[0], activityAt: now - 1_000,
                   tools: 19, tokens: 18_420),
            Worker(id: "layout", name: "Noether", backend: .gemini, task: "检查窄屏搜索布局",
                   model: "Gemini", state: .running, startedAt: start + 5_000, roundAt: start + 5_000,
                   round: 1, activity: "检查大字号下的结果列表", activityAt: now - 4_000, tools: 11),
            Worker(id: "cache", name: "Curie", backend: .codex, task: "修复缓存失效时的空白页",
                   model: "gpt-6.2-sol", effort: "high", speed: .normal, state: .running,
                   startedAt: start + 10_000, roundAt: now - 63_000, round: 2, activity: "补充连续切换项目的测试",
                   activityAt: now - 8_000, summary: "第一轮处理了启动时的空缓存。", verdict: .rework, tools: 13),
            Worker(id: "audit", name: "兼容性检查", backend: .claude, task: "复核旧版本数据迁移",
                   state: .running, startedAt: start + 35_000, roundAt: start + 35_000,
                   round: 1, activity: "核对旧版索引字段", activityAt: now - 11_000, tools: 8),
            Worker(id: "scope", name: "Hopper", backend: .gemini, task: "整理离线搜索范围",
                   state: .waiting, startedAt: start + 40_000, roundAt: start + 40_000, round: 1,
                   activity: "等待主会话回复", activityAt: now - 40_000, question: "归档项目也要进入离线索引吗？"),
            Worker(id: "copy", name: "文案校对", backend: .claude, task: "核对离线状态提示",
                   state: .done, startedAt: start + 15_000, roundAt: start + 15_000, endedAt: now - 15_000,
                   round: 1, summary: "已统一离线提示和重试按钮的文案。", verdict: .accepted, tools: 4),
            Worker(id: "fixtures", name: "Fermi", backend: .codex, task: "生成搜索测试数据",
                   state: .done, startedAt: start + 20_000, roundAt: start + 20_000, endedAt: now - 78_000,
                   round: 1, summary: "新增 12 组中英文混合的测试样例。", verdict: .accepted, tools: 9),
            Worker(id: "device", name: "真机回归", backend: .claude, task: "检查真机断网恢复",
                   state: .failed, startedAt: start + 25_000, roundAt: start + 25_000, endedAt: now - 110_000,
                   round: 1, summary: "未连接测试设备，无法完成真机检查。", tools: 3)
        ]
    }

    var counts: CrewCounts {
        CrewCounts(running: workers.filter { $0.state == .running }.count,
                   waiting: workers.filter { $0.state == .waiting }.count,
                   done: workers.filter { $0.state == .done }.count,
                   failed: workers.filter { $0.state == .failed }.count)
    }

    var activity: String { "\(counts.running) 个 worker 在跑，\(counts.waiting) 个等回复" }
    var message: HostMessage { HostMessage(type: "crew", id: Self.id, run: run, workers: workers) }

    var timeline: [FeedItem] {
        var rows = [FeedItem(id: "goal", kind: .user, at: run.startedAt, text: run.goal),
                    FeedItem(id: "split", kind: .assistant, at: run.startedAt,
                             text: "我把索引、缓存和兼容性检查分开处理，再汇总各项结果。")]
        for worker in workers {
            rows.append(FeedItem(id: "start-" + worker.id, kind: .worker, at: worker.startedAt,
                                 label: worker.name, sub: worker.task,
                                 worker: .init(id: worker.id, name: worker.name, event: .started)))
            if worker.round > 1 {
                rows.append(FeedItem(id: "follow-" + worker.id, kind: .worker, at: worker.roundAt,
                                     label: worker.name, sub: "请再检查切换项目时的缓存失效。",
                                     worker: .init(id: worker.id, name: worker.name, event: .message)))
            }
            if let end = worker.endedAt {
                rows.append(FeedItem(id: "finish-" + worker.id, kind: .worker, at: end,
                                     state: worker.state == .failed ? .failed : .ok,
                                     text: worker.summary, label: worker.name, sub: worker.task,
                                     worker: .init(id: worker.id, name: worker.name, event: .finished)))
            }
        }
        return rows.sorted { ($0.at ?? 0) < ($1.at ?? 0) }
    }

    mutating func advance(now: Int64) {
        step = (step + 1) % progress.count
        workers[0].activity = progress[step]
        workers[0].activityAt = now
        workers[0].tools = (workers[0].tools ?? 0) + 1
    }

    func detail(_ id: String) -> WorkerDetail? {
        guard let worker = workers.first(where: { $0.id == id }) else { return nil }
        var log = [WorkerDetail.Entry(at: worker.startedAt, kind: .message, text: worker.task)]
        if worker.round > 1 {
            log.append(.init(at: worker.roundAt - 1_000, kind: .report, text: worker.summary ?? "已完成第一轮检查"))
            log.append(.init(at: worker.roundAt, kind: .message, text: "请再检查切换项目时的缓存失效。"))
        }
        if let question = worker.question {
            log.append(.init(at: worker.activityAt ?? worker.roundAt, kind: .question, text: question))
        } else if let activity = worker.activity {
            log.append(.init(at: worker.activityAt ?? worker.roundAt, kind: .tool, text: activity))
        }
        var report: WorkerDetail.Report?
        if let end = worker.endedAt, let summary = worker.summary {
            let failed = worker.state == .failed
            let files = id == "copy" ? ["Sources/Offline.swift"] : ["Tests/SearchFixtures.swift"]
            report = .init(summary: summary, files: failed ? [] : files, checks: failed ? 1 : 12, failedChecks: failed ? 1 : 0)
            log.append(.init(at: end, kind: .report, text: summary))
        }
        return WorkerDetail(log: log, report: report)
    }
}

private extension DemoHost {
    static let command = #"""
    set -euo pipefail
    export LANG=en_US.UTF-8
    fixtures="Tests/Fixtures/Search/Offline"
    report=".build/reports/search"
    mkdir -p "$report"
    swift build -c release
    swift test --filter SearchIndexTests
    for locale in zh-Hans en-US; do
      .build/release/atlas-bench \
        --fixtures "$fixtures/$locale" \
        --iterations 50 \
        --output "$report/$locale.json"
    done
    python3 Scripts/compare_latency.py "$report"
    """#

    static let samples = [
        (key: "notes", name: "笔记", query: "杭州", hit: "杭州周末散步路线"),
        (key: "places", name: "地点", query: "west lake", hit: "West Lake · 西湖"),
        (key: "files", name: "文件", query: "map", hit: "Hangzhou-Map.pdf"),
        (key: "routes", name: "路线", query: "断桥", hit: "断桥到孤山"),
        (key: "photos", name: "照片", query: "日落", hit: "北山街的日落"),
        (key: "labels", name: "标签", query: "cafe", hit: "Café · 咖啡馆")
    ]

    static let longDiff: String = {
        var lines = ["--- a/Sources/Atlas/Search/CachePolicy.swift", "+++ b/Sources/Atlas/Search/CachePolicy.swift",
                     "@@ -12,19 +12,19 @@ enum CachePolicy {"]
        for (index, sample) in samples.enumerated() {
            for (suffix, old, new) in [("Capacity", 200, 400), ("MaxAge", 60, 120), ("BatchSize", 10, 20)] {
                let field = "    static let \(sample.key)\(suffix) = "
                lines += ["-" + field + String(old * (index + 1)), "+" + field + String(new * (index + 1))]
            }
        }
        return (lines + [" }"]).joined(separator: "\n")
    }()

    static let plan = """
    # 离线搜索迁移计划

    断网时，用户仍能找到最近看过的笔记、地点和附件。

    ## 1. 先记录现在的表现
    - 固定一份中英文混合的样本
      - 脱敏后保留标题和标签
      - 单独记录重音字符和空格
    - 记录冷启动后第一次搜到结果的时间
    - 统计连续输入时取消的请求

    ## 2. 建立本地索引
    1. 为每个项目分配独立目录
    2. 在临时文件中写入 `v2` 索引
    3. 核对条目数和版本号
    4. 写完后再切换读取路径

    > 如果空间不足，就继续使用现有的索引。

    ## 3. 处理输入变化
    - [ ] 拼音选词完成后才发起查询
    - [ ] 保留用户输入的原文
    - [ ] 英文匹配忽略大小写
    - [ ] 高亮范围按原文的字符计算

    ## 4. 对照结果
    | 搜索词 | 应该排在第一位 |
    | --- | --- |
    | 杭州 | 杭州周末散步路线 |
    | cafe | Café · 咖啡馆 |
    | map | Hangzhou-Map.pdf |

    ## 5. 恢复网络
    1. 先显示本地结果
    2. 后台拉取上次同步以来的变化
       - 按文件标识合并
       - 过滤已经删除的条目
    3. 只在排序发生变化时刷新列表

    ## 6. 运行回归测试
    ```shell
    swift test --filter SearchIndexTests
    swift test --filter OfflineRecoveryTests
    ```

    还需要在窄屏和双栏各检查一次键盘遮挡。

    ## 7. 发布条件
    - [ ] 冷启动后 **300 ms** 内看到结果
    - [ ] 离线打开同一项目无需重新建索引
    - [ ] 切换账号后不显示上一个账号的内容
    - [ ] 中断写入后可以从旧版本恢复

    ## 8. 回退
    若首次查询耗时比基线高出 20%，暂停切换。
    - 关掉 `offlineIndexV2`
    - 恢复原有的读取路径
    - 保留诊断用的计时记录

    最后汇总测试结果和未解决的问题，再决定是否发布。
    """

    // Five passes over the same six searches. Each 60-item page includes
    // prose, code, edits and measurements, including at the live end.
    static func history(endingAt end: Int64) -> [FeedItem] {
        let passes = [
            ("ColdStart", "冷启动", "先清空内存里的查询结果，保留磁盘索引。"),
            ("Offline", "飞行模式", "先切断网络，确认没有发出远程请求。"),
            ("FastTyping", "连续输入", "把最后两个字符分开输入，检查上一次查询有没有覆盖新结果。"),
            ("Resume", "回到前台", "在搜索中途锁屏，再恢复上次的页面。"),
            ("Reconnect", "网络恢复", "先读取本地快照，等增量同步结束后再比对排序。")
        ]
        var rows: [FeedItem] = []
        for (suite, scene, setup) in passes {
            for (index, sample) in samples.enumerated() {
                let turn = suite + "-" + sample.key
                let file = "\(suite)Tests.swift"
                let path = "Packages/AtlasSearch/Tests/Integration/OfflineSearch/Scenarios/\(suite)/\(sample.key)/\(file)"
                let test = "\(suite)Tests/test_\(sample.key)"
                let run = "swift test --filter \(test)"
                let ms = 36 + (rows.count / 10 * 17) % 73
                let snippets = [
                    "```swift\nlet hits = try await index.search(\"\(sample.query)\")\nXCTAssertEqual(hits.first?.title, \"\(sample.hit)\")\n```",
                    "```python\nrows = replay(\"\(suite)\", query=\"\(sample.query)\")\nassert rows[0][\"title\"] == \"\(sample.hit)\"\n```",
                    "```shell\n\(run) --parallel\n```",
                    "```json\n{\n  \"query\": \"\(sample.query)\",\n  \"first\": \"\(sample.hit)\",\n  \"scenario\": \"\(suite)\"\n}\n```"
                ]
                func append(_ kind: FeedItem.Kind, _ text: String? = nil, label: String? = nil, sub: String? = nil,
                            tool: FeedItem.Tool? = nil, files: [FeedItem.File]? = nil) {
                    let at = end - Int64(299 - rows.count) * 12_000
                    rows.append(FeedItem(id: "history-\(rows.count)", kind: kind, at: at, turn: turn,
                                         state: label == nil ? nil : .ok, text: text, label: label,
                                         sub: sub, tool: tool, files: files))
                }
                append(.user, "\(scene)下搜「\(sample.query)」，能找到\(sample.name)吗？顺便记一下耗时。")
                append(.assistant, "\(setup) 我会用 `\(test)` 复现。")
                append(.tool, label: "读取 \(file)", sub: path, tool: .read)
                append(.assistant, "这组样例的首条结果应该是 **\(sample.hit)**。\n\n\(snippets[index % snippets.count])")
                append(.edit, label: file, files: [.init(path: path, add: index + 5, del: 1, op: .update)])
                append(.tool, label: "运行\(scene)测试", sub: run, tool: .run)
                append(.assistant, """
                ### \(sample.name) · \(scene)

                | Query | 首条结果 | P95 |
                | --- | --- | ---: |
                | `\(sample.query)` | \(sample.hit) | \(ms) ms |

                50 次回放全部通过。测试在 `\(path)`。
                """)
                append(.user, "再跟上个版本比一下\(sample.name)这一组，排除首次加载的影响。")
                append(.tool, label: "比较两次回放", sub: "python3 Scripts/compare_latency.py --case \(turn)", tool: .run)
                append(.assistant, """
                - \(scene)下，`\(sample.key)` 的 P95 从 \(ms + 24) ms 降到 \(ms) ms。
                  - 两个版本各预热一次，再跑 50 次。
                  - 结果顺序保持一致，首条仍然是「\(sample.hit)」。
                - [x] 已把数据写入 `Reports/\(turn).json`。
                """)
            }
        }
        return rows
    }
}

// MARK: - Old conversations of the demo

private extension DemoHost {
    static func past(_ now: Int64) -> [PastChat] {
        let minute: Int64 = 60_000, day = 1440 * minute
        let list: [(AgentKind, String, String, String, Int64)] = [
            (.claude, "核对发布说明", "Afterglow", "发布说明已更新，检查全部通过。", 5 * minute),
            (.codex, "给导入加一个进度条", "Atlas", "进度条已经接好，取消时会停在当前文件。", 48 * minute),
            (.claude, "旧日志太占地方", "Atlas", "现在只留最近七天，更早的每晚清掉。", 3 * 60 * minute),
            (.agy, "把首页的插图换成新版", "website", "三张图都换好了，窄屏上也看过。", 5 * 60 * minute),
            (.codex, "为什么测试在周一会失败", "Atlas", "是时区的问题，改成按当地日期比较。", day + 90 * minute),
            (.claude, "写一份备份的说明", "notes", "写好了，恢复的步骤放在最前面。", 2 * day),
            (.claude, "搜索结果的排序", "Afterglow", "标题命中的排在前面，其余按时间。", 3 * day),
            (.agy, "旧网站的跳转", "website-2024", "所有旧地址都有了去处。", 6 * day),
            (.codex, "整理一下依赖", "Atlas", "去掉了四个没有用到的包。", 9 * day),
            (.claude, "离线时的提示语", "Afterglow", "提示都改成了一句话，说清楚接下来会怎样。", 15 * day),
            (.agy, "夏季活动页的初稿", "campaign", "初稿在分支上，等你看过再合并。", 40 * day),
            (.codex, "把图标改成矢量", "Afterglow", "全部换完，体积小了一半。", 71 * day)
        ]
        return list.enumerated().map { index, chat in
            PastChat(ref: "h_\(index)", agent: chat.0, title: chat.1, at: now - chat.4, folder: chat.2, path: "~/work/\(chat.2)", last: chat.3,
                     open: index == 0 ? "term_done" : nil, gone: chat.2 == "website-2024" ? true : nil)
        }
    }

    func pastChats(_ message: PhoneMessage) -> HostMessage {
        let query = message.query ?? ""
        let chats = past.map { chat in
            var chat = chat
            if !sessions.contains(where: { $0.id == chat.open }) { chat.open = nil }
            return chat
        }
        // What cannot go on is only shown to somebody who looks for it.
        return HostMessage(type: "history", chats: chats.filter { $0.matches(query, message.agent) && (!query.isEmpty || $0.gone != true) }, nonce: message.nonce)
    }

    func resume(_ ref: String, _ nonce: String) -> [HostMessage] {
        var result = HostMessage(type: "result", nonce: nonce, status: "delivered")
        guard let index = past.firstIndex(where: { $0.ref == ref }), past[index].gone != true else {
            (result.status, result.code) = ("rejected", "folder_gone")
            ledger[nonce] = result
            return [result]
        }
        let chat = past[index], now = clock.now.linkMilliseconds
        if let open = chat.open, sessions.contains(where: { $0.id == open }) {
            (result.id, result.code) = (open, "open")
        } else {
            let id = "term_" + nonce
            result.id = id
            past[index].open = id
            feeds[id] = [FeedItem(id: "u-" + id, kind: .user, at: chat.at - 60_000, text: chat.title),
                         FeedItem(id: "a-" + id, kind: .assistant, at: chat.at, text: chat.last)]
            sessions.insert(SessionCard(id: id, agent: chat.agent, title: chat.title, folder: chat.folder, state: .idle, stateAt: now,
                                        lastItem: "a-" + id, lastAt: chat.at, feed: .ready, key: "demo-" + id, turn: .idle), at: 0)
        }
        ledger[nonce] = result
        return [inbox, result]
    }
}

// MARK: - Models and settings of the demo

private extension DemoHost {
    static let models: [AgentKind: [EngineModel]] = {
        let levels = ["low", "medium", "high", "xhigh", "max"]
        func model(_ id: String, _ label: String, _ note: String, _ count: Int, _ effort: String?) -> EngineModel {
            EngineModel(model: id, label: label, note: note, efforts: Array(levels.prefix(count)), effort: effort)
        }
        return [
            .claude: [model("opus", "Opus 5.6", "想得最深", 5, "xhigh"), model("sonnet", "Sonnet 5.6", "日常够用，更快", 3, "medium"), model("haiku", "Haiku 5.5", "最快", 3, "medium")],
            .codex: [model("gpt-6.3-astra", "GPT-6.3 Astra", "", 5, "high"), model("gpt-6.2-sol", "GPT-6.2 Sol", "", 5, "medium")],
            .agy: [model("gemini-4-neon", "Gemini Neon", "", 3, "high"), model("gemini-4-carbon", "Gemini Carbon", "", 3, "high")]
        ]
    }()

    static let look: MacLook = {
        func item(_ key: String, _ label: String, _ value: String, _ choices: KeyValuePairs<String, String>) -> MacLook.Item {
            MacLook.Item(key: key, label: label, value: value, choices: choices.map { .init(id: $0.key, label: $0.value) })
        }
        return MacLook(items: [
            item("wallpaper", "壁纸", "dusk", ["night": "牧场 夜", "dusk": "牧场 黄昏", "dawn": "牧场 清晨", "plain": "纯色"]),
            item("strength", "浓淡", "medium", ["light": "淡", "medium": "中", "strong": "浓"]),
            item("sky", "首页天空", "on", ["on": "显示", "off": "不显示"]),
            item("icon", "Ghostty 图标", "pasture", ["pasture": "牧场", "official": "官方", "glass": "玻璃", "paper": "纸"])
        ], defaults: ["claude": .init(model: "opus", effort: "high"), "codex": .init(), "agy": .init()])
    }()

    /// Every assistant says what it uses. What waits comes into force when the turn has ended.
    func settleEngines() {
        for index in sessions.indices where sessions[index].agent != .shell {
            guard let engine = sessions[index].engine else {
                sessions[index].engine = Self.models[sessions[index].agent]?.first.map { SessionEngine(model: $0.model, label: $0.label, effort: $0.effort) }
                continue
            }
            if let next = engine.waiting, sessions[index].turn != .working, sessions[index].state != .working {
                sessions[index].engine = SessionEngine(model: next.model, label: next.label, effort: next.effort)
            }
        }
    }

    func changeEngine(_ message: PhoneMessage) -> [HostMessage] {
        guard let index = sessions.firstIndex(where: { $0.id == message.id }), let now = sessions[index].engine else { return [] }
        let asks = sessions[index].state == .needsYou, works = sessions[index].state == .working
        if !asks {
            let models = Self.models[sessions[index].agent]
            sessions[index].engine?.next = EngineChoice(model: message.model ?? now.model, effort: message.effort ?? now.effort).named(models)
            settleEngines()
        }
        return [HostMessage(type: "result", id: message.id, engine: sessions[index].engine, nonce: message.nonce, status: asks ? "rejected" : works ? "queued" : "delivered",
                            code: asks ? "prompt_pending" : nil), inbox]
    }

    func changeLook(_ message: PhoneMessage) -> HostMessage {
        let key = message.key ?? "", value = message.value ?? ""
        if let index = look.items.firstIndex(where: { $0.key == key }) { look.items[index].value = value }
        let parts = key.split(separator: ".").map(String.init)
        if parts.count == 2 {
            let new = value.isEmpty ? nil : value
            switch parts[1] {
            case "model": look.defaults[parts[0], default: .init()].model = new
            case "effort": look.defaults[parts[0], default: .init()].effort = new
            default: look.defaults[parts[0], default: .init()].access = new.flatMap(LaunchAccess.init(rawValue:))
            }
        }
        // The icon only changes when Ghostty reads its settings again.
        return HostMessage(type: "result", look: look, reload: key == "icon", nonce: message.nonce, status: "delivered")
    }
}

/// Two invented screenshots of the search page, one wide and one of a phone.
private enum DemoPicture {
    static let sizes = [FeedItem.Picture(w: 1280, h: 800), FeedItem.Picture(w: 590, h: 1180)]

    static func jpeg(_ number: Int, _ size: PictureSize) -> String {
        let real = CGSize(width: sizes[number].w, height: sizes[number].h), part = size == .full ? 1 : 0.5
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(size: CGSize(width: real.width * part, height: real.height * part), format: format).image { context in
            context.cgContext.scaleBy(x: part, y: part)
            func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ color: UIColor, _ corner: CGFloat = 12) {
                color.setFill()
                UIBezierPath(roundedRect: CGRect(x: x, y: y, width: w, height: h), cornerRadius: corner).fill()
            }
            func say(_ text: String, _ x: CGFloat, _ y: CGFloat, _ size: CGFloat, _ weight: UIFont.Weight, _ color: UIColor = .init(white: 0.15, alpha: 1)) {
                (text as NSString).draw(at: CGPoint(x: x, y: y), withAttributes: [.font: UIFont.systemFont(ofSize: size, weight: weight), .foregroundColor: color])
            }
            box(0, 0, real.width, real.height, .init(red: 0.96, green: 0.96, blue: 0.98, alpha: 1), 0)
            let edge: CGFloat = number == 0 ? 180 : 36, wide = real.width - edge * 2
            say("Atlas", edge, 48, 40, .bold)
            box(edge, 120, wide, 72, .white, 36)
            say("缓存", edge + 32, 138, 28, .regular)
            for (row, line) in ["搜索缓存的有效时间", "离线时使用上一次结果", "清空缓存后重新索引", "缓存命中率"].enumerated() {
                let y = 228 + CGFloat(row) * 132
                box(edge, y, wide, 112, .white)
                box(edge + 24, y + 24, 64, 64, .init(hue: 0.55 + CGFloat(row) * 0.09, saturation: 0.3, brightness: 0.88, alpha: 1))
                say(line, edge + 112, y + 24, 27, .semibold)
                say("60 秒内的结果直接返回", edge + 112, y + 62, 21, .regular, .init(white: 0.5, alpha: 1))
            }
        }
        return image.jpegData(compressionQuality: 0.8)?.base64EncodedString() ?? ""
    }
}

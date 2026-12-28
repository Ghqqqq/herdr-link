import SwiftUI
import XCTest
@testable import HerdrLink

/// One real request of an agent, read by mac/bridge/prompts.py from the cleaned
/// captures. `prompt` is empty where the bridge refuses to describe a dialog.
struct CapturedPrompt: Decodable {
    var agent: AgentKind
    var name: String
    var prompt: Prompt?

    static let all: [CapturedPrompt] = {
        guard let url = Bundle(for: AskTests.self).url(forResource: "CapturedPrompts", withExtension: "json"),
              let data = try? Data(contentsOf: url) else { return [] }
        return (try? JSONDecoder().decode([CapturedPrompt].self, from: data)) ?? []
    }()
}

/// The real interface in a window of its own, fed with any inbox.
@MainActor final class Stage {
    let app: AppModel
    private let rig = Rig()
    private let window: UIWindow
    @Observable final class Cover { var isOn = false }
    /// A panel above everything.
    let cover = Cover()
    private struct Root: View {
        let app: AppModel
        let cover: Cover
        var body: some View { RootView(app: app).environment(\.scenePhase, .active).environment(\.isCovered, cover.isOn) }
    }
    var channel: TestChannel { rig.current }

    init(dark: Bool = true, type: UIContentSizeCategory? = nil) throws {
        let store = AppStore(clock: SystemLinkClock(), path: rig.path, disk: rig.disk, jitter: { 0 }) { [rig] _ in
            let socket = TestChannel()
            socket.onWrite = { [weak socket] message in
                if message.type == "ping" { DispatchQueue.main.async { socket?.emit(HostMessage(type: "pong", t: message.t)) } }
            }
            rig.sockets.append(socket)
            return socket
        }
        app = AppModel(store: store, options: LaunchOptions(["--appearance", dark ? "dark" : "light"]))
        try store.pair(rig.address)
        rig.current.welcome()
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: Root(app: app, cover: cover))
        window.overrideUserInterfaceStyle = dark ? .dark : .light
        if let type { window.traitOverrides.preferredContentSizeCategory = type }
        window.makeKeyAndVisible()
    }

    func card(_ id: String = "term_a", agent: AgentKind = .claude, title: String = "整理导出脚本", prompt: Prompt?,
              state: SessionCard.State = .needsYou, at: Int64 = 0) -> SessionCard {
        SessionCard(id: id, agent: agent, title: title, folder: "herdr-link", state: state,
                    stateAt: Date().linkMilliseconds - 130_000 + at, lastItem: "i1", feed: .ready, key: "k", prompt: prompt)
    }

    func show(_ cards: [SessionCard]) { channel.inbox(cards, rtt: 40) }

    func openSession(_ id: String = "term_a") {
        app.router.open(id)
        channel.snapshot(id, items: [
            FeedItem(id: "u1", kind: .user, at: 1, text: "把导出脚本整理一下，顺便补上测试。"),
            FeedItem(id: "i1", kind: .assistant, at: 2, text: "我先看一下现在的写法，再决定怎么拆。")
        ])
    }

    /// With the keyboard, under the request that is shown.
    func type(_ text: String, under prompt: Prompt?, _ id: String = "term_a") {
        let chat = app.store.conversation(id)
        if chat.draft.isEmpty { app.decisions.began(true, in: id, under: prompt?.id) }
        chat.draft = text
    }

    func wait(_ seconds: Double) async throws { try await Task.sleep(for: .seconds(seconds)) }

    func isOpen(_ place: AnswerGate.Spot.Place, _ id: String = "term_a") -> Bool {
        app.decisions.gate.isOpen(.init(session: id, place: place), now: CACurrentMediaTime())
    }

    /// Waits until the request could be answered.
    func opens(_ place: AnswerGate.Spot.Place, _ id: String = "term_a", within seconds: Double = 2) async throws -> Bool {
        try await wait(0.1)
        for _ in 0..<Int(seconds / 0.04) {
            if isOpen(place, id) { return true }
            try await wait(0.04)
        }
        return false
    }

    func picture() -> UIImage {
        UIGraphicsImageRenderer(bounds: window.bounds, format: { let f = UIGraphicsImageRendererFormat(); f.scale = 2; return f }()).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: false)
        }
    }

    func scrollView(_ place: AnswerGate.Spot.Place) -> UIScrollView? {
        func find(_ view: UIView) -> [UIScrollView] {
            (view is UIScrollView ? [view as! UIScrollView] : []) + view.subviews.flatMap(find)
        }
        return find(window).filter { $0.window != nil && $0.bounds.height > 300 && (place == .inbox) == ($0 is UICollectionView) }.first
    }

    /// As if a finger had moved the conversation away from its resting place.
    func letGo() {
        func find(_ view: UIView) { 
            if view is FeedProbe.ProbeView { Mirror(reflecting: view).children.compactMap { $0.value as? FeedKeeper }.first?.hold() }
            view.subviews.forEach(find)
        }
        find(window)
    }

    func scrollToTop(_ place: AnswerGate.Spot.Place) async throws {
        let scroll = try XCTUnwrap(scrollView(place))
        letGo()
        scroll.contentOffset.y = -scroll.adjustedContentInset.top
        try await wait(0.5)
    }

    func scrollToEnd(_ place: AnswerGate.Spot.Place) async throws {
        let scroll = try XCTUnwrap(scrollView(place))
        letGo()
        // A long change is laid out piece by piece.
        var height: CGFloat = 0
        while scroll.contentSize.height != height { height = scroll.contentSize.height; try await wait(0.3) }
        for _ in 0..<500 {
            let end = scroll.contentSize.height + scroll.adjustedContentInset.bottom - scroll.bounds.height
            guard scroll.contentOffset.y < end - 1 else { break }
            scroll.contentOffset.y = min(end, scroll.contentOffset.y + 60)
            try await wait(0.02)
        }
    }

    var height: CGFloat { window.bounds.height }

    func close() { window.isHidden = true; window.rootViewController = nil }
}

/// Pictures of every captured request. `TEST_RUNNER_HL_SHOTS=<folder>`.
final class AskShots: XCTestCase {
    private var folder: URL? { ProcessInfo.processInfo.environment["HL_SHOTS"].map { URL(fileURLWithPath: $0, isDirectory: true) } }
    private var part: String { ProcessInfo.processInfo.environment["HL_PART"] ?? "" }

    /// 3 × 4 pictures on one sheet, small enough to look through all of them.
    @MainActor private func sheet(_ shots: [(String, UIImage)], _ name: String) throws {
        guard let folder else { return }
        for (page, start) in stride(from: 0, to: shots.count, by: 10).enumerated() {
            let part = Array(shots[start..<min(start + 10, shots.count)])
            let size = part[0].1.size, cell = CGSize(width: size.width + 10, height: size.height + 24)
            let image = UIGraphicsImageRenderer(size: CGSize(width: cell.width * 5, height: cell.height * CGFloat((part.count + 4) / 5)), format: { let f = UIGraphicsImageRendererFormat(); f.scale = 1; return f }()).image { context in
                UIColor.darkGray.setFill()
                context.fill(CGRect(x: 0, y: 0, width: 5000, height: 5000))
                for (index, shot) in part.enumerated() {
                    let origin = CGPoint(x: CGFloat(index % 5) * cell.width, y: CGFloat(index / 5) * cell.height)
                    shot.1.draw(in: CGRect(origin: CGPoint(x: origin.x, y: origin.y + 20), size: size))
                    (shot.0 as NSString).draw(at: CGPoint(x: origin.x + 4, y: origin.y + 1), withAttributes: [.font: UIFont.boldSystemFont(ofSize: 14), .foregroundColor: UIColor.white])
                }
            }
            try image.pngData()?.write(to: folder.appending(path: "\(name)-\(page + 1).png"))
        }
    }

    @MainActor private func run(_ place: AnswerGate.Spot.Place, dark: Bool, only: (CapturedPrompt) -> Bool = { _ in true }) async throws {
        guard folder != nil else { throw XCTSkip("Only for pictures") }
        let stage = try Stage(dark: dark)
        defer { stage.close() }
        var shots: [(String, UIImage)] = []
        for item in CapturedPrompt.all where only(item) {
            let card = stage.card(agent: item.agent, prompt: item.prompt)
            stage.show([card])
            if place == .session { stage.openSession() }
            if let prompt = item.prompt {
                let opens = try await stage.opens(place)
                if !opens { print("SHUT", place, item.agent, item.name, prompt.title) }
            } else { try await stage.wait(0.4) }
            shots.append(("\(item.agent.rawValue) \(item.name)", stage.picture()))
            if place == .session { stage.app.router.back(); stage.show([]) ; try await stage.wait(0.05) }
        }
        try sheet(shots, "\(place)-\(dark ? "dark" : "light")")
    }

    @MainActor func testInboxDark() async throws { try await run(.inbox, dark: true) }
    @MainActor func testSessionLight() async throws { try await run(.session, dark: false) }

    /// Requests that are longer than any screen, at the beginning, on the way and at the end.
    @MainActor func testLong() async throws {
        guard folder != nil else { throw XCTSkip("Only for pictures") }
        let large = ProcessInfo.processInfo.environment["HL_LARGE"] != nil
        let dark = ProcessInfo.processInfo.environment["HL_LIGHT"] == nil
        let stage = try Stage(dark: dark, type: large ? .accessibilityLarge : nil)
        defer { stage.close() }
        var shots: [(String, UIImage)] = []
        for (name, prompt) in Samples.long where ProcessInfo.processInfo.environment["HL_ONLY"].map({ $0 == name }) ?? true {
            for place in [AnswerGate.Spot.Place.inbox, .session] {
                stage.show([stage.card(prompt: prompt), stage.card("term_b", agent: .codex, title: "缩短搜索响应时间", prompt: Samples.short, at: 10)])
                if place == .session { stage.openSession() }
                try await stage.wait(1.1)
                shots.append(("\(name) \(place) \(stage.isOpen(place))", stage.picture()))
                if place == .inbox {
                    let start = CACurrentMediaTime()
                    stage.app.decisions.unfold(prompt)
                    try await stage.wait(0)
                    print("MEASURE unfold", name, Int((CACurrentMediaTime() - start) * 1000), "ms")
                }
                try await stage.wait(0.7)
                shots.append(("\(name) \(place) \(stage.isOpen(place))", stage.picture()))
                try await stage.scrollToEnd(place)
                _ = try await stage.opens(place, within: 3)
                shots.append(("\(name) \(place) end \(stage.isOpen(place))", stage.picture()))
                if place == .session { stage.app.router.back(); try await stage.wait(0.5) }
                stage.show([])
                try await stage.wait(0.1)
            }
        }
        try sheet(shots, "long-\(dark ? "dark" : "light")\(large ? "-large" : "")")
    }
}

/// Requests that are worse than those in the captures.
enum Samples {
    static let yes = Prompt.Option(id: "1", label: "Yes", role: .accept)
    static let no = Prompt.Option(id: "3", label: "No", role: .reject)
    static let again = Prompt.Option(id: "2", label: "Yes, and don't ask again for: python3 *", role: .acceptMore)
    static let auto = Prompt.Option(id: "4", label: "Yes, and switch to auto mode · auto mode handles these prompts for you", role: .acceptMore)

    static func approval(_ id: String, _ detail: String?, title: String = "Bash command", diff: String? = nil) -> Prompt {
        Prompt(id: id, fp: id, kind: .approval, title: title, detail: detail, diff: diff, options: [yes, again, auto, no], freeText: false, assurance: .checked)
    }

    static let short: Prompt = {
        var prompt = approval("short", "make index")
        prompt.note = "Rebuild the search index"
        prompt.warning = "Quoted text in this command can't be checked before it runs"
        return prompt
    }()
    static let command = approval("command", "cat > /tmp/rows.py <<'EOF'\n" + (1...70).map { "row_\($0) = load(\"part-\($0).json\")  # 第 \($0) 部分" }.joined(separator: "\n") + "\nEOF")
    static let diff = approval("diff", "Sources/Atlas/Search/CachePolicy.swift", title: "Do you want to make this edit to Sources/Atlas/Search/CachePolicy.swift?",
                               diff: "--- a/Sources/Atlas/Search/CachePolicy.swift\n+++ b/Sources/Atlas/Search/CachePolicy.swift\n@@ -1,1 +1,320 @@\n"
                                   + (1...300).map { ($0 % 7 == 0 ? "-" : $0 % 3 == 0 ? "+" : " ") + "    static let limit\($0) = Limit(entries: \($0 * 10), seconds: \($0), reason: \"measured on a slow connection\")" }.joined(separator: "\n"))
    static let plan = Prompt(id: "plan", fp: "plan", kind: .plan, title: "Would you like to proceed?", detail: """
        # Offline search

        Keep the old route until the integration tests pass. 目录结构不变，只改读取和写入。

        ## Steps

        1. Split `SearchIndex.swift` into reading and writing
        2. Store the index in `~/Library/Caches/Atlas/index-v2`
           - one file per project
           - a lock file next to it
        3. Migrate on first launch, in the background

        ## 数据迁移

        旧索引保留 7 天，期间两份都写。出错时退回旧索引，并在日志里留一行。

        ```swift
        let index = try SearchIndex(url: folder.appending(path: "index-v2"), readOnly: false)
        try index.migrate(from: legacy, progress: report)
        ```

        ## Verification

        - `swift test --filter SearchIndexTests`
        - Open the app without a network and search for the last ten projects
        - Compare the first screen with the old index, 不能慢于 100 毫秒

        ## Risks

        | Risk | Answer |
        |---|---|
        | Disk is full | Keep the old index |
        | Two windows write | Lock file |
        """, options: [.init(id: "1", label: "Yes, and use auto mode", role: .acceptMore), .init(id: "2", label: "Yes, manually approve edits", role: .accept)],
        freeText: true, assurance: .checked)
    static let question = Prompt(id: "question", fp: "question", kind: .choice, title: "Which of these should be part of the release, considering that the review takes until Friday and the translations are still missing?", step: "2/3",
                                 options: (1...7).map { .init(id: "\($0)", label: "[ ] Option \($0): a label that is long enough to need a second line on every phone", hint: "What it means in one sentence, with a path ~/Projects/atlas/Sources/Release/Notes\($0).md", role: .neutral, checked: $0 == 2) }
                                     + [.init(id: "continue", label: "Next", role: .neutral)], freeText: true, assurance: .checked, multi: true)
    static let long: [(String, Prompt)] = [("command", command), ("diff", diff), ("plan", plan), ("question", question)]
}

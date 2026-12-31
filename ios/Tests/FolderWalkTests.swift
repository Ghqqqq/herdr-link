import XCTest
@testable import HerdrLink

@MainActor final class FolderWalkTests: XCTestCase {
    private func spot(_ path: String, _ place: FolderSpot.Place? = nil) -> FolderSpot {
        FolderSpot(ref: "f_" + path, name: path.split(separator: "/").last.map(String.init) ?? path, path: path, place: place)
    }

    func testTheWayHasEveryFolder() {
        XCTAssertEqual(FolderWalk.crumbs("~").map(\.title), ["主目录"])
        XCTAssertEqual(FolderWalk.crumbs("~/work/我的 api").map(\.path), ["~", "~/work", "~/work/我的 api"])
        XCTAssertEqual(FolderWalk.crumbs("/Volumes/T7").map(\.path), ["/", "/Volumes", "/Volumes/T7"])
        XCTAssertEqual(FolderWalk.crumbs("/").map(\.title), ["整个磁盘"])
    }

    func testAPageAsTheMacSendsIt() throws {
        let page = try XCTUnwrap(HostMessage.decode(#"{"type":"folders.list","nonce":"n","here":{"ref":"f_1","name":"work","path":"~/work"},"up":{"ref":"f_0","name":"~","path":"~","place":"home"},"items":[{"ref":"f_2","name":"api","path":"~/work/api","repo":true},{"name":"broken"},{"ref":"f_3","name":"T","path":"/T","place":"moon"}],"more":true}"#))
        XCTAssertEqual(page.nonce, "n")
        XCTAssertEqual(page.walk?.here?.title, "work")
        XCTAssertEqual(page.walk?.up?.title, "主目录")
        XCTAssertEqual(page.walk?.items.map(\.name), ["api", "T"])
        XCTAssertEqual(page.walk?.items.map(\.repo), [true, nil])
        XCTAssertEqual(page.walk?.more, true)
        let made = try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"n","status":"delivered","folder":{"ref":"f_4","name":"new","path":"~/new"}}"#))
        XCTAssertEqual(made.folder?.path, "~/new")
        XCTAssertNil(try XCTUnwrap(HostMessage.decode(#"{"type":"result","nonce":"n","status":"rejected","code":"denied"}"#)).folder)
    }

    /// The next question that has no answer yet.
    private func question(_ rig: Rig) async throws -> PhoneMessage {
        for _ in 0..<1000 {
            if let open = (rig.current.sent("folders.list") + rig.current.sent("folders.make")).last(where: { !answered.contains($0.nonce ?? "") }) {
                answered.insert(open.nonce ?? "")
                return open
            }
            await Task.yield()
        }
        throw CancellationError()
    }

    private func answer(_ rig: Rig, _ message: HostMessage) async throws {
        var message = message
        message.nonce = try await question(rig).nonce
        rig.current.emit(message)
        for _ in 0..<4 { await Task.yield() }
    }
    private var answered = Set<String>()

    private func page(_ here: FolderSpot?, up: FolderSpot? = nil, _ items: [FolderSpot]) -> HostMessage {
        var message = HostMessage(type: "folders.list")
        message.walk = FolderPage(here: here, up: up, items: items)
        return message
    }

    func testOnlyTheLastTapCounts() async throws {
        let rig = Rig(), store = try rig.online(), walk = FolderWalk(store), work = spot("~/work"), music = spot("~/music")
        async let first: Void = walk.enter(work)
        let old = try await question(rig)
        async let second: Void = walk.enter(music)
        let new = try await question(rig)
        XCTAssertNotEqual(old.nonce, new.nonce)
        var late = page(work, [spot("~/work/api")]); late.nonce = old.nonce
        var now = page(music, []); now.nonce = new.nonce
        rig.current.emit(now)
        rig.current.emit(late)
        _ = await (first, second)
        XCTAssertEqual(walk.page?.here, music)
        XCTAssertFalse(walk.isLoading)
        XCTAssertNil(walk.trouble)
    }

    func testAPlaceThatIsGoneBeginsAnew() async throws {
        let rig = Rig(), store = try rig.online(), walk = FolderWalk(store)
        async let begun: Void = walk.begin(at: "~/work/gone")
        try await answer(rig, HostMessage(type: "result", status: "rejected", code: "folder_gone"))
        XCTAssertNil(rig.current.sent("folders.list").last?.path)
        try await answer(rig, page(nil, [spot("~", .home)]))
        await begun
        XCTAssertEqual(walk.shown.map(\.title), ["主目录"])
        XCTAssertNil(walk.trouble)
        async let closed: Void = walk.enter(spot("~/Desktop", .desktop))
        try await answer(rig, HostMessage(type: "result", status: "rejected", code: "waiting"))
        await closed
        XCTAssertEqual(walk.trouble, .waiting)
        XCTAssertEqual(walk.shown.map(\.title), ["主目录"], "What was there stays")
    }

    func testAFolderThatIsPerhapsMade() async throws {
        let rig = Rig(), store = try rig.online(), walk = FolderWalk(store), work = spot("~/work")
        async let begun: Void = walk.enter(work)
        try await answer(rig, page(work, []))
        await begun
        async let made = walk.make("new")
        try await answer(rig, HostMessage(type: "result", status: "unknown", code: "waiting"))
        try await answer(rig, page(work, [spot("~/work/new")]))
        let isMade = await made
        XCTAssertFalse(isMade)
        XCTAssertEqual(walk.shown.map(\.name), ["new"], "It looks again by itself")
        XCTAssertTrue(try XCTUnwrap(walk.note).contains("不确定"))
    }

    /// The list of the Mac was on its way while somebody chose a folder without any conversation.
    func testAnOlderListKeepsTheFoundFolder() async throws {
        let rig = Rig(), store = try rig.online()
        rig.current.emit(HostMessage(type: "welcome", features: ["launch.folders", "folders.browse"]))
        rig.current.inbox([rig.card()])
        async let loaded = store.loadFolders()
        for _ in 0..<1000 where rig.current.sent("folders").isEmpty { await Task.yield() }
        store.found(spot("~/work/new"))
        var list = HostMessage(type: "folders", nonce: try XCTUnwrap(rig.current.sent("folders").last).nonce)
        list.folders = [RecentFolder(spot("~/work/old"))]
        rig.current.emit(list)
        let isLoaded = await loaded
        XCTAssertTrue(isLoaded)
        XCTAssertEqual(store.recentFolders.map(\.path), ["~/work/old", "~/work/new"])
    }

    func testAFoundFolderIsOneOfTheFolders() throws {
        let rig = Rig(), store = try rig.online()
        store.found(spot("~/work/new"))
        XCTAssertTrue(store.knowsFolders)
        let folder = Launches.Folder(RecentFolder(spot("~/work/new")))
        XCTAssertEqual(Launches.now(folder, [], recent: store.recentFolders)?.ref, "f_~/work/new")
        store.found(FolderSpot(ref: "f_other", name: "new", path: "~/work/new"))
        XCTAssertEqual(store.recentFolders.count, 1)
        XCTAssertEqual(Launches.now(folder, [], recent: store.recentFolders)?.path, "~/work/new")
    }
}

import XCTest
import SwiftUI
import WebKit
@testable import HerdrLink

/// Two Macs that call their sessions the same, with real folders.
@MainActor private final class TwoMacs {
    static let one = "100.95.2.3", two = "100.95.2.4", three = "100.95.2.5"
    let clock = ManualClock()
    let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
    let defaults = UserDefaults(suiteName: "HerdrMacsTests")!
    /// All connections that were ever made, by address.
    private(set) var sockets: [String: [TestChannel]] = [:]
    var disks: [ProtectedDisk] = []
    /// Looks for the other folders that have not answered yet.
    private var looking = 0

    init() { defaults.removePersistentDomain(forName: "HerdrMacsTests") }
    deinit { try? FileManager.default.removeItem(at: root) }

    func make() -> Macs {
        let phone = PhoneSettings(defaults: defaults)
        var shelf = MacShelf.files(in: root) { [unowned self] disk, scope in
            if let disk = disk as? ProtectedDisk { self.disks.append(disk) }
            return AppStore(clock: self.clock, path: TestPath(), disk: disk, phone: phone, scope: scope, jitter: { 0 }) { mac in
                let socket = TestChannel()
                self.sockets[mac.address, default: []].append(socket)
                return socket
            }
        }
        shelf.now = { [clock] in clock.now }
        if let discover = shelf.discover {
            shelf.discover = { [unowned self] receive in
                self.looking += 1
                discover { [weak self] in receive($0); self?.looking -= 1 }
            }
        }
        return Macs(shelf)
    }

    func socket(_ address: String) -> TestChannel { sockets[address]!.last! }

    /// Both file queues and what they have handed to the main queue.
    func drain() async {
        // Not on one of these queues, and late when the computer is busy.
        for _ in 0..<1000 where looking > 0 { try? await Task.sleep(for: .milliseconds(5)) }
        for _ in 0..<3 {
            disks.forEach { $0.flush() }
            await withCheckedContinuation { next in DispatchQueue.main.async { next.resume() } }
        }
    }

    func card(_ id: String = "term_a", _ title: String = "eins", _ state: SessionCard.State = .idle) -> SessionCard {
        var card = SessionCard(id: id, agent: .codex, title: title, folder: "Atlas", path: "~/Atlas", state: state, stateAt: 1, lastItem: "i1", lastAt: 1, feed: .ready)
        card.key = "k-" + title
        card.turn = state == .working ? .working : .idle
        return card
    }

    func greet(_ address: String, _ cards: [SessionCard], host: String? = nil, features: [String] = []) {
        let socket = socket(address)
        socket.emit(HostMessage(type: "welcome", features: features + (host == nil ? [] : ["web"])))
        socket.inbox(cards)
        guard let host, let open = socket.sent("web.open").last else { return }
        socket.emit(HostMessage(type: "web.ready", nonce: open.nonce, port: 40000, ticket: String(repeating: "a", count: 48), hosts: [host + ".local"]))
    }

    /// Two that are connected, each with a session called term_a.
    func both() async throws -> Macs {
        let macs = make()
        await drain()
        try macs.pair(Self.one)
        greet(Self.one, [card("term_a", "eins")], host: "Studio-Mac")
        try macs.add(Self.two)
        await drain()
        greet(Self.two, [card("term_a", "zwei", .working)], host: "Reise-MacBook")
        await drain()
        return macs
    }

    func names() -> [String] { MacShelf.sorted((try? FileManager.default.contentsOfDirectory(atPath: root.path)) ?? []) }
}

@MainActor final class MacsTests: XCTestCase {
    private var kept: [Any] = []

    private func rig() -> TwoMacs { let rig = TwoMacs(); kept.append(rig); return rig }

    /// Which Mac and which folder were chosen last stays on the simulator, also from another test.
    override func setUp() async throws {
        for key in UserDefaults.standard.dictionaryRepresentation().keys where key == "lastTaskMac" || key.hasPrefix(Launches.placeKey) { UserDefaults.standard.removeObject(forKey: key) }
    }

    // MARK: One list

    func testBuildFromWelcomeAndAnOlderPhone() throws {
        let text = #"{"type":"welcome","features":["feed"],"build":{"version":"3.6.0","number":21,"source":"0123456789ab","tested":true}}"#
        let welcome = try XCTUnwrap(HostMessage.decode(text))
        let build = try XCTUnwrap(welcome.build)
        XCTAssertEqual(build.number, 21)
        XCTAssertEqual(build.source, "0123456789ab")
        XCTAssertEqual(Words.macBuild(build, newest: 20), "Herdr Link 3.6.0")
        XCTAssertEqual(Words.macBuild(build, newest: 21), "Herdr Link 3.6.0")
        XCTAssertEqual(Words.macBuild(build, newest: 22), "Herdr Link 3.6.0 · 版本较旧，在那台 Mac 上更新后功能才齐")
        struct Earlier: Decodable { var type: String, features: [String] }
        let older = try JSONDecoder().decode(Earlier.self, from: Data(text.utf8))
        XCTAssertEqual(older.type, "welcome")
        XCTAssertEqual(older.features, ["feed"])
        let malformed = try XCTUnwrap(HostMessage.decode(#"{"type":"welcome","features":["feed"],"build":42}"#))
        XCTAssertNil(malformed.build)
        XCTAssertEqual(malformed.features, ["feed"])
    }

    func testBuildComparisonFollowsEachMacEvenOffline() async throws {
        let r = rig(), macs = try await r.both()
        let first = macs.all[0], second = macs.all[1]
        XCTAssertEqual(first.macBuild, .legacy)
        XCTAssertEqual(Words.macBuild(.legacy, newest: 21), "版本较旧，在那台 Mac 上更新后功能才齐")
        let older = MacBuild(version: "3.6.0", number: 21, source: "abcdef012345")
        let newer = MacBuild(version: "3.7.0", number: 22, source: "012345abcdef")
        r.socket(TwoMacs.one).emit(HostMessage(type: "welcome", build: older, features: ["close.clean"]))
        r.socket(TwoMacs.two).emit(HostMessage(type: "welcome", build: newer))
        XCTAssertTrue(first.closesSeveral)
        XCTAssertFalse(second.closesSeveral)
        XCTAssertEqual(macs.newestBuild(phone: 20), 22)
        XCTAssertEqual(macs.newestBuild(phone: 23), 23)
        macs.scene(.background)
        await r.drain()
        let again = r.make()
        await r.drain()
        XCTAssertEqual(again.all.compactMap(\.macBuild), [older, newer])
        XCTAssertEqual(again.newestBuild(phone: 20), 22)
        r.socket(TwoMacs.two).welcome()
        XCTAssertEqual(again.all[1].macBuild, .legacy)
        XCTAssertEqual(again.newestBuild(phone: 20), 21)
        again.forget(again.all[0])
        XCTAssertEqual(again.newestBuild(phone: 20), 20)
    }

    func testCacheBeforeBuildNumbersStillLoads() throws {
        let old = #"{"address":"100.95.2.3","sessions":[],"usage":[],"feeds":{},"abilities":["feed"]}"#
        let cache = try JSONDecoder().decode(InboxCache.self, from: Data(old.utf8))
        XCTAssertNil(cache.macBuild)
        XCTAssertEqual(cache.abilities, ["feed"])
    }

    func testNoticeUsageStaysWithTheConversation() async throws {
        let r = rig(), macs = try await r.both()
        let chat = macs.conversation(macs.sessions[1].id)
        XCTAssertNil(chat.usageMac)
        r.socket(TwoMacs.two).emit(HostMessage(type: "welcome", features: ["usage.refresh"]))
        macs.face(macs.all[1])
        let selected = try XCTUnwrap(chat.usageMac)
        macs.face(macs.all[0])
        XCTAssertTrue(selected === macs.all[1])
        XCTAssertTrue(chat.usageMac === selected)
        XCTAssertNil(macs.conversation(macs.sessions[0].id).usageMac)
    }

    func testBothStandInOneListAndKeepTheirNamesApart() async throws {
        let r = rig(), macs = try await r.both()
        XCTAssertEqual(macs.sessions.map(\.title), ["eins", "zwei"])
        XCTAssertEqual(Set(macs.sessions.map(\.id)).count, 2, "The same id on two Macs is two sessions")
        XCTAssertEqual(macs.sessions.map(\.mac), ["Studio Mac", "Reise MacBook"])
        XCTAssertEqual(macs.sessions[0].id, "term_a", "Of the first one everything stays as it was")
        XCTAssertTrue(macs.of(macs.sessions[1].id) === macs.all[1])
        XCTAssertTrue(macs.of("term_a") === macs.all[0])
    }

    func testAMacIsCalledAfterItsOwner() {
        for (host, name) in [("annadeMacBook-Pro", "anna"), ("anna的MacBook Air", "anna"), ("Anna’s MacBook Pro", "Anna"), ("bertdeMac-mini", "bert"),
                             ("Reise-MacBook", "Reise MacBook"), ("Studio-Mac", "Studio Mac"), ("deMacBook", "deMacBook"), ("Claude-MacBook", "Claude MacBook")] {
            XCTAssertEqual(AppStore.title(of: host), name, host)
        }
        XCTAssertEqual(AppStore.title(of: nil), "Mac")
    }

    func testOneMacAloneIsAsBefore() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        r.greet(TwoMacs.one, [r.card()], host: "Studio-Mac")
        XCTAssertFalse(macs.several)
        XCTAssertNil(macs.sessions[0].mac)
        await r.drain()
        XCTAssertEqual(r.names(), ["HerdrLink2"], "In the folder that it always had")
    }

    func testOnlyConfirmedMacsCountUntilTheOtherReturns() async throws {
        let r = rig(), macs = try await r.both()
        let second = r.socket(TwoMacs.two)
        var tasks = r.card("tasks", "tasks", .done)
        tasks.background = 2
        let cards = [r.card("ask", "ask", .needsYou), r.card("run", "run", .working), tasks]
        second.inbox(cards)
        let waiting = try XCTUnwrap(macs.all[1].sessions.first?.id)
        func digest() -> InboxDigest {
            InboxDigest(macs.sessions, unread: Set(macs.all[1].sessions.map(\.id)), partial: macs.partialInbox)
        }
        XCTAssertEqual(digest().title, "1 件事等你")
        XCTAssertNil(macs.partialInbox)
        second.closed?(nil)
        let away = digest()
        XCTAssertEqual(away.title, "1 台 Mac 已连接")
        XCTAssertEqual(away.subtitle, "2 台里 1 台连不上")
        XCTAssertEqual(away.waiting.map(\.id), [waiting])
        XCTAssertEqual(away.working.count, 1)
        XCTAssertEqual(away.recent.count, 2)
        XCTAssertEqual(away.remembered, Set(macs.all[1].sessions.map(\.id)))
        r.socket(TwoMacs.one).inbox([r.card("here", "here", .working)])
        XCTAssertEqual(digest().title, "1 个进行中")
        XCTAssertEqual(digest().groups.first?.count, 1)
        XCTAssertFalse(r.socket(TwoMacs.two) === second)
        r.greet(TwoMacs.two, cards)
        XCTAssertNil(macs.partialInbox)
        XCTAssertEqual(digest().title, "1 件事等你")
        XCTAssertTrue(digest().subtitle.contains("2 个进行中"))
    }

    func testThreeMacsAndAllAwayKeepTheList() async throws {
        let r = rig(), macs = try await r.both()
        try macs.add(TwoMacs.three)
        await r.drain()
        r.greet(TwoMacs.three, [r.card("idle", "idle")])
        r.socket(TwoMacs.two).inbox([r.card("idle", "idle")])
        r.socket(TwoMacs.two).closed?(nil)
        XCTAssertEqual(InboxDigest(macs.sessions, partial: macs.partialInbox).subtitle, "3 台里 1 台连不上")
        r.socket(TwoMacs.three).emit(HostMessage(type: "inbox", sessions: [], usage: [], stale: true))
        let partial = InboxDigest(macs.sessions, partial: macs.partialInbox)
        XCTAssertEqual(partial.title, "1 台 Mac 已连接")
        XCTAssertEqual(partial.subtitle, "3 台里 2 台连不上")
        XCTAssertEqual(partial.recent.count, 3)
        r.socket(TwoMacs.one).closed?(nil)
        XCTAssertNil(macs.partialInbox)
        XCTAssertEqual(InboxDigest(macs.sessions, partial: macs.partialInbox), InboxDigest(macs.sessions))
        macs.forget(macs.all[2])
        macs.forget(macs.all[1])
        XCTAssertNil(macs.partialInbox)
        XCTAssertEqual(InboxDigest(macs.sessions, partial: macs.partialInbox).title, "都忙完了")
    }

    func testLastCheckIncludesYesterdayEvenAcrossMidnight() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(secondsFromGMT: 0))
        let at = try XCTUnwrap(calendar.date(from: DateComponents(year: 2026, month: 12, day: 29, hour: 23, minute: 57)))
        XCTAssertEqual(MacWords.lastCheck(at, now: at, calendar: calendar), "截至 23:57")
        XCTAssertEqual(MacWords.lastCheck(at, now: at.addingTimeInterval(600), calendar: calendar), "截至昨天 23:57")
        XCTAssertEqual(MacWords.lastCheck(at, now: at.addingTimeInterval(172800), calendar: calendar), "截至12月29日 23:57")
    }

    func testEverythingAboutASessionGoesToItsMacWithoutThePrefix() async throws {
        let r = rig(), macs = try await r.both()
        let one = r.socket(TwoMacs.one), two = r.socket(TwoMacs.two), id = macs.sessions[1].id
        let chat = macs.conversation(id)
        chat.open()
        XCTAssertEqual(two.sent("feed.open").map(\.id), ["term_a"])
        XCTAssertTrue(one.sent("feed.open").isEmpty)
        two.snapshot("term_a", items: [FeedItem(id: "i1", kind: .assistant, text: "von zwei")])
        XCTAssertEqual(chat.items.map(\.text), ["von zwei"])
        chat.draft = "nur an zwei"
        chat.send(.submit)
        await r.drain()
        XCTAssertEqual(two.sent("send").map(\.id), ["term_a"])
        XCTAssertEqual(two.sent("send").first?.text, "nur an zwei")
        XCTAssertTrue(one.sent("send").isEmpty)
        _ = macs.rename(id, to: "neu")
        _ = macs.stop(try XCTUnwrap(macs.card(id)))
        macs.terminal(id).open(cols: 80, rows: 24)
        await r.drain()
        for type in ["rename", "stop", "term.open"] {
            XCTAssertEqual(two.sent(type).map(\.id), ["term_a"], type)
            XCTAssertTrue(one.sent(type).isEmpty, type)
        }
        var frame = HostMessage(type: "term.frame", id: "term_a")
        (frame.cols, frame.rows, frame.full, frame.bytes) = (80, 24, true, Data("hallo".utf8))
        var ready = HostMessage(type: "term.ready", id: "term_a")
        (ready.view, frame.view) = (macs.terminal(id).view, macs.terminal(id).view)
        two.emit(ready)
        two.emit(frame)
        XCTAssertTrue(macs.terminal(id).ready, "What comes back finds its terminal")
    }

    func testAnAnswerReachesTheOneThatAsked() async throws {
        let r = rig(), macs = try await r.both()
        let prompt = Prompt(id: "p1", fp: "f", kind: .approval, title: "Bash", detail: "ls", options: [.init(id: "1", label: "Yes", role: .accept)], freeText: false, assurance: .checked)
        var asks = r.card("term_a", "zwei", .needsYou)
        asks.prompt = prompt
        r.socket(TwoMacs.two).inbox([asks])
        let decisions = Decisions(store: macs), card = try XCTUnwrap(macs.sessions.last)
        decisions.answer(prompt, on: card, with: .option("1"))
        await r.drain()
        XCTAssertEqual(r.socket(TwoMacs.two).sent("answer").map(\.id), ["term_a"])
        XCTAssertTrue(r.socket(TwoMacs.one).sent("answer").isEmpty)
    }

    /// Every place in a message that names a session.
    func testThePrefixIsPutOnAndTakenOff() throws {
        let s = "m1."
        var chat = PastChat(ref: "r", agent: .claude, title: "t", at: 1, folder: "f")
        chat.open = "term_b"
        var message = HostMessage(type: "inbox", sessions: [SessionCard(id: "term_a", agent: .codex, title: "", folder: "", state: .idle, stateAt: 1, feed: .none)], id: "term_c")
        message.chats = [chat]
        let scoped = message.scoped(s)
        XCTAssertEqual(scoped.id, "m1.term_c")
        XCTAssertEqual(scoped.sessions?.first?.id, "m1.term_a")
        XCTAssertEqual(scoped.chats?.first?.open, "m1.term_b")
        XCTAssertNil(HostMessage(type: "pong").scoped(s).id)
        XCTAssertEqual(HostMessage(type: "look.picture", id: "dusk").scoped(s).id, "dusk", "That is a picture")
        var out = PhoneMessage(type: "hello")
        out.open = FeedRequest(id: "m1.term_a", gen: "g", cursor: "c", limit: 7)
        out.id = "m1.term_a"
        out.ids = ["m1.term_a", "m1.term_b"]
        out.ref = "m1.term_c"
        let plain = out.plain(s)
        XCTAssertEqual(plain.open, FeedRequest(id: "term_a", gen: "g", cursor: "c", limit: 7))
        XCTAssertEqual(plain.id, "term_a")
        XCTAssertEqual(plain.ids, ["term_a", "term_b"])
        XCTAssertEqual(plain.ref, "term_c")
        XCTAssertEqual(PhoneMessage(type: "look.picture", id: "m1.jpg").plain(s).id, "m1.jpg", "The name of a file")
    }

    /// Both ways out, and the session that is asked for with the first word after a break.
    func testNoWayOutKeepsThePrefix() async throws {
        let line = TestChannel(), socket = ScopedSocket(line, scope: "m1.")
        socket.write(PhoneMessage(type: "a", id: "m1.term_a"))
        XCTAssertTrue(socket.offer(PhoneMessage(type: "b", id: "m1.term_b")))
        XCTAssertEqual(line.writes.map(\.id), ["term_a", "term_b"])
        let r = rig(), macs = try await r.both()
        macs.conversation(macs.sessions[1].id).open()
        r.socket(TwoMacs.two).closed?(nil)
        r.clock.advance(20_000)
        XCTAssertEqual(r.socket(TwoMacs.two).sent("hello").first?.open?.id, "term_a")
    }

    // MARK: On the phone

    func testBothAreThereAgainAfterAStartWithTheirDrafts() async throws {
        let r = rig(), macs = try await r.both()
        macs.conversation("term_a").draft = "für eins"
        macs.conversation(macs.sessions[1].id).draft = "für zwei"
        macs.all[1].rename(to: "Unterwegs")
        macs.scene(.background)
        await r.drain()
        let again = r.make()
        await r.drain()
        XCTAssertEqual(again.all.map(\.pairedAddress), [TwoMacs.one, TwoMacs.two])
        XCTAssertEqual(again.sessions.map(\.title), ["eins", "zwei"], "Known before any Mac has answered")
        XCTAssertEqual(again.sessions.map(\.mac), ["Studio Mac", "Unterwegs"])
        XCTAssertEqual(again.sessions.map { again.conversation($0.id).draft }, ["für eins", "für zwei"])
        XCTAssertEqual(again.sessions.map(\.id), macs.sessions.map(\.id), "Drafts find their session again")
    }

    /// What the app before this one has written, byte for byte, and nothing of it is touched.
    func testTheFolderFromBeforeStaysWhereItIs() async throws {
        let r = rig(), folder = r.root.appending(path: "HerdrLink2")
        try FileManager.default.createDirectory(at: folder.appending(path: "files/f1"), withIntermediateDirectories: true)
        try Data(#"{"address":"100.95.2.3","drafts":{"term_a":"von früher"},"outbox":[],"read":{"term_a":"i0"},"embeddedID":"nOld","taskDraft":"Aufgabe"}"#.utf8).write(to: folder.appending(path: "phone"))
        let macs = r.make()
        await r.drain()
        XCTAssertEqual(macs.pairedAddress, TwoMacs.one)
        XCTAssertEqual(macs.conversation("term_a").draft, "von früher")
        let before = try Data(contentsOf: folder.appending(path: "phone"))
        try macs.add(TwoMacs.two)
        await r.drain()
        XCTAssertEqual(try Data(contentsOf: folder.appending(path: "phone")), before)
        XCTAssertEqual(r.names().count, 2)
        XCTAssertEqual(macs.all[0].taskDraft, "Aufgabe")
        r.greet(TwoMacs.one, [r.card()])
        XCTAssertTrue(macs.isUnread("term_a"))
    }

    func testForgettingOneLeavesTheOther() async throws {
        let r = rig(), macs = try await r.both(), second = macs.sessions[1].id
        macs.conversation(second).draft = "bleibt"
        await r.drain()
        macs.forget(macs.all[0])
        await r.drain()
        XCTAssertFalse(macs.several)
        XCTAssertEqual(macs.pairedAddress, TwoMacs.two)
        XCTAssertEqual(macs.sessions.map(\.id), [second], "Still under the same id, for its draft")
        XCTAssertEqual(macs.conversation(second).draft, "bleibt")
        XCTAssertEqual(r.names().count, 1)
        XCTAssertFalse(r.names().contains("HerdrLink2"))
        XCTAssertFalse(r.socket(TwoMacs.two).ended)
        XCTAssertTrue(r.socket(TwoMacs.one).ended)
        // One more takes the free place, and nobody gets the sessions of somebody else.
        try macs.add(TwoMacs.three)
        await r.drain()
        r.greet(TwoMacs.three, [r.card("term_a", "drei")])
        XCTAssertEqual(Set(macs.sessions.map(\.id)), ["term_a", second])
        XCTAssertEqual(macs.conversation("term_a").draft, "")
        let again = r.make()
        macs.scene(.background)
        await r.drain()
        XCTAssertEqual(Set(again.all.compactMap(\.pairedAddress)), [TwoMacs.two, TwoMacs.three])
    }

    func testTheLastOneLeavesAnEmptyPhone() async throws {
        let r = rig(), macs = try await r.both()
        macs.forget(macs.all[1])
        macs.forget(macs.all[0])
        await r.drain()
        XCTAssertFalse(macs.isPaired)
        XCTAssertTrue(r.names().isEmpty)
        try macs.pair(TwoMacs.one)
        await r.drain()
        XCTAssertEqual(r.names(), ["HerdrLink2"])
    }

    func testTheSameAddressIsNotAddedTwice() async throws {
        let r = rig(), macs = try await r.both()
        XCTAssertTrue(try macs.add(TwoMacs.two) === macs.all[1])
        XCTAssertEqual(macs.all.count, 2)
        XCTAssertThrowsError(try macs.add("192.168.1.2"))
        XCTAssertEqual(macs.all.count, 2)
    }

    /// A folder that cannot be read is no Mac, and nobody deletes it.
    func testAFolderThatCannotBeReadIsLeftAlone() async throws {
        let r = rig()
        _ = try await r.both()
        let broken = r.root.appending(path: "HerdrLink2-mac-1")
        try FileManager.default.createDirectory(at: broken, withIntermediateDirectories: true)
        try Data("not json".utf8).write(to: broken.appending(path: "phone"))
        let again = r.make()
        await r.drain()
        XCTAssertEqual(again.all.count, 2)
        try again.add(TwoMacs.three)
        await r.drain()
        XCTAssertEqual(try String(contentsOf: broken.appending(path: "phone"), encoding: .utf8), "not json")
        XCTAssertEqual(again.all.count, 3)
    }

    func testFoldersAndPrefixes() throws {
        XCTAssertEqual(MacShelf.scope("HerdrLink2"), "")
        XCTAssertEqual(MacShelf.scope("HerdrLink2-mac-6ab1"), "m6ab1.")
        XCTAssertEqual(MacShelf.sorted(["HerdrLink2-mac-ff", "x", "HerdrLink2-fixture-9", "HerdrLink2-mac-100", "HerdrLink2", "HerdrLink2-mac-", "HerdrLink2-mac-../a"]),
                       ["HerdrLink2", "HerdrLink2-mac-ff", "HerdrLink2-mac-100"])
        let shelf = MacShelf(folders: { ["HerdrLink2", "HerdrLink2-mac-10"] }, make: { _ in fatalError() }, now: { Date(timeIntervalSince1970: 16) })
        XCTAssertEqual(try shelf.next(besides: ["HerdrLink2-mac-11"]), "HerdrLink2-mac-12", "Never one that is there")
    }

    /// The only record cannot be read. Its folder is closed: nobody writes there, nobody deletes it.
    func testAFolderThatCannotBeReadIsNeverTouched() async throws {
        let r = rig(), folder = r.root.appending(path: "HerdrLink2"), file = folder.appending(path: "phone"), words = Data("broken, but somebody's words".utf8)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try words.write(to: file)
        let macs = r.make()
        for _ in 0..<50 where macs.isLoading { await r.drain() }
        XCTAssertFalse(macs.isPaired)
        XCTAssertFalse(macs.isLoading)
        try macs.pair(TwoMacs.one)
        await r.drain()
        XCTAssertEqual(macs.pairedAddress, TwoMacs.one)
        XCTAssertEqual(try Data(contentsOf: file), words)
        XCTAssertFalse(macs.front.scope.isEmpty, "In a folder of its own")
        AppModel(store: macs, options: LaunchOptions([])).forget()
        await r.drain()
        XCTAssertEqual(try Data(contentsOf: file), words, "Somebody else was forgotten")
        XCTAssertEqual(r.names(), ["HerdrLink2"])
    }

    /// A phone that was still locked: the record is there a moment later, and its Mac comes back.
    func testARecordIsReadAgainWhenTheAppComesToTheFront() async throws {
        let r = rig(), file = r.root.appending(path: "HerdrLink2/phone")
        try await r.both().scene(.background)
        await r.drain()
        let good = try Data(contentsOf: file)
        try Data("?".utf8).write(to: file)
        let macs = r.make(), app = AppModel(store: macs, options: LaunchOptions([]))
        await r.drain()
        XCTAssertEqual(macs.all.map(\.pairedAddress), [TwoMacs.two])
        app.router.open(try XCTUnwrap(macs.sessions.first).id)
        let era = app.era, open = app.router.route.session
        try good.write(to: file)
        macs.scene(.active)
        await r.drain()
        app.pairingChanged()
        XCTAssertEqual(macs.all.map(\.pairedAddress), [TwoMacs.one, TwoMacs.two], "In its old place")
        XCTAssertEqual(app.era, era, "Nothing that is open is disturbed")
        XCTAssertEqual(app.router.route.session, open)
    }

    /// It was paired again before its old folder could be read. The old one has the words.
    func testTheSameMacIsNotThereTwiceAfterwards() async throws {
        for written in [false, true] {
            let r = rig(), folder = r.root.appending(path: "HerdrLink2"), file = folder.appending(path: "phone")
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("?".utf8).write(to: file)
            let macs = r.make()
            await r.drain()
            try macs.pair(TwoMacs.one)
            await r.drain()
            if written { macs.front.taskDraft = "neu" }
            let old = try JSONEncoder().encode(PhoneRecord(address: TwoMacs.one, drafts: ["term_a": "alt"]))
            try old.write(to: file)
            macs.scene(.active)
            await r.drain()
            XCTAssertEqual(macs.all.count, 1)
            XCTAssertEqual(macs.conversation("term_a").draft, written ? "" : "alt")
            XCTAssertEqual(macs.front.taskDraft, written ? "neu" : "")
            XCTAssertTrue(try String(contentsOf: file, encoding: .utf8).contains("alt"), "Also when it has to wait")
            XCTAssertEqual(r.sockets[TwoMacs.one]?.filter { !$0.ended }.count, 1, "One connection")
            guard written else { continue }
            // Whatever changes on the phone, and after the next start: the one that waits stays quiet.
            macs.front.phone.connectionWay = .builtIn
            macs.front.phone.connectionWay = .external
            macs.scene(.background)
            await r.drain()
            XCTAssertEqual(r.sockets[TwoMacs.one]?.filter { !$0.ended }.count, 1)
            let count = r.sockets[TwoMacs.one]?.count ?? 0, again = r.make()
            await r.drain()
            XCTAssertEqual(again.all.count, 1)
            XCTAssertEqual(again.front.taskDraft, "neu", "The same one as before")
            XCTAssertEqual(r.sockets[TwoMacs.one]?.dropFirst(count).filter { !$0.ended }.count, 1)
            // Forgetting this Mac means both of its folders.
            again.forget()
            XCTAssertTrue(r.names().isEmpty)
        }
    }

    func testPairingAgainKeepsTheNameAndMarksOfARecoveredJournal() async throws {
        let r = rig(), folder = r.root.appending(path: MacShelf.first), file = folder.appending(path: "phone")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data("?".utf8).write(to: file)
        let macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        await r.drain()
        let fresh = macs.front
        fresh.taskDraft = "keep"
        macs.scene(.background)
        await r.drain()
        XCTAssertEqual(try Data(contentsOf: file), Data("?".utf8))
        let card = r.card(), key = card.readKey(card.key)
        let old = PhoneRecord(address: TwoMacs.one, name: "desk", read: [key: "old", "term_b": "seen"])
        try JSONEncoder().encode(old).write(to: file)
        macs.scene(.active)
        await r.drain()
        XCTAssertEqual(macs.all.count, 1)
        XCTAssertEqual(macs.front.name, "desk")
        let again = r.make()
        await r.drain()
        XCTAssertEqual(again.front.taskDraft, "keep")
        XCTAssertEqual(again.front.name, "desk")
        var other = r.card("term_b")
        other.key = nil
        r.greet(TwoMacs.one, [card, other])
        XCTAssertTrue(again.isUnread(again.front.scope + card.id))
        XCTAssertTrue(again.isUnread(again.front.scope + other.id))
        await r.drain()
    }

    func testFailedTwinMergeLeavesTheOriginalJournalIntact() throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one, name: "desk", read: ["term_a": "old"])
        b.record = PhoneRecord(address: TwoMacs.one, taskDraft: "keep")
        b.failWrites = true
        let macs = onDisks(r, [a, b])
        XCTAssertEqual(macs.all.count, 1)
        XCTAssertEqual(macs.front.taskDraft, "keep")
        XCTAssertEqual(a.record?.name, "desk")
        XCTAssertEqual(a.record?.read["term_a"], "old")
        b.failWrites = false
        macs.scene(.background)
        XCTAssertEqual(b.record?.name, "desk")
        XCTAssertEqual(b.record?.read["m1.term_a"], "old")
        let again = onDisks(r, [a, b])
        XCTAssertEqual(again.front.name, "desk")
        XCTAssertEqual(b.record?.read["m1.term_a"], "old")
    }

    func testNewerTwinKeepsItsChoicesAndFillsEmptyMarks() throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one, name: "old", read: ["term_a": "seen", "term_b": "before"],
                               unmarkedKeys: ["conversation codex old"])
        b.record = PhoneRecord(address: TwoMacs.one, name: "new", read: ["m1.term_a": "", "m1.term_b": "after"])
        let macs = onDisks(r, [a, b])
        XCTAssertEqual(macs.front.name, "new")
        XCTAssertEqual(b.record?.read, ["m1.term_a": "seen", "m1.term_b": "after"])
        XCTAssertEqual(b.record?.unmarkedKeys, ["conversation codex old"])
    }

    func testANewFolderIsNeverOneThatIsThere() throws {
        let shelf = MacShelf(folders: { [] }, make: { _ in fatalError() }, isTaken: { $0 != "HerdrLink2-mac-12" }, now: { Date(timeIntervalSince1970: 16) })
        XCTAssertEqual(try shelf.next(besides: []), "HerdrLink2-mac-12", "Also when the folders could not be listed")
        XCTAssertThrowsError(try MacShelf(folders: { [] }, make: { _ in fatalError() }, isTaken: { _ in true }).next(besides: []), "Nobody can tell what is free")
        XCTAssertFalse(ProtectedDisk.mayExist(URL(fileURLWithPath: "/tmp/" + UUID().uuidString)))
        XCTAssertTrue(ProtectedDisk.mayExist(URL(fileURLWithPath: "/tmp/" + String(repeating: "x", count: 300))), "A question that failed is no answer")
    }

    /// Two that lie on disks of the test.
    private func onDisks(_ r: TwoMacs, _ disks: [TestDisk], connect: @escaping (String) -> Void = { _ in }) -> Macs {
        let phone = PhoneSettings(defaults: r.defaults), clock = r.clock, names = ["HerdrLink2", "HerdrLink2-mac-1", "HerdrLink2-mac-2"]
        return Macs(MacShelf(folders: { Array(names.prefix(disks.count)) }) { name in
            AppStore(clock: clock, path: TestPath(), disk: disks[names.firstIndex(of: name) ?? 0], phone: phone, scope: MacShelf.scope(name), jitter: { 0 }) { mac in
                connect(mac.address)
                return TestChannel()
            }
        })
    }

    /// At every moment at least one disk has it.
    func testATextThatMovesIsNeverInNoPlace() async throws {
        let r = rig(), a = TestDisk(), b = TestDisk(), c = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one, taskDraft: "wichtig")
        b.record = PhoneRecord(address: TwoMacs.two)
        c.record = PhoneRecord(address: TwoMacs.three, taskDraft: "anderes")
        let macs = onDisks(r, [a, b, c]), launches = Launches(store: macs, defaults: r.defaults)
        b.failWrites = true
        launches.turn(to: macs.all[1])
        XCTAssertEqual(a.record?.taskDraft, "wichtig", "The other one could not keep it")
        XCTAssertEqual(macs.all[0].taskDraft, "wichtig")
        b.failWrites = false
        launches.turn(to: macs.all[0])
        for disk in [a, b, c] { disk.holdWrites = true }
        for step in [1, 0, 2, 1, 2, 0, 1] {
            launches.turn(to: macs.all[step])
            XCTAssertEqual([a, b, c].compactMap { $0.record?.taskDraft }.sorted(), ["anderes", "wichtig"], "Without waiting for anything")
            XCTAssertEqual(macs.all.map(\.taskDraft).filter { !$0.isEmpty }.sorted(), ["anderes", "wichtig"])
        }
        XCTAssertEqual(c.record?.taskDraft, "anderes", "Two texts are never made one")
    }

    func testInterruptedTaskMoveKeepsBothEditsWhenSwitchingOrMoving() throws {
        for explicit in [false, true] {
            let r = rig(), a = TestDisk(), b = TestDisk()
            a.record = PhoneRecord(address: TwoMacs.one, taskDraft: "first", taskID: "task")
            b.record = PhoneRecord(address: TwoMacs.two)
            let macs = onDisks(r, [a, b]), launches = Launches(store: macs, defaults: r.defaults)
            a.failWrites = true
            launches.turn(to: macs.all[1])
            a.failWrites = false
            launches.draft += " edit"
            r.clock.advance(400)
            launches.bring(try XCTUnwrap(launches.others.first))
            XCTAssertEqual(launches.draft, "first")
            if explicit { launches.move(to: macs.all[1]) } else { launches.turn(to: macs.all[1]) }
            XCTAssertEqual(launches.draft, explicit ? "first" : "first edit")
            let cold = onDisks(r, [a, b])
            let tasks = cold.all.flatMap { [$0.task].compactMap { $0 } + $0.otherTasks }
            XCTAssertEqual(tasks.map(\.text).sorted(), ["first", "first edit"])
            XCTAssertEqual(Set(tasks.map(\.id)).count, 2)
        }
    }

    func testWalkedFoldersAreClearedWhenLeavingAMacOrForgettingAll() throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one)
        b.record = PhoneRecord(address: TwoMacs.two)
        let macs = onDisks(r, [a, b]), launches = Launches(store: macs, defaults: r.defaults)
        let other = macs.all[1].scope
        launches.walked = ["": "~/first", other: "~/second"]
        launches.leave(macs.front)
        XCTAssertEqual(launches.walked, [other: "~/second"])
        launches.forget()
        XCTAssertTrue(launches.walked.isEmpty)
    }

    func testFolderDiscoveryDoesNotDelayTheFirstRecordOrAllowAnotherPairing() throws {
        let a = Rig(), b = Rig()
        a.disk.record = PhoneRecord(address: TwoMacs.one)
        a.disk.snapshot = InboxCache(address: TwoMacs.one, sessions: [a.card()])
        b.disk.record = PhoneRecord(address: TwoMacs.two)
        var listed: (@MainActor ([String]) -> Void)?
        let macs = Macs(MacShelf(folders: { XCTFail("Synchronous listing"); return [] }, discover: { listed = $0 }) {
            $0 == MacShelf.first ? a.make() : b.make()
        })
        XCTAssertTrue(macs.isLoading)
        XCTAssertTrue(macs.isRestoring)
        XCTAssertEqual(macs.sessions, [a.card()])
        XCTAssertThrowsError(try macs.pair(TwoMacs.two))
        XCTAssertThrowsError(try macs.add(TwoMacs.two))
        XCTAssertTrue(b.sockets.isEmpty)
        listed?([MacShelf.first, "HerdrLink2-mac-1"])
        XCTAssertEqual(macs.all.count, 2)
        XCTAssertEqual(a.sockets.count, 1)
        XCTAssertEqual(b.sockets.count, 1)
        XCTAssertFalse(macs.isLoading)
    }

    func testWideStartRestoresTheSecondMacInEitherOrder() {
        for first in [0, 1] {
            let r = rig(), a = TestDisk(), b = TestDisk()
            let saved = "m1.term_a", point = ReturnPoint(session: saved, terminal: true, at: r.clock.now, share: 0.6)
            a.record = PhoneRecord(address: TwoMacs.one)
            b.record = PhoneRecord(address: TwoMacs.two, focus: saved)
            a.snapshot = InboxCache(address: TwoMacs.one, sessions: [r.card()], inboxAt: r.clock.now)
            b.snapshot = InboxCache(address: TwoMacs.two, sessions: [r.card(saved)], inboxAt: r.clock.now)
            let disks = [a, b]
            for disk in disks { disk.holdLoad = true }
            let macs = onDisks(r, disks), app = AppModel(store: macs, options: LaunchOptions([]))
            app.pane(.inbox).mode = .pair
            disks[first].finishLoad?()
            XCTAssertTrue(macs.isLoading)
            if macs.focus == saved { app.restored(point, now: r.clock.now) }
            app.router.adapt(to: .pair)
            disks[1 - first].finishLoad?()
            XCTAssertFalse(macs.isLoading)
            app.restored(point, now: r.clock.now)
            XCTAssertEqual(app.router.route.session, saved)
            XCTAssertTrue(app.router.route.terminal)
            XCTAssertEqual(app.router.route.share, 0.6)
            XCTAssertFalse(app.router.isAutomatic)
            XCTAssertTrue(macs.front === macs.all[1])
            app.router.open("term_a")
            app.restored(point, now: r.clock.now)
            app.router.adapt(to: .pair)
            XCTAssertEqual(app.router.route.session, "term_a")
        }
    }

    func testBothColumnsChooseTheOldestReachableRequest() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        var old = r.card("term_a", "older", .needsYou), new = r.card("term_a", "newer", .needsYou)
        old.stateAt = r.clock.now.linkMilliseconds - 720_000
        new.stateAt = r.clock.now.linkMilliseconds - 180_000
        r.greet(TwoMacs.one, [new])
        try macs.add(TwoMacs.two)
        await r.drain()
        let early = Router(store: macs)
        early.adapt(to: .pair)
        XCTAssertEqual(early.route.session, new.id)
        r.greet(TwoMacs.two, [old])
        early.follow(macs.sessions)
        XCTAssertEqual(early.route.session, macs.all[1].sessions.first?.id)
        early.adapt(to: .single)
        for reversed in [false, true] {
            r.socket(TwoMacs.one).inbox([reversed ? old : new])
            r.socket(TwoMacs.two).inbox([reversed ? new : old])
            let router = Router(store: macs)
            let first = try XCTUnwrap(InboxDigest(macs.sessions).waiting.first)
            XCTAssertEqual(first.title, "older")
            router.adapt(to: .pair)
            XCTAssertEqual(router.route.session, first.id)
            router.adapt(to: .single)
            let chosen = try XCTUnwrap(macs.sessions.first { $0.id != first.id })
            router.open(chosen.id)
            router.follow(macs.sessions)
            router.adapt(to: .pair)
            XCTAssertEqual(router.route.session, chosen.id)
            router.back()
        }
        r.socket(TwoMacs.one).closed?(nil)
        let router = Router(store: macs)
        router.adapt(to: .pair)
        XCTAssertEqual(router.route.session, macs.all[1].sessions.first?.id)
    }

    func testAnAutomaticPreviewStaysAfterTheFirstInboxes() async throws {
        let r = rig(), macs = try await r.both(), router = Router(store: macs)
        router.adapt(to: .pair)
        let preview = try XCTUnwrap(router.route.session)
        XCTAssertTrue(router.isAutomatic)
        r.socket(TwoMacs.one).inbox([r.card("term_a", "eins", .needsYou)])
        router.follow(macs.sessions)
        XCTAssertEqual(router.route.session, preview)
        // A reconnect does not start another round of first inboxes.
        router.adapt(to: .single)
        r.socket(TwoMacs.one).inbox([r.card()])
        r.socket(TwoMacs.one).closed?(nil)
        r.socket(TwoMacs.two).inbox([r.card("term_a", "zwei", .working)])
        router.adapt(to: .pair)
        let again = try XCTUnwrap(router.route.session)
        r.greet(TwoMacs.one, [r.card("another", "older", .needsYou)])
        XCTAssertTrue(macs.all[0].hasFreshInbox)
        router.follow(macs.sessions)
        XCTAssertEqual(router.route.session, again)
    }

    func testAnEmptyLastInboxAlsoSettlesTheAutomaticPreview() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        r.greet(TwoMacs.one, [r.card()])
        try macs.add(TwoMacs.two)
        await r.drain()
        let app = AppModel(store: macs, options: LaunchOptions([]))
        app.router.adapt(to: .pair)
        XCTAssertEqual(app.router.route.session, "term_a")
        // No change of rows for RootView to report.
        r.greet(TwoMacs.two, [])
        await r.drain()
        r.socket(TwoMacs.two).inbox([r.card("term_b", "late", .needsYou)])
        app.router.follow(macs.sessions)
        XCTAssertEqual(app.router.route.session, "term_a")
    }

    func testAnAutomaticPreviewHasTenSecondsForTheLastInbox() async throws {
        for delay in [9_999, 10_000] {
            let r = rig(), macs = r.make()
            await r.drain()
            try macs.pair(TwoMacs.one)
            r.greet(TwoMacs.one, [r.card()])
            try macs.add(TwoMacs.two)
            await r.drain()
            r.socket(TwoMacs.two).welcome()
            let router = Router(store: macs)
            router.adapt(to: .pair)
            XCTAssertEqual(router.route.session, "term_a")
            r.clock.advance(delay)
            var late = r.card("term_b", "late", .needsYou)
            late.stateAt = 2
            r.socket(TwoMacs.two).inbox([late])
            router.follow(macs.sessions)
            let other = try XCTUnwrap(macs.all[1].sessions.first?.id)
            let expected = delay < 10_000 ? other : "term_a"
            XCTAssertEqual(router.route.session, expected)
            r.socket(TwoMacs.one).inbox([r.card(), r.card("another", "older", .needsYou)])
            router.follow(macs.sessions)
            XCTAssertEqual(router.route.session, expected)
            XCTAssertTrue(router.isAutomatic)
            XCTAssertNil(macs.focus)
        }
    }

    func testFirstInboxAppearsWhileTheSecondRecordWaits() async throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one, focus: "term_a")
        a.snapshot = InboxCache(address: TwoMacs.one, sessions: [r.card()], inboxAt: r.clock.now,
                                feeds: ["term_a": SavedFeed(gen: "g", cursor: "c", items: [.init(id: "i1", kind: .assistant, text: "cached")], hasMore: false, turn: .idle)])
        b.record = PhoneRecord(address: TwoMacs.two, taskDraft: "keep")
        a.holdLoad = true
        b.holdLoad = true
        var connections: [String] = []
        let macs = onDisks(r, [a, b]) { connections.append($0) }
        let app = AppModel(store: macs, options: LaunchOptions([]))
        let previous = ReturnPoint.load()
        defer { if let previous { previous.save() } else { ReturnPoint.clear() } }
        ReturnPoint(session: "term_a", terminal: false, at: Date()).save()
        let host = UIHostingController(rootView: RootView(app: app))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        window.layoutIfNeeded()
        func hasShell(_ controller: UIViewController) -> Bool {
            controller is ShellController || controller.children.contains(where: hasShell)
        }
        XCTAssertFalse(hasShell(host))
        XCTAssertTrue(connections.isEmpty)
        a.finishLoad?()
        for _ in 0..<50 where !hasShell(host) || app.router.route.session == nil {
            try await Task.sleep(for: .milliseconds(20))
        }
        XCTAssertTrue(hasShell(host))
        XCTAssertTrue(macs.isLoading)
        XCTAssertEqual(app.router.route.session, "term_a")
        XCTAssertEqual(macs.sessions.map(\.title), [r.card().title])
        XCTAssertEqual(macs.conversation("term_a").items.first?.text, "cached")
        XCTAssertThrowsError(try macs.add(TwoMacs.two))
        XCTAssertThrowsError(try macs.pair(TwoMacs.two))
        XCTAssertEqual(macs.front.pairedAddress, TwoMacs.one)
        XCTAssertNil(macs.all[1].pairedAddress)
        XCTAssertEqual(macs.all[1].link, .none)
        XCTAssertEqual(b.saves, 0)
        XCTAssertEqual(connections, [TwoMacs.one])
        b.finishLoad?()
        XCTAssertEqual(connections, [TwoMacs.one, TwoMacs.two])
        XCTAssertFalse(macs.isLoading)
        XCTAssertEqual(macs.all[1].taskDraft, "keep")
        await Task.yield()
        XCTAssertEqual(app.router.route.session, "term_a")
    }

    func testNobodyWritesIntoAMacThatIsStillBeingRead() async throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one, taskDraft: "von eins")
        b.record = PhoneRecord(address: TwoMacs.two, taskDraft: "von zwei")
        b.holdLoad = true
        let macs = onDisks(r, [a, b])
        let launches = Launches(store: macs, defaults: r.defaults)
        XCTAssertTrue(macs.isLoading, "Nothing is shown yet")
        launches.turn(to: macs.all[1])
        XCTAssertEqual(launches.draft, "von eins")
        XCTAssertThrowsError(try macs.add(TwoMacs.two), "It may be the one that is still coming")
        XCTAssertEqual(macs.all.count, 2)
        // Even so nothing would be lost.
        macs.all[1].taskDraft = "früh"
        b.finishLoad?()
        XCTAssertFalse(macs.isLoading)
        XCTAssertEqual(macs.all[1].taskDraft, "von zwei\nfrüh")
        XCTAssertEqual(b.record?.taskDraft, "von zwei\nfrüh", "And on disk")
    }

    /// The demo begins before the folder was read, and ends while another Mac is there.
    func testTheDemoNeverLeavesAnEmptyScreen() async throws {
        let r = rig(), a = TestDisk(), b = TestDisk()
        a.record = PhoneRecord(address: TwoMacs.one)
        b.record = PhoneRecord(address: TwoMacs.two)
        a.holdLoad = true
        let macs = onDisks(r, [a, b]), launches = Launches(store: macs, defaults: r.defaults)
        XCTAssertTrue(macs.isLoading)
        macs.startDemo(latency: .zero)
        XCTAssertFalse(macs.isLoading)
        macs.endDemo()
        XCTAssertFalse(macs.isLoading)
        XCTAssertTrue(launches.mac === macs.all[1], "Not the one that is still being read")
        a.finishLoad?()
        XCTAssertEqual(macs.all.compactMap(\.pairedAddress).count, 2)
    }

    /// The address is changed before the empty folder was even looked at.
    func testOneThatIsWithdrawnAtOnceDoesNotComeBack() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        let app = AppModel(store: macs, options: LaunchOptions([]))
        let wrong = try macs.add(TwoMacs.two)
        XCTAssertTrue(wrong.isRestoring)
        app.withdraw(wrong)
        await r.drain()
        XCTAssertEqual(macs.all.count, 1)
        XCTAssertNil(r.sockets[TwoMacs.two])
        XCTAssertEqual(r.names(), ["HerdrLink2"])
    }

    /// Only its address is known, but the user has written something for it.
    func testWordsForAMacThatNeverAnsweredAreNotThrownAway() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        let app = AppModel(store: macs, options: LaunchOptions([]))
        XCTAssertTrue(app.isFirstContact)
        macs.front.taskDraft = "Aufgabe"
        XCTAssertFalse(app.isFirstContact, "The way to change the address deletes without a question")
    }

    // MARK: One is away

    func testAMessageWaitsForItsOwnMac() async throws {
        let r = rig(), macs = try await r.both(), id = macs.sessions[1].id
        r.socket(TwoMacs.two).closed?(nil)
        XCTAssertFalse(macs.of(id).accepts)
        XCTAssertTrue(macs.of("term_a").accepts, "The other one goes on")
        if case .online = macs.bestLink {} else { XCTFail("One Mac answers") }
        let chat = macs.conversation(id)
        chat.draft = "später"
        chat.send(.submit)
        await r.drain()
        XCTAssertTrue(r.socket(TwoMacs.one).sent("send").isEmpty)
        r.clock.advance(20_000)
        r.greet(TwoMacs.two, [r.card("term_a", "zwei")])
        await r.drain()
        XCTAssertEqual(r.socket(TwoMacs.two).sent("send").map(\.text), ["später"])
        XCTAssertTrue(r.socket(TwoMacs.one).sent("send").isEmpty)
    }

    func testWordsAboutOneOfSeveral() {
        let at = Date(timeIntervalSince1970: 1_790_000_000)
        XCTAssertNil(MacWords.trouble("Mini", .online(.init(kind: .direct, rtt: 9)), waits: false, isLate: true, at: at, storage: nil))
        XCTAssertNil(MacWords.trouble("Mini", .waiting(since: at), waits: false, isLate: false, at: at, storage: nil), "A short outage is no news")
        XCTAssertEqual(MacWords.trouble("Mini", .waiting(since: at), waits: false, isLate: true, at: nil, storage: nil), "Mini 连不上")
        XCTAssertEqual(MacWords.trouble("Mini", .waiting(since: at), waits: true, isLate: false, at: nil, storage: nil), "Mini 上的 Herdr 没有回应")
        XCTAssertEqual(MacWords.trouble("Mini", .refused(""), waits: false, isLate: false, at: nil, storage: nil), "Mini 还没有允许这台手机")
    }

    // MARK: The app around it

    func testOneMoreMacChangesNothingThatIsOpen() async throws {
        let r = rig(), macs = r.make()
        await r.drain()
        try macs.pair(TwoMacs.one)
        r.greet(TwoMacs.one, [r.card()])
        let app = AppModel(store: macs, options: LaunchOptions([]))
        app.router.open("term_a")
        let era = app.era
        try macs.add(TwoMacs.two)
        app.pairingChanged()
        await r.drain()
        app.pairingChanged()
        XCTAssertEqual(app.era, era)
        XCTAssertEqual(app.router.route.session, "term_a")
        XCTAssertFalse(app.isFirstContact, "The list stays while the new one is asked")
        app.withdraw(macs.all[1])
        app.pairingChanged()
        XCTAssertEqual(app.era, era, "Nothing was said with it")
        XCTAssertEqual(app.router.route.session, "term_a")
        app.forget(macs.all[0])
        XCTAssertGreaterThan(app.era, era)
        XCTAssertNil(app.router.route.session)
    }

    func testTheOpenSessionDecidesWhichMacIsMeant() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), second = macs.sessions[1].id
        app.router.open("term_a")
        XCTAssertTrue(app.current === macs.all[0])
        app.router.open(second)
        XCTAssertTrue(app.current === macs.all[1])
        XCTAssertTrue(macs.front === macs.all[1])
        XCTAssertEqual(macs.focus, second)
        XCTAssertNil(macs.all[0].focus, "Only one is open in the whole app")
        XCTAssertEqual(r.socket(TwoMacs.one).sent("feed.close").map(\.id), ["term_a"])
        r.socket(TwoMacs.two).closed?(nil)
        XCTAssertFalse(app.canAct(second))
        XCTAssertTrue(app.canAct("term_a"))
        app.router.back()
        XCTAssertNil(macs.focus)
    }

    /// The ports and pages of one Mac are never those of the other.
    func testPagesComeFromTheMacOfTheirSession() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), second = macs.sessions[1].id
        app.router.open("term_a")
        let site = try XCTUnwrap(URL(string: "http://localhost:3000"))
        XCTAssertTrue(app.router.openPage(site, from: "term_a", over: .session))
        for _ in 0..<20 { await Task.yield() }
        XCTAssertEqual(r.socket(TwoMacs.one).sent("web.watch").last?.on, true)
        let page = try XCTUnwrap(app.router.pages.current)
        app.router.open(second)
        XCTAssertEqual(r.socket(TwoMacs.one).sent("web.watch").last?.on, false, "The one that was watched is told")
        XCTAssertEqual(macs.webLease?.address, TwoMacs.two)
        XCTAssertTrue(app.router.openPage(site, from: second, over: .session))
        XCTAssertFalse(app.router.pages.current === page, "The same address on another Mac is another page")
        for _ in 0..<20 { await Task.yield() }
        XCTAssertEqual(r.socket(TwoMacs.two).sent("web.watch").last?.on, true)
        guard case .local? = app.router.pages.link(try XCTUnwrap(URL(string: "http://reise-macbook.local:8080")), session: second)?.address else { return XCTFail("Its own name is known") }
        app.router.pages.forget()
    }

    func testANewTaskStartsOnTheMacThatWasChosen() async throws {
        let r = rig(), macs = try await r.both(), launches = Launches(store: macs, defaults: r.defaults), app = AppModel(store: macs, options: LaunchOptions([]))
        XCTAssertTrue(launches.mac === macs.all[0])
        launches.draft = "Bitte aufräumen"
        launches.turn(to: macs.all[1])
        XCTAssertEqual(launches.draft, "Bitte aufräumen", "What was written goes along")
        XCTAssertEqual(macs.all[0].taskDraft, "")
        let folder = Launches.Folder(try XCTUnwrap(macs.all[1].sessions.first))
        launches.agent = .codex
        XCTAssertNil(launches.start(.codex, in: folder, app: app))
        await r.drain()
        let launch = try XCTUnwrap(r.socket(TwoMacs.two).sent("launch").first)
        XCTAssertEqual(launch.ref, "term_a")
        XCTAssertEqual(launch.text, "Bitte aufräumen")
        XCTAssertTrue(r.socket(TwoMacs.one).sent("launch").isEmpty)
        XCTAssertEqual(launches.running.map(\.mac), ["Reise MacBook"])
        XCTAssertTrue(Launches(store: macs, defaults: r.defaults).mac === macs.all[1], "The next one starts there as well")
        launches.turn(to: macs.all[0])
        XCTAssertNil(launches.lastFolder, "Every Mac has its last folder")
    }

    func testTheOtherMacDoesNotLockTheCardsOfThisOne() async throws {
        let r = rig(), macs = try await r.both(), decisions = Decisions(store: macs)
        let spot = AnswerGate.Spot(session: "term_a", place: .inbox), other = AnswerGate.Spot(session: macs.sessions[1].id, place: .inbox)
        let here = CardWatch(), there = CardWatch()
        decisions.register(here, at: spot)
        decisions.register(there, at: other)
        for _ in 0..<5 { await Task.yield() }
        let picture = AnswerGate.Picture(prompt: Prompt(id: "p", fp: "f", kind: .approval, title: "", detail: nil, options: [], freeText: false, assurance: .checked), place: .zero)
        decisions.gate.painted(picture, at: spot, now: 1)
        decisions.gate.painted(picture, at: other, now: 1)
        r.socket(TwoMacs.two).closed?(nil)
        for _ in 0..<20 { await Task.yield() }
        XCTAssertTrue(decisions.gate.isOpen(spot, now: 100))
        XCTAssertFalse(decisions.gate.isOpen(other, now: 100))
    }

    func testOldConversationsOfOneMacAtATime() async throws {
        let r = rig(), macs = try await r.both(), history = History(store: macs)
        for address in [TwoMacs.one, TwoMacs.two] { r.greet(address, [r.card()], features: ["history"]) }
        history.show(in: .inbox)
        await r.drain()
        for _ in 0..<20 { await Task.yield() }
        XCTAssertEqual(r.socket(TwoMacs.one).sent("history.list").count, 1)
        history.look(at: macs.all[1])
        for _ in 0..<20 { await Task.yield() }
        let asked = try XCTUnwrap(r.socket(TwoMacs.two).sent("history.list").first)
        var answer = HostMessage(type: "history", nonce: asked.nonce)
        var chat = PastChat(ref: "r2", agent: .claude, title: "Zwei", at: 1, folder: "f")
        chat.open = "term_a"
        answer.chats = [chat]
        r.socket(TwoMacs.two).emit(answer)
        for _ in 0..<20 { await Task.yield() }
        XCTAssertEqual(history.chats.map(\.title), ["Zwei"])
        XCTAssertEqual(history.chats.first?.open, macs.sessions[1].id, "Open there leads to the session there")
        XCTAssertTrue(macs.all[0].keptHistory.isEmpty)
    }

    func testANameOfItsOwnAndTwoThatAreCalledTheSame() async throws {
        let r = rig(), macs = try await r.both()
        r.socket(TwoMacs.two).closed?(nil)
        r.clock.advance(20_000)
        r.greet(TwoMacs.two, [r.card()], host: "Studio-Mac")
        XCTAssertEqual(macs.all.map(macs.title), ["Studio Mac 1", "Studio Mac 2"])
        for card in macs.sessions { XCTAssertEqual(macs.card(card.id), card) }
        macs.all[1].rename(to: "  Reise  ")
        XCTAssertEqual(macs.all.map(macs.title), ["Studio Mac", "Reise"])
        for card in macs.sessions { XCTAssertEqual(macs.card(card.id), card) }
        macs.all[1].rename(to: "")
        XCTAssertEqual(macs.all[1].title, "Studio Mac")
    }

    /// The task failed on the second Mac while a session of the first is open beside the list.
    func testATextThatCameBackStaysWithItsMac() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), launches = app.launches
        launches.turn(to: macs.all[1])
        launches.draft = "Nur dort"
        let folder = Launches.Folder(try XCTUnwrap(macs.all[1].sessions.first))
        XCTAssertNil(launches.start(.codex, in: folder, app: app))
        await r.drain()
        let sent = try XCTUnwrap(r.socket(TwoMacs.two).sent("launch").first)
        r.socket(TwoMacs.two).emit(HostMessage(type: "result", nonce: sent.nonce, status: "rejected", code: "no_agent", message: "Nicht da"))
        await r.drain()
        app.router.open("term_a")
        let owner = try XCTUnwrap(launches.take(try XCTUnwrap(launches.problems.first)))
        XCTAssertTrue(owner === macs.all[1])
        launches.begin(on: owner, from: macs.focus)
        XCTAssertTrue(launches.mac === macs.all[1])
        XCTAssertEqual(launches.draft, "Nur dort")
        launches.begin(on: nil, from: macs.focus)
        XCTAssertTrue(launches.mac === macs.all[1], "A text that waits stays on the Mac that it was written for")
        launches.draft = ""
        launches.begin(on: nil, from: macs.focus)
        XCTAssertTrue(launches.mac === macs.all[0], "The next time the open session counts again")
        for key in ["lastTaskMac", Launches.placeKey + "." + macs.all[1].scope, Launches.placeKey] { UserDefaults.standard.removeObject(forKey: key) }
    }

    /// The list was closed and shows another Mac when the answer comes.
    func testARefusalStaysWithItsMac() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), history = app.history
        let chat = PastChat(ref: "r9", agent: .claude, title: "Alt", at: 1, folder: "f")
        history.show(in: .inbox, of: macs.all[1])
        history.open(chat, app: app)
        await r.drain()
        let sent = try XCTUnwrap(r.socket(TwoMacs.two).sent("launch").first)
        history.close()
        history.show(in: .inbox, of: macs.all[0])
        XCTAssertNil(history.opening)
        r.socket(TwoMacs.two).emit(HostMessage(type: "result", nonce: sent.nonce, status: "rejected", code: "folder_gone", message: "weg"))
        await r.drain()
        for _ in 0..<20 { await Task.yield() }
        XCTAssertNil(history.refusal)
        XCTAssertTrue(r.socket(TwoMacs.one).sent("launch").isEmpty)
        XCTAssertEqual(launchTitles(app), ["Alt"], "The inbox says it")
    }

    private func launchTitles(_ app: AppModel) -> [String?] { app.launches.problems.map(\.title) }

    func testPagesOfTwoMacsShareNothing() async throws {
        let r = rig(), macs = try await r.both(), places = macs.all.map { WebPages.data(of: $0).identifier }
        XCTAssertEqual(Set(places.compactMap { $0 }).count, 2)
        await r.drain()
        let again = r.make()
        await r.drain()
        XCTAssertEqual(again.all.map { WebPages.data(of: $0).identifier }, places, "The same after every start")
        again.forget(again.all[0])
        let next = try again.add(TwoMacs.three)
        await r.drain()
        XCTAssertFalse(places.contains(WebPages.data(of: next).identifier), "The next one in that folder has nothing of it")
        // A phone from before there were several.
        let old = TestDisk()
        old.record = PhoneRecord(address: TwoMacs.one)
        XCTAssertTrue(WebPages.data(of: onDisks(r, [old]).front) === WKWebsiteDataStore.default(), "Logins from before stay")
    }

    /// Written with build 19, which did not say what a text is meant for.
    func testATextWithoutAPlanStaysOnItsMac() async throws {
        let r = rig(), macs = try await r.both(), launches = Launches(store: macs, defaults: r.defaults), second = macs.sessions[1].id
        launches.turn(to: macs.all[0])
        macs.all[0].taskDraft = "alt"
        XCTAssertNil(macs.all[0].taskPlan)
        launches.begin(on: nil, from: second)
        XCTAssertTrue(launches.mac === macs.all[0])
        XCTAssertEqual(launches.draft, "alt")
        XCTAssertEqual(macs.all[1].taskDraft, "")
        launches.begin(on: nil, from: second, isNamed: true)
        XCTAssertTrue(launches.mac === macs.all[0], "Only an own word moves it")
    }

    /// Words for another assistant lie in the panel of one Mac, and somebody looks at the draft of the other.
    func testTheOtherMacKeepsItsDraftAndTheWordsGo() async throws {
        let r = rig(), macs = try await r.both(), launches = Launches(store: macs, defaults: r.defaults)
        launches.turn(to: macs.all[0])
        launches.agent = .codex
        launches.draft = "mine"
        let place = Launches.Folder(try XCTUnwrap(macs.all[0].sessions.first))
        launches.mean(place)
        let kept = try XCTUnwrap(macs.all[0].taskPlan)
        XCTAssertNotNil(launches.handOn("go on", from: macs.sessions[1]))
        launches.begin(on: macs.all[1], from: macs.sessions[1].id)
        XCTAssertEqual(launches.agent, .claude)
        launches.turn(to: macs.all[0])
        XCTAssertEqual(launches.agent, .codex, "Before anything is saved")
        launches.mean(place)
        XCTAssertEqual(macs.all[0].taskPlan, kept)
        launches.end()
        XCTAssertEqual(macs.all[1].taskDraft, "", "Nobody has touched them")
        XCTAssertTrue(macs.all[1].otherTasks.isEmpty)
        XCTAssertEqual(launches.draft, "mine")
    }

    /// The same, but the words go along to a Mac where nothing waits.
    func testWordsThatWentAlongGoAsWell() async throws {
        let r = rig(), macs = try await r.both(), launches = Launches(store: macs, defaults: r.defaults)
        launches.turn(to: macs.all[1])
        launches.draft = "mine"
        XCTAssertNotNil(launches.handOn("go on", from: macs.sessions[1]))
        launches.begin(on: macs.all[1], from: macs.sessions[1].id)
        launches.turn(to: macs.all[0])
        XCTAssertEqual(launches.draft, "go on")
        launches.end()
        XCTAssertEqual(macs.all[0].taskDraft, "")
        XCTAssertEqual(macs.all[1].taskDraft, "mine", "The own one is back in its place")
        XCTAssertTrue(macs.all[1].otherTasks.isEmpty)
    }

    /// Opened without a choice. Another session comes to the front while somebody writes.
    func testAnOpenPanelKeepsItsMac() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([]))
        let before = UserDefaults.standard.string(forKey: "lastTaskMac")
        defer { UserDefaults.standard.set(before, forKey: "lastTaskMac") }
        app.launches.begin(on: nil, from: nil)
        let mac = app.launches.mac
        for card in macs.sessions { app.router.open(card.id); XCTAssertTrue(app.launches.mac === mac) }
    }

    /// The demo is only a visit.
    func testTheSessionIsThereAgainAfterTheDemo() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([]))
        app.router.open("term_a")
        await r.drain()
        app.startDemo(latency: 0)
        app.endDemo()
        await r.drain()
        XCTAssertEqual(macs.focus, "term_a")
    }

    /// What stood under the finger is what starts, whatever has opened meanwhile.
    func testAQuickStartGoesWhereItSaid() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([]))
        let plan = try XCTUnwrap(app.launches.quick)
        XCTAssertTrue(plan.words.contains("Studio Mac"))
        app.router.open(macs.sessions[1].id)
        XCTAssertTrue(app.launches.mac === macs.all[1])
        XCTAssertNil(app.launches.start(plan.kind, in: plan.folder, on: try XCTUnwrap(macs.all.first { $0.pairing == plan.pairing }), usesDraft: false, app: app))
        await r.drain()
        XCTAssertEqual(r.socket(TwoMacs.one).sent("launch").count, 1)
        XCTAssertTrue(r.socket(TwoMacs.two).sent("launch").isEmpty)
    }

    /// Stop first, then send, on the second Mac, and the demo comes in between.
    func testAMessageAfterAStopGoesOutBehindTheDemo() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), id = macs.sessions[1].id
        let two = r.socket(TwoMacs.two)
        app.router.open(id)
        two.snapshot("term_a", items: [])
        two.emit(HostMessage(type: "feed.delta", id: "term_a", gen: "g1", cursor: "c2", items: [], turn: .working))
        let chat = macs.conversation(id)
        chat.draft = "danach"
        XCTAssertTrue(app.actions.interrupt(try XCTUnwrap(macs.card(id)), with: chat))
        await r.drain()
        let stop = try XCTUnwrap(two.sent("stop").first)
        app.startDemo(latency: 0)
        two.result(stop)
        await r.drain()
        for _ in 0..<20 { await Task.yield() }
        await r.drain()
        XCTAssertEqual(two.sent("send").map(\.text), ["danach"])
        app.endDemo()
    }

    /// A terminal of the second Mac is open when the first one is forgotten.
    func testNothingStaysOpenOnAMacThatIsStillThere() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([])), id = macs.sessions[1].id
        app.router.open(id, terminal: true)
        macs.terminal(id).open(cols: 80, rows: 24)
        await r.drain()
        app.forget(macs.all[0])
        await r.drain()
        XCTAssertEqual(r.socket(TwoMacs.two).sent("term.close").map(\.id), ["term_a"])
        XCTAssertNil(macs.focus)
        XCTAssertNil(app.router.route.session)
    }

    /// The place of the first Mac is free again. The next one there has nothing of it.
    func testTheNextMacInTheSamePlaceStartsFresh() async throws {
        let r = rig(), macs = try await r.both(), launches = Launches(store: macs, defaults: r.defaults)
        launches.turn(to: macs.all[0])
        launches.engines.choose(EngineChoice(model: "comet"), for: .claude)
        XCTAssertNotNil(r.defaults.data(forKey: Engines.key))
        launches.leave(macs.all[0])
        macs.forget(macs.all[0])
        try macs.add(TwoMacs.three)
        await r.drain()
        XCTAssertEqual(macs.all.map(\.scope).filter(\.isEmpty).count, 1)
        XCTAssertNil(r.defaults.data(forKey: Engines.key))
        XCTAssertTrue(launches.mac === macs.front, "Not the one that only took the place")
    }

    func testAFileGoesOnWhenAnotherMacIsForgotten() async throws {
        let r = rig(), macs = try await r.both(), id = macs.sessions[1].id, desk = macs.of(id).desk
        let file = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString + ".txt")
        try Data("Text".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        desk.take([FileChoice(isPicture: false) { try? await Task.sleep(for: .milliseconds(60)); return try FileDesk.copy(file) }], for: id)
        Purge.run()
        macs.forget(macs.all[0])
        for _ in 0..<60 where desk.reading[id] != nil { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertNil(desk.reading[id], "No tile turns for ever")
        XCTAssertEqual(macs.files(in: id).count, 1)
        // And its own Mac may go as well.
        desk.take([FileChoice(isPicture: false) { try? await Task.sleep(for: .milliseconds(60)); return try FileDesk.copy(file) }], for: id)
        try macs.add(TwoMacs.three)
        await r.drain()
        macs.forget(macs.of(id))
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(macs.all.map(\.pairedAddress), [TwoMacs.three])
    }

    func testNothingIsKeptAliveByItself() async throws {
        weak var macs: Macs?
        weak var router: Router?
        await {
            let r = TwoMacs(), app = AppModel(store: r.make(), options: LaunchOptions([]))
            await r.drain()
            macs = app.store
            router = app.router
        }()
        for _ in 0..<50 where macs != nil { try await Task.sleep(for: .milliseconds(20)) }
        XCTAssertNil(macs)
        XCTAssertNil(router)
    }

    func testTheDemoShowsNoRealMac() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([]))
        app.startDemo(latency: 0)
        XCTAssertTrue(macs.isDemo)
        XCTAssertFalse(macs.several)
        XCTAssertFalse(macs.canAdd)
        XCTAssertFalse(macs.sessions.contains { $0.title == "zwei" })
        app.endDemo()
        await r.drain()
        XCTAssertEqual(macs.sessions.map(\.title), ["eins", "zwei"])
    }
}

extension MacsTests {
    func testPullWaitsForEveryMacEvenWhenOneTakesThreeSeconds() async throws {
        let r = rig(), macs = try await r.both(), app = AppModel(store: macs, options: LaunchOptions([]))
        let refresh = InboxRefresh(macs)
        app.reconnect()
        r.clock.advance(2100)
        XCTAssertEqual(refresh.result(), .pending)
        r.greet(TwoMacs.one, [r.card()])
        XCTAssertEqual(refresh.result(), .pending)
        XCTAssertEqual(refresh.result(expired: true), .partial)
        r.clock.advance(900)
        r.socket(TwoMacs.two).welcome()
        XCTAssertEqual(refresh.result(), .pending)
        r.socket(TwoMacs.two).emit(.init(type: "inbox", sessions: [], usage: [], stale: true))
        XCTAssertEqual(refresh.result(), .pending)
        r.socket(TwoMacs.two).inbox([])
        XCTAssertEqual(refresh.result(), .answered)
        let again = InboxRefresh(macs)
        app.reconnect()
        for mac in [TwoMacs.one, TwoMacs.two] { r.socket(mac).inbox([]) }
        XCTAssertEqual(again.result(), .answered, "Two pulls may have the same receipt time")
        await r.drain()
    }
}

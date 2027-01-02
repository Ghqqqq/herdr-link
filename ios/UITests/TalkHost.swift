import Foundation
import Network
import UIKit

/// A Mac inside of the test: speaks the phone protocol on a loopback port, with
/// invented content that the test decides. Everything runs on one queue.
final class TalkHost {
    typealias Message = [String: Any]

    private let queue = DispatchQueue(label: "TalkHost", qos: .userInteractive)
    private var listener: NWListener?
    private var link: NWConnection?
    private var cards: [Message] = []
    private var feeds: [String: [Message]] = [:]
    private var bodies: [String: (String, Bool)] = [:]
    /// Items of which only the beginning is given.
    private var parts: Set<String> = []
    /// Older messages do not come while this is true. How often they were asked for.
    var losesPages = false
    private(set) var pageAsks = 0
    private var crews: [String: Message] = [:]
    private var results: [String: Message] = [:]
    private var openFeed: String?
    private var generation = 0
    private var gen: String { "g\(generation)" }
    private var isClosed = false
    /// Answer to the next `send`. Empty: delivered, and the message is recorded.
    private var refusal: Message = [:]
    private(set) var sent: [String] = []
    /// The same with everything that came with them, and the answers.
    private(set) var sends: [Message] = []
    private(set) var answers: [Message] = []
    /// How often it was asked to stop, and the seconds until it stands.
    private(set) var stops = 0
    var stopTakes = 0.0
    /// Like Claude: a stopped turn gives its text back into the editor.
    var givesBack = false
    private var back: String?
    /// Commands of this Mac. Nil: it cannot list them.
    var commands: [Message]?
    /// What a command opens: values of the card.
    var pages: [String: Message] = [:]
    /// The pages of a long list, which “prev” and “next” turn, and how long one takes.
    var book: [Message] = []
    var turnTakes = 0.3
    private var leaf = 0
    private(set) var port: UInt16 = 0
    /// Pages of this Mac. Nil: a Mac that cannot do that yet.
    var lab: WebLab?
    /// As it calls itself, for tests without pages.
    var name: String?
    /// Answer to a path: files, their first page and its name, or a reason.
    enum Shared { case page(token: String, path: String, name: String), no(String) }
    var share: (String) -> Shared = { _ in .no("missing") }
    private(set) var askedFiles: [String] = []
    /// Takes files. Needs a lab for its tunnel.
    var takesFiles = false { didSet { lab?.put = { [weak self] in self?.arrived($0, $1) } } }
    /// Answer to the next announced file, instead of a place for it.
    var putRefusal: String?
    private var announced: [String: Message] = [:]
    /// Files that have come, as they were announced, with their bytes.
    private(set) var files: [(name: String, kind: String, data: Data)] = []
    private var watchesPorts = false
    private var ports: [Int] = []
    /// Requests to close a session, as they came. A `refusal` counts for them as well.
    private(set) var closes: [Message] = []
    /// What every worker hands back.
    var report = "**Done**\n\n- three files"
    /// What the terminal shows, and what the phone did with it.
    var screen = ""
    private(set) var terminal: [Message] = []
    /// Goes on with a conversation that the phone knows, as the real one does, instead of sending all of it.
    var resumes = false
    /// Seconds for one round trip of every message.
    var roundTrip = 0.0
    /// Old conversations, newest first. Nil: a Mac that cannot do that yet.
    var past: [Message]?
    /// Folders of those conversations. Nil: a Mac that cannot say them yet.
    var folders: [Message]?
    /// Its first answers, while it is still reading.
    var firstFolders: [[Message]] = []
    private(set) var folderAsks = 0
    var folderTakes = 0.0
    /// What is in every folder of the Mac, by path. Nil: it cannot be walked through yet.
    var tree: [String: [String]]?
    /// Folders that macOS keeps closed, with the code it answers.
    var closed: [String: String] = [:]
    var walkTakes = 0.0
    private(set) var madeFolders: [String] = []
    /// Sessions that this Mac does not close, by id: code and sentence. And how long one takes.
    var keeps: [String: (code: String, message: String)] = [:]
    var closeTakes = 0.0
    /// It closes the next one, and the line breaks before anybody hears of it. Nobody gets in until `close(false)`.
    var closesSilently = false
    /// Models of each assistant, and the settings of this Mac. Nil: it cannot do that yet.
    var models: [String: [Message]]?
    var look: Message?
    /// Whether Ghostty has to be told by hand, and the changes as they came.
    var reload = false
    private(set) var changes: [String] = []
    /// Another model for a session: kept for all of them, and the changes as they came.
    var sharesEngine = false
    private(set) var engines: [Message] = []
    /// What was asked for, and the orders to start something.
    private(set) var asked: [Message] = []
    private(set) var launches: [Message] = []
    /// Keeps a message for after the turn, as docs/protocol-v2.md §17 says. The feed then says whether the turn runs.
    var keepsForLater = false
    private var held: [Message] = []
    private(set) var cancels: [Message] = []
    /// Too late to take one back.
    var letsGo = true
    /// Like Codex: such a message goes into the queue of the assistant at once.
    var queuesItself = false
    /// It can take one out of that queue again. Without it the phone may not offer that.
    var recallsQueued = false
    private var inQueue: [Message] = []
    /// Where the next messages go: “turn”, “queue”, “new”. Nil: only the terminal is known.
    var into: String?
    /// False: the assistant has not read it yet.
    var keepsRecord = true
    /// What Herdr itself has lost.
    var loss: String? { didSet { queue.sync { write(inbox) } } }
    /// It can look through a conversation, and give long bodies in pages of so many bytes. How long a search takes, and how much has nothing.
    var finds = false, pageSize: Int?, findTime = 0.05, findRests = 0
    private(set) var searches: [Message] = []
    private(set) var pageRequests: [Message] = []
    /// How long a new session is only a terminal, as on a real Mac, until its assistant is there.
    var birth: TimeInterval = 0

    init() throws {
        let options = NWParameters.tcp
        options.requiredInterfaceType = .loopback
        options.defaultProtocolStack.applicationProtocols.insert(NWProtocolWebSocket.Options(), at: 0)
        let listener = try NWListener(using: options)
        let ready = DispatchSemaphore(value: 0)
        listener.stateUpdateHandler = { if case .ready = $0 { ready.signal() } }
        listener.newConnectionHandler = { [weak self] link in self?.accept(link) }
        listener.start(queue: queue)
        guard ready.wait(timeout: .now() + 5) == .success, let port = listener.port?.rawValue else { throw URLError(.cannotConnectToHost) }
        self.listener = listener
        self.port = port
    }

    func stop() { queue.sync { link?.cancel(); listener?.cancel() } }

    // MARK: Content

    static func item(_ id: String, _ kind: String, _ more: Message = [:]) -> Message {
        ["id": id, "kind": kind, "at": Int(Date().timeIntervalSince1970 * 1000) - 60_000].merging(more) { $1 }
    }

    /// What the phone asked for, how long one takes, and how many are refused first.
    private(set) var pictureAsks: [Message] = []
    var pictureTime: TimeInterval = 0.05
    var brokenPictures = 0
    /// The person at the Mac has allowed the folder.
    var isAllowed = false

    /// A coloured field with its number, so that a test and a person see which one it is.
    private static func picture(_ number: Int, _ scale: CGFloat) -> String {
        let format = UIGraphicsImageRendererFormat()
        format.scale = scale
        return UIGraphicsImageRenderer(size: CGSize(width: 640, height: 400), format: format).image { context in
            UIColor(hue: CGFloat(number) * 0.13, saturation: 0.35, brightness: 0.85, alpha: 1).setFill()
            context.fill(CGRect(x: 0, y: 0, width: 640, height: 400))
            ("\(number + 1)" as NSString).draw(at: CGPoint(x: 270, y: 90), withAttributes: [.font: UIFont.boldSystemFont(ofSize: 180), .foregroundColor: UIColor.white])
        }.jpegData(compressionQuality: 0.7)?.base64EncodedString() ?? ""
    }

    func add(_ id: String, agent: String = "claude", title: String, state: String = "done", items: [Message], crew: Message? = nil) {
        queue.sync {
            feeds[id] = items
            cards.append(["id": id, "agent": agent, "title": title, "folder": "atlas", "state": state, "feed": "ready", "key": "k-" + id,
                          "stateAt": Int(Date().timeIntervalSince1970 * 1000) - 120_000, "lastItem": items.last?["id"] as? String ?? ""])
            if let crew { crews[id] = crew.merging(["type": "crew", "id": id]) { $1 } }
        }
    }

    /// A session whose record does not exist yet.
    func addWithoutRecord(_ id: String, title: String, _ more: Message = [:]) {
        queue.sync {
            cards.append(["id": id, "agent": "claude", "title": title, "folder": "atlas", "state": "idle", "feed": "none", "key": "k-" + id,
                          "stateAt": Int(Date().timeIntervalSince1970 * 1000)].merging(more) { $1 })
        }
    }

    /// Another state of the workers, while the session is open.
    func crew(_ id: String, _ workers: [Message]) {
        queue.sync {
            let message: Message = ["type": "crew", "id": id, "workers": workers]
            crews[id] = message
            write(message)
        }
    }

    /// The record appears while the session is open.
    func record(_ id: String, _ items: [Message], key: String? = nil) {
        queue.sync {
            generation += 1
            feeds[id] = items
            if let index = cards.firstIndex(where: { $0["id"] as? String == id }) {
                cards[index]["feed"] = "ready"
                if let key {
                    // The same conversation under its final key.
                    cards[index]["was"] = cards[index]["key"]
                    cards[index]["key"] = key
                }
            }
            write(inbox)
            write(["type": "feed.snapshot", "id": id, "gen": gen, "cursor": "1", "items": items, "hasMore": false, "turn": "idle"])
        }
    }

    /// Something has started or ended on the Mac.
    func listen(on ports: [Int]) {
        queue.sync {
            self.ports = ports
            if watchesPorts { write(["type": "web.ports", "ports": ports]) }
        }
    }

    func body(_ item: String, _ text: String, diff: Bool = false, isPart: Bool = false) {
        queue.sync { bodies[item] = (text, diff); if isPart { parts.insert(item) } }
    }

    /// The turn ends with this. The list hears of it as well.
    func finish(_ id: String, _ item: Message) {
        push(id, [item])
        change(id, ["state": "done", "lastItem": item["id"] ?? ""])
    }

    func change(_ id: String, _ values: Message) {
        queue.sync {
            guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
            cards[index].merge(values) { $1 }
            write(inbox)
        }
    }

    /// The turn is over, and what was kept for that goes out.
    func endTurn(_ id: String) {
        queue.sync {
            guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
            cards[index].merge(["state": "done", "turn": "idle"]) { $1 }
            write(inbox)
            write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(feeds[id]?.count ?? 0), "items": [Message](), "turn": "idle"])
            let ready = (inQueue + held).filter { $0["id"] as? String == id }
            for key in [\TalkHost.inQueue, \.held] { self[keyPath: key].removeAll { $0["id"] as? String == id } }
            for message in ready { deliver(message, into: "new") }
        }
    }

    private func turn(_ id: String) -> String {
        keepsForLater && cards.first { $0["id"] as? String == id }?["turn"] as? String == "working" ? "working" : "idle"
    }

    private func deliver(_ message: Message, into: String?) {
        let id = message["id"] as? String ?? "", nonce = message["nonce"] as? String ?? ""
        var result: Message = ["type": "result", "id": id, "nonce": nonce, "status": "delivered"]
        if let into { result["into"] = into }
        results[nonce] = result
        write(result)
        if into == "queue" { inQueue.append(message) }
        guard keepsRecord, into != "queue", message["mode"] as? String != "fill" else { return }
        let row = Self.item("kept-" + nonce, "user", ["text": message["text"] ?? "", "nonce": nonce, "at": Int(Date().timeIntervalSince1970 * 1000)])
        feeds[id, default: []].append(row)
        write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(feeds[id]?.count ?? 0), "items": [row], "turn": turn(id)])
    }

    /// News twenty times a second: each time over a slightly slower way, and somebody is one step further.
    func murmur(_ times: Int) {
        queue.asyncAfter(deadline: .now() + 0.05) { [weak self] in
            guard let self, times > 0 else { return }
            if !self.cards.isEmpty { self.cards[0]["activity"] = "step \(times)" }
            self.write(self.inbox.merging(["rtt": 20 + times]) { $1 })
            self.murmur(times - 1)
        }
    }

    /// Closed on the Mac.
    func remove(_ id: String) { queue.sync { cards.removeAll { $0["id"] as? String == id }; write(inbox) } }

    /// The Mac starts its record again. The same ids can mean something else now.
    func renew(_ id: String, _ items: [Message]) {
        queue.sync {
            generation += 1
            feeds[id] = items
            write(["type": "feed.snapshot", "id": id, "gen": gen, "cursor": String(items.count), "items": items, "hasMore": false, "turn": "idle"])
        }
    }

    /// Cuts the connection. The phone comes back by itself.
    func drop() { queue.sync { link?.cancel() } }

    /// While true, nobody gets in.
    func close(_ isClosed: Bool) { queue.sync { self.isClosed = isClosed; if isClosed { link?.cancel() } } }

    /// New items while the session is open.
    func push(_ id: String, _ items: [Message], turn: String = "idle") {
        queue.sync {
            feeds[id, default: []] += items
            write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(feeds[id]?.count ?? 0), "items": items, "turn": turn])
        }
    }

    func live(_ id: String, _ lines: [String], steps: [(String, String)] = [], waits: Bool = false) {
        var message: Message = ["type": "live", "id": id, "lines": lines, "at": Int(Date().timeIntervalSince1970 * 1000)]
        if !steps.isEmpty { message["steps"] = steps.map { ["title": $0.0, "state": $0.1] } }
        if waits { message["waits"] = true }
        queue.sync { write(message) }
    }

    /// The next message is refused with this status, code and sentence.
    func refuse(_ status: String, _ code: String, _ message: String, change values: Message = [:], showing more: Message = [:]) {
        queue.sync { refusal = ["status": status, "code": code, "message": message, "change": values, "more": more] }
    }

    /// The list or page of a command has gone.
    private func shut(_ id: String) {
        guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
        for key in ["menu", "prompt", "screen", "page"] { cards[index][key] = nil }
        if cards[index]["state"] as? String == "needs_you" { cards[index]["state"] = "idle" }
    }

    // MARK: Protocol

    var usage: [Message] = []
    private var inbox: Message {
        var inbox: Message = ["type": "inbox", "rev": 12, "sessions": cards, "usage": usage, "route": "direct", "rtt": 20]
        if let loss { inbox["health"] = ["herdr": loss] }
        return inbox
    }

    /// How often the phone has come, and when it was heard last.
    var visits: Int { queue.sync { came } }
    var heard: Date { queue.sync { spoke } }
    /// The last connection to get this far, so a new launch cannot use an old handshake.
    var startup: (connected: Int, hello: Int, welcome: Int, inbox: Int) {
        queue.sync { (came, greeted, welcomed, sentInbox) }
    }
    private var greeted = 0, welcomed = 0, sentInbox = 0
    private var came = 0
    private var spoke = Date.distantPast

    private func accept(_ new: NWConnection) {
        came += 1
        link?.cancel()
        guard !isClosed else { new.cancel(); return }
        link = new
        new.start(queue: queue)
        read(new)
    }

    private func read(_ source: NWConnection) {
        source.receiveMessage { [weak self] data, _, _, error in
            guard let self, error == nil, source === self.link else { return }
            if let data, let message = try? JSONSerialization.jsonObject(with: data) as? Message {
                if self.roundTrip > 0 { self.queue.exactly(at: .now() + self.roundTrip / 2) { if source === self.link { self.handle(message) } } }
                else { self.handle(message) }
            }
            self.read(source)
        }
    }

    private func write(_ message: Message) {
        var message = message
        if message["type"] as? String == "welcome" {
            let more = ["close.clean", keepsForLater ? "send.next" : nil, recallsQueued ? "send.recall" : nil, past == nil ? nil : "history", folders == nil ? nil : "launch.folders", tree == nil ? nil : "folders.browse", models == nil ? nil : "engine", look == nil ? nil : "look"].compactMap { $0 }
            if !more.isEmpty { message["features"] = (message["features"] as? [String] ?? []) + more }
        }
        guard let link, let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        let context = NWConnection.ContentContext(identifier: "text", metadata: [NWProtocolWebSocket.Metadata(opcode: .text)])
        let type = message["type"] as? String
        let sent: NWConnection.SendCompletion = type == "welcome" || type == "inbox" ? .contentProcessed { [weak self] error in
            guard let self, error == nil, link === self.link else { return }
            if type == "welcome" { self.welcomed = self.came } else { self.sentInbox = self.came }
        } : .idempotent
        if roundTrip > 0 { queue.exactly(at: .now() + roundTrip / 2) { link.send(content: data, contentContext: context, completion: sent) } }
        else { link.send(content: data, contentContext: context, completion: sent) }
    }

    private func snapshot(_ id: String, since known: Message = [:]) {
        openFeed = id
        guard let rows = feeds[id] else { return write(["type": "feed.none", "id": id, "reason": "no_record"]) }
        if resumes, known["gen"] as? String == gen, let cursor = Int(known["cursor"] as? String ?? ""), cursor <= rows.count {
            return write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(rows.count), "items": Array(rows[cursor...]), "turn": turn(id)])
        }
        write(["type": "feed.snapshot", "id": id, "gen": gen, "cursor": String(rows.count), "items": Array(rows.suffix(60)), "hasMore": rows.count > 60, "turn": turn(id)])
        if let crew = crews[id] { write(crew) }
    }

    private func history(_ message: Message, _ nonce: String) -> Message {
        asked.append(message)
        let words = (message["query"] as? String ?? "").split(separator: " "), agent = message["agent"] as? String
        let hits = (past ?? []).filter { chat in
            let text = ["title", "folder", "last"].compactMap { chat[$0] as? String }.joined(separator: "\n")
            return (agent == nil || chat["agent"] as? String == agent) && words.allSatisfy { text.localizedCaseInsensitiveContains($0) }
                && (!words.isEmpty || chat["gone"] == nil)
        }
        let start = Int(message["after"] as? String ?? "") ?? 0, end = min(hits.count, start + (message["limit"] as? Int ?? 40))
        var page: Message = ["type": "history", "nonce": nonce, "items": Array(hits[min(start, end)..<end])]
        if end < hits.count { page["after"] = String(end) }
        return page
    }

    /// While the session works the change waits. A `refusal` counts for it, and one without a status is silence.
    private func changeEngine(_ message: Message, _ id: String, _ nonce: String) {
        engines.append(message)
        guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
        guard refusal.isEmpty else {
            defer { refusal = [:] }
            if refusal["status"] as? String == "" { return }
            return write(["type": "result", "id": id, "nonce": nonce, "status": refusal["status"] ?? "", "code": refusal["code"] ?? "", "message": refusal["message"] ?? ""])
        }
        var engine = cards[index]["engine"] as? Message ?? [:], next = message.filter { ["model", "effort"].contains($0.key) }
        let isBack = next.allSatisfy { engine[$0.key] as? String == $0.value as? String }, waits = cards[index]["state"] as? String == "working" && !isBack
        engine["next"] = nil
        if waits { engine["next"] = next } else {
            if let model = next["model"] as? String { next["label"] = models?.values.joined().first { $0["model"] as? String == model }?["label"] }
            engine.merge(next) { $1 }
        }
        cards[index]["engine"] = engine
        let when = cards[index]["agent"] as? String == "claude" ? "等 Mac 上空出来就立即生效。" : "这一轮结束后生效。"
        write(["type": "result", "id": id, "nonce": nonce, "status": waits ? "queued" : "delivered", "engine": engine, "message": waits ? when : ""])
        write(inbox)
    }

    private func change(_ message: Message, _ nonce: String) -> Message {
        let key = message["key"] as? String ?? "", value = message["value"] as? String ?? ""
        changes.append(key + "=" + value)
        guard refusal.isEmpty else {
            defer { refusal = [:] }
            return ["type": "result", "nonce": nonce, "status": refusal["status"] ?? "", "code": refusal["code"] ?? "", "message": refusal["message"] ?? ""]
        }
        var items = look?["items"] as? [Message] ?? [], defaults = look?["defaults"] as? [String: Message] ?? [:]
        if let index = items.firstIndex(where: { $0["key"] as? String == key }) { items[index]["value"] = value }
        let parts = key.split(separator: ".").map(String.init)
        if parts.count == 2 { defaults[parts[0], default: [:]][parts[1]] = value.isEmpty ? nil : value }
        look = ["items": items, "defaults": defaults]
        return ["type": "result", "nonce": nonce, "status": "delivered", "look": look ?? [:], "reload": reload]
    }

    /// Starts something new, or goes on with an old conversation. A `refusal` counts for it.
    private func path(of message: Message) -> String {
        (message["ref"] as? String).map { String($0.dropFirst(3)) } ?? message["path"] as? String ?? ""
    }

    private func spot(_ path: String) -> Message {
        let places = ["~": "home", "~/Desktop": "desktop", "~/Documents": "documents", "~/Downloads": "downloads", "/Volumes/T7": "volume"]
        var spot: Message = ["ref": "f_w" + path, "name": path.split(separator: "/").last.map(String.init) ?? path, "path": path]
        if let place = places[path] { spot["place"] = place }
        if path.hasSuffix("atlas") || path.hasSuffix("kites") { spot["repo"] = true }
        return spot
    }

    private func walk(_ message: Message, _ nonce: String) -> Message {
        let path = path(of: message)
        guard !path.isEmpty else {
            return ["type": "folders.list", "nonce": nonce, "items": ["~", "~/Desktop", "~/Documents", "~/Downloads", "/Volumes/T7"].map(spot)]
        }
        if let code = closed[path] { return ["type": "result", "nonce": nonce, "status": "rejected", "code": code] }
        guard let inside = tree?[path] else { return ["type": "result", "nonce": nonce, "status": "rejected", "code": "folder_gone"] }
        var answer: Message = ["type": "folders.list", "nonce": nonce, "here": spot(path), "items": inside.map { spot(path + "/" + $0) }]
        if path.contains("/") { answer["up"] = spot(path.split(separator: "/").dropLast().joined(separator: "/")) }
        return answer
    }

    private func launch(_ message: Message, _ nonce: String) {
        launches.append(message)
        let chat = past?.first { $0["ref"] as? String == message["resume"] as? String }
        let place = message["folder"].map { ref in folders?.first { $0["ref"] as? String == ref as? String } ?? (ref as? String).flatMap { $0.hasPrefix("f_w") ? spot(String($0.dropFirst(3))) : nil } }
        var result: Message = ["type": "result", "nonce": nonce, "status": "delivered"]
        if refusal.isEmpty, let place, place == nil { refusal = ["status": "rejected", "code": "gone", "message": "没有这个目录"] }
        if !refusal.isEmpty {
            for key in ["status", "code", "message"] { result[key] = refusal[key] }
            refusal = [:]
        } else {
            let id = "term_new\(launches.count)", last = chat?["last"] as? String
            result["id"] = id
            feeds[id] = last.map { [Self.item("old", "assistant", ["text": $0])] } ?? []
            cards.insert(["id": id, "agent": message["kind"] ?? "claude", "title": chat?["title"] ?? "New one", "folder": chat?["folder"] ?? place??["name"] ?? "atlas",
                          "state": "idle", "feed": "ready", "key": "k-" + id, "stateAt": Int(Date().timeIntervalSince1970 * 1000)], at: 0)
            if birth > 0 {
                let ready = cards[0]
                cards[0].merge(["agent": "shell", "state": "shell", "feed": "none"]) { $1 }
                cards[0]["key"] = nil
                queue.asyncAfter(deadline: .now() + birth) { [self] in
                    guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
                    cards[index] = ready
                    write(inbox)
                }
            }
            write(inbox)
        }
        results[nonce] = result
        write(result)
    }

    private func arrived(_ token: String, _ data: Data?) {
        queue.async { [self] in
            guard let file = announced[token] else { return }
            guard let data, data.count == file["size"] as? Int else { return write(["type": "file.error", "nonce": file["nonce"] ?? "", "code": "failed"]) }
            files.append((file["name"] as? String ?? "", file["kind"] as? String ?? "", data))
            write(["type": "file.done", "token": token])
        }
    }

    private func handle(_ message: Message) {
        spoke = Date()
        let id = message["id"] as? String ?? "", nonce = message["nonce"] as? String ?? ""
        switch message["type"] as? String {
        case "hello":
            greeted = came
            let features = (lab == nil && name == nil ? [] : ["web"]) + (commands == nil ? [] : ["commands", "send2", "menu"]) + (takesFiles ? ["files"] : []) + ["feed.picture"]
                + (finds ? ["feed.find"] : []) + (pageSize == nil ? [] : ["feed.detail.pages"])
            write(features.isEmpty ? ["type": "welcome"] : ["type": "welcome", "features": features])
            watchesPorts = false
            write(inbox)
            if let open = message["open"] as? Message, let id = open["id"] as? String { snapshot(id, since: open) }
        case "ping": write(["type": "pong", "t": message["t"] ?? 0])
        case "web.open":
            if let name { return write(["type": "web.ready", "nonce": nonce, "port": 40000, "ticket": String(repeating: "a", count: 48), "hosts": [name + ".local"]]) }
            guard let lab else { return }
            write(["type": "web.ready", "nonce": nonce, "port": Int(lab.tunnelPort), "ticket": lab.renew(), "hosts": ["lab-mac.local"]])
        case "web.watch":
            watchesPorts = message["on"] as? Bool ?? false
            if watchesPorts { write(["type": "web.ports", "ports": ports]) }
        case "web.file":
            let path = message["path"] as? String ?? ""
            askedFiles.append(path)
            switch share(path) {
            case .page(let token, let path, let name): write(["type": "web.file.ready", "nonce": nonce, "token": token, "path": path, "name": name])
            case .no(let reason): write(["type": "web.file.error", "nonce": nonce, "reason": reason])
            }
        case "file.put":
            if let code = putRefusal { putRefusal = nil; return write(["type": "file.error", "nonce": nonce, "code": code]) }
            let token = "f_" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
            announced[token] = message
            write(["type": "file.ready", "nonce": nonce, "token": token])
        case "term.key", "term.text", "term.close": terminal.append(message)
        case "term.open", "term.size":
            terminal.append(message)
            var frame: Message = ["id": id, "view": message["view"] ?? 0, "cols": message["cols"] ?? 80, "rows": message["rows"] ?? 24, "full": true]
            if message["type"] as? String == "term.open" { write(["type": "term.ready", "id": id, "view": message["view"] ?? 0]) }
            frame["type"] = "term.frame"
            frame["bytes"] = Data(screen.utf8).base64EncodedString()
            write(frame)
        case "history.list": write(history(message, nonce))
        case "folders":
            folderAsks += 1
            guard let folders else { return }
            let answer: Message = ["type": "folders", "nonce": nonce, "items": firstFolders.isEmpty ? folders : firstFolders.removeFirst()]
            if folderTakes > 0 { queue.asyncAfter(deadline: .now() + folderTakes) { [self] in write(answer) } } else { write(answer) }
        case "folders.list":
            let answer = walk(message, nonce)
            if walkTakes > 0 { queue.asyncAfter(deadline: .now() + walkTakes) { [self] in write(answer) } } else { write(answer) }
        case "folders.make":
            let base = path(of: message), name = message["name"] as? String ?? ""
            madeFolders.append(name)
            let exists = tree?[base]?.contains(name) == true
            if !exists { tree?[base, default: []].append(name); tree?[base + "/" + name] = [] }
            write(["type": "result", "nonce": nonce, "status": exists ? "rejected" : "delivered", "folder": spot(base + "/" + name)].merging(exists ? ["code": "exists"] : [:]) { $1 })
        case "engine.list":
            let card = cards.first { $0["id"] as? String == id }, kind = message["kind"] as? String ?? card?["agent"] as? String ?? "claude"
            write(["type": "engine", "nonce": nonce, "kind": kind, "rev": "r", "current": card?["engine"] ?? Message(), "models": models?[kind] ?? [], "shared": sharesEngine])
        case "engine.set": changeEngine(message, id, nonce)
        case "look.get": write((look ?? [:]).merging(["type": "look", "nonce": nonce]) { $1 })
        case "look.set": write(change(message, nonce))
        case "launch": launch(message, nonce)
        case "feed.open": snapshot(id, since: message)
        case "feed.close": openFeed = nil
        case "feed.before":
            pageAsks += 1
            guard !losesPages else { return }
            let rows = feeds[id] ?? [], end = rows.firstIndex { $0["id"] as? String == message["before"] as? String } ?? 0
            write(["type": "feed.page", "id": id, "gen": gen, "nonce": nonce, "items": Array(rows[..<end].suffix(60)), "hasMore": end > 60])
        case "feed.detail":
            let item = message["item"] as? String ?? "", body = bodies[item] ?? ("", false)
            if let pageSize, message["page"] as? Bool == true {
                pageRequests.append(message)
                let page = ReadAnswers.page(body.0, diff: body.1, isPart: parts.contains(item), after: message["after"] as? String, size: pageSize)
                return write(page.merging(["type": "feed.detail", "id": id, "gen": gen, "item": item, "nonce": nonce]) { $1 })
            }
            write(["type": "feed.detail", "id": id, "gen": gen, "item": item, "nonce": nonce, "body": body.0, "diff": body.1, "truncated": parts.contains(item)])
        case "feed.find":
            searches.append(message)
            guard message["query"] as? String != "" else { return }
            let answer = ReadAnswers.find(message, in: feeds[id] ?? [], rests: findRests)
            queue.asyncAfter(deadline: .now() + findTime) { [self] in write(answer.merging(["type": "feed.found", "id": id, "gen": gen, "nonce": nonce]) { $1 }) }
        case "feed.around":
            let item = message["item"] as? String ?? ""
            guard let items = ReadAnswers.around(item, in: feeds[id] ?? []) else { return write(["type": "error", "nonce": nonce, "code": "gone"]) }
            write(["type": "feed.around", "id": id, "gen": gen, "nonce": nonce, "item": item, "items": items])
        case "feed.picture":
            pictureAsks.append(message)
            if brokenPictures > 0 { brokenPictures -= 1; return write(["type": "error", "nonce": nonce, "code": "unavailable"]) }
            // A picture that a reply names. The name says what the Mac does with it.
            for reason in ["missing", "access"] where (message["path"] as? String)?.contains(reason) == true && !isAllowed {
                return write(["type": "feed.picture", "id": id, "nonce": nonce, "reason": reason])
            }
            let number = message["n"] as? Int ?? 0, isFull = message["size"] as? String == "full"
            queue.asyncAfter(deadline: .now() + pictureTime) { [self] in
                write(["type": "feed.picture", "id": id, "nonce": nonce, "jpeg": Self.picture(number, isFull ? 2 : 1), "w": 640, "h": 400])
            }
        case "crew.detail":
            write(["type": "crew.detail", "id": id, "worker": message["worker"] ?? "", "nonce": nonce,
                   "log": [["at": 1_790_000_000_000, "kind": "command", "text": "swift test"]],
                   "report": ["summary": report, "files": ["/Users/anna/a/One.swift"], "checks": 0, "failedChecks": 0, "commands": 4, "failedCommands": 0, "unresolvedCommands": 0]])
        case "close":
            closes.append(message)
            if closesSilently {
                closesSilently = false
                cards.removeAll { $0["id"] as? String == id }
                isClosed = true
                link?.cancel()
                return
            }
            var result: Message = ["type": "result", "id": id, "nonce": nonce, "status": "delivered"]
            if let reason = keeps[id] { refusal = ["status": "rejected", "code": reason.code, "message": reason.message] }
            let isKept = !refusal.isEmpty
            for key in ["status", "code", "message"] where isKept { result[key] = refusal[key] }
            refusal = [:]
            let end = { [self] in
                if !isKept { cards.removeAll { $0["id"] as? String == id }; feeds[id] = nil }
                results[nonce] = result
                write(result)
                write(inbox)
            }
            if closeTakes > 0 { queue.asyncAfter(deadline: .now() + closeTakes, execute: end) } else { end() }
        case "outcome":
            for nonce in message["nonces"] as? [String] ?? [] {
                write(results[nonce] ?? ["type": "result", "nonce": nonce, "status": "rejected", "code": "gone", "message": "没有送达"])
            }
        case "commands.list":
            if let commands { write(["type": "commands", "nonce": nonce, "id": id, "rev": "r", "items": commands]) }
        case "stop":
            stops += 1
            var result: Message = ["type": "result", "id": id, "nonce": nonce, "status": "delivered"]
            for key in ["status", "code", "message"] where refusal[key] != nil { result[key] = refusal[key] }
            let isStopped = refusal.isEmpty
            refusal = [:]
            queue.asyncAfter(deadline: .now() + stopTakes) { [self] in
                results[nonce] = result
                write(result)
                guard isStopped, let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
                cards[index]["state"] = "idle"
                if givesBack { back = feeds[id]?.last { $0["kind"] as? String == "user" }?["text"] as? String }
                write(inbox)
                write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(feeds[id]?.count ?? 0), "items": [Message](), "turn": "idle"])
            }
        case "answer":
            answers.append(message)
            var result: Message = ["type": "result", "id": id, "nonce": nonce, "status": "delivered"]
            if let way = ["prev": -1, "next": 1][message["option"] as? String ?? ""], book.indices.contains(leaf + way) {
                leaf += way
                queue.asyncAfter(deadline: .now() + turnTakes) { [self] in
                    guard let index = cards.firstIndex(where: { $0["id"] as? String == id }) else { return }
                    cards[index]["prompt"] = book[leaf]
                    write(result)
                    write(inbox)
                }
                return
            }
            if refusal.isEmpty { shut(id) } else {
                for key in ["status", "code", "message"] { result[key] = refusal[key] }
                refusal = [:]
            }
            results[nonce] = result
            write(result)
            write(inbox)
        case "send.cancel":
            cancels.append(message)
            let target = message["target"] as? String ?? "", isHeld = letsGo && held.contains { $0["nonce"] as? String == target }
            if isHeld {
                held.removeAll { $0["nonce"] as? String == target }
                // As the real one: the message itself ends as well.
                results[target] = ["type": "result", "nonce": target, "status": "rejected", "code": "gone", "message": "没有发送"]
                write(results[target] ?? [:])
            }
            // The message in the queue keeps its own result, whatever becomes of it.
            let isQueued = letsGo && recallsQueued && inQueue.contains { $0["nonce"] as? String == target }, isBack = isHeld || isQueued
            if isQueued { inQueue.removeAll { $0["nonce"] as? String == target } }
            write(["type": "result", "nonce": nonce, "status": isBack ? "delivered" : "rejected", "code": isBack ? "" : "busy"])
        case "send" where keepsForLater:
            if held.contains(where: { $0["nonce"] as? String == nonce }) || message["when"] as? String == "next" && results[nonce] == nil && turn(id) == "working" && !queuesItself {
                if !held.contains(where: { $0["nonce"] as? String == nonce }) { held.append(message); sends.append(message) }
                return write(["type": "result", "id": id, "nonce": nonce, "status": "pending", "code": "waiting", "message": "正在等这一轮结束。"])
            }
            if let result = results[nonce] { return write(result) }
            sends.append(message)
            sent.append(message["text"] as? String ?? "")
            deliver(message, into: message["when"] as? String == "next" && turn(id) == "working" ? "queue" : into)
        case "send":
            let text = message["text"] as? String ?? ""
            sent.append(text)
            sends.append(message)
            var result: Message = ["type": "result", "id": id, "nonce": nonce, "status": "delivered"]
            if let text = back {
                if (message["mac"] as? Message)?["text"] as? String == text { back = nil } else {
                    result.merge(["status": "rejected", "code": "draft", "message": "x", "draft": text]) { $1 }
                    results[nonce] = result
                    return write(result)
                }
            }
            if refusal.isEmpty {
                results[nonce] = result
                write(result)
                if message["close"] as? Bool == true { shut(id); write(inbox) }
                if text.hasPrefix("/"), !text.contains(" ") {
                    // The assistant keeps no record of a command.
                    if let page = pages[text], let index = cards.firstIndex(where: { $0["id"] as? String == id }) { cards[index].merge(page) { $1 }; write(inbox) }
                    return
                }
                // Nothing is recorded where there is no record.
                guard feeds[id] != nil else { return }
                // As the real one: the pictures are marks in the text, and then nobody says whose message it is.
                let count = (message["files"] as? [String])?.count ?? 0
                let marks = count == 0 ? "" : (1...count).map { "[Image #\($0)] " }.joined()
                let row = Self.item("sent-\(sent.count)", "user", count == 0 ? ["text": text, "nonce": nonce]
                    : ["at": Int(Date().timeIntervalSince1970 * 1000), "text": (marks + text).trimmingCharacters(in: .whitespaces)])
                feeds[id, default: []].append(row)
                write(["type": "feed.delta", "id": id, "gen": gen, "cursor": String(feeds[id]?.count ?? 0), "items": [row], "turn": "idle"])
            } else {
                for key in ["status", "code", "message"] { result[key] = refusal[key] }
                result.merge(refusal["more"] as? Message ?? [:]) { $1 }
                if let values = refusal["change"] as? Message, !values.isEmpty, let index = cards.firstIndex(where: { $0["id"] as? String == id }) {
                    cards[index].merge(values) { $1 }
                    write(inbox)
                }
                refusal = [:]
                results[nonce] = result
                write(result)
            }
        default: break
        }
    }
}

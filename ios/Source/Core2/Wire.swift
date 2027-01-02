import Foundation

struct FeedRequest: Codable, Equatable {
    var id: SessionID
    var gen: String?
    var cursor: String?
    var limit = 60
}

/// Small stands in the conversation, full is what the viewer shows.
enum PictureSize: String, Codable { case small, full }

struct PhoneMessage: Encodable, Equatable {
    var type: String
    var client: String?
    var open: FeedRequest?
    var t: Int64?
    var id: SessionID?
    var ids: [SessionID]?
    var gen: String?
    var cursor: String?
    var limit: Int?
    var before: String?
    var item: String?
    /// Of a picture.
    var size: PictureSize?
    var worker: String?
    var logRev: String?
    var nonce: String?
    var nonces: [String]?
    var text: String?
    var mode: SendMode?
    var madeAt: Int64?
    var turnAt: Int64?
    var prompt: String?
    var fp: String?
    var option: String?
    var options: [String]?
    var kind: AgentKind?
    var ref: SessionID?
    var path: String?
    var folderKey: String?
    /// One of `folders`, instead of the three above.
    var folder: String?
    /// Of a new folder.
    var name: String?
    /// Old conversations: which ones to list, and the one that a launch goes on with.
    var query: String?
    var after: String?
    var resume: String?
    var reopen: SessionID?
    /// Model and effort of a start, and the new value of a setting of the Mac.
    var model: String?
    var effort: String?
    var value: String?
    var title: String?
    var cols: Int?
    var rows: Int?
    var n: Int?
    var key: String?
    var direction: String?
    var lines: Int?
    var on: Bool?
    /// The user was told that running work ends with it.
    var working: Bool?
    /// Close only when nothing unsent stands in the editor on the Mac. An older Mac does not look.
    var clean: Bool?
    /// Only for the launch of an assistant.
    var access: LaunchAccess?
    var agent: AgentKind?
    var view: Int?
    /// The recipient key of a card, on terminal input that is meant for it alone.
    var to: String?
    /// “next”: not before the running turn has ended. `target` is the message that is taken back.
    var when: String?
    var target: String?
    // How a refused message goes on.
    var sure: Bool?
    var close: Bool?
    var mac: MacText?
    // Files of a message, and the announcement of one.
    var files: [String]?
    var file: FilePut?
    /// The picture that the phone has already.
    var stamp: String?
    var stableID: String?
    var app: String?
    var items: [Snag]?
    /// Asks for a body in pages. `after` names the next one.
    var page: Bool?
    /// Enter is only for this foreground program.
    var program: String?

    func encoded() -> String? {
        guard let data = try? file.map({ try JSONEncoder().encode($0) }) ?? JSONEncoder().encode(self), data.count <= 100 * 1024 else { return nil }
        return String(decoding: data, as: UTF8.self)
    }
}

/// A file that will come over the tunnel. Its `kind` is not one of an assistant, so it is a message of its own.
struct FilePut: Encodable, Equatable {
    var type = "file.put"
    var nonce: String
    var name: String
    var size: Int
    var kind: String
}

// Decoded sequentially in the socket's reader. Data's JSON representation is
// base64, so a frame callback never has to validate or decode a frame string.
struct HostMessage: Decodable {
    var type: String
    var build: MacBuild?
    var serverAt: Int64?
    var t: Int64?
    var sessions: [SessionCard]?
    var usage: [Usage]?
    var stale: Bool?
    var route: String?
    var rtt: Int?
    var id: SessionID?
    var gen: String?
    var cursor: String?
    var items: [FeedItem]?
    var hasMore: Bool?
    /// Old conversations. They arrive under `items`, which is something else elsewhere.
    var chats: [PastChat]?
    var folders: [RecentFolder]?
    var walk: FolderPage?
    /// The one that was made.
    var folder: FolderSpot?
    var after: String?
    var models: [EngineModel]?
    /// Of a session: in the answer to a question, and to a change.
    var current: SessionEngine?
    var engine: SessionEngine?
    /// It can only be kept for all new sessions as well.
    var shared: Bool?
    /// Settings of the Mac. Their `items` are again something else.
    var look: MacLook?
    var reload: Bool?
    var turn: Turn?
    var reason: Unavailable?
    var nonce: String?
    var item: String?
    var body: String?
    var diff: Bool?
    var truncated: Bool?
    var status: String?
    var late: Bool?
    var created: Bool?
    var code: String?
    var message: String?
    var lines: [String]?
    /// With the live line: the list that is being worked on, and that the next run comes by itself.
    var steps: [FeedItem.Step]?
    var waits: Bool?
    var cols: Int?
    var rows: Int?
    var full: Bool?
    var bytes: Data?
    var n: Int?
    var echo: Bool?
    var features: [String]?
    var port: Int?
    var ports: [Int]?
    var ticket: String?
    var hosts: [String]?
    var token: String?
    var path: String?
    var name: String?
    /// Why a file has no page. `reason` belongs to conversations.
    var fileReason: String?
    var run: CrewRun?
    var workers: [Worker]?
    var worker: String?
    var logRev: String?
    var unchanged: Bool?
    var log: [WorkerDetail.Entry]?
    var report: WorkerDetail.Report?
    var view: Int?
    var dropped: Bool?
    // Commands, and what the Mac showed when it refused a message.
    var commandsRev: String?
    var commands: [Command]?
    var screen: [String]?
    var draft: String?
    var draftReadOnly: Bool?
    var canClose: Bool?
    // The wallpaper of the Mac. Without `jpeg` it is still the one with this stamp.
    var stamp: String?
    var jpeg: String?
    var stableID: String?
    var key: String?
    /// Where a delivered message went, and what Herdr has lost.
    var into: String?
    var health: HerdrHealth?
    // What was found in a conversation, and one page of a long body.
    var hits: [FoundText]?
    var next: String?
    var from: BodyPage.Start?
    var tail: String?
    var cut: Bool?
    var program: String?

    static func decode(_ text: String) -> Self? {
        guard text.utf8.count <= 2 * 1024 * 1024 else { return nil }
        let data = Data(text.utf8)
        var message = try? JSONDecoder().decode(Self.self, from: data)
        if message == nil || message?.type == "history" || message?.type == "look" { message = PastChat.page(data) ?? MacLook.answer(data) ?? message }
        if message == nil || message?.type == "folders" { message = RecentFolder.page(data) ?? message }
        if message == nil || message?.type == "folders.list" { message = FolderPage.message(data) ?? message }
        if message?.type == "web.file.error" || message?.type == "feed.picture" { message?.fileReason = (try? JSONDecoder().decode(FileReason.self, from: data))?.reason }
        if message == nil || message?.type == "commands" { message = CommandsReply.message(data) ?? message }
        return message
    }
}

private struct FileReason: Decodable { var reason: String }

/// Never a reason to lose the inbox that it came with.
struct HerdrHealth: Decodable, Equatable {
    var herdr: HerdrLoss?
    private enum CodingKeys: CodingKey { case herdr }
    init(herdr: HerdrLoss?) { self.herdr = herdr }
    init(from decoder: Decoder) throws {
        herdr = try? decoder.container(keyedBy: CodingKeys.self).decode(HerdrLoss.self, forKey: .herdr)
    }
}

/// A message in which the words were found.
struct FoundText: Codable, Equatable, Identifiable {
    var item: String
    /// “user” or “assistant”.
    var role: String
    var at: Int64?
    /// One line around the first place.
    var text: String
    /// Start and length in UTF-16 units of `text`.
    var marks: [[Int]]?
    var id: String { item }
}

/// One page of a long output or diff, as the Mac sends it.
struct BodyPage: Equatable {
    /// Where the page begins, so that it can be drawn alone.
    struct Start: Codable, Equatable {
        var file: String?
        var old: Int?
        var new: Int?
        /// In the whole body, from 1.
        var line: Int?
    }
    var body: String
    var diff: Bool
    /// On the last page: the record itself holds only a beginning.
    var truncated = false
    /// Names the next page. nil: this is the last one.
    var next: String?
    var from: Start?
    /// The true end of an output that has more pages. Only with the first one.
    var tail: String?
    /// A single line was too long for a page: it goes on over there, or came from there.
    var cut = false
}

/// Its `items` are not those of a conversation.
private struct CommandsReply: Decodable {
    var type: String
    var id: SessionID
    var rev: String
    var items: [Command]

    static func message(_ data: Data) -> HostMessage? {
        guard let reply = try? JSONDecoder().decode(Self.self, from: data), reply.type == "commands" else { return nil }
        var message = HostMessage(type: reply.type, id: reply.id)
        message.commandsRev = reply.rev
        message.commands = reply.items
        return message
    }
}

// These optional fields use the same tolerant decoding as the disk snapshot.
private extension KeyedDecodingContainer {
    func decodeIfPresent(_ type: [Worker].Type, forKey key: Key) -> [Worker]? {
        guard contains(key) else { return nil }
        return try? decode(CrewState.Roster.self, forKey: key).workers
    }

    func decodeIfPresent(_ type: CrewRun.Type, forKey key: Key) -> CrewRun? {
        guard contains(key) else { return nil }
        return try? decode(type, forKey: key)
    }
}

@MainActor protocol LiveSocket: AnyObject {
    var opened: (() -> Void)? { get set }
    var received: ((HostMessage) -> Void)? { get set }
    var closed: ((Int?) -> Void)? { get set }
    var tunnelRoute: TunnelRoute { get }
    func start()
    func write(_ command: PhoneMessage)
    func offer(_ command: PhoneMessage) -> Bool
    func end()
}

extension LiveSocket {
    var tunnelRoute: TunnelRoute { .external }
    func offer(_ command: PhoneMessage) -> Bool {
        write(command)
        return true
    }
}

private final class UpgradeDelegate: NSObject, URLSessionWebSocketDelegate {
    let didOpen: @Sendable () -> Void
    let didFail: @Sendable (Int?) -> Void

    init(open: @escaping @Sendable () -> Void, fail: @escaping @Sendable (Int?) -> Void) {
        didOpen = open
        didFail = fail
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        completionHandler(.cancelAuthenticationChallenge, nil)
    }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask,
                    didOpenWithProtocol protocol: String?) {
        didOpen()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let response = task.response as? HTTPURLResponse
        let embedded = (error as NSError?)?.userInfo.values.compactMap { $0 as? HTTPURLResponse }.first
        didFail(response?.statusCode ?? embedded?.statusCode)
    }
}

@MainActor final class PrivateSocket: LiveSocket {
    var opened: (() -> Void)?
    var received: ((HostMessage) -> Void)?
    var closed: ((Int?) -> Void)?
    private let endpoint: URL
    private var session: URLSession?
    private var socket: URLSessionWebSocketTask?
    private var reader: Task<Void, Never>?
    private var writer: Task<Void, Never>?
    private var outgoing: AsyncStream<String>.Continuation?

    init(_ mac: PrivateMac) {
        endpoint = URL(string: "ws://\(mac.address)/v2/live")!
    }

    #if DEBUG && targetEnvironment(simulator)
    init?(fixturePort port: UInt16) {
        guard port > 1023 else { return nil }
        endpoint = URL(string: "ws://127.0.0.1:\(port)/v2/live")!
    }
    #endif

    var request: URLRequest {
        var request = SecureChannel.request(endpoint)
        request.setValue("ios-v2", forHTTPHeaderField: "X-Herdr-Client")
        return request
    }

    func start() {
        let delegate = UpgradeDelegate(open: { [weak self] in
            Task { @MainActor in self?.upgraded() }
        }, fail: { [weak self] status in
            Task { @MainActor in self?.closed?(status) }
        })
        let session = URLSession(configuration: SecureChannel.configuration(), delegate: delegate, delegateQueue: nil)
        let task = session.webSocketTask(with: request)
        self.session = session
        socket = task
        task.maximumMessageSize = 2 * 1024 * 1024
        task.resume()
    }

    private func upgraded() {
        guard let socket else { return }
        guard socket.currentRequest?.url == endpoint else { closed?(nil); return }
        let stream = AsyncStream<String>.makeStream(bufferingPolicy: .bufferingOldest(512))
        outgoing = stream.continuation
        writer = Task { [weak self, endpoint] in
            do {
                for await text in stream.stream {
                    guard !Task.isCancelled, socket.currentRequest?.url == endpoint else { return }
                    try await socket.send(.string(text))
                }
            } catch { self?.closed?(nil) }
        }
        reader = Task.detached(priority: .userInitiated) { [weak self, endpoint] in
            do {
                while !Task.isCancelled {
                    let incoming = try await socket.receive()
                    guard !Task.isCancelled, socket.currentRequest?.url == endpoint,
                          case let .string(text) = incoming else { break }
                    if let event = HostMessage.decode(text) { await self?.deliver(event) }
                }
            } catch { /* Forward a single loss signal through the connection owner. */ }
            await self?.lost()
        }
        opened?()
    }

    private func deliver(_ event: HostMessage) { received?(event) }
    private func lost() { closed?(nil) }

    func write(_ command: PhoneMessage) {
        _ = offer(command)
    }

    func offer(_ command: PhoneMessage) -> Bool {
        guard let text = command.encoded(), case .enqueued = outgoing?.yield(text) else {
            closed?(nil)
            return false
        }
        return true
    }

    func end() {
        opened = nil
        received = nil
        closed = nil
        reader?.cancel()
        writer?.cancel()
        outgoing?.finish()
        socket?.cancel(with: .goingAway, reason: nil)
        session?.invalidateAndCancel()
        socket = nil
        session = nil
    }

    deinit {
        reader?.cancel()
        writer?.cancel()
        outgoing?.finish()
        session?.invalidateAndCancel()
    }
}

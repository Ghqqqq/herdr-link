import Foundation
import Observation

typealias SessionID = String

/// Only for the words in Settings. A Mac that has not yet answered has no value.
struct MacBuild: Codable, Equatable {
    var version: String
    var number: Int
    var source: String
    static let legacy = MacBuild(version: "", number: 0, source: "")
}

extension KeyedDecodingContainer {
    // A bad optional stamp must never cost the rest of a welcome or a saved inbox.
    func decodeIfPresent(_ type: MacBuild.Type, forKey key: Key) -> MacBuild? {
        guard contains(key), let build = try? decode(type, forKey: key), build.number > 0,
              build.version.utf8.count <= 32,
              build.version.wholeMatch(of: #/[0-9]+\.[0-9]+\.[0-9]+/#) != nil,
              build.source.wholeMatch(of: #/[a-f0-9]{12}/#) != nil else { return nil }
        return build
    }
}

enum DraftTarget: Equatable {
    case same, newConversation, otherAgent(AgentKind), shell
}

struct Leftover: Identifiable, Equatable {
    let id: SessionID
    let title: String
    let agent: AgentKind
    let texts: [String]
    var isUncertain = false
    /// How many files belong to it.
    var files = 0
}

/// Messages of a session that is still open: refused, or nobody knows whether they arrived.
struct Stuck: Equatable {
    /// The nonce of the oldest one.
    var first: String
    var failed = 0
    var uncertain = 0
}

/// One of them, for a notice. Also of a session that has gone meanwhile.
struct LostSend: Equatable {
    var nonce: String
    var text: String
    var title: String?
    var isUncertain = false
}

/// Where a delivered message went.
enum Landing: String, Codable {
    /// The running turn takes it, it waits for the end of that turn, or it has begun one.
    case turn, queue, new
    /// The terminal has it, and nobody can say more.
    case terminal
}

/// What became of the wish to have a waiting message back.
enum RecallEnd {
    case back
    /// It was read, or is about to be.
    case gone
    /// The assistant did not let go of it. That says nothing about where it is.
    case refused
    /// Nothing has happened. The next tap may try it again.
    case offline
    /// Nobody knows. The message says so itself.
    case unsure
    /// The phone could not store the wish, so the Mac was not asked.
    case unsaved
}

/// A message that waits for the end of the turn on the Mac and is wanted back. The question
/// keeps its name, so that it can be asked again after a lost answer.
struct Recall: Codable, Equatable {
    var nonce = UUID().uuidString
    /// Not into the draft: it goes out at once.
    var now = false
}

/// What Herdr itself does not give any more since an update.
enum HerdrLoss: String, Codable { case sessions, events, screen }

// Keep protocol timestamps as integer milliseconds, including across a disk round trip.
extension Date {
    var linkMilliseconds: Int64 { Int64((timeIntervalSince1970 * 1000).rounded()) }
}

// Dates are Unix milliseconds. Keep subtraction and summing counters safe
// even for a whole 2 MiB frame of rows, including after a cache round trip.
private extension KeyedDecodingContainer {
    func timestamp(_ key: Key) throws -> Int64 {
        let value = try decode(Int64.self, forKey: key)
        return (0...253_402_300_799_999).contains(value) ? value : 0
    }

    func counter(_ key: Key) throws -> Int {
        min(1_000_000_000, max(0, try decode(Int.self, forKey: key)))
    }
}

private protocol WireValue: RawRepresentable, Codable where RawValue == String {
    static var fallback: Self { get }
}

extension WireValue {
    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = Self(rawValue: raw) ?? Self.fallback
    }
}

enum AgentKind: String, WireValue, CaseIterable {
    case codex, claude, agy, shell
    static let fallback = Self.shell
}

enum Turn: String, WireValue {
    case idle, working
    static let fallback = Self.idle
}

enum Unavailable: String, WireValue {
    case noRecord = "no_record", ambiguous, unsupported
    static let fallback = Self.unsupported
}

/// How an assistant starts: without a single question, and with the folder
/// trusted, or as the user has set it up on the Mac.
enum LaunchAccess: String, Codable, CaseIterable { case full, ask }

enum SendMode: String, Codable { case submit, fill }
enum Answer: Equatable {
    case option(String), options([String]), text(String)
    /// Exactly these ticks, and words of one's own.
    case both([String], String)

    /// What was written.
    var words: String? {
        switch self {
        case .text(let text), .both(_, let text): return text
        case .option, .options: return nil
        }
    }
}
enum Delivery: Equatable, Codable {
    case queued, sending, delivered, failed(String), unknown
}

struct SessionCard: Codable, Equatable, Identifiable {
    enum Fallback: String, Codable {
        case reopen, reconnecting, terminal

        var words: String {
            switch self {
            case .reopen: return "这个窗口通过终端收发，重新打开这个对话后会直接连接"
            case .reconnecting: return "正在重新连接，暂时通过终端收发"
            case .terminal: return "这个窗口通过终端收发"
            }
        }
    }

    enum State: String, WireValue {
        case needsYou = "needs_you", working, done, idle, stopped, shell
        static let fallback = Self.idle
    }

    enum Outcome: String, Codable { case failed, limit, stopped }

    /// What the running version of an assistant does not offer, although others do.
    struct Health: Codable, Equatable {
        enum Loss: String, Codable, CaseIterable { case send, ask, model, queue, history }
        var version: String
        var lost: [Loss]
    }

    enum Feed: String, WireValue {
        case ready, none
        static let fallback = Self.none
    }

    var id: SessionID
    var agent: AgentKind
    var title: String
    var folder: String
    var path: String?
    var folderKey: String?
    var state: State
    var stateAt: Int64
    var activity: String?
    var preview: String?
    var lastItem: String?
    var lastAt: Int64?
    var feed: Feed
    var key: String?
    var was: String?
    var prompt: Prompt?
    var crew: CrewCounts?
    var turn: Turn?
    // An unknown agent uses the terminal-only presentation, but is never an
    // authorization to submit what was typed as a shell command.
    var unsupportedAgent: Bool?
    /// A list or page that the user's own command has opened. The state stays what it was.
    var menu: Bool?
    /// The last lines on the Mac, when they cannot be shown as a list.
    var screen: [String]?
    /// Names exactly this screen, when Esc closes it.
    var page: String?
    /// Model and effort, as the assistant itself says.
    var engine: SessionEngine?
    /// Which Mac it runs on, when there are several. Only for reading, see `Macs.sessions`.
    var mac: String?
    var fallback: Fallback?
    /// Encoded bytes for a message whose files travel inside the request.
    var inlineLimit: Int?
    /// A polling server may take files directly only after the current turn.
    var inlineLimitAfterTurn: Int?
    var outcome: Outcome?
    var end: String?
    var background: Int?
    var blocking: Bool?
    var health: Health?
    /// For elapsed time and ordering only. Stop always names the Mac's original stateAt.
    var localStart: Int64?
    var began: Int64 { localStart ?? stateAt }

    /// Only for the words of a limit on the current list. Never cache the reading.
    var quotaSpent = false

    private enum CodingKeys: String, CodingKey {
        case id, agent, title, folder, path, folderKey, state, stateAt, activity, preview, lastItem, lastAt, feed, key, was
        case prompt, crew, turn, unsupportedAgent, menu, screen, page, engine, mac, fallback, inlineLimit, inlineLimitAfterTurn, outcome, end, background, blocking, health, localStart
    }

    func readKey(_ key: String?) -> String {
        key.map { "conversation \(agent.rawValue) \($0)" } ?? id
    }

    /// What can be chosen from, or a page that can only be closed.
    var list: Prompt? {
        if let prompt { return prompt.kind == .menu ? prompt : nil }
        return page.map { Prompt(id: $0, fp: $0, kind: .menu, title: "", options: [], freeText: false, assurance: .checked) }
    }

    /// The open list or page of a command. It is no request and waits for nobody.
    var isPage: Bool { menu == true && state != .needsYou && (prompt != nil || screen != nil) }

    /// Something would be cut off when it ended now. A terminal cannot tell.
    var isBusy: Bool { agent == .shell || state == .working || state == .needsYou }

    /// Only the Antigravity screen accepts an empty selection without any words.
    var takesEveryTick: Bool { agent == .agy && prompt?.assurance != .bound }

    var hasOptionalQuestion: Bool { state == .needsYou && (blocking == false || blocking == nil && prompt?.optional == true) }
    /// Its run is over, and it goes on by itself when the command is, for which it waits.
    var waitsForTask: Bool { state == .working && turn == .idle && (background ?? 0) > 0 }
    var mainTrouble: Bool { state == .working && turn == .idle && end != nil && (outcome == .failed || outcome == .limit) }
    /// It asks, and it does not wait for the answer.
    var worksMeanwhile: Bool { hasOptionalQuestion && turn == .working }

    var canStopTurn: Bool {
        hasOptionalQuestion ? turn == .working : state == .working && turn != .idle && prompt == nil
    }

    var canReceiveDraft: Bool { agent != .shell && state != .shell && unsupportedAgent != true }

    /// The conversation of a card that somebody has seen, also when it has got its lasting key since.
    func goesOn(with seen: SessionCard) -> Bool { agent == seen.agent && (key == seen.key || replaces(seen.key, for: seen.agent)) }

    // Called only for the same terminal ID. A missing key is not evidence
    // that a newly reported conversation owns the previous draft.
    func replaces(_ oldKey: String?, for owner: AgentKind?) -> Bool {
        canReceiveDraft && agent == owner && key != nil && oldKey != nil && was == oldKey && key != oldKey
    }

    func owns(_ recipient: DraftRecipient) -> Bool {
        agent == recipient.agent && (key == recipient.key || replaces(recipient.key, for: recipient.agent))
    }
}

// A future or malformed prompt must not make the entire inbox unreadable,
// and should never turn into an actionable approval by default.
extension SessionCard {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        let rawAgent = try c.decode(String.self, forKey: .agent)
        let known = AgentKind(rawValue: rawAgent)
        agent = known ?? .shell
        if known == nil || (try? c.decode(Bool.self, forKey: .unsupportedAgent)) == true {
            unsupportedAgent = true
        }
        title = try c.decode(String.self, forKey: .title)
        folder = try c.decode(String.self, forKey: .folder)
        if let value = try? c.decode(String.self, forKey: .path), !value.isEmpty {
            path = String(value.prefix(200))
        }
        folderKey = try? c.decode(String.self, forKey: .folderKey)
        state = try c.decode(State.self, forKey: .state)
        stateAt = try c.timestamp(.stateAt)
        localStart = try? c.timestamp(.localStart)
        if state == .needsYou { blocking = try? c.decode(Bool.self, forKey: .blocking) }
        if let value = try? c.decode(String.self, forKey: .end), (1...256).contains(value.utf8.count) { end = value }
        if let count = try? c.decode(Int.self, forKey: .background), (1...1_000_000).contains(count) { background = count }
        activity = try? c.decode(String.self, forKey: .activity)
        preview = try? c.decode(String.self, forKey: .preview)
        lastItem = try? c.decode(String.self, forKey: .lastItem)
        lastAt = try? c.timestamp(.lastAt)
        if let value = try? c.decode(String.self, forKey: .key), !value.isEmpty { key = value }
        if agent == .shell { feed = .none }
        else {
            feed = try c.decode(Feed.self, forKey: .feed)
            fallback = try? c.decode(Fallback.self, forKey: .fallback)
            if let limit = try? c.decode(Int.self, forKey: .inlineLimit), limit > 0 { inlineLimit = limit }
            if let limit = try? c.decode(Int.self, forKey: .inlineLimitAfterTurn), limit > 0 { inlineLimitAfterTurn = limit }
            health = try? c.decode(Health.self, forKey: .health)
            turn = try? c.decode(Turn.self, forKey: .turn)
            if key != nil, let value = try? c.decode(String.self, forKey: .was), !value.isEmpty, value != key {
                was = value
            }
        }
        if state == .done || state == .idle || state == .working && turn == .idle && end != nil {
            outcome = try? c.decode(Outcome.self, forKey: .outcome)
        }
        engine = try? c.decode(SessionEngine.self, forKey: .engine)
        if (try? c.decode(Bool.self, forKey: .menu)) == true { menu = true }
        if state == .needsYou || menu == true { prompt = try? c.decode(Prompt.self, forKey: .prompt) }
        // Only a list may stand open without waiting for the user.
        if state != .needsYou, prompt?.kind != .menu { prompt = nil }
        if prompt == nil, let lines = try? c.decode([String].self, forKey: .screen) {
            screen = Array(lines.suffix(14))
            if let value = try? c.decode(String.self, forKey: .page), !value.isEmpty { page = value }
        }
        if let counts = try? c.decode(CrewCounts.self, forKey: .crew),
           [counts.running, counts.waiting, counts.done, counts.failed].allSatisfy({ (0...1_000_000).contains($0) }) {
            crew = counts
        }
    }
}

extension SessionCard.Health {
    /// A later Mac can name something that this phone has no words for.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = String(((try? c.decode(String.self, forKey: .version)) ?? "").prefix(40))
        let named = Set(try c.decode([String].self, forKey: .lost))
        lost = Loss.allCases.filter { named.contains($0.rawValue) }
        guard !lost.isEmpty else { throw DecodingError.dataCorruptedError(forKey: .lost, in: c, debugDescription: "Nothing known") }
    }
}

struct Usage: Codable, Equatable {
    var label: String
    var active: Bool
    var week: Double?
    var fiveHour: Double?
    var stale: Bool
    /// “codex” or “agy”. An older Mac only knows Codex and does not say it.
    var kind: String?
    /// When it was read, and when the two limits start anew.
    var at: Int64?
    var weekAt: Int64?
    var fiveHourAt: Int64?
}

extension Usage {
    func current(at now: Int64) -> Usage {
        var row = self
        if let weekAt, weekAt <= now { row.week = nil }
        if let fiveHourAt, fiveHourAt <= now { row.fiveHour = nil }
        return row
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = try c.decode(String.self, forKey: .label)
        active = try c.decode(Bool.self, forKey: .active)
        stale = try c.decode(Bool.self, forKey: .stale)
        if let value = try? c.decode(Double.self, forKey: .week), (0...100).contains(value) { week = value }
        if let value = try? c.decode(Double.self, forKey: .fiveHour), (0...100).contains(value) { fiveHour = value }
        kind = try? c.decode(String.self, forKey: .kind)
        at = try? c.decode(Int64.self, forKey: .at)
        weekAt = try? c.timestamp(.weekAt)
        fiveHourAt = try? c.timestamp(.fiveHourAt)
    }
}

struct Prompt: Codable, Equatable, Identifiable {
    enum Kind: String, Codable, CaseIterable { case approval, choice, plan, text, menu }
    enum Assurance: String, Codable { case bound, checked }

    struct Option: Codable, Equatable, Identifiable {
        enum Role: String, Codable {
            case accept, acceptMore = "accept_more", reject, neutral
        }
        var id: String
        var label: String
        var hint: String?
        var role: Role
        var checked: Bool?
        var endsBatch: Bool?
        /// Only in a list: what the screen says about the row, and whether it is in force now.
        var note: String?
        var current: Bool?

        var text: String {
            // Brackets in ordinary choices and approvals are literal.
            guard checked != nil,
                  let box = ["[ ] ", "[x] ", "[X] ", "[✓] ", "[✔] ", "☐ ", "☑ ", "☒ "]
                    .first(where: { label.hasPrefix($0) }) else { return label }
            return String(label.dropFirst(box.count).drop(while: { $0 == " " }))
        }
    }

    var id: String
    var fp: String
    var kind: Kind
    var title: String
    var detail: String?
    var note: String?
    var warning: String?
    var diff: String?
    var preview: String?
    var step: String?
    var batch: String?
    var options: [Option]
    var freeText: Bool
    var assurance: Assurance
    /// Only an explicit true means the assistant can keep working through the question.
    var optional: Bool?
    var multi: Bool?
    /// Only for a list: what else its screen offers, and whether it has rows that are not here.
    var keys: [String]?
    var more: Bool?
    /// The list comes in pages: which way there is another one, “prev” and “next”, and where this one
    /// stands, “11-20 / 1658”. Each way is an answer like a row.
    var flip: [String]?
    var range: String?
    var waitID: String?
    var waitKey: String { waitID.map { "wait." + $0 } ?? fp }

    /// A new connection can replace the id, and a tick changes the fingerprint.
    func sameWait(as previous: Prompt) -> Bool {
        if let waitID, let old = previous.waitID { return waitID == old }
        if fp == previous.fp { return true }
        guard multi == true, previous.multi == true, kind == previous.kind, step == previous.step,
              title == previous.title, detail == previous.detail else { return false }
        let boxes = options.filter { $0.checked != nil }, old = previous.options.filter { $0.checked != nil }
        return boxes.map(\.checked) != old.map(\.checked) && boxes.map(\.text) == old.map(\.text)
    }
}

/// Something the assistant does when its name is sent, such as “/compact”.
struct Command: Codable, Equatable, Identifiable {
    var name: String
    var source = "builtin"
    /// Its arguments. Empty when it takes none.
    var hint = ""
    var about = ""
    /// It opens a list or page on the Mac, so the next step is a card and not the keyboard.
    var asks = false
    /// It throws something away or ends the session, so the phone asks once.
    var careful = false
    var id: String { name }
}

extension Command {
    init(from decoder: Decoder) throws {
        try self.init(from: decoder, defaultSource: "builtin")
    }

    fileprivate init(from decoder: Decoder, defaultSource: String) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        source = (try? c.decode(String.self, forKey: .source)) ?? defaultSource
        hint = (try? c.decode(String.self, forKey: .hint)) ?? ""
        about = (try? c.decode(String.self, forKey: .about)) ?? ""
        asks = (try? c.decode(Bool.self, forKey: .asks)) ?? false
        careful = (try? c.decode(Bool.self, forKey: .careful)) ?? false
    }
}

struct CommandList: Codable, Equatable {
    var agent: AgentKind
    var rev: String
    var items: [Command]
}

extension CommandList {
    /// Older caches discarded the origin even when the Mac supplied it.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        agent = try c.decode(AgentKind.self, forKey: .agent)
        rev = try c.decode(String.self, forKey: .rev)
        var rows = try c.nestedUnkeyedContainer(forKey: .items)
        items = []
        while !rows.isAtEnd { items.append(try Command(from: rows.superDecoder(), defaultSource: "unknown")) }
    }
}

/// Text in the editor on the Mac, and what happens to it when a message is sent.
struct MacText: Codable, Equatable {
    enum Way: String, Codable { case join, aside }
    var text: String
    var `do`: Way
}

/// How a refused message goes on.
enum SendWay: Equatable { case sure, close, join, aside }

/// What the Mac showed when it refused a message.
struct Refusal: Codable, Equatable {
    var screen: [String]?
    var draft: String?
    var canClose: Bool?
    var readOnly: Bool?

    var preview: [String] {
        guard let screen, screen.contains(where: { line in
            line.unicodeScalars.contains { !$0.properties.isWhitespace && !$0.properties.isDefaultIgnorableCodePoint && !CharacterSet.controlCharacters.contains($0) }
        }) else { return [] }
        return screen
    }

    /// Only what the Mac has named itself.
    func ways(_ code: String?) -> [SendWay] {
        guard readOnly != true else { return [] }
        switch code {
        case "unavailable": return preview.isEmpty || draft?.isEmpty == false ? [] : [.sure]
        case "prompt_pending": return canClose == true ? [.close] : []
        case "draft": return draft?.isEmpty == false ? [.join, .aside] : []
        default: return []
        }
    }
}

struct FeedItem: Codable, Equatable, Identifiable {
    enum Kind: String, WireValue, CaseIterable {
        case user, assistant, tool, edit, question, plan, notice, worker
        static let fallback = Self.notice
    }

    enum State: String, WireValue {
        case running, ok, failed, cancelled
        static let fallback = Self.cancelled
    }

    enum Tool: String, WireValue {
        case run, read, search, edit, web, agent, other
        static let fallback = Self.other
    }

    enum Notice: String, WireValue {
        case error, interrupted, compacted
        static let fallback = Self.error
    }

    enum Reason: String, Codable { case limit, temporary }

    struct File: Codable, Equatable {
        enum Operation: String, WireValue {
            case create, update, delete, move
            static let fallback = Self.update
        }
        var path: String
        var add: Int
        var del: Int
        var op: Operation
    }

    struct Question: Codable, Equatable {
        var title: String
        var options: [String]
        var multi: Bool
        var answer: String?
    }

    /// One line of the assistant's own list.
    struct Step: Codable, Equatable {
        enum State: String, WireValue {
            case pending, running, done, skipped, failed
            static let fallback = Self.pending
        }
        var title: String
        var state: State
    }

    /// A picture in the assistant's own record: something the person has shown it, or that a tool gave
    /// back. Only its size in pixels, so that there is room before it comes. The bytes are asked for.
    struct Picture: Codable, Equatable {
        var w: Int
        var h: Int
    }

    struct WorkerEvent: Codable, Equatable {
        enum Event: String, WireValue {
            case started, message, finished, unknown
            static let fallback = Self.unknown
        }
        var id: String
        var name: String
        var event: Event
        var round: Int?
    }

    var id: String
    var kind: Kind
    var at: Int64?
    var turn: String?
    var state: State?
    var text: String?
    var clipped: Bool?
    var label: String?
    var sub: String?
    /// A ready copy, or the empty string when only a preview came with the row.
    var command: String?
    var tool: Tool?
    var files: [File]?
    var questions: [Question]?
    var notice: Notice?
    var reason: Reason?
    var more: Bool?
    var nonce: String?
    var worker: WorkerEvent?
    var pictures: [Picture]?
    /// Of a plan: a list that is ticked off while the work goes on. `text` says the same in Markdown.
    var steps: [Step]?
    var delivery: Delivery?
    // Local only. A manual retry of an uncertain send can produce a duplicate.
    var mayDuplicate = false
    var deliveryMessage: String?
    var deliveryCode: String?
    var refusal: Refusal?
    /// The name of a command. The assistant keeps no record of it.
    var isCommand = false
    /// It leaves when the running turn has ended.
    var afterStop = false
    /// It waits for the end of the turn by itself, on the Mac as soon as that has it.
    var later = false
    /// The Mac keeps it itself, or it lies in the queue of the assistant and has not begun: it can still be taken back.
    var isHeld = false
    /// It was written for after the turn, so it may also go at once.
    var canHurry = false
    var recall: Recall?
    /// Written into the editor on the Mac, without Return.
    var isFill = false
    var into: Landing?
    /// When it reached the Mac. It may have been written long before, without a connection.
    var sentAt: Int64?
    // A recorded Mac row may still have an unconfirmed phone action.
    var recorded = false
    // The exact record may have left the visible snapshot.
    var nonceEcho = false
    var isLocal: Bool { delivery != nil && !recorded }
    /// It will be read after this turn: kept for that, or in the queue of the assistant.
    var waits: Bool { later || delivery == .delivered && into == .queue }
    /// Only of a message that the record does not have: the turn before it was over. See `Conversation.markOpenings`.
    var opens = false
    /// The one meaning of where a turn begins. A message that came in the middle and has no record parts nothing.
    var beginsTurn: Bool { kind == .user && (!isLocal || opens || into == .new) }
    /// Said by the user, and not only written for later.
    var isSaid: Bool { kind == .user && !waits }

    /// The time at which a message without a record stands. For a command the same as in `follows`.
    var place: Int64? { isCommand ? at ?? sentAt : sentAt ?? at }

    /// A sent command that this row came after.
    func follows(_ other: Self) -> Bool { other.isCommand && other.delivery == .delivered && (at ?? 0) >= (other.at ?? 0) }

    var withoutOutcome: Self {
        guard recorded else { return self }
        var row = self
        row.recorded = false
        row.delivery = nil
        row.deliveryMessage = nil
        row.deliveryCode = nil
        row.refusal = nil
        row.mayDuplicate = false
        return row
    }

    // Delivery is exclusively managed by the phone, never decoded from the Mac.
    enum CodingKeys: String, CodingKey {
        case id, kind, at, turn, state, text, clipped, label, sub, command, tool, files, questions, notice, reason, more, nonce, worker, pictures, steps
    }
}

extension FeedItem.File {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = try c.decode(String.self, forKey: .path)
        add = try c.counter(.add)
        del = try c.counter(.del)
        op = try c.decode(Operation.self, forKey: .op)
    }
}

extension FeedItem {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decode(Kind.self, forKey: .kind)
        at = try? c.timestamp(.at)
        turn = try? c.decode(String.self, forKey: .turn)
        state = try? c.decode(State.self, forKey: .state)
        text = try? c.decode(String.self, forKey: .text)
        clipped = try? c.decode(Bool.self, forKey: .clipped)
        label = try? c.decode(String.self, forKey: .label)
        sub = try? c.decode(String.self, forKey: .sub)
        command = try? c.decode(String.self, forKey: .command)
        tool = try? c.decode(Tool.self, forKey: .tool)
        files = try? c.decode([File].self, forKey: .files)
        questions = try? c.decode([Question].self, forKey: .questions)
        notice = try? c.decode(Notice.self, forKey: .notice)
        if kind == .notice, notice == .error { reason = try? c.decode(Reason.self, forKey: .reason) }
        more = try? c.decode(Bool.self, forKey: .more)
        nonce = try? c.decode(String.self, forKey: .nonce)
        worker = try? c.decode(WorkerEvent.self, forKey: .worker)
        // They are asked for by their number, so either all of them count or none.
        if let all = try? c.decode([Picture].self, forKey: .pictures), (1...12).contains(all.count),
           all.allSatisfy({ (1...100_000).contains($0.w) && (1...100_000).contains($0.h) }) { pictures = all }
        if let list = try? c.decode([Step].self, forKey: .steps), !list.isEmpty { steps = list }
    }
}

struct ItemDetail: Codable, Equatable {
    var body: String
    var diff: Bool
    var truncated: Bool
}

// MARK: - Session crew

struct CrewCounts: Codable, Equatable {
    var running: Int
    var waiting: Int
    var done: Int
    var failed: Int
}

struct Worker: Codable, Equatable, Identifiable {
    enum Backend: String, WireValue {
        case codex, gemini, claude, unknown
        static let fallback = Self.unknown
    }

    enum State: String, WireValue {
        case running, waiting, done, failed, stopped, unknown
        static let fallback = Self.unknown
    }

    enum Speed: String, WireValue {
        case fast, normal, ultrafast, unknown
        static let fallback = Self.unknown
    }

    enum Verdict: String, WireValue {
        case accepted, rework, reassigned, unknown
        static let fallback = Self.unknown
    }

    struct Asking: Codable, Equatable {
        var at: Int64?
        var expiresAt: Int64?
        var options: [String]?
    }

    var id: String
    var name: String
    var backend: Backend
    var task: String
    var model: String?
    var effort: String?
    var speed: Speed?
    var state: State
    var startedAt: Int64
    var roundAt: Int64
    var endedAt: Int64?
    var round: Int
    var activity: String?
    var activityAt: Int64?
    var movedAt: Int64? // seconds on the Mac, including on disk
    var question: String?
    var asking: Asking?
    var summary: String?
    var verdict: Verdict?
    var tools: Int?
    var tokens: Int?

    var isSettled: Bool { state == .done || state == .failed || state == .stopped }
    /// The Mac sorts settled ones by it, the latest first.
    var settledAt: Int64 { endedAt ?? roundAt }
    var movement: Int64? { movedAt.map { $0 * 1000 } }
}

struct CrewRun: Codable, Equatable {
    enum Closed: String, WireValue {
        case passed, blocked, abandoned, unknown
        static let fallback = Self.unknown
    }

    enum Mode: String, WireValue {
        case ultra, pair, duel, roundtable, unknown
        static let fallback = Self.unknown
    }

    var goal: String
    var startedAt: Int64
    var criteria: Int
    var closed: Closed?
    var mode: Mode?
}

struct CrewState: Codable, Equatable {
    /// The Mac lists so many at most: those at work first, then the latest.
    static let most = 60

    var run: CrewRun?
    var workers: [Worker]
    var confirmedAt: Date

    /// There may be earlier ones that the Mac only counts.
    var isCut: Bool { workers.count >= Self.most }

    var running: [Worker] { workers.filter { $0.state == .running } }
    var waiting: [Worker] { workers.filter { $0.state == .waiting } }
    var finished: [Worker] { workers.filter { $0.state != .running && $0.state != .waiting } }
    /// Nothing more comes from these, unless they are sent out again.
    var settled: [Worker] { workers.filter(\.isSettled) }

    // Advance past each row before decoding it so a damaged row cannot
    // suppress the remaining workers or make decoding loop on the same value.
    struct Roster: Decodable {
        var workers: [Worker] = []

        init(from decoder: Decoder) throws {
            var rows = try decoder.unkeyedContainer()
            var seen = Set<String>()
            while !rows.isAtEnd, workers.count < CrewState.most {
                let row = try rows.superDecoder()
                guard let worker = try? Worker(from: row), !worker.id.isEmpty, !worker.name.isEmpty,
                      worker.round > 0, seen.insert(worker.id).inserted else { continue }
                workers.append(worker)
            }
        }
    }
}

extension CrewState {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        run = try? c.decode(CrewRun.self, forKey: .run)
        workers = try c.decode(Roster.self, forKey: .workers).workers
        confirmedAt = try c.decodeIfPresent(Date.self, forKey: .confirmedAt) ?? .distantPast
    }
}

struct WorkerDetail: Codable, Equatable {
    struct Entry: Codable, Equatable {
        enum Kind: String, WireValue {
            case message, command, edit, tool, report, question, answer, unknown
            static let fallback = Self.unknown
        }
        var at: Int64
        var kind: Kind
        var text: String
        var round: Int?
        var resolution: String?
    }

    struct Report: Codable, Equatable {
        var summary: String
        var files: [String]
        var checks: Int
        var failedChecks: Int
        var commands: Int?
        var failedCommands: Int?
        var unresolvedCommands: Int?
        var cumulative: Bool?
        var verification: [String]?
    }

    var log: [Entry]
    var report: Report?
    var logRev: String?
}

extension Worker {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        backend = try c.decode(Backend.self, forKey: .backend)
        task = try c.decode(String.self, forKey: .task)
        model = try? c.decode(String.self, forKey: .model)
        effort = try? c.decode(String.self, forKey: .effort)
        speed = try? c.decode(Speed.self, forKey: .speed)
        state = try c.decode(State.self, forKey: .state)
        startedAt = try c.timestamp(.startedAt)
        roundAt = try c.timestamp(.roundAt)
        endedAt = try? c.timestamp(.endedAt)
        round = try c.counter(.round)
        activity = try? c.decode(String.self, forKey: .activity)
        activityAt = try? c.timestamp(.activityAt)
        if let seconds = try? c.decode(Int64.self, forKey: .movedAt), (0...253_402_300_799).contains(seconds) {
            movedAt = seconds
        }
        question = try? c.decode(String.self, forKey: .question)
        asking = try? c.decode(Asking.self, forKey: .asking)
        summary = try? c.decode(String.self, forKey: .summary)
        verdict = try? c.decode(Verdict.self, forKey: .verdict)
        tools = try? c.counter(.tools)
        tokens = try? c.counter(.tokens)
    }
}

extension CrewRun {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        goal = try c.decode(String.self, forKey: .goal)
        startedAt = try c.timestamp(.startedAt)
        criteria = try c.counter(.criteria)
        closed = try? c.decode(Closed.self, forKey: .closed)
        mode = try? c.decode(Mode.self, forKey: .mode)
    }
}

extension WorkerDetail.Entry {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = try c.timestamp(.at)
        kind = try c.decode(Kind.self, forKey: .kind)
        text = try c.decode(String.self, forKey: .text)
        round = try? c.counter(.round)
        resolution = try? c.decode(String.self, forKey: .resolution)
    }
}

extension WorkerDetail.Report {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        summary = try c.decode(String.self, forKey: .summary)
        files = try c.decode([String].self, forKey: .files)
        checks = try c.counter(.checks)
        failedChecks = min(checks, try c.counter(.failedChecks))
        commands = try? c.counter(.commands)
        failedCommands = try? c.counter(.failedCommands)
        unresolvedCommands = try? c.counter(.unresolvedCommands)
        cumulative = try? c.decode(Bool.self, forKey: .cumulative)
        verification = try? c.decode([String].self, forKey: .verification)
    }
}

@MainActor @Observable final class Pending {
    enum State: Equatable { case sending, done, rejected(String), unknown }
    private(set) var state: State = .sending
    private(set) var id: SessionID?
    /// Launch refusal code, including "changed" for a locally invalidated reference.
    private(set) var code: String?
    /// Names the order in `launchIssues`.
    var nonce: String?
    private(set) var notSent = false
    private(set) var returnedText: String?

    func returnedAnswer(_ text: String) { returnedText = text }
    func returnedToDraft() { notSent = true }
    func launchOverdue() { if state == .sending { state = .unknown } }
    func resumeLaunch() { if state == .unknown { state = .sending } }

    func settle(_ state: State, id: SessionID? = nil, code: String? = nil) {
        guard self.state == .sending else { return }
        self.id = id
        self.code = code
        self.state = state
    }
}

enum LinkIssue: LocalizedError {
    case address, disconnected, outdated, unavailable, timeout, storage

    var errorDescription: String? {
        switch self {
        case .address: return "请填写 Herdr Link 显示的 Tailscale IPv4 地址"
        case .disconnected: return "与 Mac 的连接已断开，请在恢复后重试"
        case .outdated: return "会话已更新，请重新打开"
        case .unavailable: return "无法读取这项内容，请在终端里查看"
        case .timeout: return "Mac 暂时没有响应，请稍后重试"
        case .storage: return "无法保存消息，请检查手机的可用空间后重试"
        }
    }
}

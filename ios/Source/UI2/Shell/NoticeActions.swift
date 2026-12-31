import CryptoKit
import Observation
import UIKit
import UserNotifications

/// Action identifiers include the option id. Reordering or relabelling buttons changes the digest.
struct NoticeButton: Codable, Equatable {
    var id: String
    var label: String
    var destructive = false
    static let write = Self(id: "write", label: "写一句")
    static let reply = Self(id: "reply", label: "回复")

    var action: UNNotificationAction {
        let options: UNNotificationActionOptions = destructive ? [.authenticationRequired, .destructive] : [.authenticationRequired]
        if self == .write || self == .reply {
            return UNTextInputNotificationAction(identifier: id, title: label, options: options,
                                                 textInputButtonTitle: "发送", textInputPlaceholder: label)
        }
        return UNNotificationAction(identifier: id, title: label, options: options)
    }
}

struct NoticeTarget: Codable, Equatable {
    let session: SessionID
    let agent: AgentKind
    let key: String
    let prompt: String?
    let fp: String?
    let end: String?
    let digest: String

    var owner: DraftRecipient {
        var recipient = DraftRecipient(agent: agent, key: key)
        recipient.request = prompt
        return recipient
    }
}

extension Notice {
    func offered(on card: SessionCard, before: [Trail.Step]) -> Self {
        guard card.canReceiveDraft, let key = card.key, !key.isEmpty else { return self }
        var notice = self, body = text
        if isEnd {
            guard card.end?.isEmpty == false, card.outcome != .limit, !text.contains("[已隐藏]"),
                  !Self.hasHiddenCharacters(text) else { return self }
            notice.buttons = [.reply]
        } else {
            guard let prompt = card.prompt, let offer = Self.question(prompt, card.agent, before) else { return self }
            body = offer.text
            notice.text = offer.text
            if card.hasOptionalQuestion {
                guard Self.fits(Herald.later + body) else { return self }
                notice.text = Herald.later + body
            }
            notice.buttons = offer.buttons
        }
        // Neither how urgent it is nor a second session with the same name changes what is answered.
        let fields = [title, card.mac ?? "", body] + notice.buttons.flatMap { [$0.id, $0.label, String($0.destructive)] }
        guard let bytes = try? JSONEncoder().encode(fields) else { return self }
        notice.target = NoticeTarget(session: id, agent: card.agent, key: key, prompt: isEnd ? nil : card.prompt?.id,
                                     fp: isEnd ? nil : card.prompt?.fp, end: isEnd ? card.end : nil,
                                     digest: SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined())
        return notice
    }

    private static func hasHiddenCharacters(_ text: String) -> Bool {
        for character in text {
            if character.isNewline || character == "\t" { continue }
            guard character.unicodeScalars.contains(where: {
                $0.properties.isDefaultIgnorableCodePoint || [.format, .control].contains($0.properties.generalCategory)
            }) else { continue }
            // Joiners and presentation selectors may belong to one visible emoji.
            let emoji = #"^\p{Extended_Pictographic}[\uFE0E\uFE0F]?\p{Emoji_Modifier}?(?:\u200D\p{Extended_Pictographic}[\uFE0E\uFE0F]?\p{Emoji_Modifier}?)*$"#
            if String(character).range(of: emoji, options: .regularExpression) == nil { return true }
        }
        return false
    }

    static func fits(_ body: String) -> Bool {
        guard !body.isEmpty, body.count <= 400, !hasHiddenCharacters(body) else { return false }
        var lines = 1, column = 0
        for character in body {
            if character.isNewline {
                lines += 1
                column = 0
            } else {
                // Tabs depend on the renderer. Count a full tab stop.
                let width = character == "\t" ? 8 : CellWidth.of(character)
                if column + width > 38 { lines += 1; column = 0 }
                column += width
            }
            if lines > 10 { return false }
        }
        return true
    }

    private static func question(_ prompt: Prompt, _ agent: AgentKind, _ before: [Trail.Step]) -> (text: String, buttons: [NoticeButton])? {
        let ask = Ask(prompt, agent: agent), choices = PromptChoices(prompt), ids = prompt.options.map(\.id)
        guard !prompt.id.isEmpty, !prompt.fp.isEmpty, !ids.contains(""), !ids.contains("text"), Set(ids).count == ids.count,
              prompt.kind != .menu, prompt.kind != .plan, prompt.multi != true, prompt.more != true, (prompt.flip ?? []).isEmpty,
              (prompt.diff ?? "").isEmpty, ask.code.isEmpty, !ask.isIncomplete, !ask.lacksChanges, ask.draft == nil,
              prompt.step == nil || prompt.step == "1/1", !prompt.options.contains(where: { hasHiddenCharacters($0.label) }),
              !ask.body.isEmpty || !ask.lead.isEmpty else { return nil }
        var lines = before.map { $0.question + " " + $0.answer } + [ask.step, ask.lead, ask.body].compactMap { $0 }
        lines += ask.code + ask.replies.flatMap { [$0.question, $0.answer] } + ask.notes
        if let warning = ask.warning { lines.append(warning) }
        lines += choices.remarks(in: prompt)
        var buttons: [NoticeButton] = []
        if prompt.kind == .approval {
            for option in choices.wider {
                lines.append(option.label)
                if let meaning = OptionWords.meaning(option) { lines.append(meaning) }
            }
            if let accept = choices.accept, ask.warning == nil {
                buttons.append(.init(id: "option." + accept.id, label: choices.label(accept, in: prompt)))
            }
            if let reject = choices.reject {
                buttons.append(.init(id: "option." + reject.id, label: "拒绝", destructive: true))
            }
        } else {
            guard prompt.options.count <= 4, choices.wider.isEmpty else { return nil }
            for option in prompt.options {
                let label = OptionWords.recommended(choices.label(option, in: prompt))
                guard !label.text.isEmpty, !label.text.contains(where: \.isNewline) else { return nil }
                lines.append(label.text + (label.isRecommended ? "（推荐）" : ""))
                if let hint = OptionWords.hint(option, in: prompt) { lines.append(hint) }
                if ask.warning == nil || option.role == .reject {
                    buttons.append(.init(id: "option." + option.id, label: String(label.text.prefix(40)), destructive: option.role == .reject))
                }
            }
        }
        if prompt.kind != .approval, prompt.freeText, ask.warning == nil {
            if buttons.count == 4 { lines.append("想自己写，点开会话。") } else { buttons.append(.write) }
        }
        let body = lines.filter { !$0.isEmpty }.joined(separator: "\n")
        if body.contains("[已隐藏]") {
            let refusals = buttons.filter(\.destructive)
            guard refusals.count == 1, let reject = refusals.first else { return nil }
            buttons = [.init(id: reject.id, label: "拒绝", destructive: true)]
        }
        guard !buttons.isEmpty, Set(buttons.map(\.label)).count == buttons.count, fits(body) else { return nil }
        return (body, buttons)
    }
}

/// Each posting has its own ticket even when the session id is reused.
struct NoticeTicket: Codable, Equatable {
    var nonce = UUID().uuidString
    let mac: UUID
    let target: NoticeTarget

    func matches(_ request: UNNotificationRequest) -> Bool {
        request.identifier == target.session && request.content.categoryIdentifier == "notice." + nonce
    }
}

struct NoticeResponse: Codable {
    let ticket: NoticeTicket
    let button: String
    var words: String?
    let title: String
    let place: String?
    var reported: Bool?
    var handed: Bool?

    var target: NoticeTarget { ticket.target }
    var nonce: String { ticket.nonce }
}

enum NoticeOutcome: String, Codable {
    case waiting, delivered, changed, offline, refused, unknown, storage
    var words: String? {
        switch self {
        case .changed: return "问题已经变了，没有替你回答。点开看看"
        case .offline: return "没连上 Mac，还没有回答。点开看看"
        case .refused: return "没有送到。点开看看"
        case .unknown, .waiting: return "不确定有没有送到。点开看看"
        case .storage: return "手机没能保存这次回答。点开看看"
        case .delivered: return nil
        }
    }
}

struct NoticeReceipt: Codable {
    var at: Date
    var outcome: NoticeOutcome
}

extension PhoneRecord {
    mutating func rememberNotice(_ nonce: String, _ outcome: NoticeOutcome, now: Date) {
        if noticeReceipts == nil { noticeReceipts = [:] }
        noticeReceipts?[nonce] = nil
        trimNoticeReceipts(now: now, limit: 255)
        noticeReceipts?[nonce] = NoticeReceipt(at: now, outcome: outcome)
    }

    @discardableResult mutating func trimNoticeReceipts(now: Date, limit: Int = 256) -> Bool {
        guard let receipts = noticeReceipts else { return false }
        let oldest = now.addingTimeInterval(-30 * 24 * 3600)
        let recent = receipts.filter { $0.value.at >= oldest }.sorted { $0.value.at > $1.value.at }.prefix(limit)
        guard recent.count < receipts.count else { return false }
        noticeReceipts = Dictionary(uniqueKeysWithValues: recent.map { ($0.key, $0.value) })
        return true
    }
}

/// Protect words received during a cold launch, before the correct Mac's journal can be opened.
/// An interrupted response is recovered as text or by querying its nonce. Recovery never submits it.
struct NoticeInbox {
    static let local = Self(folder: URL.applicationSupportDirectory.appending(path: "NoticeResponses"))
    let folder: URL
    // Pruning can rename a ticket in either direction. Intake must see the whole move or none of it.
    private let disk = DispatchQueue(label: "NoticeResponses", qos: .userInitiated)

    func onDisk<Value>(_ work: @escaping @Sendable (Self) -> Value, then apply: @escaping @MainActor (Value) -> Void) {
        disk.async {
            let result = work(self)
            DispatchQueue.main.async { apply(result) }
        }
    }

    func onDisk<Value>(_ work: @escaping @Sendable (Self) -> Value) async -> Value {
        await withCheckedContinuation { continuation in
            disk.async { continuation.resume(returning: work(self)) }
        }
    }

    private func ticketFile(_ nonce: String) -> URL { file(nonce).appendingPathExtension("ticket") }

    // The empty ticket is consumed at intake. After the bounded journal receipt has aged out,
    // a duplicate still cannot act, while an older notice that is still delivered can.
    func issue(_ nonce: String) throws {
        try prepare()
        try Data().write(to: ticketFile(nonce), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    private func retired(_ nonce: String) -> URL { file(nonce).appendingPathExtension("retired") }
    private func exists(_ url: URL) throws -> Bool {
        var info = stat()
        if lstat(url.path, &info) == 0 { return true }
        if errno == ENOENT { return false }
        throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }

    func issued(_ nonce: String) throws -> Bool {
        try exists(ticketFile(nonce)) || exists(retired(nonce))
    }

    private func unlinkFile(_ url: URL) throws -> Bool {
        if unlink(url.path) == 0 { return true }
        if errno == ENOENT { return false }
        throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }

    @discardableResult func consume(_ nonce: String) throws -> Bool {
        let current = try unlinkFile(ticketFile(nonce))
        let old = try unlinkFile(retired(nonce))
        return current || old
    }

    func take(_ response: NoticeResponse) throws -> Bool {
        guard try !exists(file(response.nonce)), try issued(response.nonce) else { return false }
        try save(response)
        guard try consume(response.nonce) else { throw CocoaError(.fileNoSuchFile) }
        return true
    }

    func prune(keeping ids: Set<String>, now: Date) {
        let keys: Set<URLResourceKey> = [.contentModificationDateKey]
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: Array(keys))) ?? []
        for url in files where UUID(uuidString: url.lastPathComponent) != nil && expired(url.lastPathComponent, now: now) {
            remove(url.lastPathComponent)
        }
        for url in files where ["ticket","retired"].contains(url.pathExtension) {
            let id = url.deletingPathExtension().lastPathComponent
            if ids.contains("notice." + id) {
                if url.pathExtension == "retired" { try? FileManager.default.moveItem(at: url, to: ticketFile(id)) }
            } else if url.pathExtension == "ticket" {
                // Start the grace period when the notice disappears, even after a long absence.
                do {
                    try FileManager.default.setAttributes([.modificationDate: now], ofItemAtPath: url.path)
                    try FileManager.default.moveItem(at: url, to: retired(id))
                } catch {}
            } else if let date = try? url.resourceValues(forKeys: keys).contentModificationDate,
                      now.timeIntervalSince(date) > 30 * 24 * 3600 { _ = try? consume(id) }
        }
    }

    func file(_ nonce: String) -> URL { folder.appending(path: nonce) }

    private func prepare() throws {
        let files = FileManager.default
        try files.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
        var directory = folder, flags = URLResourceValues()
        flags.isExcludedFromBackup = true
        try directory.setResourceValues(flags)
    }

    func save(_ response: NoticeResponse) throws {
        try prepare()
        try JSONEncoder().encode(response).write(to: file(response.nonce), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    // The intent and text are now in the Mac's journal. Replace the intake copy before the
    // first socket write, so even an aged-out receipt can never return delivered text to a draft.
    func handOff(_ response: NoticeResponse) -> Bool {
        var marker = response
        marker.words = nil
        marker.handed = true
        do { try save(marker); return true } catch { return false }
    }

    /// A protected directory can be unreadable at launch. Try again after restoration.
    fileprivate func responseNames() -> [String]? {
        do { return try FileManager.default.contentsOfDirectory(atPath: folder.path).filter { UUID(uuidString: $0) != nil } }
        catch CocoaError.fileReadNoSuchFile { return [] }
        catch { return nil }
    }

    func remaining(in names: [String]? = nil) -> [NoticeResponse] {
        (names ?? responseNames() ?? []).compactMap { name in
            guard let data = try? Data(contentsOf: file(name)),
                  let value = try? JSONDecoder().decode(NoticeResponse.self, from: data), value.nonce == name else { return nil }
            return value
        }
    }

    func expired(_ nonce: String, now: Date) -> Bool {
        guard let date = try? file(nonce).resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate else { return false }
        return now.timeIntervalSince(date) >= 30 * 24 * 3600
    }

    @discardableResult func remove(_ nonce: String) -> Bool {
        // The intake is also the duplicate guard while a ticket still exists.
        do {
            try consume(nonce)
            _ = try unlinkFile(file(nonce))
            return true
        } catch { return false }
    }
}

@MainActor final class NoticeActions {
    private final class Run {
        let response: NoticeResponse
        let start: Date
        let recovering: Bool
        var completions: [() -> Void]
        var task = UIBackgroundTaskIdentifier.invalid
        var beat: LinkTimer?
        var linkLimit: LinkTimer?
        var limit: LinkTimer?
        var mac: AppStore?
        var submitted = false
        var reporting = false
        init(_ response: NoticeResponse, start: Date, recovering: Bool, done: @escaping () -> Void) {
            self.response = response
            self.start = start
            self.recovering = recovering
            completions = [done]
        }
    }

    private let macs: Macs
    private let herald: Herald
    private let clock: LinkClock
    private let inbox: NoticeInbox
    private let backgroundTasks: Bool
    private var runs: [String: Run] = [:]

    init(_ macs: Macs, herald: Herald, clock: LinkClock, inbox: NoticeInbox, backgroundTasks: Bool = true) {
        self.macs = macs
        self.herald = herald
        self.clock = clock
        self.inbox = inbox
        self.backgroundTasks = backgroundTasks
    }

    func recover() {
        let busy = Set(runs.keys), now = clock.now
        inbox.onDisk { inbox -> [NoticeResponse]? in
            guard let names = inbox.responseNames() else { return nil }
            return inbox.remaining(in: names.filter { nonce in
                guard !busy.contains(nonce) else { return false }
                if inbox.expired(nonce, now: now) { inbox.remove(nonce); return false }
                return true
            })
        } then: { [weak self] responses in
            guard let self, responses?.isEmpty != true else { return }
            let restoring = withObservationTracking { self.macs.isRestoring } onChange: { [weak self] in
                Task { @MainActor in self?.recover() }
            }
            guard !restoring, let responses else { return }
            // A live action may have arrived while the directory was being read.
            for response in responses where self.runs[response.nonce] == nil {
                guard self.macs.all.contains(where: { $0.noticeOwner == response.ticket.mac }) else { continue }
                self.intake(response, recovering: true, done: {})
            }
        }
    }

    func receive(_ response: NoticeResponse, done: @escaping () -> Void) {
        guard UUID(uuidString: response.nonce) != nil else { return done() }
        if let run = runs[response.nonce] { run.completions.append(done); return }
        if macs.all.first(where: { $0.noticeOwner == response.ticket.mac })?.noticeOutcome(response) != nil { return done() }
        intake(response, recovering: false, done: done)
    }

    private func intake(_ response: NoticeResponse, recovering: Bool, done: @escaping () -> Void) {
        // Reserve the nonce before leaving the main actor, including during a cold launch.
        let run = Run(response, start: clock.now, recovering: recovering, done: done)
        runs[response.nonce] = run
        inbox.onDisk { inbox -> Bool? in
            do {
                if recovering { try inbox.consume(response.nonce); return true }
                return try inbox.take(response)
            } catch { return nil }
        } then: { [self] taken in
            if taken == false {
                finish(run)
                // A duplicate can have crossed recovery of an interrupted intake.
                recover()
                return
            }
            // If storage is full the existing per-Mac journal may still accept a replacement.
            let recorded = macs.all.first { $0.noticeOwner == response.ticket.mac }?.noticeOutcome(response)
            begin(run, failed: taken == nil && recorded == nil ? .storage : nil)
        }
    }

    private func begin(_ run: Run, failed: NoticeOutcome?) {
        let response = run.response, elapsed = clock.now.timeIntervalSince(run.start)
        run.linkLimit = clock.after(max(0, 20 - elapsed)) { [weak self, weak run] in
            guard let self, let run, !run.reporting, !run.submitted else { return }
            let mac = self.macs.all.first { !$0.isRestoring && $0.noticeOwner == response.ticket.mac }
            run.mac = mac
            if mac?.noticeOutcome(response) == .waiting { return }
            self.report(run, mac?.keepNotice(response, outcome: .offline) ?? .offline)
        }
        run.limit = clock.after(max(0, 25 - elapsed)) { [weak self, weak run] in
            if let run { self?.expire(run) }
        }
        if backgroundTasks {
            run.task = UIApplication.shared.beginBackgroundTask(withName: "Notice") { [weak self, weak run] in
                MainActor.assumeIsolated { if let run { self?.expire(run) } }
            }
            if run.task == .invalid {
                let mac = macs.all.first { $0.noticeOwner == response.ticket.mac }
                run.mac = mac
                let outcome = failed ?? .offline
                return report(run, mac?.keepNotice(response, outcome: outcome) ?? outcome)
            }
        }
        if let failed {
            run.mac = macs.all.first { $0.noticeOwner == response.ticket.mac }
            return report(run, run.mac?.keepNotice(response, outcome: failed) ?? failed)
        }
        check(run)
    }

    private func check(_ run: Run) {
        if let outcome = advance(run) { return report(run, outcome) }
        run.beat = clock.after(0.1) { [weak self, weak run] in if let run { self?.check(run) } }
    }

    /// A nil outcome waits for restoration, a fresh inbox, or the result of the one write.
    private func advance(_ run: Run) -> NoticeOutcome? {
        let response = run.response, expired = clock.now.timeIntervalSince(run.start) >= 20
        let mac = macs.all.first { !$0.isRestoring && $0.noticeOwner == response.ticket.mac }
        if let previous = run.mac, previous !== mac { return run.submitted ? .unknown : .changed }
        guard let mac, !macs.isRestoring else {
            guard expired else { return nil }
            run.mac = mac
            return mac?.keepNotice(response, outcome: .offline) ?? .offline
        }
        let borrowed = run.mac != nil
        run.mac = mac
        if let receipt = mac.noticeOutcome(response) {
            if receipt != .waiting { return receipt }
            if !borrowed { mac.borrowNotice(response, until: run.start.addingTimeInterval(25)) }
            if run.recovering, mac.canActOnNotice(response) { mac.checkNotice(response.nonce) }
            return nil
        }
        if run.submitted { return .unknown }
        if run.recovering || expired { return mac.keepNotice(response, outcome: response.handed == true ? .unknown : .offline) }
        if !borrowed { mac.borrowNotice(response, until: run.start.addingTimeInterval(25)) }
        if mac.isConnected, mac.isUnsure { return mac.keepNotice(response, outcome: .changed) }
        guard mac.canActOnNotice(response) else { return nil }
        let target = response.target
        guard let card = macs.card(target.session), macs.of(card.id) === mac, card.agent == target.agent,
              card.key == target.key, card.canReceiveDraft else { return mac.keepNotice(response, outcome: .changed) }
        if target.end != nil, response.button == NoticeButton.reply.id {
            _ = mac.replyToNotice(response, inbox: inbox)
        } else if let prompt = card.prompt, let offer = herald.offering(card, .all), offer.target == target,
                  offer.buttons.contains(where: { $0.id == response.button }) {
            let answer: Answer
            if response.button == NoticeButton.write.id, let words = response.words { answer = .text(words) }
            else if response.button.hasPrefix("option."), response.words == nil {
                answer = .option(String(response.button.dropFirst(7)))
            } else { return mac.keepNotice(response, outcome: .changed) }
            _ = mac.answer(prompt, in: card.id, with: answer, notice: (response, inbox))
        } else { return mac.keepNotice(response, outcome: .changed) }
        run.submitted = true
        let receipt = mac.noticeOutcome(response) ?? .storage
        return receipt == .waiting ? nil : receipt
    }

    private func report(_ run: Run, _ outcome: NoticeOutcome) {
        guard !run.reporting else { return }
        run.reporting = true
        run.beat = nil
        run.mac?.endNotice(run.response.nonce)
        let completed = { [weak self] in
            guard let self else { return }
            let settled = run.mac?.noticeOutcome(run.response).map { $0 != .waiting } == true
            let handed = settled || (run.submitted && outcome != .storage)
            self.inbox.onDisk { [response = run.response] inbox in
                if settled && inbox.remove(response.nonce) { return }
                var marker = response
                if handed { marker.handed = true; marker.words = nil }
                marker.reported = true
                try? inbox.save(marker)
            } then: {
                self.finish(run)
                if run.mac == nil { self.recover() }
            }
        }
        if run.response.reported == true { completed() }
        else { herald.report(run.response, outcome, done: completed) }
    }

    private func expire(_ run: Run) {
        let response = run.response
        if !run.reporting {
            run.mac?.expireNotice(response)
            let outcome = run.mac?.keepNotice(response, outcome: .offline) ?? .offline
            report(run, outcome)
        }
        finish(run)
    }

    private func finish(_ run: Run) {
        let completions = run.completions
        guard !completions.isEmpty else { return }
        run.completions.removeAll()
        run.limit = nil
        run.linkLimit = nil
        run.beat = nil
        runs[run.response.nonce] = nil
        for complete in completions { complete() }
        if run.task != .invalid { UIApplication.shared.endBackgroundTask(run.task) }
    }
}

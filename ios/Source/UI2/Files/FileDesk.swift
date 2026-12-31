import Foundation
import SwiftUI
import UniformTypeIdentifiers

/// Something that was chosen and is not read yet. `load` brings a copy that is ours, under its own name.
struct FileChoice: Sendable {
    var isPicture = true
    var load: @Sendable () async throws -> URL
}

/// Makes chosen files ready and brings them to the Mac, while the user still
/// writes. What belongs to which draft or message is kept by the store.
@MainActor @Observable final class FileDesk {
    /// A place on the shelf for something that is still being read.
    struct Waiting: Equatable, Identifiable {
        let id: String
        var isPicture: Bool
        var recipient: DraftRecipient
    }

    enum Problem: Equatable {
        case line, full, large, empty, unsupported
        var words: String {
            switch self {
            case .line: return "没有传上去"
            case .full: return "没有传上去，Mac 上放不下了"
            case .large: return "太大了，一个文件最多 25 MB"
            case .empty: return FileRules.empty
            case .unsupported: return "这台 Mac 暂时不能接收文件"
            }
        }
    }

    private(set) var reading: [SessionID: [Waiting]] = [:]
    /// Why something could not be added.
    private(set) var notes: [SessionID: String] = [:]
    /// How much of a file has left, from 0 to 1.
    private(set) var progress: [Attachment.ID: Double] = [:]
    private(set) var problems: [Attachment.ID: Problem] = [:]

    @ObservationIgnored private unowned let store: AppStore
    @ObservationIgnored private var reads: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var order: [SessionID: [String]] = [:]
    @ObservationIgnored private var runs: [Attachment.ID: Run] = [:]
    @ObservationIgnored private var tries: [Attachment.ID: Int] = [:]
    @ObservationIgnored private var pauses: [Attachment.ID: LinkTimer] = [:]

    private final class Run {
        let nonce = UUID().uuidString
        let file: Attachment
        var token: String?
        var pipe: FilePipe?
        var timer: LinkTimer?
        init(_ file: Attachment) { self.file = file }
        deinit { pipe?.cancel() }
    }

    init(store: AppStore) { self.store = store }

    var isBusy: Bool { !runs.isEmpty }

    // MARK: Choosing

    func position(_ file: String, in id: SessionID) -> Int {
        order[id]?.firstIndex(of: file) ?? Int.max
    }

    func ordered(_ files: [Attachment], in id: SessionID) -> [Attachment] {
        files.sorted { position($0.id, in: id) < position($1.id, in: id) }
    }

    func take(_ choices: [FileChoice], for id: SessionID) {
        let room = FileRules.most - store.files(in: id).count - (reading[id]?.count ?? 0)
        notes[id] = choices.count > room ? "一条消息最多带 \(FileRules.most) 个文件" : nil
        let recipient = DraftRecipient(store.sessions.first { $0.id == id })
        let new = choices.prefix(max(0, room)).map { (Waiting(id: UUID().uuidString, isPicture: $0.isPicture, recipient: recipient), $0) }
        guard !new.isEmpty else { return }
        store.conversation(id).cancelPreparation("文件有改动，已取消发送")
        let before = store.files(in: id).map(\.id) + (reading[id] ?? []).map(\.id)
        order[id] = before.sorted { position($0, in: id) < position($1, in: id) } + new.map(\.0.id)
        reading[id, default: []] += new.map(\.0)
        let pairing = store.pairing, now = store.clock.now.linkMilliseconds
        // One iCloud transfer can wait indefinitely. The others keep their places.
        for (place, choice) in new {
            reads[place.id] = Task(priority: .userInitiated) { [weak self, weak store] in
                var issue: String?
                do {
                    let (file, url) = try await Self.prepare(choice, id: place.id, at: now)
                    defer { Self.discardCopy(url) }
                    guard let self, let store, !Task.isCancelled, pairing == store.pairing,
                          let owner = self.reading[id]?.first(where: { $0.id == place.id })?.recipient else { return }
                    issue = FileRules.refusal(file.name, file.size, beside: store.files(in: id))
                    if issue == nil, !store.attach(file, from: url, to: id, for: owner) { issue = "手机上没有地方了，没有加上" }
                } catch { issue = (error as? TooLarge)?.words ?? "这个文件读不出来，没有加上" }
                guard let self, let store, !Task.isCancelled, pairing == store.pairing else { return }
                if let issue {
                    let chat = store.conversation(id)
                    self.notes[id] = chat.isPreparing ? issue + "，已取消发送" : issue
                    chat.cancelPreparation()
                }
                self.finished(place.id, in: id)
            }
        }
    }

    func resolveRecipients(_ cards: [SessionCard]) {
        guard !reading.isEmpty else { return }
        for card in cards where card.was != nil {
            for (index, place) in (reading[card.id] ?? []).enumerated() where card.replaces(place.recipient.key, for: place.recipient.agent) {
                reading[card.id]?[index].recipient.key = card.key
            }
        }
    }

    private func finished(_ file: String, in id: SessionID) {
        reads[file] = nil
        reading[id]?.removeAll { $0.id == file }
        if reading[id]?.isEmpty == true {
            reading[id] = nil
            store.conversation(id).finishedReading()
            if store.card(id)?.messageLimit != nil { advance() }
        }
    }

    func remove(_ file: String, from id: SessionID) {
        notes[id] = nil
        store.conversation(id).cancelPreparation("文件已移除，已取消发送")
        reads[file]?.cancel()
        finished(file, in: id)
        store.detach(file, from: id)
    }

    /// What does not concern the draft any more.
    func clearNote(_ id: SessionID) { if notes[id] != nil { notes[id] = nil } }
    func say(_ note: String, in id: SessionID) { notes[id] = note }

    // MARK: Reading, on another thread

    private struct TooLarge: Error { let words: String }

    /// Each copy lies in a folder of its own, so that it keeps its name.
    nonisolated static func draft(_ name: String) throws -> URL {
        let folder = URL.temporaryDirectory.appending(path: "chosen/" + UUID().uuidString, directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder.appending(path: FileRules.name(name))
    }

    nonisolated private static func discardCopy(_ url: URL) {
        let folder = url.deletingLastPathComponent()
        guard folder.deletingLastPathComponent().standardizedFileURL == URL.temporaryDirectory.appending(path: "chosen", directoryHint: .isDirectory).standardizedFileURL,
              UUID(uuidString: folder.lastPathComponent) != nil else { return }
        try? FileManager.default.removeItem(at: folder)
    }

    /// Of a file that belongs to somebody else. iCloud may have to bring it first.
    nonisolated static func copy(_ source: URL) throws -> URL {
        let isOpen = source.startAccessingSecurityScopedResource()
        defer { if isOpen { source.stopAccessingSecurityScopedResource() } }
        let size = try source.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        let isPicture = UTType(filenameExtension: source.pathExtension)?.conforms(to: .image) == true
        // A picture may become small enough. Anything else is refused before it is copied.
        if size > FileRules.each, !isPicture { throw TooLarge(words: FileRules.refusal(source.lastPathComponent, size, beside: []) ?? "") }
        let goal = try draft(source.lastPathComponent)
        var problem: NSError?, result: Result<Void, Error>?
        NSFileCoordinator().coordinate(readingItemAt: source, error: &problem) { url in result = Result { try FileManager.default.copyItem(at: url, to: goal) } }
        if let problem { throw problem }
        try result?.get()
        return goal
    }

    // Download in parallel, but never decode ten full-size photos at once.
    private actor Decoder {
        func ready(_ url: URL) throws -> PictureRules.Ready? {
            try Task.checkCancellation()
            return PictureRules.ready(try Data(contentsOf: url, options: .mappedIfSafe))
        }
    }
    private static let decoder = Decoder()

    nonisolated static func prepare(_ choice: FileChoice, id: String, at now: Int64) async throws -> (Attachment, URL) {
        try Task.checkCancellation()
        var url = try await choice.load(), shape: Double?
        var done = false
        defer { if !done { discardCopy(url) } }
        try Task.checkCancellation()
        var type = UTType(filenameExtension: url.pathExtension)
        if choice.isPicture || type?.conforms(to: .image) == true {
            if let ready = try await decoder.ready(url) {
                (type, shape) = (ready.type, ready.shape)
                // A new place, because the old bytes may still be read from the old one.
                let goal = try draft(FileRules.name(url.lastPathComponent, ext: ready.type == .jpeg ? "jpg" : ready.type.preferredFilenameExtension))
                try ready.data.write(to: goal)
                discardCopy(url)
                url = goal
            }
        }
        let size = try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int ?? 0
        done = true
        return (Attachment(id: id, name: url.lastPathComponent, kind: type?.preferredMIMEType ?? "application/octet-stream", size: size, shape: shape, at: now), url)
    }

    // MARK: To the Mac

    /// Goes on with whatever is missing there. Safe to call at any time.
    func advance() {
        let wanted = store.filesToBring.filter { problems[$0.id] == nil && pauses[$0.id] == nil }
        for id in runs.keys where !store.isWanted(id) { finish(id) }
        guard store.delivers, !wanted.isEmpty else { return }
        // Drafts and queued messages saved before empty files were refused.
        let empty = wanted.filter { $0.size == 0 }
        if !empty.isEmpty { return fail(empty.map(\.id), .empty) }
        // Only this connection's welcome can rule out an upload.
        if !store.isDemo, store.hasWeb != nil, store.hasFiles == false {
            return fail(wanted.map(\.id), .unsupported)
        }
        guard store.isDemo || store.webLease != nil else { return store.openWeb() }
        // Three at once: each waits for the Mac three times, and that is slow on a long line.
        for file in wanted where runs[file.id] == nil && runs.count < 3 {
            let run = Run(file)
            runs[file.id] = run
            progress[file.id] = 0
            watch(run)
            store.write(PhoneMessage(type: "file.put", nonce: run.nonce, file: FilePut(nonce: run.nonce, name: file.name, size: file.size, kind: file.kind)))
        }
    }

    func receive(_ event: HostMessage) {
        guard let run = runs.values.first(where: { event.nonce == $0.nonce || event.token != nil && event.token == $0.token }) else { return }
        switch event.type {
        case "file.ready":
            guard let token = event.token, run.token == nil else { return }
            run.token = token
            watch(run)
            if store.isDemo { return pretend(run) }
            guard let lease = store.webLease.map(WebPages.tunnelLease) else { return fail(run) }
            run.pipe = FilePipe(store.place(of: run.file), size: run.file.size, token: token, over: lease) { [weak self, weak run] part in
                guard let self, let run, self.runs[run.file.id] === run else { return }
                self.progress[run.file.id] = part
                self.watch(run)
            } failed: { [weak self, weak run] in
                guard let self, let run else { return }
                self.fail(run)
            }
            if run.pipe == nil { fail(run) }
        case "file.done":
            guard let token = run.token else { return }
            finish(run.file.id)
            tries[run.file.id] = nil
            store.brought(run.file.id, as: token)
            advance()
        case "file.error": fail(run, event.code == "full" ? .full : event.code == "too_large" ? .large : .line)
        default: break
        }
    }

    /// The demo has no Mac behind it.
    private func pretend(_ run: Run, _ part: Double = 0.2) {
        run.timer = store.clock.after(0.25) { [weak self, weak run] in
            guard let self, let run, self.runs[run.file.id] === run else { return }
            self.progress[run.file.id] = part
            if part < 1 { self.pretend(run, part + 0.2) } else { self.receive(HostMessage(type: "file.done", token: run.token)) }
        }
    }

    /// Nothing has happened for a while.
    private func watch(_ run: Run) {
        run.timer = store.clock.after(30) { [weak self, weak run] in if let self, let run { self.fail(run) } }
    }

    private func finish(_ id: Attachment.ID) {
        runs[id]?.pipe?.cancel()
        runs[id] = nil
        progress[id] = nil
    }

    private func fail(_ run: Run, _ problem: Problem = .line) {
        let id = run.file.id
        guard runs[id] === run else { return }
        finish(id)
        fail([id], problem)
    }

    /// No upload has begun yet. A missing lease costs each waiting file one try.
    func missedLease(timedOut: Bool) {
        let waiting = store.filesToBring.map(\.id).filter { problems[$0] == nil && pauses[$0] == nil }
        fail(waiting, .line, pause: !timedOut)
    }

    private func fail(_ files: [Attachment.ID], _ problem: Problem, pause: Bool = true) {
        for id in files { noteFailure(id, problem, pause: pause) }
        // Mark all of them before releasing any queue. Its next message can need a lease too.
        for id in files where problems[id] != nil { store.stopWaiting(for: id, because: problem.words) }
        advance()
    }

    private func noteFailure(_ id: Attachment.ID, _ problem: Problem, pause: Bool) {
        let count = (tries[id] ?? 0) + 1
        tries[id] = count
        if problem == .line, count < 3 {
            // Two more times, without a word.
            guard pause else { return }
            pauses[id] = store.clock.after(Double(count) * 1.5) { [weak self] in
                self?.pauses[id] = nil
                self?.advance()
            }
        } else {
            problems[id] = problem
        }
    }

    /// The connection has gone, and every half of a file with it.
    func cut() {
        for id in Array(runs.keys) { finish(id) }
        tries.removeAll()
        pauses.removeAll()
        // The next connection may be a better one.
        problems = problems.filter { $0.value != .line && $0.value != .unsupported }
    }

    func again(_ files: [Attachment.ID]) {
        for id in files { (problems[id], tries[id]) = (nil, nil) }
        advance()
    }

    func reset() {
        cut()
        for read in reads.values { read.cancel() }
        reads = [:]
        order = [:]
        (reading, notes, problems) = ([:], [:], [:])
    }
}

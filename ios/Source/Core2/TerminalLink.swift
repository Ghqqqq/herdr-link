import Foundation
import Observation

@MainActor @Observable final class TerminalLink {
    struct Frame: Equatable {
        var bytes: Data
        var cols: Int
        var rows: Int
        var full: Bool

        var package: [String: Any] {
            ["bytes": bytes.base64EncodedString(), "cols": cols, "rows": rows, "full": full]
        }
    }

    /// For whom a paste is. The Mac compares it with who is in the terminal
    /// immediately before the write, and drops the key when they differ.
    struct Recipient: Equatable {
        var agent: AgentKind
        var key: String
    }

    let id: SessionID
    /// Numbers are scoped to the current view. Read after a successful write.
    private(set) var lastSequence = 0
    /// Legacy progress for settling the display. Use acknowledged/dropped for individual writes.
    private(set) var lastConfirmed = 0
    private(set) var view = 0
    private(set) var lastDropped: Int?
    @ObservationIgnored var onDropped: ((Int) -> Void)?
    private(set) var ready = false
    private(set) var historyLines: [String] = []
    private(set) var hasMore = false
    @ObservationIgnored var onFrame: ((Frame) -> Void)?
    @ObservationIgnored var onHistory: (([String], Bool) -> Void)?
    @ObservationIgnored var onClosed: ((String?) -> Void)?
    @ObservationIgnored private weak var store: AppStore?
    @ObservationIgnored private var viewport = Viewport(cols: 48, rows: 30)
    @ObservationIgnored private var requestedSize: Viewport?
    @ObservationIgnored private var sizeCheck: LinkTimer?
    @ObservationIgnored private(set) var extendedKeys = false
    @ObservationIgnored private(set) var program: String?
    /// Only the uncertainty survives leaving the view, never the keys.
    var unconfirmed = false
    @ObservationIgnored private(set) var attached = false
    @ObservationIgnored private var tagged = false
    private var awaitingEcho = Set<Int>()
    private var droppedKeys = Set<Int>()
    // The original terminal screen also uses progress to grant trust after
    // Return. Keep it behind every Return that hasn't had its own reply.
    @ObservationIgnored private var pendingReturns = Set<Int>()
    @ObservationIgnored private var highestReply = 0

    func acknowledged(_ n: Int) -> Bool {
        n > 0 && n <= lastSequence && !awaitingEcho.contains(n) && !droppedKeys.contains(n)
    }

    func dropped(_ n: Int) -> Bool { droppedKeys.contains(n) }

    init(id: SessionID, store: AppStore) {
        self.id = id
        self.store = store
    }

    func open(cols: Int, rows: Int) {
        if attached { detach(release: true) }
        resize(cols: cols, rows: rows)
        store?.open(self)
    }

    func attach() {
        if attached { syncSize(); return }
        guard let store, store.owns(self), store.accepts else { return }
        attached = true
        if view != 0 { tagged = true }
        view = store.nextTerminalView()
        requestedSize = viewport
        if !store.write(PhoneMessage(type: "term.open", id: id, cols: viewport.cols, rows: viewport.rows, view: view)) {
            detach(release: false)
        }
    }

    func resize(cols: Int, rows: Int) {
        let size = Viewport(cols: cols, rows: rows)
        guard size != viewport else { return }
        viewport = size
        syncSize()
    }

    private func syncSize() {
        guard ready, requestedSize != viewport, let store, store.isOnline else { return }
        requestedSize = viewport
        requestSize(store, retries: 2)
    }

    private func requestSize(_ store: AppStore, retries: Int) {
        // An older bridge may time out on the lock without naming this view.
        sizeCheck = store.clock.after(3.25) { [weak self, view, viewport] in
            guard let self, self.view == view, self.ready, self.viewport == viewport, let store = self.store else { return }
            if !store.isOnline { self.requestedSize = nil; return }
            guard retries > 0 else { self.detach(release: true); return }
            self.requestSize(store, retries: retries - 1)
        }
        store.write(PhoneMessage(type: "term.size", id: id, cols: viewport.cols, rows: viewport.rows, view: view))
    }

    @discardableResult func key(_ key: ControlKey, view expected: Int? = nil, for recipient: Recipient? = nil, program: String? = nil) -> Bool {
        input(PhoneMessage(type: "term.key", id: id, key: key.rawValue, agent: recipient?.agent, to: recipient?.key, program: program), expected: expected)
    }

    @discardableResult func text(_ text: String, view expected: Int? = nil, for recipient: Recipient? = nil) -> Bool {
        guard InputRule.issue(text, submit: false) == nil else { return false }
        return input(PhoneMessage(type: "term.text", id: id, text: text, agent: recipient?.agent, to: recipient?.key), expected: expected)
    }

    // A paste is one validated terminal write. Multi-line approvals must
    // explicitly pace individual lines and Returns against term.echo.
    @discardableResult func paste(_ text: String, view expected: Int? = nil) -> Bool {
        self.text(text, view: expected)
    }

    private func input(_ command: PhoneMessage, expected: Int?) -> Bool {
        guard attached, ready, let store, store.owns(self), store.accepts,
              expected == nil || expected == view else { return false }
        var message = command
        let n = lastSequence + 1
        message.n = n
        message.view = view
        awaitingEcho.insert(n)
        if command.key == ControlKey.enter.rawValue { pendingReturns.insert(n) }
        lastSequence = n
        guard store.write(message) else {
            if message.view == view, awaitingEcho.remove(n) != nil {
                pendingReturns.remove(n)
                lastSequence -= 1
            }
            return false
        }
        return true
    }

    func scroll(older: Bool, lines: Int) {
        guard ready else { return }
        store?.write(PhoneMessage(type: "term.scroll", id: id, direction: older ? "up" : "down",
                                  lines: min(60, max(1, lines)), view: view))
    }

    func history(_ lines: Int = 384) {
        guard ready else { return }
        store?.write(PhoneMessage(type: "term.history", id: id, lines: min(2048, max(1, lines)), view: view))
    }

    func close() { store?.close(self) }

    func detach(release: Bool) {
        let sendClose = release && attached
        sizeCheck = nil
        extendedKeys = false
        program = nil
        if !awaitingEcho.isEmpty { unconfirmed = true }
        attached = false
        ready = false
        lastSequence = 0
        lastConfirmed = 0
        lastDropped = nil
        awaitingEcho.removeAll()
        droppedKeys.removeAll()
        pendingReturns.removeAll()
        highestReply = 0
        historyLines = []
        hasMore = false
        if sendClose { store?.write(PhoneMessage(type: "term.close", id: id, view: view)) }
    }

    func invalidate() {
        detach(release: false)
        store = nil
        historyLines = []
        hasMore = false
        onFrame = nil
        onHistory = nil
        onClosed = nil
        onDropped = nil
    }

    func receive(_ event: HostMessage) {
        guard attached, store?.owns(self) == true, event.id == id else { return }
        if let tag = event.view {
            guard tag == view else { return }
            tagged = true
        } else if tagged || store?.sessions.first(where: { $0.id == id })?.key != nil {
            return
        }
        switch event.type {
        case "term.ready":
            extendedKeys = event.features?.contains("term.keys") == true
            ready = true
            syncSize()
        case "term.closed":
            detach(release: false)
            onClosed?(event.code)
        case "term.echo":
            guard ready, let n = event.n, event.echo != nil || event.dropped == true,
                  awaitingEcho.contains(n) else { return }
            // A negative echo flag still acknowledges input. Only dropped
            // means the Mac did not pass this exact key to the terminal.
            if event.dropped == true {
                droppedKeys.insert(n)
                if pendingReturns.contains(n) { program = nil }
            }
            awaitingEcho.remove(n)
            pendingReturns.remove(n)
            highestReply = max(n, highestReply)
            let firstReturn = pendingReturns.min() ?? Int.max
            let progress = highestReply < firstReturn ? highestReply : n
            if progress < firstReturn && progress > lastConfirmed { lastConfirmed = progress }
            if event.dropped == true {
                lastDropped = n
                onDropped?(n)
            }
        case "term.frame":
            guard ready, let cols = event.cols, let rows = event.rows, let full = event.full,
                  (24...200).contains(cols), (6...90).contains(rows), let bytes = event.bytes else { return }
            if sizeCheck != nil {
                guard full, cols == viewport.cols, rows == viewport.rows else { return }
                sizeCheck = nil
            }
            if full || event.program != nil {
                program = store?.abilities.contains("term.program") == true && event.program?.isEmpty == false ? event.program : nil
            }
            onFrame?(Frame(bytes: bytes, cols: cols, rows: rows, full: full))
        case "term.history":
            guard let lines = event.lines, let more = event.hasMore else { return }
            historyLines = lines
            hasMore = more
            onHistory?(lines, more)
        default: break
        }
    }
}

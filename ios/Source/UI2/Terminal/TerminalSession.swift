import SwiftUI

/// Connects a `TerminalLink` with what is on the screen: size, frames, older
/// output, and the characters that were typed but not shown by the Mac yet.
@MainActor @Observable final class TerminalSession {
    /// The line at the cursor, as the Mac shows it.
    struct CommandLine: Equatable {
        var text: String
        /// Every key has been passed on and the Mac has had time to draw.
        var isSettled: Bool
        /// Something was typed on it that never became visible.
        var hasUnseen = false
        /// Nothing of it can be missing, see `TerminalPrompt.line`.
        var isCertain = true
        /// Where text would be inserted.
        var cursor: TerminalPoint?
        var isAtEnd = true
        /// All of it is known, and what is pasted goes behind it.
        var isKnown: Bool { isSettled && isCertain && !hasUnseen && isAtEnd }
    }

    /// Time for a program to draw after the Mac has passed on a key.
    static let drawing: TimeInterval = 0.4

    let id: SessionID
    let link: TerminalLink
    @ObservationIgnored let canvas: TerminalCanvas
    @ObservationIgnored let keyboard = TerminalKeyboard()
    /// The first live picture has arrived since the terminal was opened.
    private(set) var isLive = false
    /// Older output is on the screen.
    private(set) var isReading = false
    private(set) var isWide = false { didSet { canvas.setWide(isWide) } }
    /// The Mac does not send a picture, or has closed the terminal.
    private(set) var isLost = false
    private(set) var closeCode: String?
    /// Counts keys that the Mac did not pass on, because it was writing itself.
    private(set) var dropped = 0
    /// Changes when the line to run may have changed.
    private(set) var glances = 0
    /// Somebody looks at the line to run.
    @ObservationIgnored var followsLine = false { didSet { if followsLine { proveLine() } } }
    /// The first command in a shell has been confirmed and has been passed on.
    private(set) var isTrusted = false
    /// Something was typed while nothing could be written. It is gone.
    private(set) var hasLostKeys = false
    /// The rest of a paste that ended while the terminal was not on the screen.
    @ObservationIgnored var unsent: PasteDraft?
    /// Steps of a paste that are still to go, while one is running.
    private(set) var pasteLeft: Int?
    @ObservationIgnored private(set) var pasteLinesLeft = 0

    @ObservationIgnored let predicts: Bool
    @ObservationIgnored private var size: Viewport?
    @ObservationIgnored private var wanted = false
    @ObservationIgnored private var historyLimit = 384
    @ObservationIgnored private var watch: Task<Void, Never>?
    @ObservationIgnored private var echo = TerminalEcho()
    @ObservationIgnored private var marked = ""
    @ObservationIgnored private var settling: Task<Void, Never>?
    @ObservationIgnored private var isSettled = true
    /// The last key that was not plain typing. Answers overtake pictures, so in
    /// the same opening every later picture can still be one from before the key.
    /// Only the first picture of a new opening tells what stands at the cursor.
    @ObservationIgnored private var change: Int?
    /// That key was a Return. What is typed after it is a line of its own.
    @ObservationIgnored private var isNewLine = false
    /// Something typed did not become visible in time. Perhaps it is hidden, perhaps
    /// its picture is late. Only a new opening tells what the line says now.
    @ObservationIgnored private var isLate = false
    /// The terminal is being opened again for such a picture. The old one stays.
    private var renewal: (view: Int, target: PasteTarget)?
    /// The number of a renewed opening, and of the one that it goes on with.
    @ObservationIgnored private var renewed: (view: Int, opening: Int)?
    /// Every key of this opening up to `n` has been answered.
    @ObservationIgnored private var answered = (view: 0, n: 0)
    /// The Return that earns trust once exactly this one was passed on.
    @ObservationIgnored private var trust: (view: Int, n: Int)?
    @ObservationIgnored private var pasteTurn = 0
    /// Who runs in this terminal at the moment.
    @ObservationIgnored private let occupant: () -> (agent: AgentKind, key: String?)?
    @ObservationIgnored private let accepts: () -> Bool

    init(id: SessionID, link: TerminalLink, canvas: TerminalCanvas, predicts: Bool,
         accepts: @escaping () -> Bool, occupant: @escaping () -> (agent: AgentKind, key: String?)?) {
        self.accepts = accepts
        self.occupant = occupant
        self.id = id
        self.link = link
        self.canvas = canvas
        self.predicts = predicts
        canvas.resized = { [weak self] size in
            guard let self, size != self.size else { return }
            self.size = size
            guard self.wanted else { return }
            // Attached already: only the size is new. Otherwise the terminal opens now.
            if self.link.ready { self.link.resize(cols: size.cols, rows: size.rows) }
            else if !self.isLost { self.connect() }
        }
        canvas.readingChanged = { [weak self] in self?.isReading = $0 }
        canvas.wantsHistory = { [weak self] limit in
            guard let self, self.wanted else { return }
            self.historyLimit = limit
            self.link.history(limit)
        }
        // Programs that fill the screen move by one line for each message, whatever it says.
        canvas.wheeled = { [weak self] older, lines in
            guard let self, self.wanted else { return }
            for _ in 0..<min(40, lines) { self.link.scroll(older: older, lines: 1) }
        }
        link.onFrame = { [weak self] frame in self?.show(frame) }
        link.onHistory = { [weak self] lines, more in
            guard let self, self.wanted else { return }
            self.canvas.showHistory(lines, hasMore: more, limit: self.historyLimit)
            self.glance()
        }
        link.onDropped = { [weak self] n in self?.lost(n) }
        // A refusal can come before ready has ever changed.
        link.onClosed = { [weak self] code in
            guard let self, self.wanted else { return }
            self.watch?.cancel()
            self.renewal = nil
            self.closeCode = code
            self.readyChanged(false, online: true)
        }
        followAnswers()
    }

    private func followAnswers() {
        withObservationTracking { _ = link.lastConfirmed; _ = link.acknowledged(link.lastSequence) } onChange: { [weak self] in
            Task { @MainActor in self?.confirmed(); self?.followAnswers() }
        }
    }

    private func glance() { if followsLine { glances += 1 } }

    // MARK: Opening and closing

    func toggleWidth() {
        guard wanted, isLive, link.ready, !isRenewing, !isComposing else { return }
        isWide.toggle()
    }

    func open() {
        wanted = true
        isLost = false
        closeCode = nil
        renewal = nil
        if !isLive { canvas.goStale() }
        canvas.isOnStage = true
        connect()
    }

    private func connect() {
        guard let size else { return }
        let before = renewal.map { ($0.target, opening) }
        link.open(cols: size.cols, rows: size.rows)
        if let (target, opening) = before {
            renewal = (link.view, target)
            renewed = (link.view, opening)
        }
        expectPicture()
    }

    /// The number of the opening. A quiet renewal does not count as another one.
    private var opening: Int { renewed.map { $0.view == link.view ? $0.opening : link.view } ?? link.view }

    /// The terminal is opened again by itself, and nothing on the screen shows it.
    var isRenewing: Bool { renewal != nil }

    /// Opens the terminal again when somebody looks at a line that a key has
    /// changed. The Mac has passed on everything by then and had time to draw.
    private func proveLine() {
        guard followsLine, change != nil || isLate, renewal == nil, isSettled, isAnswered, wanted, isLive, link.ready, accepts(), pasteLeft == nil else { return }
        trust = nil
        renewal = (link.view, target)
        connect()
    }

    /// Nothing after a few seconds is a problem that the user should know about.
    private func expectPicture() {
        watch?.cancel()
        watch = Task { [weak self] in
            try? await Task.sleep(for: .seconds(8))
            guard let self, !Task.isCancelled, self.wanted, !self.isLive || self.isRenewing else { return }
            if self.isLive { self.isLive = false; self.canvas.goStale() }
            self.isLost = true
        }
    }

    /// The terminal is not on the screen any more. From here on nothing comes in
    /// and nothing goes out, and the Mac gets its size back.
    func rest() {
        guard wanted || isLive else { return }
        wanted = false
        isLive = false
        isLost = false
        closeCode = nil
        hasLostKeys = false
        renewal = nil
        watch?.cancel()
        forgetTyping()
        keyboard.holdsControl = false
        canvas.clearSelection()
        canvas.isOnStage = false
        canvas.toEnd(animated: false)
        isTrusted = false
        link.close()
        if isWide { isWide = false }
    }

    func readyChanged(_ ready: Bool, online: Bool) {
        guard wanted else { return }
        if !ready, isLost, !isLive { return }
        // The own quiet renewal. Its picture comes right behind.
        if renewed?.view == link.view, ready || isRenewing { return }
        renewal = nil
        forgetTyping()
        if link.unconfirmed { hasLostKeys = true }
        if ready {
            isLost = false
            closeCode = nil
            // Behind the same prompt there may be another machine by now.
            isTrusted = false
            canvas.requestHistory(historyLimit)
            return
        }
        isLive = false
        canvas.goStale()
        // The Mac has closed it although the connection is fine.
        if online {
            isLost = true
            if isWide { isWide = false }
        } else { watch?.cancel() }
    }

    /// Back online the store attaches by itself. A picture is expected again.
    func cameOnline() {
        guard wanted, link.attached else { return }
        isLost = false
        closeCode = nil
        expectPicture()
    }

    func end() {
        if isWide { rest() }
        watch?.cancel()
        settling?.cancel()
        pasteTurn += 1
        wanted = false
        link.onFrame = nil
        link.onHistory = nil
        link.onDropped = nil
        link.onClosed = nil
        canvas.close()
    }

    // MARK: Typing

    /// True only when the text is really on its way. `view` is the number of the
    /// opening that the text was meant for.
    @discardableResult
    func type(_ text: String, view: Int? = nil) -> Bool {
        guard !isComposing else { return false }
        stopPaste()
        return enter(text, view: view)
    }

    @discardableResult
    func press(_ key: ControlKey, view: Int? = nil, program: String? = nil) -> Bool {
        guard !isComposing else { return false }
        stopPaste()
        if key == .newline {
            guard let recipient = target.recipient, recipient.agent != .shell else { return false }
            if recipient.agent == .codex { return enter(key, view: view, for: recipient) }
            guard link.extendedKeys else { return false }
            return enter(ControlKey(rawValue: "newline"), view: view, for: recipient)
        }
        if key.isModifiedArrow, key != .shiftLeft, key != .shiftRight, !link.extendedKeys { return false }
        return enter(key, view: view, program: program)
    }

    /// Return for a line that was looked at. Trust comes with the answer of the Mac.
    func runFirst(earnsTrust: Bool, view: Int) -> Bool {
        guard press(.enter, view: view) else { return false }
        if earnsTrust { trust = (link.view, link.lastSequence) }
        return true
    }

    /// Until the first picture of a renewed opening nothing is taken. It would
    /// be a change that this picture may not show yet.
    private func enter(_ text: String, view: Int?, for recipient: TerminalLink.Recipient? = nil) -> Bool {
        guard wanted, isLive, !isRenewing, link.text(text, view: view ?? link.view, for: recipient) else { miss(); return false }
        count { $0.type(text) }
        return true
    }

    private func enter(_ key: ControlKey, view: Int?, for recipient: TerminalLink.Recipient? = nil, program: String? = nil) -> Bool {
        guard wanted, isLive, !isRenewing, link.key(key, view: view ?? link.view, for: recipient, program: program) else { miss(); return false }
        let isTyping = key == .backspace && echo.canErase
        count { $0.press(key) }
        if !isTyping { change = link.lastSequence; isNewLine = key == .enter; isLate = false }
        return true
    }

    /// Only what was written counts, so that the numbers stay those of the link.
    private func count(_ change: (inout TerminalEcho) -> Void) {
        canvas.toEnd(animated: false)
        canvas.followCursor()
        if hasLostKeys { forgetLostKeys() }
        change(&echo)
        isSettled = false
        settling?.cancel()
        glance()
        showEcho()
    }

    /// A key that was not written. What comes after it is not the line that was meant.
    func miss() {
        guard wanted else { return }
        isTrusted = false
        trust = nil
        echo.miss()
        if !accepts() || !link.ready || isRenewing { hasLostKeys = true }
        glance()
        showEcho()
    }

    var isComposing: Bool { !marked.isEmpty || canvas.catcher.markedTextRange != nil }

    func compose(_ text: String) {
        guard text != marked else { return }
        if !text.isEmpty { stopPaste(); canvas.followCursor() }
        marked = text
        glance()
        showEcho()
    }

    private func forgetTyping() {
        echo.clear()
        marked = ""
        isSettled = true
        settling?.cancel()
        trust = nil
        change = nil
        isLate = false
        pasteTurn += 1
        glance()
        showEcho()
    }

    var commandLine: CommandLine {
        let line = TerminalPrompt.line(canvas.latest, above: canvas.rowAbove, knowsAbove: canvas.knowsAbove)
        return CommandLine(text: line.text, isSettled: change == nil && !isLate && isSettled && !echo.isWaiting && marked.isEmpty, hasUnseen: echo.hasUnseen, isCertain: line.isCertain,
                           cursor: canvas.latest.cursor, isAtEnd: TerminalPrompt.isAtEnd(canvas.latest))
    }

    /// A Return here runs what the user knows: the picture is newer than every
    /// other key, or all of the line was typed after a Return that has arrived.
    var isFamiliar: Bool {
        guard let change else { return true }
        return isNewLine && link.lastSequence > change && link.acknowledged(change)
    }

    /// Every key has been answered, each one by itself.
    private var isAnswered: Bool {
        if answered.view != link.view { answered = (link.view, 0) }
        while answered.n < link.lastSequence, link.acknowledged(answered.n + 1) || link.dropped(answered.n + 1) { answered.n += 1 }
        return answered.n >= link.lastSequence
    }

    /// The Mac has passed on another key.
    private func confirmed() {
        guard wanted else { return }
        if let trust, trust.view == link.view, link.acknowledged(trust.n) { self.trust = nil; isTrusted = true }
        guard !isSettled, isAnswered else { return }
        settling?.cancel()
        settling = Task { [weak self] in
            try? await Task.sleep(for: .seconds(Self.drawing))
            guard let self, !Task.isCancelled else { return }
            self.isSettled = true
            // What is not visible by now is hidden on purpose, or its picture is
            // still on the way. Only at a password it is certainly the first.
            if self.echo.isWaiting || self.echo.isBlind, !TerminalPrompt.isPrivate(self.canvas.latest) { self.isLate = true }
            self.echo.settle()
            self.glance()
            self.showEcho()
            self.proveLine()
        }
    }

    private func lost(_ n: Int) {
        guard wanted else { return }
        // What comes after it is not the line that was meant.
        trust = nil
        isTrusted = false
        dropped += 1
        echo.miss()
        glance()
        showEcho()
    }

    private func show(_ frame: TerminalLink.Frame) {
        // A picture on its way when the terminal was left.
        guard wanted else { return }
        var isRenewed = false
        if let renewal, renewal.view == link.view {
            // The whole screen, read after every key had arrived.
            guard frame.full else { return }
            isRenewed = true
            self.renewal = nil
            change = nil
            isLate = false
            watch?.cancel()
            if renewal.target != target { isTrusted = false }
        }
        if !isLive { isLive = true; isLost = false; watch?.cancel() }
        canvas.show(frame)
        // The line may begin above the screen, and an earlier question is lost.
        if isRenewed, !canvas.knowsAbove { canvas.requestHistory(historyLimit) }
        echo.compare(with: canvas.latest)
        glance()
        showEcho()
    }

    private func showEcho() {
        let isOpen = echo.isProven && !TerminalPrompt.isPrivate(canvas.latest)
        // Letters that become Chinese are shown like typed ones: only where the
        // line has proved that it shows them. Otherwise only that there are some.
        canvas.showGuess(TerminalGuess(steps: predicts && isOpen && echo.hasRoom ? echo.steps : [], marked: marked.isEmpty ? "" : isOpen ? marked : "…"))
    }

    // MARK: Paste

    /// What is in the terminal now. An approval is only good for exactly this.
    var target: PasteTarget {
        let now = occupant()
        return PasteTarget(view: opening, agent: now?.agent, key: now?.key)
    }

    /// The text of the clipboard comes a moment after the tap. `target` is what was
    /// here when paste was tapped. Returns what has to be looked at, nil when all
    /// of it is on its way.
    func paste(_ paste: TerminalPaste, for target: PasteTarget, review: Bool = false) -> PasteDraft? {
        guard !paste.text.isEmpty else { return PasteDraft(text: "", target: target, problem: paste.problem) }
        guard !isComposing else { return PasteDraft(text: paste.text, target: target, note: "请先选好正在输入的字") }
        guard target == self.target else { return PasteDraft(text: paste.text, target: target, note: PasteResult(reason: .moved).note) }
        guard let recipient = target.recipient else { return PasteDraft(text: paste.text, target: target, note: "还不知道这里运行的是什么，没有发出去。") }
        if target.isShell, let problem = paste.problem { return PasteDraft(text: paste.text, target: target, problem: problem) }
        if !paste.needsReview, !review {
            stopPaste()
            if enter(paste.text, view: nil, for: recipient) { return nil }
        }
        let tabs = paste.convertedTabs ? "每个制表符已换成 4 个空格。" : nil
        guard target.isShell else { return PasteDraft(text: paste.text, target: target, conversion: tabs) }
        return PasteDraft(text: paste.text, steps: paste.steps, target: target, note: paste.needsReview ? tabs : "没有发出去，先留在这里。")
    }

    /// Sends step by step and waits for the Mac each time. The first step that is
    /// not passed on ends it, so a Return never follows a line that is missing.
    /// `line` is what stood at the cursor when the steps were looked at. The first
    /// Return runs it too, so it must be known and still be there.
    func paste(_ steps: [PasteStep], after line: CommandLine?, for target: PasteTarget) async -> PasteResult {
        // All of it is looked at before the first key.
        guard target.isShell, target == self.target, let recipient = target.recipient else { return PasteResult(reason: .moved, rest: steps) }
        guard PasteStep.problem(steps) == nil, wanted, isLive, link.ready, accepts(), !isComposing, pasteLeft == nil else { return PasteResult(reason: .refused, rest: steps) }
        if steps.contains(.enter) {
            guard let line, line.isKnown, line == commandLine else { return PasteResult(reason: .unclear, rest: steps) }
        }
        let view = link.view
        pasteTurn += 1
        let turn = pasteTurn
        defer { pasteLeft = nil }
        for (index, step) in steps.enumerated() {
            let rest = Array(steps[index...])
            guard target == self.target else { return PasteResult(reason: .moved, rest: rest) }
            guard turn == pasteTurn else { return PasteResult(reason: .stopped, rest: rest) }
            pasteLinesLeft = rest.lineCount
            pasteLeft = steps.count - index
            let isWritten = switch step {
            case .text(let line): enter(line, view: view, for: recipient)
            case .enter: enter(.enter, view: view, for: recipient)
            }
            guard isWritten else { leaveOut(step); return PasteResult(reason: .refused, rest: rest) }
            switch await answer(link.lastSequence, in: view) {
            case .passed: continue
            case .refused: leaveOut(step); return PasteResult(reason: .refused, rest: rest)
            case .silent: return PasteResult(reason: .uncertain, rest: rest)
            }
        }
        return PasteResult(reason: .done)
    }

    /// A line that certainly did not arrive hides nothing at the cursor. In front of
    /// it is the line that was looked at, or a Return. A new picture shows which.
    private func leaveOut(_ step: PasteStep) {
        guard case .text = step else { return }
        echo.clear()
        change = link.lastSequence
        isNewLine = false
        glance()
        showEcho()
    }

    func forgetLostKeys() { hasLostKeys = false; link.unconfirmed = false }

    func stopPaste() { if pasteLeft != nil { pasteTurn += 1 } }

    private enum Answer { case passed, refused, silent }

    private func answer(_ n: Int, in view: Int) async -> Answer {
        let end = ContinuousClock.now + .seconds(6)
        while ContinuousClock.now < end {
            guard wanted, link.view == view, link.ready else { return .silent }
            if link.dropped(n) { return .refused }
            if link.acknowledged(n) { return .passed }
            try? await Task.sleep(for: .milliseconds(12))
        }
        return .silent
    }
}

/// Only changes to the space above the keyboard concern the shell.
@MainActor @Observable final class TerminalDrawer {
    var extra = false
    var line: CGFloat = 17
}

/// Keeps the one terminal that is or was on the screen, and the last pictures
/// of the others, so that opening one shows something at once.
@MainActor final class TerminalRack {
    private struct Picture { var id: SessionID; var grid: TerminalGrid; var history: [TerminalCanvas.HistoryLine] }
    private let store: Macs
    private var current: TerminalSession?
    let drawer = TerminalDrawer()
    private var pictures: [Picture] = []
    var isHidden = false { didSet { current?.canvas.isSuspended = isHidden || isBehind } }
    var isBehind = false { didSet { current?.canvas.isSuspended = isHidden || isBehind } }

    convenience init(store: AppStore) { self.init(store: Macs(store)) }
    init(store: Macs) { self.store = store }

    func session(_ id: SessionID) -> TerminalSession {
        let mac = store.of(id), link = mac.terminal(id)
        // After a change of pairing the same id belongs to another link.
        if let current, current.id == id, current.link === link { return current }
        remember()
        current?.end()
        let isShell = store.sessions.first { $0.id == id }.map { $0.agent == .shell } ?? true
        let canvas = TerminalCanvas(size: TerminalInk.current())
        canvas.isSuspended = isHidden || isBehind
        if let known = pictures.first(where: { $0.id == id }) { canvas.recall(known.grid, history: known.history) }
        let next = TerminalSession(id: id, link: link, canvas: canvas, predicts: isShell, accepts: { [weak mac] in mac?.accepts == true },
                                   occupant: { [weak mac] in mac?.sessions.first { $0.id == id }.map { ($0.agent, $0.key) } })
        current = next
        return next
    }

    /// The keyboard writes into the terminal.
    var isTyping: Bool { current?.canvas.catcher.isFirstResponder == true }
    var isComposing: Bool { current?.isComposing == true }
    var typingChanged: (() -> Void)?

    func followsEnd(of id: SessionID) -> Bool {
        guard let current, current.id == id, current.isLive, current.link.ready, !current.isRenewing else { return false }
        return !current.isReading && !current.canvas.hasSelection && !current.canvas.isSuspended && current.canvas.isOnStage
    }

    /// The route has left this terminal.
    func rest(_ id: SessionID) { if current?.id == id { current?.rest() } }

    /// Another Mac, or none. Nothing that was on the old one may stay.
    func forget() {
        current?.end()
        current = nil
        pictures = []
    }

    private func remember() {
        guard let current, current.canvas.hasPicture, store.sessions.contains(where: { $0.id == current.id }) else { return }
        let kept = current.canvas.keepsake
        pictures.removeAll { $0.id == current.id }
        pictures.append(Picture(id: current.id, grid: kept.grid, history: kept.history))
        if pictures.count > 16 { pictures.removeFirst() }
    }
}

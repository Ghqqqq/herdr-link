import SwiftUI
import UIKit

/// The Mac's screen, drawn by the phone. One scroll view holds the older output
/// and below it the live screen. Only the rows near the window have views, and
/// only rows that changed are drawn again.
@MainActor final class TerminalCanvas: UIScrollView, UIScrollViewDelegate, UIGestureRecognizerDelegate, UIAccessibilityReadingContent {
    /// Columns and rows that fit, whenever they change.
    var resized: ((Viewport) -> Void)?
    /// Older output is on the screen.
    var readingChanged: ((Bool) -> Void)?
    var reachedEnd: (() -> Void)?
    var tapped: (() -> Void)?
    var linkTapped: ((URL) -> Void)?
    var wantsHistory: ((Int) -> Void)?
    var historyNotice: ((String) -> Void)?
    var wheeled: ((Bool, Int) -> Void)?
    /// A pinch has chosen another size.
    var fontChosen: ((Int) -> Void)?
    /// Adds actions to the menu of a selection.
    var menuActions: ((String) -> [UIMenuElement])?

    // MARK: Content

    /// What the Mac sent last, and what is shown. A selection or a page holds
    /// the picture still. Typed characters may also be ahead of the Mac.
    private(set) var latest = TerminalGrid(cols: 48, rows: 30)
    private(set) var shown = TerminalGrid(cols: 48, rows: 30)
    private var guess = TerminalGuess()
    /// Most of an answer is never scrolled into view. Keep the plain lines
    /// until their cells are needed. Lines from the live screen keep their ink.
    @MainActor final class HistoryLine {
        let plain: String
        lazy var cells: TerminalRow = {
            let row = TerminalRow(plain: plain)
            #if DEBUG
            Self.made += row.count
            #endif
            return row
        }()
        #if DEBUG
        static var made = 0
        #endif
        // Tabs, zero-width characters and trailing spaces compare as on screen.
        lazy var text: String = plain.utf8.last == 32 || plain.utf8.contains(where: { $0 < 32 || $0 >= 127 }) ? cells.text : plain

        init(plain: String) { self.plain = plain.utf8.count <= 1000 ? plain : String(plain.prefix(1000)) }
        init(_ row: TerminalRow) {
            plain = row.text
            cells = row
            text = plain
        }

        func matches(_ other: HistoryLine) -> Bool { plain == other.plain || text == other.text }
    }
    private var history: [HistoryLine] = []
    /// Number of the first line of `history`. A line keeps its number while others come and go.
    private var first = 1_000_000
    /// Width at which the older output was broken into lines.
    private var historyCols = 0
    private var hasMore = false
    private var historyLimited = false
    private var saidLimit = false
    private var isLive = false
    /// The Mac has told at least once what came before.
    private var isKnown = false
    /// More has happened on the Mac than the phone could follow line by line.
    private var isOutdated = true
    private var asked: Date?
    private var requestedTop: Int?
    private var refreshed: Date?
    /// Lines that left the screen while text was selected.
    private var held: [TerminalRow] = []
    private var refresh: Task<Void, Never>?

    /// Number of the first line of the live screen.
    private var top: Int { first + history.count }
    private var end: Int { top + shown.rows }

    /// Lines that are kept, and the most that the Mac is asked for.
    private static let longest = 2400, deepest = 2048
    /// Lines that are kept while text is selected.
    static let mostHeld = 400

    // MARK: Parts

    private(set) var ink: TerminalInk
    private var rowViews: [TerminalRowView] = []
    private let caret = UIView()
    let catcher = CatcherView(frame: .zero)
    private let sizeLabel = UILabel()
    private var highlight: TerminalSelection? { didSet { selectedLink = nil } }
    private(set) var selectedLink: URL?
    private lazy var handles = [TerminalHandle(isStart: true), TerminalHandle(isStart: false)]
    private lazy var menu = UIEditMenuInteraction(delegate: self)
    private var loupe: UITextLoupeSession?
    private var links: [TerminalLinks.Found] = []
    private var linkWork: Task<Void, Never>?

    /// False while the column waits beside the screen. Nothing is animated there.
    var isOnStage = false { didSet { catcher.isWelcome = isOnStage } }

    /// A page can hide a terminal that still owns the line. Apply every frame,
    /// but only lay out the newest picture, before the column comes into view.
    var isSuspended = false {
        didSet {
            guard isSuspended != oldValue else { return }
            if isSuspended {
                linkWork?.cancel(); linkWork = nil
                refresh?.cancel(); refresh = nil
                stopGlide()
                stopSliding()
                settleLean()
                return
            }
            dim(!isLive)
            redraw(linksNow: true)
            if let deferredHistory { requestHistory(deferredHistory) }
            else if isOutdated, isLive { refreshSoon() }
        }
    }
    private var deferredHistory: Int?
    private var movedWhileHidden = 0

    /// A finger moves the edge below. Then the page follows it at once.
    var isPulled = false
    /// Height at the bottom that is covered by the keyboard and extra keys.
    var covered: CGFloat = 0 { didSet { if covered != oldValue { coverChanged(from: oldValue) } } }
    private var fitted: CGSize = .zero
    private static let wideColumns = 100
    private var isWide = false
    private var changingWidth = false
    private var followsCursor = false
    private var verticalX: CGFloat?
    /// In the gap above the keys, outside the rows.
    weak var widthMark: UIView? { didSet { placeMark() } }
    private var isMoving = false
    private var isReading = false
    private var isPlacing = false
    private var pinchStart = 0
    private var isPinching = false

    init(size: Int) {
        ink = TerminalInk(size: size, scale: UITraitCollection.current.displayScale)
        super.init(frame: .zero)
        delegate = self
        backgroundColor = Tone.Role.screen.uiColor
        contentInsetAdjustmentBehavior = .never
        showsHorizontalScrollIndicator = false
        alwaysBounceVertical = true
        isDirectionalLockEnabled = true
        indicatorStyle = .white
        keyboardDismissMode = .none
        clipsToBounds = true

        caret.isUserInteractionEnabled = false
        caret.layer.cornerRadius = 1.5
        addSubview(caret)
        catcher.frame = CGRect(x: 0, y: 0, width: 2, height: 17)
        addSubview(catcher)

        sizeLabel.font = .monospacedDigitSystemFont(ofSize: 20, weight: .semibold)
        sizeLabel.textColor = Tone.Role.screenInk.uiColor
        sizeLabel.textAlignment = .center
        sizeLabel.backgroundColor = Tone.Role.screenKey.uiColor
        sizeLabel.layer.cornerRadius = 14
        sizeLabel.layer.cornerCurve = .continuous
        sizeLabel.layer.masksToBounds = true
        sizeLabel.alpha = 0

        addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(tap)))
        let press = UILongPressGestureRecognizer(target: self, action: #selector(longPress))
        press.minimumPressDuration = 0.4
        addGestureRecognizer(press)
        addGestureRecognizer(UIPinchGestureRecognizer(target: self, action: #selector(pinch)))
        let wheel = UIPanGestureRecognizer(target: self, action: #selector(wheel))
        wheel.maximumNumberOfTouches = 1
        wheel.allowedScrollTypesMask = .all
        wheel.delegate = self
        addGestureRecognizer(wheel)
        addInteraction(menu)

        isAccessibilityElement = true
        accessibilityTraits = [.causesPageTurn, .updatesFrequently]
        accessibilityLabel = "终端画面"
        accessibilityHint = "轻点打开或收起键盘"
        accessibilityIdentifier = "terminalLoading"
        registerForTraitChanges([UITraitAccessibilityContrast.self, UITraitDisplayScale.self]) { (canvas: TerminalCanvas, _) in canvas.setFont(canvas.ink.size, force: true) }
        paintCaret()
    }
    required init?(coder: NSCoder) { fatalError("No storyboard") }

    func close() {
        resized = nil; readingChanged = nil; tapped = nil; linkTapped = nil; wantsHistory = nil; wheeled = nil; fontChosen = nil; menuActions = nil
        reachedEnd = nil; historyNotice = nil
        catcher.close()
        refresh?.cancel(); linkWork?.cancel(); fitting?.cancel(); leanEnd?.cancel()
        stopGlide()
        stopSliding()
    }

    // MARK: What the Mac sends

    func show(_ frame: TerminalLink.Frame) {
        let before = latest
        latest.apply(frame.bytes, cols: frame.cols, rows: frame.rows, full: frame.full)
        if latest.cols != before.cols, changingWidth || isReading && isLive {
            // The history now wraps elsewhere, even if nobody has left the old page.
            changingWidth = false
            held = []
            isKnown = false
            asked = nil
            let rows = isReading && latest.cols < historyCols ? Self.deepest : history.count
            ask(min(Self.deepest, max(384, rows)))
        }
        let risen = isLive ? latest.risen(from: before) : 0
        if !isLive { goLive() }
        if risen > 0, isKnown, !history.isEmpty || hasMore { held += before.lines.prefix(risen) }
        else if risen > 0 || latest.differs(from: before) { isOutdated = true; refreshSoon() }
        if !isSuspended { settleWheel(risen, before) }
        if held.count > Self.mostHeld {
            // The Mac tells again what is missing here.
            held.removeFirst(held.count - Self.mostHeld)
            isOutdated = true
        }
        // After a new size the selected rows are no longer what they were.
        if highlight != nil, shown.cols != latest.cols || shown.rows != latest.rows { clearSelection(); return }
        guard highlight == nil else { return }
        keepHeld()
        redraw(frameOnly: true)
    }

    private func goLive() {
        isLive = true
        accessibilityIdentifier = "terminalReady"
        dim(false)
    }

    /// Shows the last picture until the live one is there.
    func recall(_ grid: TerminalGrid, history: [HistoryLine]) {
        latest = grid
        self.history = history
        historyCols = grid.cols
        isLive = false
        accessibilityIdentifier = "terminalLoading"
        dim(true)
        redraw()
    }

    /// The connection is gone or the terminal was closed. What was seen stays.
    func goStale() {
        isLive = false
        requestedTop = nil
        changingWidth = false
        followsCursor = false
        isOutdated = true
        accessibilityIdentifier = "terminalLoading"
        dim(true)
    }

    /// The row before the screen, for a line that began there.
    var rowAbove: TerminalRow? { historyCols == latest.cols ? history.last?.cells : nil }
    /// Nothing is missing between the older output and the screen.
    var knowsAbove: Bool { isKnown && !isOutdated && (!history.isEmpty || !hasMore) }

    /// Asks for the older output when a line may have begun there.
    func learnAbove() { if isLive, !knowsAbove { ask(384) } }

    /// For the tests: lines that wait for the end of a selection.
    var heldCount: Int { held.count }
    #if DEBUG
    var historyCells: Int { HistoryLine.made }
    private(set) var layouts = 0
    private(set) var redraws = 0
    private(set) var placements = 0
    private(set) var linkSearches = 0
    #endif

    var hasPicture: Bool { latest.lines.contains { $0.inked > 0 } }

    var keepsake: (grid: TerminalGrid, history: [HistoryLine]) { (latest, Array(history.suffix(200))) }

    private func dim(_ flag: Bool) {
        guard !isSuspended else { return }
        let value: CGFloat = flag ? 0.5 : 1
        for row in rowViews { row.alpha = value }
        paintCaret()
    }

    /// Lines that have just left the screen at the top.
    private func keepHeld() {
        guard !held.isEmpty else { return }
        let lines = held, tail = history.suffix(lines.count)
        held = []
        // The Mac may have counted them already.
        if tail.count == lines.count, zip(tail, lines).allSatisfy({ $0.text == $1.text }), lines.contains(where: { $0.inked > 0 }) { return }
        history += lines.map(HistoryLine.init)
        trim()
    }

    private func trim() {
        let extra = history.count - Self.longest
        guard extra > 0 else { return }
        history.removeFirst(extra)
        move(by: extra)
    }

    /// Lines above were dropped or added. What is on the screen stays where it is.
    private func move(by lines: Int) {
        first += lines
        if isSuspended { movedWhileHidden += lines; return }
        isPlacing = true
        contentOffset.y -= CGFloat(lines) * ink.cell.height
        isPlacing = false
    }

    /// Find the same passage after a resize. A reader may be halfway through
    /// a long line. Keep the character that was at the left of that row.
    private func reflowShift(to next: [HistoryLine]) -> Int? {
        guard isReading, historyCols > 0, historyCols != latest.cols else { return nil }
        let visible = firstReadable - first - movedWhileHidden
        guard history.indices.contains(visible) else { return nil }
        let bottom = min(history.count, visible + max(1, Int(opening / ink.cell.height)))
        var start = visible
        while start > 0, history[start - 1].cells.runsInto(history[start].cells, cols: historyCols) { start -= 1 }
        // A blank or a repeated heading tells little. Try the next visible line.
        while start < bottom {
            let row = max(visible, start)
            var end = row
            while end + 1 < history.count, history[end].cells.runsInto(history[end + 1].cells, cols: historyCols) { end += 1 }
            let text = history[start...end].map(\.text).joined()
            let offset = history[start..<row].reduce(0) { $0 + $1.text.utf8.count }
            if !text.isEmpty, let match = historyRow(text, offset: offset, in: next) { return min(visible, row - match) }
            start = end + 1
        }
        return nil
    }

    private func historyRow(_ text: String, offset: Int, in next: [HistoryLine]) -> Int? {
        // Most lines can be ruled out without making cells for the whole history.
        var found: Int?
        for index in next.indices where !next[index].plain.isEmpty {
            let part = next[index].plain
            guard text.hasPrefix(part) || part.hasPrefix(text) else { continue }
            if index > 0, next[index - 1].cells.runsInto(next[index].cells, cols: latest.cols) { continue }
            var last = index, match = index, joined = next[index].text
            while last + 1 < next.count, next[last].cells.runsInto(next[last + 1].cells, cols: latest.cols) {
                last += 1
                if joined.utf8.count <= offset { match = last }
                joined += next[last].text
                if joined.utf8.count > text.utf8.count { break }
            }
            guard joined == text else { continue }
            guard found == nil else { return nil }
            found = match
        }
        return found
    }

    func showHistory(_ lines: [String], hasMore: Bool, limit: Int) {
        asked = nil
        let risen = requestedTop.map { max(0, top - $0) } ?? 0
        requestedTop = nil
        isOutdated = false
        isKnown = true
        self.hasMore = hasMore
        // A shorter reply can also be an earlier request still on its way.
        // Stop when asking for more no longer brings any, or at the deepest request.
        historyLimited = hasMore && (limit >= Self.deepest || lines.count < limit && lines.count <= history.count)
        if !historyLimited || lines.count != history.count { saidLimit = false }
        defer { if historyLimited, isReading, !isSuspended { nearTop(contentOffset.y) } }
        let incoming = lines.suffix(Self.longest)
        if historyCols == latest.cols, incoming.count == history.count,
           zip(history, incoming).allSatisfy({ $0.plain == $1 }) { return }
        var next = incoming.map(HistoryLine.init(plain:))
        let reflow = reflowShift(to: next)
        // Lines that the phone has seen itself keep their colours. Find where both overlap.
        // After a resize only the reading position carries over.
        let known = historyCols == latest.cols ? history : []
        historyCols = latest.cols
        var shift: Int?
        if !known.isEmpty, !next.isEmpty {
            // If many rows have moved, also look near the top at request time.
            let earlier = risen >= 40 ? Array(known.indices.dropLast(risen).suffix(7)) : []
            let probe = earlier + known.indices.suffix(40)
            search: for index in probe.reversed() where !known[index].text.isEmpty {
                for place in next.indices.reversed() where next[place].matches(known[index]) {
                    let reach = min(6, index, place)
                    if (0...reach).allSatisfy({ next[place - $0].matches(known[index - $0]) }) { shift = index - place; break search }
                }
            }
        }
        var sameEnd = false, newerEnd = false
        if let shift {
            let end = shift + next.count
            var matches = true
            for place in next.indices where known.indices.contains(place + shift) {
                let old = known[place + shift]
                if next[place].plain == old.plain { next[place] = old }
                else if next[place].text == old.text { next[place].cells = old.cells }
                else { matches = false }
            }
            // A frame can overtake the history sample. Keep just the rows it
            // scrolled off after the last line common to both readings.
            if matches, end < known.count, end >= known.count - risen {
                next += known[end...]
            }
            // A selection still shows the rows in held. Count them only once,
            // when the selection ends, even if the sample includes some of them.
            let overlap = end - known.count
            if matches, overlap > 0, overlap <= held.count,
               zip(next.suffix(overlap), held).allSatisfy({ $0.text == $1.text }) {
                next.removeLast(overlap)
            }
            sameEnd = matches && shift + next.count == known.count
            newerEnd = matches && end > known.count
        }
        if risen > 0, !known.isEmpty, !sameEnd, !newerEnd {
            isOutdated = true
            refreshSoon()
            return
        }
        if !sameEnd {
            if highlight != nil { clearSelection() }
            held = []
        }
        if let shift, shift > 0 {
            // Only the end was read again. What came before is still true.
            history = history.prefix(shift) + next
            trim()
        } else {
            history = next
            if let distance = shift ?? reflow { move(by: distance) }
            trim()
        }
        redraw()
    }

    /// Reads the older output again, but not more often than every few seconds.
    private func refreshSoon() {
        guard !isSuspended, refresh == nil else { return }
        let wait = max(1.2, 6 + (refreshed?.timeIntervalSinceNow ?? -6))
        refresh = Task { [weak self] in
            try? await Task.sleep(for: .seconds(wait))
            guard let self, !Task.isCancelled else { return }
            self.refresh = nil
            guard self.isOutdated, self.isLive, !self.isMoving, !self.isReading, self.highlight == nil else { return }
            self.refreshed = Date()
            self.ask(384)
        }
    }

    private func ask(_ lines: Int) {
        if let asked, asked.timeIntervalSinceNow > -4 { return }
        asked = Date()
        requestHistory(lines)
    }

    func requestHistory(_ lines: Int) {
        if isSuspended { deferredHistory = lines; return }
        deferredHistory = nil
        requestedTop = isLive && isKnown ? top : nil
        wantsHistory?(lines)
    }

    func showGuess(_ guess: TerminalGuess) {
        guard guess != self.guess else { return }
        self.guess = guess
        if highlight == nil { redraw() }
    }

    // MARK: Layout

    func setFont(_ size: Int) { setFont(size, force: false) }

    private func setFont(_ size: Int, force: Bool) {
        guard force || size != ink.size else { return }
        let line = contentOffset.y / ink.cell.height
        ink = makeInk(size)
        for row in rowViews { row.forget() }
        redraw()
        if isReading { contentOffset.y = min(rest, line * ink.cell.height) }
        if !isPinching { fit() }
    }

    private func makeInk(_ size: Int) -> TerminalInk {
        TerminalInk(size: size, scale: max(1, traitCollection.displayScale), highContrast: traitCollection.accessibilityContrast == .high,
                    width: fitted.width > 1 ? fitted.width : .infinity)
    }

    override func layoutSubviews() {
        #if DEBUG
        layouts += 1
        #endif
        super.layoutSubviews()
        guard bounds.width > 1, bounds.height > 1 else { return }
        if bounds.size != fitted {
            let isFirst = fitted == .zero
            let changedWidth = bounds.width != fitted.width
            fitted = bounds.size
            if changedWidth, ink.x(24) > fitted.width || ink.pointSize < CGFloat(ink.size) { ink = makeInk(ink.size) }
            stopSliding()
            redraw()
            if isFirst { fit() } else { fitSoon() }
        } else if !isPlacing { placeRows() }
    }

    private var fitting: Task<Void, Never>?

    /// A fold passes through many sizes. Only the last one is worth a message.
    private func fitSoon() {
        fitting?.cancel()
        fitting = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(140))
            if !Task.isCancelled { self?.fit() }
        }
    }

    func setWide(_ wide: Bool) {
        guard wide != isWide else { return }
        isWide = wide
        changingWidth = isLive && isOnStage && latest.cols != fittedColumns
        followsCursor = false
        verticalX = nil
        if shown.cols == Self.wideColumns { redraw() }
        tellSize()
    }

    private var fittedColumns: Int { isWide ? Self.wideColumns : ink.columns(in: fitted.width) }

    private func tellSize() {
        guard fitted != .zero else { return }
        resized?(Viewport(cols: fittedColumns, rows: ink.rows(in: fitted.height)))
    }

    private func fit() {
        tellSize()
        // A keyboard that has moved to another screen forgets that suggestions are not wanted.
        if catcher.isFirstResponder { catcher.reloadInputViews() }
    }

    private var opening: CGFloat { max(1, bounds.height - covered) }
    private func y(_ number: Int) -> CGFloat { CGFloat(number - first) * ink.cell.height }

    /// Where the page stands when nobody scrolls: the whole screen, or as much
    /// of its end as fits above the keyboard, always with the cursor.
    private var rest: CGFloat {
        let height = ink.cell.height, screen = CGFloat(shown.rows) * height
        let last = shown.lines.lastIndex { $0.inked > 0 } ?? 0
        guard screen > opening else {
            // More room than the Mac knows of yet. It will fill it with older lines when the screen is full.
            let free = Int((opening - screen) / height)
            return free > 0 && max(last, shown.cursor.row) >= shown.rows - 2 ? max(y(first), y(top - free)) : y(top)
        }
        var place = CGFloat(max(last, shown.cursor.row) + 1) * height - opening
        if shown.showsCursor { place = min(place, CGFloat(shown.cursor.row) * height) }
        return y(top) + max(0, min(screen - opening, place))
    }

    /// Takes over a new state: size of the page, position, rows, cursor.
    private func redraw(linksNow: Bool = false, frameOnly: Bool = false) {
        guard !isSuspended else { return }
        #if DEBUG
        redraws += 1
        #endif
        // Selected text stands still, whatever happens to size and font meanwhile.
        let previous = shown.lines
        if highlight == nil { shown = guess.applied(to: latest) }
        guard fitted != .zero else { return }
        isPlacing = true
        let height = ink.cell.height
        // Until a matching picture arrives, the old one still fits as before.
        let width = isWide && shown.cols == Self.wideColumns ? max(bounds.width, ink.x(shown.cols)) : bounds.width
        let page = CGSize(width: width, height: CGFloat(history.count) * height + max(CGFloat(shown.rows) * height, opening))
        if movedWhileHidden != 0 {
            if isReading || isMoving { contentOffset.y -= CGFloat(movedWhileHidden) * height }
            movedWhileHidden = 0
        }
        if contentSize != page { contentSize = page }
        if width == bounds.width, contentOffset.x != 0 { contentOffset.x = 0 }
        else if !isMoving, contentOffset.x > width - bounds.width { contentOffset.x = width - bounds.width }
        if !isReading, !isMoving { contentOffset.y = rest }
        if followsCursor { revealCursor() }
        if widthMark != nil { placeMark() }
        isPlacing = false
        if linksNow { links = findLinks() }
        else if !frameOnly || shown.lines != previous { findLinksSoon() }
        placeRows()
        placeCaret()
        placeHandles()
    }

    /// Rows above the opening that are still needed while it moves.
    private var trail: CGFloat = 0

    private func coverChanged(from old: CGFloat) {
        let change = {
            self.contentInset.bottom = self.covered
            self.verticalScrollIndicatorInsets.bottom = self.covered
            self.redraw()
        }
        guard !isSuspended, isOnStage, superview?.window != nil, fitted != .zero, !isReading, !isPulled, !UIAccessibility.isReduceMotionEnabled else { change(); return }
        trail = abs(covered - old)
        // The keyboard moves with this curve.
        UIView.animate(withDuration: 0.36, delay: 0, usingSpringWithDamping: 1, initialSpringVelocity: 0, options: [.allowUserInteraction, .beginFromCurrentState]) { change() } completion: { [weak self] _ in
            guard let self, self.trail > 0 else { return }
            self.trail = 0
            self.placeRows()
        }
    }

    private func placeRows() {
        guard !isSuspended else { return }
        #if DEBUG
        placements += 1
        #endif
        let height = ink.cell.height
        let low = max(first, first + Int(((contentOffset.y - trail) / height).rounded(.down)))
        let high = min(end, first + Int(((contentOffset.y + bounds.height) / height).rounded(.up)))
        let need = Int(((bounds.height + trail) / height).rounded(.up)) + 2
        if rowViews.count < need {
            // With another count every line belongs to another view.
            for row in rowViews { row.number = nil; row.isHidden = true }
            while rowViews.count < need {
                let row = TerminalRowView()
                row.alpha = isLive ? 1 : 0.5
                insertSubview(row, at: 0)
                rowViews.append(row)
            }
        }
        let used = low..<max(low, high)
        // The page may be moving. A view that gets another line must not fly there.
        UIView.performWithoutAnimation { fill(used) }
    }

    private func fill(_ used: Range<Int>) {
        let height = ink.cell.height
        for row in rowViews where row.number.map({ !used.contains($0) }) ?? !row.isHidden { row.isHidden = true; row.number = nil }
        for number in used {
            // Numbers can become negative when much older output arrives again and again.
            let row = rowViews[((number % rowViews.count) + rowViews.count) % rowViews.count]
            let live = number >= top
            let cells = live ? shown.lines[number - top] : history[number - first].cells
            row.show(number, cells,
                     links: live ? liveLinks(number - top) : nil,
                     chosen: highlight?.columns(in: number, count: cells.count), ink: ink)
            let frame = CGRect(x: 0, y: y(number), width: contentSize.width, height: height)
            if row.frame != frame { row.frame = frame }
            if row.isHidden { row.isHidden = false }
        }
    }

    private func line(_ number: Int) -> TerminalRow? {
        if number >= top { return shown.lines.indices.contains(number - top) ? shown.lines[number - top] : nil }
        return history.indices.contains(number - first) ? history[number - first].cells : nil
    }

    // MARK: Cursor

    func followCursor() {
        guard isWide else { return }
        followsCursor = true
        revealCursor()
    }

    private func revealCursor() {
        guard contentSize.width > bounds.width, isLive, shown.showsCursor, !isReading, !isMoving, highlight == nil else { return }
        let left = ink.x(shown.cursor.col), right = ink.x(shown.cursor.col + 1)
        let room = ink.x(3)
        if left < bounds.minX { contentOffset.x = max(0, left - room) }
        else if right > bounds.maxX { contentOffset.x = min(contentSize.width - bounds.width, right + room - bounds.width) }
    }

    private func placeCaret() {
        let point = shown.cursor
        let frame = CGRect(x: ink.x(point.col), y: y(top + point.row), width: max(2, ink.x(point.col + 1) - ink.x(point.col)), height: ink.cell.height)
        UIView.performWithoutAnimation {
            caret.frame = frame
            if catcher.frame.origin != frame.origin { catcher.frame = CGRect(origin: frame.origin, size: CGSize(width: 2, height: frame.height)) }
        }
        caret.isHidden = !shown.showsCursor || !isLive
    }

    /// Solid while the keyboard writes here, an outline otherwise.
    func paintCaret() {
        let colour = Tone.Role.tint.uiColor.resolvedColor(with: UITraitCollection(userInterfaceStyle: .dark))
        let active = catcher.isFirstResponder
        caret.backgroundColor = active ? colour.withAlphaComponent(0.5) : .clear
        caret.layer.borderColor = colour.withAlphaComponent(active ? 0.9 : 0.75).cgColor
        caret.layer.borderWidth = 1
        caret.isHidden = !shown.showsCursor || !isLive
    }

    // MARK: Scrolling

    private func placeMark() {
        guard let widthMark else { return }
        widthMark.isHidden = !isWide || contentSize.width <= bounds.width
        guard !widthMark.isHidden else { return }
        let scale = bounds.width / contentSize.width
        let left = max(0, min(contentOffset.x, contentSize.width - bounds.width))
        widthMark.frame = CGRect(x: left * scale, y: 0, width: bounds.width * scale, height: 2)
    }

    func scrollViewWillBeginDragging(_ scrollView: UIScrollView) {
        isMoving = true
        followsCursor = false
        if contentSize.width > bounds.width {
            let speed = panGestureRecognizer.velocity(in: self)
            verticalX = abs(speed.y) > abs(speed.x) ? contentOffset.x : nil
        }
        // Somebody wants to read. The Mac may have written more in the meantime.
        if isLive, isOutdated { ask(384) }
    }

    func scrollViewDidScroll(_ scrollView: UIScrollView) {
        guard !isSuspended, !isPlacing, bounds.size == fitted else { return }
        if let verticalX, contentOffset.x != verticalX { contentOffset.x = verticalX }
        if widthMark != nil { placeMark() }
        if isMoving {
            reading(contentOffset.y < rest - 3)
            nearTop(contentOffset.y)
        }
    }

    private func nearTop(_ place: CGFloat) {
        guard isLive, hasMore else { return }
        guard place < opening else { saidLimit = false; return }
        if !historyLimited, history.count < Self.deepest {
            ask(min(Self.deepest, max(384, history.count) * 3))
        } else if place <= 0.5, !saidLimit {
            saidLimit = true
            historyNotice?("已到手机能显示的最早一行，更早的内容请在 Mac 上查看")
        }
    }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate: Bool) { if !willDecelerate { stopped() } }
    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { stopped() }
    func scrollViewDidEndScrollingAnimation(_ scrollView: UIScrollView) { stopped() }

    private func stopped() {
        isMoving = false
        verticalX = nil
        reading(contentOffset.y < rest - 3)
        guard !isReading else { return }
        if abs(contentOffset.y - rest) > 1, !UIAccessibility.isReduceMotionEnabled { UIView.animate(withDuration: 0.22) { self.redraw() } } else { redraw() }
    }

    private func reading(_ value: Bool) {
        guard value != isReading else { return }
        isReading = value
        readingChanged?(value)
        if !value { reachedEnd?() }
    }

    func toEnd(animated: Bool) {
        if highlight != nil { clearSelection() }
        stopGlide()
        guard isReading || isMoving else { return }
        let animated = animated && !UIAccessibility.isReduceMotionEnabled
        // A long way is shortened, otherwise the page rushes by for seconds.
        if animated, rest - contentOffset.y > opening * 3 { contentOffset.y = rest - opening * 1.5 }
        isMoving = false
        verticalX = nil
        reading(false)
        if animated { UIView.animate(withDuration: 0.3, delay: 0, options: [.curveEaseOut, .allowUserInteraction]) { self.redraw() } } else { setContentOffset(contentOffset, animated: false); redraw() }
    }

    override func scrollRectToVisible(_ rect: CGRect, animated: Bool) {
        // The invisible text view asks for this at every key. The page knows better.
    }

    // MARK: Programs that fill the screen

    /// They have no older output. Then a drag turns the wheel on the Mac.
    private var turnsWheel: Bool { isLive && isKnown && history.isEmpty && !hasMore }
    private var turned: CGFloat = 0
    private var glide: CADisplayLink?
    private var speed: CGFloat = 0
    /// How far the picture follows the finger before the Mac has answered.
    private var lean: CGFloat = 0
    private var leanEnd: Task<Void, Never>?

    override func gestureRecognizerShouldBegin(_ recognizer: UIGestureRecognizer) -> Bool {
        if recognizer === panGestureRecognizer {
            if !turnsWheel || contentSize.height > opening + 1 { return true }
            let speed = panGestureRecognizer.velocity(in: self)
            return contentSize.width > bounds.width && abs(speed.x) > abs(speed.y)
        }
        if let pan = recognizer as? UIPanGestureRecognizer {
            let speed = pan.velocity(in: self)
            return turnsWheel && abs(speed.y) > abs(speed.x)
        }
        return super.gestureRecognizerShouldBegin(recognizer)
    }

    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool {
        other === panGestureRecognizer
    }

    @objc private func wheel(_ recognizer: UIPanGestureRecognizer) {
        switch recognizer.state {
        case .began: stopGlide(); turned = 0
        case .changed:
            let step = recognizer.translation(in: self).y
            recognizer.setTranslation(.zero, in: self)
            turn(step)
        case .ended:
            speed = recognizer.velocity(in: self).y
            guard abs(speed) > 220 else { settleLean(); return }
            let link = CADisplayLink(target: self, selector: #selector(glideStep))
            link.add(to: .main, forMode: .common)
            glide = link
        default: settleLean()
        }
    }

    private func turn(_ distance: CGFloat) {
        // With the keyboard open the screen itself has more to show first.
        if distance > 0 ? contentOffset.y > y(first) + 0.5 : contentOffset.y < contentSize.height - opening - 0.5, contentSize.height > opening + 1 { return }
        turned += distance
        let height = ink.cell.height
        lean = max(-height * 2, min(height * 2, lean + distance))
        lean(to: lean)
        let lines = Int(turned / height)
        guard lines != 0 else { return }
        turned -= CGFloat(lines) * height
        wheeled?(lines > 0, abs(lines))
    }

    @objc private func glideStep(_ link: CADisplayLink) {
        let time = CGFloat(link.targetTimestamp - link.timestamp)
        turn(speed * time)
        speed *= pow(0.998, time * 1000)
        if abs(speed) < 60 { stopGlide(); settleLean() }
    }

    private func stopGlide() { glide?.invalidate(); glide = nil }

    private func lean(to distance: CGFloat) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        layer.sublayerTransform = CATransform3DMakeTranslation(0, distance, 0)
        CATransaction.commit()
        leanEnd?.cancel()
        leanEnd = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(1200))
            if !Task.isCancelled { self?.settleLean() }
        }
    }

    private func settleLean() {
        guard lean != 0 else { return }
        let from = lean
        lean = 0
        leanEnd?.cancel()
        layer.sublayerTransform = CATransform3DIdentity
        guard !isSuspended, !UIAccessibility.isReduceMotionEnabled else { return }
        let back = CABasicAnimation(keyPath: "sublayerTransform.translation.y")
        back.fromValue = from
        back.toValue = 0
        back.duration = 0.22
        back.timingFunction = CAMediaTimingFunction(name: .easeOut)
        layer.add(back, forKey: "lean")
    }

    /// The answer of the Mac has moved the text. The picture gives way by as much.
    private func settleWheel(_ risen: Int, _ before: TerminalGrid) {
        guard lean != 0 else { return }
        let moved = risen > 0 ? -risen : before.risen(from: latest)
        if moved == 0 { return }
        let next = lean - CGFloat(moved) * ink.cell.height
        lean = lean > 0 ? max(0, next) : min(0, next)
        lean(to: lean)
    }

    // MARK: Taps, links, size

    func point(at place: CGPoint) -> TerminalPoint {
        TerminalPoint(row: first + Int((place.y / ink.cell.height).rounded(.down)), col: max(0, Int(place.x / ink.cell.width)))
    }

    private func liveLinks(_ row: Int) -> [Range<Int>] { links.flatMap { $0.spans.filter { $0.row == row }.map(\.cols) } }

    private func findLinks() -> [TerminalLinks.Found] {
        #if DEBUG
        linkSearches += 1
        #endif
        return TerminalLinks.find(in: shown.lines, clipped: true)
    }

    private func findLinksSoon() {
        guard linkWork == nil else { return }
        linkWork = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(90))
            guard let self, !Task.isCancelled else { return }
            self.linkWork = nil
            let found = self.findLinks()
            guard found != self.links else { return }
            self.links = found
            self.placeRows()
        }
    }

    func link(at point: TerminalPoint) -> URL? {
        linkHit(at: point, nearby: true)?.url
    }

    private func linkHit(at point: TerminalPoint, nearby: Bool) -> (url: URL, selection: TerminalSelection)? {
        guard let row = line(point.row) else { return nil }
        let cols = shown.cols
        let reach = TerminalLinks.searchCells / cols + 1
        let limit = min(end, point.row + reach + 1)
        var low = point.row, high = point.row + 1
        var head = row, tail = row
        while low > max(first, point.row - reach), let previous = line(low - 1), previous.runsInto(head, cols: cols) {
            head = previous
            low -= 1
        }
        while high < limit, let next = line(high), tail.runsInto(next, cols: cols) {
            tail = next
            high += 1
        }
        let rows = (low..<high).compactMap(line)
        // A finger is wider than a letter.
        let found = TerminalLinks.find(in: rows, cols: cols, clipped: high == limit)
        for col in nearby ? [0, -1, 1, -2, 2] : [0] {
            guard let hit = found.first(where: { $0.contains(TerminalPoint(row: point.row - low, col: point.col + col)) }),
                  let start = hit.spans.first, let end = hit.spans.last else { continue }
            return (hit.url, TerminalSelection(from: .init(row: low + start.row, col: start.cols.lowerBound),
                                               to: .init(row: low + end.row, col: end.cols.upperBound)))
        }
        return nil
    }

    @objc private func tap(_ recognizer: UITapGestureRecognizer) {
        if highlight != nil { clearSelection(); return }
        if let url = link(at: point(at: recognizer.location(in: self))) { linkTapped?(url) } else { tapped?() }
    }

    @objc private func pinch(_ recognizer: UIPinchGestureRecognizer) {
        switch recognizer.state {
        case .began:
            pinchStart = ink.size
            isPinching = true
            superview?.addSubview(sizeLabel)
            showSize()
        case .changed:
            let size = min(TerminalInk.sizes.upperBound, max(TerminalInk.sizes.lowerBound, Int((CGFloat(pinchStart) * recognizer.scale).rounded())))
            guard size != ink.size else { return }
            Haptic.tick.play()
            setFont(size, force: false)
            showSize()
        default:
            isPinching = false
            UIView.animate(withDuration: 0.25, delay: 0.35) { self.sizeLabel.alpha = 0 }
            guard ink.size != pinchStart else { return }
            fit()
            fontChosen?(ink.size)
        }
    }

    private func showSize() {
        sizeLabel.layer.removeAllAnimations()
        sizeLabel.alpha = 1
        sizeLabel.text = "\(ink.size)"
        sizeLabel.bounds = CGRect(x: 0, y: 0, width: 64, height: 48)
        sizeLabel.center = CGPoint(x: frame.midX, y: frame.minY + opening / 2)
    }

    // MARK: Selection

    func select(at point: TerminalPoint) -> Bool {
        guard let line = line(point.row) else { return false }
        let hit = linkHit(at: point, nearby: false)
        highlight = hit?.selection ?? TerminalSelection.word(at: point, in: line)
        selectedLink = hit?.url
        placeRows(); placeHandles()
        return true
    }

    @objc private func longPress(_ recognizer: UILongPressGestureRecognizer) {
        let place = recognizer.location(in: self)
        switch recognizer.state {
        case .began:
            guard select(at: point(at: place)) else { return }
            Haptic.tick.play()
            loupe = UITextLoupeSession.begin(at: place, fromSelectionWidgetView: nil, in: self)
        case .changed: extend(to: place, moving: false)
        case .ended:
            loupe?.invalidate(); loupe = nil
            stopSliding()
            showMenu()
        default:
            loupe?.invalidate(); loupe = nil
            stopSliding()
        }
    }

    private var slide: CADisplayLink?
    private var slideSpeed = CGVector.zero
    private var finger: CGPoint = .zero
    private var movesStart = false

    /// Moves one end of the selection. Near the edge the page follows.
    func extend(to place: CGPoint, moving start: Bool) {
        guard var selection = highlight else { return }
        followsCursor = false
        finger = CGPoint(x: place.x - contentOffset.x, y: place.y - contentOffset.y)
        movesStart = start
        var point = point(at: place)
        point.row = min(end - 1, max(first, point.row))
        let half = place.x / ink.cell.width - CGFloat(point.col) >= 0.5
        point.col = min(shown.cols, point.col + (half ? 1 : 0))
        if start { selection.from = min(point, TerminalPoint(row: selection.to.row, col: max(0, selection.to.col - 1))) }
        else { selection.to = max(point, TerminalPoint(row: selection.from.row, col: selection.from.col + 1)) }
        if selection != highlight {
            highlight = selection
            placeRows(); placeHandles()
        }
        loupe?.move(to: place, withCaretRect: CGRect(x: ink.x(start ? selection.from.col : selection.to.col), y: y(start ? selection.from.row : selection.to.row), width: 2, height: ink.cell.height), trackingCaret: false)
        func speed(_ distance: CGFloat, _ length: CGFloat) -> CGFloat {
            distance < 36 ? (distance - 36) * 9 : distance > length - 36 ? (distance - length + 36) * 9 : 0
        }
        slideSpeed = CGVector(dx: contentSize.width > bounds.width ? speed(finger.x, bounds.width) : 0, dy: speed(finger.y, opening))
        if slideSpeed == .zero { stopSliding() } else if slide == nil {
            let link = CADisplayLink(target: self, selector: #selector(slideStep))
            link.add(to: .main, forMode: .common)
            slide = link
        }
    }

    private func stopSliding() { slide?.invalidate(); slide = nil }

    @objc private func slideStep(_ link: CADisplayLink) {
        slideSelection(by: CGFloat(link.targetTimestamp - link.timestamp))
    }

    func slideSelection(by time: CGFloat) {
        let next = CGPoint(x: contentOffset.x + slideSpeed.dx * time, y: contentOffset.y + slideSpeed.dy * time)
        contentOffset = CGPoint(x: max(0, min(contentSize.width - bounds.width, next.x)), y: max(0, min(contentSize.height - opening, next.y)))
        reading(contentOffset.y < rest - 3)
        extend(to: CGPoint(x: finger.x + contentOffset.x, y: finger.y + contentOffset.y), moving: movesStart)
    }

    private func placeHandles() {
        guard let highlight else { if handles.contains(where: { $0.superview != nil }) { handles.forEach { $0.removeFromSuperview() } }; return }
        for handle in handles {
            if handle.superview == nil {
                addSubview(handle)
                if handle.pan == nil {
                    let pan = UIPanGestureRecognizer(target: self, action: #selector(dragHandle))
                    handle.addGestureRecognizer(pan)
                    handle.pan = pan
                }
            }
            bringSubviewToFront(handle)
            let point = handle.isStart ? highlight.from : highlight.to
            // At the upper edge there is no room for the knob above the text.
            handle.place(at: CGRect(x: ink.x(point.col), y: y(point.row), width: 0, height: ink.cell.height), above: handle.isStart && y(point.row) - contentOffset.y > 12)
        }
    }

    @objc private func dragHandle(_ recognizer: UIPanGestureRecognizer) {
        guard let handle = recognizer.view as? TerminalHandle else { return }
        // The finger holds the knob, the text is above or below it.
        var place = recognizer.location(in: self)
        place.y += handle.isStart ? ink.cell.height * 0.9 : -ink.cell.height * 0.9
        switch recognizer.state {
        case .began:
            menu.dismissMenu()
            loupe = UITextLoupeSession.begin(at: place, fromSelectionWidgetView: handle, in: self)
        case .changed: extend(to: place, moving: handle.isStart)
        default:
            loupe?.invalidate(); loupe = nil
            stopSliding()
            showMenu()
        }
    }

    func clearSelection() {
        guard highlight != nil else { return }
        highlight = nil
        stopSliding()
        menu.dismissMenu()
        keepHeld()
        redraw()
        if !isReading { reachedEnd?() }
    }

    var hasSelection: Bool { highlight != nil }

    var selectedLinkText: String? {
        guard let selectedLink else { return nil }
        guard let file = MacFile(url: selectedLink) else { return selectedLink.absoluteString }
        return file.path + (file.line.map { ":\($0)" } ?? "") + (file.column.map { ":\($0)" } ?? "") + file.tail
    }

    var selectedText: String {
        guard let highlight else { return "" }
        let low = max(first, highlight.from.row), high = min(end - 1, highlight.to.row)
        guard low <= high else { return "" }
        let rows = (low...high).map { ($0, line($0) ?? []) }
        return TerminalSelection.text(rows, highlight, cols: shown.cols)
    }

    func copySelection() {
        copyText(selectedText)
    }

    private func copyText(_ text: String) {
        guard !text.isEmpty else { return }
        UIPasteboard.general.string = text
        Haptic.tick.play()
        clearSelection()
        UIAccessibility.post(notification: .announcement, argument: "已拷贝")
    }

    /// `row` 0 is the first line of the live screen, older ones are negative.
    func choose(_ selection: TerminalSelection) {
        highlight = TerminalSelection(from: TerminalPoint(row: top + selection.from.row, col: selection.from.col), to: TerminalPoint(row: top + selection.to.row, col: selection.to.col))
        placeRows(); placeHandles()
    }

    private func chooseAll() {
        highlight = TerminalSelection(from: TerminalPoint(row: first, col: 0), to: TerminalPoint(row: top + (shown.lines.lastIndex { $0.inked > 0 } ?? 0), col: shown.cols))
        placeRows(); placeHandles()
        showMenu()
    }

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        action == #selector(paste(_:)) && isLive
    }

    override func paste(_ sender: Any?) {
        clearSelection()
        catcher.paste(sender)
    }

    private func showMenu() {
        guard let highlight else { return }
        let from = y(highlight.from.row)
        let middle = highlight.from.row == highlight.to.row ? (ink.x(highlight.from.col) + ink.x(highlight.to.col)) / 2 : bounds.midX
        let x = max(bounds.minX, min(bounds.maxX, middle))
        let visible = max(contentOffset.y + 40, min(contentOffset.y + opening - 40, from))
        menu.presentEditMenu(with: UIEditMenuConfiguration(identifier: nil, sourcePoint: CGPoint(x: x, y: visible)))
    }

    // MARK: VoiceOver reads line by line

    override var accessibilityValue: String? {
        get {
            let rows = readable
            return rows.isEmpty ? (isLive ? "没有内容" : "正在取画面") : rows.joined(separator: "\n")
        }
        set {}
    }

    /// Lines in the opening, as text.
    private var readableRows: [TerminalRow] {
        let height = ink.cell.height
        let low = firstReadable, high = min(end, first + Int(((contentOffset.y + opening) / height).rounded(.down)))
        guard low < high else { return [] }
        var rows = (low..<high).map { line($0) ?? [] }
        while rows.last?.text.isEmpty == true { rows.removeLast() }
        return rows
    }

    private var readable: [String] { readableRows.map(\.text) }

    private var firstReadable: Int { max(first, first + Int((contentOffset.y / ink.cell.height).rounded())) }

    func accessibilityLineNumber(for point: CGPoint) -> Int {
        let row = self.point(at: point).row - firstReadable
        return readable.indices.contains(row) ? row : NSNotFound
    }

    func accessibilityContent(forLineNumber lineNumber: Int) -> String? {
        let rows = readable
        return rows.indices.contains(lineNumber) ? (rows[lineNumber].isEmpty ? "空行" : rows[lineNumber]) : nil
    }

    func accessibilityFrame(forLineNumber lineNumber: Int) -> CGRect {
        UIAccessibility.convertToScreenCoordinates(CGRect(x: bounds.minX, y: y(firstReadable + lineNumber), width: bounds.width, height: ink.cell.height), in: self)
    }

    func accessibilityPageContent() -> String? { readable.joined(separator: "\n") }

    /// One opening up or down, for the menu and for VoiceOver.
    func page(older: Bool) {
        if turnsWheel { wheeled?(older, max(1, shown.rows - 2)); return }
        let step = max(ink.cell.height, opening - ink.cell.height)
        let place = max(0, min(rest, contentOffset.y + (older ? -step : step)))
        reading(place < rest - 3)
        // A reply can prepend lines before a scroll animation reaches its target.
        let animate = window != nil && !(older && hasMore && place < opening) && !UIAccessibility.isReduceMotionEnabled && !UIAccessibility.isVoiceOverRunning
        setContentOffset(CGPoint(x: contentOffset.x, y: place), animated: animate)
        if older { nearTop(place) }
        if isOutdated, isLive { ask(384) }
    }

    /// Everything that is in the opening, for “拷贝画面”.
    var visibleRowsText: String { readable.joined(separator: "\n") }

    var visibleText: String {
        let rows = readableRows
        guard let last = rows.last else { return "" }
        let selection = TerminalSelection(from: .init(row: 0, col: 0), to: .init(row: rows.count - 1, col: last.count))
        return TerminalSelection.text(Array(rows.enumerated()), selection, cols: shown.cols)
    }

    override func accessibilityActivate() -> Bool { tapped?(); return true }

    override func accessibilityScroll(_ direction: UIAccessibilityScrollDirection) -> Bool {
        guard direction == .up || direction == .down else { return false }
        page(older: direction == .down)
        if !saidLimit || direction == .up { UIAccessibility.post(notification: .pageScrolled, argument: isReading ? "较早的内容" : "最新的画面") }
        return true
    }
}

extension TerminalCanvas: @preconcurrency UIEditMenuInteractionDelegate {
    func editMenuInteraction(_ interaction: UIEditMenuInteraction, menuFor configuration: UIEditMenuConfiguration, suggestedActions: [UIMenuElement]) -> UIMenu? {
        guard highlight != nil else { return nil }
        var own = [UIAction(title: "拷贝") { [weak self] _ in self?.copySelection() }, UIAction(title: "全选") { [weak self] _ in self?.chooseAll() }]
        if let selectedLinkText {
            own.insert(UIAction(title: "拷贝链接") { [weak self] _ in self?.copyText(selectedLinkText) }, at: 0)
        }
        // Pasting comes from the system, because then iOS does not ask for permission.
        return UIMenu(children: own + suggestedActions + (menuActions?(selectedText) ?? []))
    }

    func editMenuInteraction(_ interaction: UIEditMenuInteraction, targetRectFor configuration: UIEditMenuConfiguration) -> CGRect {
        guard let highlight else { return .null }
        let area = CGRect(x: highlight.from.row == highlight.to.row ? ink.x(highlight.from.col) : 0, y: y(highlight.from.row),
                          width: highlight.from.row == highlight.to.row ? ink.x(highlight.to.col) - ink.x(highlight.from.col) : contentSize.width,
                          height: CGFloat(highlight.to.row - highlight.from.row + 1) * ink.cell.height)
        let visible = area.insetBy(dx: 0, dy: -14).intersection(CGRect(origin: contentOffset, size: CGSize(width: bounds.width, height: opening)))
        return visible.isNull ? .null : visible
    }
}

/// One line. Draws only when its content, its links or its selection changed.
@MainActor final class TerminalRowView: UIView {
    fileprivate(set) var number: Int?
    private var line: TerminalRow = []
    private var links: [Range<Int>] = []
    private var chosen: Range<Int>?
    private weak var ink: TerminalInk?
    /// For the tests: how often lines were really drawn.
    static var drawings = 0

    override init(frame: CGRect) {
        super.init(frame: frame)
        isOpaque = true
        isUserInteractionEnabled = false
        backgroundColor = Tone.Role.screen.uiColor
        contentMode = .topLeft
        isAccessibilityElement = false
    }
    required init?(coder: NSCoder) { fatalError("No storyboard") }

    /// `links` nil is for older lines. They find theirs when they appear.
    fileprivate func show(_ number: Int, _ line: TerminalRow, links: [Range<Int>]?, chosen: Range<Int>?, ink: TerminalInk) {
        self.number = number
        let isSame = self.line == line && self.ink === ink
        let found = links ?? (isSame ? self.links : line.contains { $0.code == 58 || $0.code == 47 || $0.link > 0 } ? TerminalLinks.find(in: [line]).flatMap { $0.spans.map(\.cols) } : [])
        guard !isSame || found != self.links || chosen != self.chosen else { return }
        self.line = line
        self.links = found
        self.chosen = chosen
        self.ink = ink
        setNeedsDisplay()
    }

    fileprivate func forget() { ink = nil }

    override var frame: CGRect { didSet { if frame.width != oldValue.width || frame.height != oldValue.height { setNeedsDisplay() } } }

    override func draw(_ rect: CGRect) {
        guard let ink, let context = UIGraphicsGetCurrentContext() else { return }
        Self.drawings += 1
        ink.draw(line, in: context, width: bounds.width, links: links, chosen: chosen)
    }
}

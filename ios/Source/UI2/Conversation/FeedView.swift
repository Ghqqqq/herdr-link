import SwiftUI

/// The scrolling part. A piece of the feed is laid out exactly, not lazily,
/// because only then the end is really the end. It grows upwards, a few rows in
/// each frame, long before the reader gets there.
struct FeedView: View {
    let chat: Conversation
    let card: SessionCard?
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.isCovered) private var isCovered
    @Environment(\.dynamicTypeSize) private var type
    /// First item that is laid out. nil: only the last few rows, for the first picture.
    @State private var start: String?
    /// How many rows from there. Only while the first picture of an older place is new, nil: all of them.
    @State private var limit: Int?
    /// The Mac did not bring the older messages.
    @State private var missesOlder = false
    @State private var isHere = false
    @State private var isFilling = false
    @State private var isFinishing = false
    @State private var pages: [String: Ready] = [:]
    @State private var loadsOlder = false
    @State private var finding: Task<Void, Never>?
    /// The last message by the user is above the page.
    @State private var askIsAbove = false
    /// The first messages are simply there, and so is what has come while nobody looked.
    /// Only what comes later moves in.
    @State private var isFollowing = false
    /// The row that the inbox has sent somebody to, for a moment, or until a finger comes.
    @State private var wanted: (row: String, since: TimeInterval)?
    /// The words that were looked for are in this row.
    @State private var found: (row: String, place: FoundPlace)?
    /// Lower edge of the visible part. Buttons of a long request stay above it.
    @State private var floor: CGFloat = .infinity
    @State private var phraseHeight: CGFloat = Size.touch
    /// Height of the visible part.
    @State private var room: CGFloat = 400

    private static let few = 8, step = 6, many = 160, page = 16

    init(chat: Conversation, card: SessionCard?, memory: FeedMemory) {
        self.chat = chat
        self.card = card
        self.memory = memory
        _start = State(initialValue: memory.place?.item)
        _limit = State(initialValue: memory.place == nil ? nil : Self.page)
    }

    var body: some View {
        let deck = memory.dealer.deck(chat)
        let new = deck.place(of: memory.mark).map { deck.rows.count - 1 - $0 } ?? 0
        messages(deck)
        // Back can leave this column alive. A restored column follows the same rule.
        .onChange(of: chat.newsOnReturn, initial: true) { _, news in
            guard news != nil, memory.keeper.isReading, app.router.wantsMessage == nil, placeOfWanted(memory.dealer.deck(chat)) == nil else { return }
            memory.keeper.toEnd(animated: false)
        }
        // Whoever comes back for a request finds it, not the place where he read before.
        .onChange(of: [card?.prompt?.id ?? "", pane.isShown ? "shown" : ""]) { old, new in
            guard !pane.isShown, card?.prompt != nil else { return }
            // A page that a link has opened gives the place back, when nothing new was asked.
            if old[0] == new[0], app.router.route.session == chat.id, app.router.route.page != nil { return }
            memory.keeper.toEnd(animated: false)
        }
        // The options of a new question would stand behind the keyboard. Who is writing goes on.
        .onChange(of: card?.prompt?.title) { _, title in
            guard title != nil, card?.prompt?.options.isEmpty == false, pane.isShown,
                  memory.focus.isActive, chat.draft.isEmpty, !memory.focus.isMarked else { return }
            memory.focus.dismiss()
            memory.keeper.toEnd()
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            // Always there: sending, stopping and answering need no record.
            Composer(chat: chat, card: card, focus: memory.focus, room: room) { memory.keeper.toEnd() }
                .frame(maxWidth: .infinity)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { memory.barHeight = $0 }
                .padding(.bottom, pane.isTypedOver ? -memory.barHeight : 0).offset(y: pane.isTypedOver ? Space.s : 0)
                .overlay(alignment: .top) {
                    if memory.keeper.isReading, !memory.focus.listsCommands {
                        latest(new: new, waits: waits).offset(y: -Size.touch - Space.xs)
                    }
                }
                .motion(.strip, value: memory.keeper.isReading)
                .overlay(alignment: .top) { PhrasePlace(chat: chat, card: card, column: pane.column, memory: memory, fits: offersPhrases, height: $phraseHeight) }
                // VoiceOver reads the messages before the place to answer.
                .accessibilityElement(children: .contain).accessibilitySortPriority(-1)
        }
    }

    private func messages(_ deck: FeedDeck) -> some View {
        // The number belongs to the text. A task below begins later than this.
        let epoch = Purge.epoch
        let first = first(deck)
        // The open request shows this plan or question itself.
        let all = isInRequest(deck.rows.last) ? deck.rows.count - 1 : deck.rows.count
        let end = min(all, first + (limit ?? Self.many))
        let ask = deck.lastAsk
        return page(deck, first: first, all: all, end: end, ask: ask, epoch: epoch)
        // What has come into sight is read. The router knows who looks.
        .onChange(of: [showsEnd ? "end" : "", chat.isStale ? "" : "live", chat.items.last?.id ?? ""], initial: true) { app.router.shows(end: showsEnd, of: chat.id) }
        // Comes back to what the connection has interrupted.
        .onChange(of: app.canAct && !chat.isStale) { _, isLive in if isLive, memory.keeper.isNearTop { missesOlder = false; fill() } }
        .task {
            // The rest follows once the column has arrived.
            try? await Task.sleep(for: .milliseconds(520))
            guard !Task.isCancelled else { return }
            finish()
            fill()
        }
        .onChange(of: memory.keeper.returns) { latestWindow() }
        .onChange(of: memory.keeper.isNearBottom) { _, near in if near, limit == nil { finish() } }
        .onChange(of: memory.keeper.isNearTop) { _, near in if near { fill() } }
        .onChange(of: memory.keeper.isReading) { _, reading in
            memory.mark = reading ? chat.items.last?.id : nil
            if reading {
                if start == nil {
                    let current = memory.dealer.deck(chat)
                    start = current.rows.dropFirst(self.first(current)).first?.items.first?.id
                }
                fill()
            } else { trim() }
        }
        .onChange(of: deck.rows.count) { trim() }
        .onChange(of: memory.jump) { toAsk() }
        .onChange(of: memory.found) { toFound() }
        .onChange(of: pane.isShown && !isCovered) { _, visible in if !visible { cancelJump() } }
        .onChange(of: app.router.wantsMessage, initial: true) { _, nonce in want(nonce, in: memory.dealer.deck(chat)) }
        .onChange(of: app.router.wantsPrompt, initial: true) { _, id in
            guard id == chat.id, app.router.route.session == chat.id else { return }
            app.router.wantsPrompt = nil
            guard card?.state == .needsYou else { return }
            cancelJump()
            wanted = nil
            if memory.worker != nil { memory.worker = nil }
            if memory.crewOpen { memory.crewOpen = false }
            // What is only read gives way to the question. What is being written stays.
            if memory.reading != nil { memory.reading = nil }
            if memory.changes != nil { memory.changes = nil }
            if memory.usage != nil { memory.usage = nil }
            if memory.find.around != nil { memory.find.around = nil }
            if memory.find.isOpen { memory.find.isOpen = false }
            memory.keeper.toEnd(animated: false)
        }
        // The Mac's own list can give it another place.
        .onChange(of: placeOfWanted(deck)) { toWanted() }
    }

    private struct Source: Equatable {
        let id: String
        let text: String
        let epoch: Int
        let gen: String?
    }
    private struct Ready {
        let source: Source
        let page: MarkdownPages.Page
    }
    private struct Line: Identifiable {
        let index: Int
        let row: FeedRow
        let time: Int64?
        let gap: CGFloat
        var page: MarkdownPages.Page?
        var changed: String?
        var id: String { row.id }
    }

    /// Only this small slice may be captured by SwiftUI. Keeping the whole
    /// deck in a closure would copy the row array and both indices on write.
    private func lines(_ deck: FeedDeck, _ range: Range<Int>, epoch: Int) -> ([Line], [Source]) {
        var missing: [Source] = []
        let gen = chat.request.gen
        let lines = range.map { index in
            let row = deck.rows[index]
            let gap = FeedRowView.gap(row, after: index > range.lowerBound ? deck.rows[index - 1] : nil)
            // The deck knows which row a turn has ended with.
            var line = Line(index: index, row: row, time: deck.times[row.id], gap: gap, changed: deck.turns[row.id].map { TurnChanges.key($0, hasMore: chat.hasMore) })
            let text: String
            switch row {
            case .assistant(let item): text = item.text ?? ""
            case .plan(let item) where item.steps == nil: text = FeedWords.plan(item.text ?? "").body
            default: return line
            }
            let source = Source(id: row.id, text: text, epoch: epoch, gen: gen)
            if let ready = pages[row.id], ready.source == source { line.page = ready.page }
            else if let cached = MarkdownPages.cached(text) { line.page = cached }
            else { missing.append(source) }
            return line
        }
        return (lines, missing)
    }

    private func render(_ sources: [Source]) async {
        guard !sources.isEmpty else { return }
        var next: [String: Ready] = [:]
        for source in sources.reversed() {
            guard let page = await MarkdownPages.prepared(source.text, since: source.epoch),
                  source.gen == chat.request.gen else { return }
            next[source.id] = Ready(source: source, page: page)
        }
        guard !Task.isCancelled, sources.first?.epoch == Purge.epoch else { return }
        memory.keeper.willMoveRows()
        pages = next
    }

    /// The messages and what follows them. In two pieces, one is too much for the compiler.
    private func page(_ deck: FeedDeck, first: Int, all: Int, end: Int, ask: Int?, epoch: Int) -> some View {
        let last = deck.rows.last, plan = all < deck.rows.count ? Self.plan(last) : nil
        let (lines, missing) = lines(deck, min(first, end)..<end, epoch: epoch)
        // New answers enter already dressed, together on the first screen.
        // A replacement keeps its row and its room until the page is ready.
        let shown = missing.isEmpty ? lines : lines.filter { line in
            if case .user(let item, _) = line.row, item.isLocal { return true }
            guard memory.keeper.hasRows else { return false }
            switch line.row {
            case .plan(let item) where item.steps != nil: return true
            case .assistant, .plan: return line.page != nil || memory.keeper.height(of: line.id) > 0
            default: return true
            }
        }
        let moving = end == all && !missing.isEmpty ? shown.last?.row : last
        let hasPlace = deck.place(of: memory.place?.item) != nil
        return ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                FeedProbe(keeper: memory.keeper).frame(width: 0, height: 0)
                if let reason = chat.unavailable { NoRecord(isFresh: FeedWords.isFresh(card, reason), reason: reason) }
                if first > 0 || chat.hasMore, last != nil {
                    OlderLine(loads: loadsOlder, missed: missesOlder && app.canAct) {
                        cancelJump()
                        missesOlder = false
                        fill(manual: true)
                    }
                }
                ForEach(shown) { line in
                    let row = line.row
                    FeedRowView(row: row, time: line.time, page: line.page, changed: line.changed, isPart: line.index == 0 && chat.hasMore, chat: chat, memory: memory).equatable()
                        .environment(\.foundWords, row.id == found?.row ? found?.place.words ?? [] : [])
                        .background(alignment: .top) {
                            if line.index == ask {
                                FeedProbe(keeper: memory.keeper, name: "ask").frame(height: 0).accessibilityHidden(true)
                                    .onGeometryChange(for: Bool.self) { $0.frame(in: .scrollView).minY < -8 } action: { askIsAbove = $0 }
                            }
                            if row.id == wanted?.row { FeedProbe(keeper: memory.keeper, name: "wanted-" + row.id).frame(height: 0).accessibilityHidden(true) }
                        }
                        .background { if row.id == found?.row { FoundGlow() } }
                        .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { memory.keeper.place(row.id, at: $0) }
                        .onDisappear { memory.keeper.forget(row.id) }
                        .padding(.top, line.gap)
                        .transition(.offset(y: 44).combined(with: .opacity))
                }
                if end == all {
                    FeedTail(chat: chat, card: card, memory: memory, last: last, plan: plan,
                             toStart: (ask.map { askIsAbove || first > $0 } ?? chat.hasMore) ? { toAsk() } : nil)
                        // The page goes to its new end at once, and the tail with it. On its own way
                        // it would run through the words that have just come.
                        .transaction(value: moving?.id) { $0.animation = nil }
                }
            }
            .padding(.horizontal, Margin.text).padding(.top, Space.m).padding(.bottom, Space.l + (offersPhrases ? phraseHeight : 0))
            .readingWidth()
            // Whatever a row wants, the page is as wide as its column. A lower
            // limit is what keeps a frame from growing with its content.
            .frame(minWidth: 0, maxWidth: .infinity)
            .transaction(value: moving?.id) { if !Self.moves(moving, isFollowing: isFollowing) { $0.animation = nil } }
            .motion(.move, value: moving?.id)
            .coordinateSpace(.named("feed"))
        }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { floor = $0.maxY; room = $0.height }
        .onGeometryChange(for: CGFloat.self) { $0.frame(in: .named("session")).minY } action: { memory.keeper.top = $0 }
        .environment(\.promptFloor, floor)
        .environment(\.feedKeeper, memory.keeper)
        // Only while it looks for the question. Otherwise nothing listens beside the scrolling.
        .simultaneousGesture(DragGesture().onChanged { _ in cancelJump() }, including: finding == nil ? .subviews : .all)
        .overlay(alignment: .top) {
            if finding != nil, !chat.hasUser {
                Button("正在找上一句，点一下取消", action: cancelJump)
                    .role(.note).foregroundStyle(Tone.ink).padding(.horizontal, Space.m)
                    .frame(minHeight: Size.touch).background(Tone.ground, in: Capsule())
                    .buttonStyle(.fade).accessibilityIdentifier("findingQuestion")
            }
        }
        .onChange(of: moving != nil && !chat.isStale, initial: true) { isFollowing = $1 }
        .onChange(of: end < all, initial: true) { memory.keeper.isPart = $1 }
        .scrollDismissesKeyboard(.interactively)
        // Only what is laid out. `fill` prepares the rest before it is.
        .task(id: missing) { await render(missing) }
        .onChange(of: chat.request.gen, initial: true) { old, gen in
            memory.follow(gen)
            // The same words may be somewhere else in another record, or nowhere.
            guard old != nil, old != gen else { return }
            cancelJump()
            pages = [:]
            latestWindow()
            missesOlder = false
            if memory.keeper.isReading { memory.keeper.toEnd(animated: false) }
        }
        .onAppear {
            isHere = true
            if memory.place != nil, !hasPlace { memory.keeper.toEnd(animated: false) }
        }
        .onDisappear {
            isHere = false
            cancelJump()
            let deck = memory.dealer.deck(chat), spot = memory.keeper.spot
            let item = spot.flatMap { spot in deck.rows.last { $0.id == spot.row }?.items.first?.id }
            app.router.keep(spot.flatMap { spot in item.map { ReadingPlace(gen: chat.request.gen, item: $0, spot: spot, mark: memory.mark) } }, of: chat.id)
        }
    }

    /// What the user has just sent always moves in, also without a connection.
    static func moves(_ last: FeedRow?, isFollowing: Bool) -> Bool { isFollowing || last?.items.last?.isLocal == true }

    /// The newest row is on the screen, and nothing lies over it.
    private var showsEnd: Bool { pane.isShown && !isCovered && !memory.keeper.isReading }

    // MARK: The laid out piece

    private func first(_ deck: FeedDeck) -> Int {
        let index = deck.place(of: start) ?? max(0, deck.rows.count - Self.few)
        if !memory.keeper.isReading, limit == nil { return max(index, deck.rows.count - Self.many) }
        return index
    }

    /// Grow below a restored place. Once full, move the window along with
    /// the reader, in the same small steps in either direction.
    private func finish() {
        guard !isFinishing else { return }
        isFinishing = true
        Task {
            defer { isFinishing = false; fill() }
            while isHere, limit != nil || memory.keeper.isNearBottom {
                let deck = memory.dealer.deck(chat), first = first(deck), size = limit ?? Self.many
                let end = min(deck.rows.count, first + size)
                guard end < deck.rows.count else { limit = nil; return }
                let next = min(deck.rows.count, end + Self.step)
                let version = chat.revision, old = start
                await prepare(deck.rows[end..<next].flatMap(\.items), since: Purge.epoch)
                guard isHere, !Task.isCancelled else { return }
                guard start == old, chat.revision == version else { continue }
                if size < Self.many {
                    limit = next < deck.rows.count && next - first < Self.many ? next - first : nil
                } else {
                    guard memory.keeper.isNearBottom, !memory.keeper.isNearTop, memory.keeper.isReading else { return }
                    grow(to: next - Self.many, of: deck)
                }
                try? await Task.sleep(for: .milliseconds(20))
            }
        }
    }

    /// Adds rows above until there are some screens in reserve, then asks the Mac.
    private func fill(manual: Bool = false) {
        guard !isFilling, limit == nil, finding == nil else { return }
        isFilling = true
        Task {
            defer { isFilling = false }
            var tapped = manual
            while isHere, finding == nil, tapped || memory.keeper.isNearTop {
                let deck = memory.dealer.deck(chat), first = first(deck)
                if first > 0 {
                    let next = max(0, first - Self.step)
                    let version = chat.revision, old = start
                    await prepare(deck.rows[next..<first].flatMap(\.items), since: Purge.epoch)
                    guard isHere, !Task.isCancelled else { return }
                    guard finding == nil, start == old, chat.revision == version, tapped || memory.keeper.isNearTop else { continue }
                    tapped = false
                    grow(to: next, of: deck)
                    try? await Task.sleep(for: .milliseconds(20))
                } else {
                    guard chat.hasMore, tapped || memory.keeper.isReading, app.canAct else { return }
                    tapped = false
                    start = deck.rows.first?.items.first?.id
                    let count = chat.items.count
                    loadsOlder = true
                    let hasCome = await chat.loadOlder()
                    loadsOlder = false
                    missesOlder = !hasCome
                    guard chat.items.count > count else { return }
                }
            }
        }
    }

    private func grow(to index: Int, of deck: FeedDeck) {
        guard deck.rows.indices.contains(index) else { return }
        memory.keeper.willMoveRows()
        start = deck.rows[index].items.first?.id
    }

    private func latestWindow() {
        start = nil
        limit = nil
        memory.keeper.forgetRows()
    }

    private func trim() {
        guard !memory.keeper.isReading, limit == nil else { return }
        let deck = memory.dealer.deck(chat)
        guard let first = deck.place(of: start), deck.rows.count - first > Self.many else { return }
        start = deck.rows[deck.rows.count - Self.many / 3].items.first?.id
    }

    private func jump(to place: Int, of deck: FeedDeck) {
        let index = max(0, place - 2)
        if deck.rows.count - index > Self.many {
            limit = Self.page
            start = deck.rows[index].items.first?.id
            memory.keeper.forgetRows()
            finish()
        } else {
            limit = nil
            grow(to: index, of: deck)
        }
    }

    private func prepare(_ items: [FeedItem], since epoch: Int) async {
        let texts = items.reversed().compactMap { item -> String? in
            switch item.kind {
            case .assistant: return item.text
            case .plan: return item.text.map { FeedWords.plan($0).body }
            default: return nil
            }
        }
        guard !texts.isEmpty else { return }
        await MarkdownPages.prepare(texts, since: epoch)
    }

    /// Brings the last message of the user to the top. The answer begins there.
    private func toAsk() {
        if finding != nil { cancelJump(); return }
        let deck = memory.dealer.deck(chat)
        if deck.lastAsk != nil, memory.keeper.show("ask") { return }
        // Keep the window on its current rows until the question has arrived.
        if start == nil { start = deck.rows.dropFirst(first(deck)).first?.items.first?.id }
        let gen = chat.request.gen
        finding = Task {
            defer { if !Task.isCancelled { finding = nil } }
            let result = await chat.findQuestion()
            guard !Task.isCancelled, isHere, pane.isShown, !isCovered, chat.request.gen == gen,
                  app.router.route.session == chat.id else { return }
            switch result {
            case .limit: app.toaster.show("还没找到，再点一次继续往前找", in: .session); return
            case .missing: app.toaster.show("没有找到上一句", in: .session); return
            case .failed: app.toaster.show("没能取到更早的内容", in: .session); return
            case .cancelled: return
            case .found: break
            }
            let current = memory.dealer.deck(chat)
            guard let ask = current.lastAsk else { return }
            memory.keeper.hold()
            jump(to: ask, of: current)
            for _ in 0..<10 {
                try? await Task.sleep(for: .milliseconds(30))
                guard !Task.isCancelled, isHere, pane.isShown, chat.request.gen == gen,
                      app.router.route.session == chat.id else { return }
                if memory.keeper.show("ask") { return }
            }
        }
    }

    private func cancelJump() {
        guard let finding else { return }
        finding.cancel()
        self.finding = nil
    }

    private func want(_ nonce: String?, in deck: FeedDeck) {
        guard let nonce, app.router.route.session == chat.id else { return }
        cancelJump()
        app.router.wantsMessage = nil
        let row = deck.rows.first { $0.items.first?.nonce == nonce }
        wanted = row.map { ($0.id, CACurrentMediaTime()) }
        toWanted()
    }

    /// Somewhere in what was said, from the list of what was found.
    private func toFound() {
        guard let words = memory.found else { return }
        memory.found = nil
        let deck = memory.dealer.deck(chat)
        guard app.router.route.session == chat.id, let place = deck.place(of: words.item) else { return }
        cancelJump()
        let row = deck.rows[place]
        // The rest of a long message is folded, and the words may be there.
        if row.isAsk, let item = row.items.first, FeedWords.ask(item.text ?? "").isLong, !memory.isOpen("ask-" + item.id) { memory.toggle("ask-" + item.id) }
        found = (row.id, words)
        wanted = (row.id, CACurrentMediaTime())
        toWanted()
        let epoch = Purge.epoch
        Task {
            // Long code and tables are not all here. Then all of it opens, at the words.
            guard case .assistant(let item) = row, let text = item.text, let page = await MarkdownPages.prepared(text, since: epoch),
                  found?.place == words, app.router.route.session == chat.id, let all = FoundWords.hidden(words.words, in: page, of: text) else { return }
            memory.reading = all
        }
        Task {
            // Its light is out by then, and a row that comes back into sight must not shine again.
            try? await Task.sleep(for: .milliseconds(2_500))
            if found?.row == row.id { found = nil }
        }
    }

    /// How far down in a row that is higher than the page. nil: that is not known yet.
    private func depth(_ tries: Int) -> CGFloat? {
        guard let found, found.row == wanted?.row else { return 0 }
        let height = memory.keeper.height(of: found.row), place = memory.keeper.depth(ofWordsIn: "wanted-" + found.row)
        guard height > room * 0.8 else { return 0 }
        guard place != nil || tries > 5 || found.place.words.isEmpty else { return nil }
        return max(0, (place ?? height * found.place.depth) - room * 0.3)
    }

    private func placeOfWanted(_ deck: FeedDeck) -> Int? {
        guard let wanted, CACurrentMediaTime() - wanted.since < 3 else { return nil }
        return deck.rows.firstIndex { $0.id == wanted.row }
    }

    /// A message that did not go out, from its line in the inbox. As the last one it is in sight already.
    private func toWanted() {
        guard let wanted else { return }
        let deck = memory.dealer.deck(chat)
        func here() -> Int? {
            guard self.wanted?.since == wanted.since else { return nil }
            let age = CACurrentMediaTime() - wanted.since
            // Later than this somebody is reading, also without having touched it.
            return age < 3 && FingerWatch.rest > age ? memory.dealer.deck(chat).rows.firstIndex { $0.id == wanted.row } : nil
        }
        guard let place = here() else { self.wanted = nil; return }
        guard place < deck.rows.count - 1 || found?.row == wanted.row else { memory.keeper.toEnd(animated: false); return }
        memory.keeper.hold()
        if first(deck) > place || place >= first(deck) + (limit ?? Self.many) { jump(to: place, of: deck) }
        Task {
            // It can still be on its way to its place. A long message is prepared first.
            var shown = 0
            while shown < 14 {
                try? await Task.sleep(for: .milliseconds(30))
                guard here() == place else { return }
                if let depth = depth(shown) { memory.keeper.show("wanted-" + wanted.row, below: depth, animated: false) }
                if found?.row != wanted.row || memory.keeper.height(of: wanted.row) > 0 { shown += 1 }
            }
        }
    }

    // MARK: 常用语

    /// Decides about the free place. The first letter only takes the row away, so nothing moves for it.
    /// With very large text and the keyboard one line is left above the editor. It belongs to the answer.
    private var offersPhrases: Bool {
        !app.phone.phrases.isEmpty && !chat.isGone && !(type.isAccessibilitySize && memory.focus.isActive) && Phrases.fit(card, isWriting: memory.focus.isActive)
    }

    // MARK: Requests

    private var waits: Bool { card.map { $0.state == .needsYou && app.decisions.held[$0.id] == nil } ?? false }

    private static func plan(_ row: FeedRow?) -> String? { if case .plan(let item)? = row { return item.text } else { return nil } }

    private func isInRequest(_ row: FeedRow?) -> Bool {
        guard let card, let prompt = card.prompt, card.state == .needsYou || app.decisions.held[card.id] != nil else { return false }
        switch row {
        case .plan(let item):
            guard prompt.kind == .plan, item.state == nil || item.state == .running else { return false }
            return memory.dealer.isSamePlan(item, prompt)
        case .question(let item): return item.questions?.contains { $0.answer != nil } != true && (prompt.kind == .choice || prompt.kind == .text)
        default: return false
        }
    }

    /// Back to the end. Warm only when a request stands there.
    private func latest(new: Int, waits: Bool) -> some View {
        Button { cancelJump(); memory.keeper.toEnd() } label: {
            HStack(spacing: 7) {
                if waits { MarkView(mark: .waiting) }
                Text(FeedWords.latest(new: new, waits: waits)).role(.liveStrong).monospacedDigit().contentTransition(.numericText())
                Image(systemName: "arrow.down").font(.system(.footnote, weight: .bold)).accessibilityHidden(true)
            }
            .foregroundStyle(Tone.ink).padding(.horizontal, 14).frame(minHeight: 36)
            // Words move below it, so it is less transparent than the bars.
            .background(waits ? Tone.lit : Tone.ground.opacity(0.6), in: Capsule())
            .floating(in: Capsule(), interactive: true)
            .frame(minHeight: Size.touch)
        }
        .buttonStyle(.fade).transition(.opacity)
        .motion(.strip, value: new)
        .accessibilityLabel(new > 0 || waits ? "\(FeedWords.latest(new: new, waits: waits))，回到最新" : "回到最新")
        .accessibilityIdentifier("latest")
    }
}

/// 常用语 above the empty editor. A view of its own, because it follows every letter.
private struct PhrasePlace: View {
    let chat: Conversation
    let card: SessionCard?
    let column: Column
    let memory: FeedMemory
    let fits: Bool
    @Binding var height: CGFloat
    @Environment(AppModel.self) private var app

    var body: some View {
        let isShown = fits && chat.draft.isEmpty && chat.draftTarget == .same && !memory.keeper.isReading
        Color.clear.frame(height: 0).overlay(alignment: .bottom) {
            if isShown {
                PhraseRow(say: say, insert: { text in
                    guard Phrases.insert(text, in: chat, for: card, on: app.store.of(chat.id)) else { return }
                    memory.focus.focus()
                }) { memory.focus.dismiss(); memory.editsPhrases = true }
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
                    .transition(.opacity)
            }
        }
        .motion(.strip, value: isShown)
        .onChange(of: chat.draft.isEmpty, initial: true) { _, isEmpty in memory.hasDraft = !isEmpty }
    }

    private func say(_ text: String) {
        guard chat.draft.isEmpty, !app.history.opens(for: text, from: card, in: column), app.decisions.isMessage(in: chat.id) else { return }
        chat.draft = text
        // One that throws something away is asked about by the send key.
        guard CommandSearch.called(text, in: app.store.commands(in: chat.id) ?? [])?.careful != true, chat.send(.submit) else { return }
        Haptic.send.play()
        memory.keeper.toEnd()
    }
}

/// Stands above the first message that is laid out.
private struct OlderLine: View {
    let loads: Bool
    let missed: Bool
    let load: () -> Void

    var body: some View {
        Group {
            if loads { words("正在取更早的内容").foregroundStyle(Tone.quiet) }
            else {
                Button(action: load) {
                    words(missed ? "没能取到更早的内容，点一下重试" : "更早的内容").foregroundStyle(missed ? Tone.dim : Tone.quiet)
                }.buttonStyle(.fade).accessibilityIdentifier(missed ? "olderRetry" : "older")
            }
        }
        .role(.note)
    }

    private func words(_ text: String) -> some View { Text(text).multilineTextAlignment(.center).frame(maxWidth: .infinity, minHeight: Size.touch) }
}

/// What comes after the last message. A view of its own, because it changes with
/// every line that the assistant writes.
private struct FeedTail: View {
    let chat: Conversation
    let card: SessionCard?
    let memory: FeedMemory
    let last: FeedRow?
    /// The plan that the open request is about, as it was written.
    let plan: String?
    let toStart: (() -> Void)?
    @Environment(AppModel.self) private var app

    var body: some View {
        let keeper = memory.keeper
        VStack(spacing: 0) {
            if last == nil, chat.unavailable == nil {
                Text(chat.isStale && !app.isOffline ? "正在取内容" : "说说要做什么。").role(.said).foregroundStyle(Tone.dim)
                    .frame(maxWidth: .infinity).padding(.vertical, Space.xxl)
            }
            if let card, card.state == .needsYou || app.decisions.held[card.id] != nil {
                PromptCard(card: card, place: .session).environment(\.writtenPlan, plan)
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { keeper.request = $0 }
                    .onDisappear { keeper.request = nil }
                    .padding(.horizontal, -Space.s).padding(.top, 18).id("prompt")
            } else if let card, card.waitsForTask || FeedWords.turn(chat.turn, card, hasRecord: chat.unavailable == nil) == .working {
                // Without a record the inbox still knows what is going on.
                let steps = chat.unavailable == nil ? chat.liveSteps : []
                if steps.contains(where: \.isOpen) { LivePlan(steps: steps, memory: memory, frozen: app.frozenAt != nil).padding(.top, 18) }
                LiveRow(lines: chat.unavailable == nil ? FeedWords.live(chat.live, waits: card.waitsForTask, activity: card.activity) : [],
                        activity: steps.isEmpty ? card.activity : nil, since: card.stateAt, frozen: app.frozenAt).padding(.top, Space.m)
            } else if let last, !last.isAsk, card?.isPage != true {
                FeedFooter(at: last.items.last?.at, changed: memory.dealer.latest(chat).map { TurnChanges.key($0, hasMore: chat.hasMore) },
                           showChanges: { memory.changes = last.items.last?.id }, toStart: toStart).padding(.top, Space.m)
            }
            if let card, card.isPage {
                PageCard(card: card)
                    .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("feed")) } action: { keeper.request = $0 }
                    .onDisappear { keeper.request = nil }
                    .padding(.horizontal, -Space.s).padding(.top, 18).id("page")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Stands where the conversation would be. One sentence and the terminal; the
/// rest of the screen works as always.
private struct NoRecord: View {
    let isFresh: Bool
    let reason: Unavailable
    @Environment(AppModel.self) private var app

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            Text(FeedWords.noRecord(reason, isFresh: isFresh)).role(.said).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("noRecord")
            Button { app.router.openTerminal() } label: {
                Label("打开终端", systemImage: "apple.terminal").role(.liveStrong).foregroundStyle(Tone.ink)
                    .padding(.horizontal, Space.l).frame(minHeight: Size.touch).background(Tone.raised, in: Capsule())
            }
            .buttonStyle(.fade).accessibilityIdentifier("openTerminalInstead")
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, Space.xl)
    }
}

private struct WrittenPlan: EnvironmentKey { static let defaultValue: String? = nil }

extension EnvironmentValues {
    @Entry var feedKeeper: FeedKeeper? = nil

    /// The plan of an open request as the assistant wrote it. The request itself
    /// was read from a screen, with lines cut to its width.
    var writtenPlan: String? {
        get { self[WrittenPlan.self] }
        set { self[WrittenPlan.self] = newValue }
    }

    /// Code and tables of a plan that is being decided on. Nothing of them is left
    /// out, and long lines break, because nobody approves what stands beyond the edge.
    @Entry var showsAllCode = false
}

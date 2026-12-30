import SwiftUI

/// Sessions that are closed with one confirmation: only those where nothing is left to lose.
enum Finished {
    /// Why this one is not among them. Nil: it can be closed. Pure, tested.
    static func obstacle(_ card: SessionCard, hasDraft: Bool, hasMessage: Bool = false) -> String? {
        if card.agent == .shell || card.unsupportedAgent == true { return "只能单独关闭" }
        if card.state == .needsYou { return "在等你回答" }
        if card.state == .working || card.turn == .working { return "又开始工作了" }
        let workers = (card.crew?.running ?? 0) + (card.crew?.waiting ?? 0)
        if workers > 0 { return "还有 \(workers) 个 worker 在跑" }
        if let count = card.background, count > 0 { return Words.background(count) }
        if hasMessage { return "还有消息没送到" }
        return hasDraft ? "还有没发的草稿" : nil
    }
}

/// One confirmation for several sessions, and what became of each.
@MainActor @Observable final class Sweep {
    /// `unsure`: nobody has answered. It counts neither as closed nor as open.
    enum State: Equatable { case waiting, closing, closed, kept(String), unsure }
    struct Row: Identifiable, Equatable {
        var card: SessionCard
        var title: String
        var state = State.waiting
        var id: SessionID { card.id }
    }

    private(set) var rows: [Row]
    /// Somebody looks at it. Else what stayed open is said elsewhere.
    @ObservationIgnored var isWatched = true

    init(_ rows: [Row]) { self.rows = rows }

    func set(_ id: SessionID, _ state: State) {
        if let index = rows.firstIndex(where: { $0.id == id }) { rows[index].state = state }
    }

    var closed: Int { rows.lazy.filter { $0.state == .closed }.count }
    var kept: [Row] { rows.filter { if case .kept = $0.state { true } else { false } } }
    /// Nobody knows yet what becomes of these.
    var left: Int { rows.lazy.filter { $0.state == .waiting || $0.state == .closing }.count }
    var isOver: Bool { left == 0 }
    var unsure: [Row] { rows.filter { $0.state == .unsure } }
    /// Nothing is left to say.
    var isDone: Bool { closed == rows.count }

    static func reason(_ row: Row) -> String? {
        switch row.state {
        case .kept(let reason): return reason
        case .unsure: return "不确定有没有关闭"
        case .waiting, .closing, .closed: return nil
        }
    }

    /// What became of all of them, each kind counted by itself. Tested.
    var words: String {
        if !isOver { return "正在关闭，还剩 \(left) 个" }
        if isDone { return "都关闭了" }
        let kept = kept.count, unsure = unsure.count
        if closed == 0, unsure == 0 { return "一个也没有关闭" }
        return [closed > 0 ? "关闭了 \(closed) 个" : nil, kept > 0 ? "留下 \(kept) 个" : nil, unsure > 0 ? "\(unsure) 个不确定" : nil].compactMap { $0 }.joined(separator: "，")
    }
}

/// Which ones, then all of them by name, then one key. It stays and says what was left open.
struct SweepPanel: View {
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type
    /// The cards as they were when the finger chose them. They name the conversations up to the order.
    @State private var chosen: [SessionID: SessionCard] = [:]
    /// What the user has seen by name. Nil while choosing.
    @State private var named: [SessionCard]?
    /// Nobody can have read names that are newer than this.
    @State private var isFresh = false
    /// In the order of the inbox when the panel opened. A row stays in its place, whatever the Mac says,
    /// and one more that is done joins at the end.
    @State private var offered: [SessionCard] = []

    private func isReady(_ id: SessionID) -> Bool { app.store.card(id).map { app.actions.obstacle($0) == nil } ?? false }
    /// Another conversation goes on in the terminal of this one.
    private func isReplaced(_ seen: SessionCard) -> Bool { app.store.card(seen.id)?.goesOn(with: seen) == false }
    private func current(_ seen: SessionCard) -> SessionCard { app.store.card(seen.id) ?? seen }
    private func obstacle(_ seen: SessionCard, isNamed: Bool = false) -> String? {
        guard let now = app.store.card(seen.id) else { return "已经不在了" }
        return isNamed ? app.actions.obstacle(now, named: seen) : app.actions.obstacle(now)
    }
    /// A lasting key can come later. The conversation is the one that was chosen.
    private func follow(_ seen: SessionCard) -> SessionCard { isReplaced(seen) ? seen : current(seen) }
    private func offer(_ sessions: [SessionCard]) {
        chosen = chosen.mapValues(follow)
        named = named?.map(follow)
        let known = Set(offered.map(\.id))
        offered += InboxDigest(sessions).recent.filter { !known.contains($0.id) && isReady($0.id) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            if let sweep = app.actions.sweep { result(sweep) } else if let named { review(named) } else { choice(offered.map(current)) }
        }
        .padding(.horizontal, Margin.text).padding(.bottom, Space.l)
        .motion(.strip, value: named == nil)
        .onChange(of: app.store.sessions, initial: true) { _, sessions in offer(sessions) }
        .onAppear { app.actions.sweep?.isWatched = true }
        .onDisappear {
            app.actions.sweep?.isWatched = false
            if app.actions.sweep?.isOver == true { app.actions.sweepSeen() }
        }
    }

    // MARK: Which ones

    @ViewBuilder private func choice(_ cards: [SessionCard]) -> some View {
        let ready = cards.filter { isReady($0.id) }
        let now = Set(ready.lazy.map(\.id).filter { id in chosen[id].map { !isReplaced($0) } ?? false }), isAll = !ready.isEmpty && now.count == ready.count
        list {
            if cards.isEmpty { Text("现在没有可以一起关闭的会话。").role(.said).foregroundStyle(Tone.dim).frame(maxWidth: .infinity, alignment: .leading) }
            ForEach(cards) { card in
                let isOn = now.contains(card.id), why = obstacle(card), isOther = chosen[card.id].map(isReplaced) ?? false
                Button { chosen[card.id] = isOn ? nil : card; Haptic.tick.play() } label: {
                    SweepRow(card: card, title: app.actions.title(card), isUnread: app.unread.contains(card.id), isOn: isOn, isOut: why != nil,
                             note: why ?? (isOther ? "刚刚换成了另一个对话，要关请重新选" : nil))
                }
                .buttonStyle(.fade).disabled(why != nil)
                .accessibilityAddTraits(isOn ? .isSelected : []).accessibilityIdentifier("sweep-\(card.id)")
            }
            Text("终端、正在做事的，还有草稿或消息没发的，不在这里。").role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.top, Space.m)
        }
        keys {
            Button(isAll ? "全不选" : "全选") { chosen = isAll ? [:] : Dictionary(ready.map { ($0.id, $0) }) { first, _ in first }; Haptic.tick.play() }
                .buttonStyle(.pill(.raised)).disabled(ready.isEmpty).accessibilityIdentifier("sweepAll")
            Button(now.isEmpty ? "选好了" : "选好了，\(now.count) 个") { named = cards.filter { now.contains($0.id) }.compactMap { chosen[$0.id] } }
                .buttonStyle(.pill(.ink)).disabled(now.isEmpty).accessibilityIdentifier("sweepNext")
        }
    }

    // MARK: By name

    @ViewBuilder private func review(_ cards: [SessionCard]) -> some View {
        let cards = cards.map(follow), ready = cards.filter { obstacle($0, isNamed: true) == nil }
        let unread = ready.filter { app.unread.contains($0.id) }.count
        VStack(alignment: .leading, spacing: Space.xs) {
            Text(ready.isEmpty ? "没有可以关闭的了" : "关闭这 \(ready.count) 个会话").role(.name).foregroundStyle(Tone.ink).accessibilityAddTraits(.isHeader)
            Text("对话记录会留在 Mac 上，以后在“接着以前的”里就能找到。" + (unread > 0 ? "有 \(unread) 个新结果还没看。" : ""))
                .role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("sweepNote")
        }
        list {
            ForEach(cards) { card in
                SweepRow(card: card, title: app.actions.title(card), isUnread: app.unread.contains(card.id) && !isReplaced(card), isOut: obstacle(card, isNamed: true) != nil,
                         note: obstacle(card, isNamed: true).map { $0 + "，不关闭" })
                    .accessibilityIdentifier("sweepName")
            }
        }
        .task(id: ready.map(\.id)) {
            isFresh = true
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isFresh = false }
        }
        keys {
            Button("返回") { named = nil }.buttonStyle(.pill(.raised)).accessibilityIdentifier("sweepBack")
            Button(ready.isEmpty ? "关闭" : "关闭 \(ready.count) 个") { app.actions.closeTogether(cards, from: .inbox) }
                .buttonStyle(.pill(.danger)).disabled(ready.isEmpty || isFresh || !ready.allSatisfy { app.canAct($0.id) }).accessibilityIdentifier("sweepConfirm")
        }
    }

    // MARK: What became of them

    @ViewBuilder private func result(_ sweep: Sweep) -> some View {
        let isOver = sweep.isOver, isDone = sweep.isDone, rows = isOver && !isDone ? sweep.rows.filter { $0.state != .closed } : sweep.rows
        Text(sweep.words)
            .role(.name).foregroundStyle(Tone.ink).monospacedDigit().accessibilityAddTraits(.isHeader).accessibilityIdentifier("sweepState")
        list {
            ForEach(rows) { row in
                SweepRow(card: row.card, title: row.title, isUnread: false, state: row.state).accessibilityIdentifier("sweepLeft")
            }
        }
        .motion(.strip, value: isOver)
        Button("好") { app.actions.sweepSeen(); done() }.buttonStyle(.pill(.raised)).disabled(!isOver).accessibilityIdentifier("sweepSeen")
            .task(id: isDone) {
                guard isDone else { return }
                try? await Task.sleep(for: .milliseconds(350))
                guard !Task.isCancelled else { return }
                app.actions.sweepSeen()
                done()
            }
    }

    /// As high as its rows, and what does not fit ends softly in the gap above the keys.
    private func list(@ViewBuilder _ rows: () -> some View) -> some View {
        FitHeight { ScrollView { VStack(spacing: 0) { rows() }.padding(.bottom, 10) }.scrollBounceBehavior(.basedOnSize) }
            .overlay(alignment: .bottom) {
                LinearGradient(colors: [Tone.surface.opacity(0), Tone.surface], startPoint: .top, endPoint: .bottom).frame(height: 10).allowsHitTesting(false)
            }
            .padding(.bottom, -10)
    }

    private func keys(@ViewBuilder _ keys: () -> some View) -> some View {
        let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: Space.s)) : AnyLayout(HStackLayout(spacing: Space.s))
        return row { keys() }
    }
}

/// Who it is and where, as in the inbox.
private struct SweepRow: View {
    let card: SessionCard
    let title: String
    let isUnread: Bool
    /// Nil: nothing is chosen here.
    var isOn: Bool?
    /// It cannot go.
    var isOut = false
    /// Why it stays.
    var note: String?
    var state: Sweep.State?
    @Environment(\.dynamicTypeSize) private var type

    private var reason: String? { state.flatMap { Sweep.reason(.init(card: card, title: title, state: $0)) } ?? note }

    var body: some View {
        let dims = state == .waiting || state == .closing || isOut
        HStack(alignment: .top, spacing: Space.m) {
            if let isOn {
                Image(systemName: isOn ? "checkmark.circle.fill" : "circle").font(.system(.title3)).foregroundStyle(isOn ? Tone.ink : Tone.quiet)
                    .frame(minWidth: 24).padding(.top, 1)
            }
            if !type.isAccessibilitySize { AnimalView(kind: card.agent, pose: .rest, cell: 2).padding(.top, 2) }
            VStack(alignment: .leading, spacing: 1) {
                Text(title).role(isUnread ? .name : .nameRead).foregroundStyle(Tone.ink).lines(1).opacity(dims ? 0.55 : 1)
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Text(isUnread ? "\(Text("新结果").fontWeight(.semibold).foregroundStyle(Tone.ink))，\(Words.place(card))" : Words.place(card))
                        .role(.note).foregroundStyle(Tone.dim).lines(1)
                    if let mac = card.mac { MacTag(name: mac).layoutPriority(1) }
                }
                .opacity(dims ? 0.55 : 1)
                // Why it stays has to be read.
                if let reason { Text(reason).role(.note).foregroundStyle(state == .unsure ? Tone.dim : Tone.bad).fixedSize(horizontal: false, vertical: true) }
            }
            Spacer(minLength: 0)
            if let state { sign(state).padding(.top, 2) }
        }
        .padding(.vertical, Space.s).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
        .contentShape(Rectangle()).hairline(leading: 0)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
        .accessibilityValue([isUnread ? "新结果" : nil, Words.whole(card), reason, said].compactMap { $0 }.joined(separator: "，"))
    }

    private var said: String? {
        switch state {
        case .waiting, .closing: return "正在关闭"
        case .closed: return "已关闭"
        case .kept, .unsure, nil: return nil
        }
    }

    @ViewBuilder private func sign(_ state: Sweep.State) -> some View {
        switch state {
        case .waiting: EmptyView()
        case .closing: MarkView(mark: .working)
        case .closed: MarkView(mark: .seen)
        case .kept: MarkView(mark: .failed)
        case .unsure: Image(systemName: "questionmark.circle").font(.system(.footnote, weight: .semibold)).foregroundStyle(Tone.dim).frame(minWidth: 18, minHeight: 18)
        }
    }
}

import SwiftUI

/// Text that was written for a session that is gone, or that is only a terminal
/// now. It is never sent anywhere by itself.
enum LeftoverWords {
    /// Pure, tested. `isTerminal`: the pane still exists, but no assistant is in it.
    static func place(_ leftover: Leftover, isTerminal: Bool) -> String {
        // The core only knows the number of a very old one.
        if leftover.title == leftover.id { return isTerminal ? "原来的助手已经退出" : "原来的会话已经关闭" }
        let title = RowText.saysNothing(leftover.title, leftover.agent) ? Words.agent(leftover.agent) : leftover.title
        return isTerminal ? "「\(title)」里的助手已经退出" : "「\(title)」已经关闭"
    }

    /// The heading of the row. Whether the Mac has it is the first thing to know.
    static func title(_ leftover: Leftover) -> String {
        leftover.isUncertain ? "有段文字可能已经送到了" : leftover.texts.isEmpty ? "有没发出去的文件" : "有没发出去的文字"
    }

    /// The same for a task that did not become a session.
    static func open(_ problem: Launches.Problem) -> String { problem.isUnclear ? "有任务待核对" : "有任务没开始" }

    /// Files that go along with the text. nil: there are none.
    static func files(_ leftover: Leftover) -> String? {
        guard leftover.files > 0 else { return nil }
        return leftover.texts.isEmpty ? "\(leftover.files) 个文件" : "还有 \(leftover.files) 个文件，和文字在一起"
    }

    static func explanation(_ leftover: Leftover, isTerminal: Bool) -> String {
        place(leftover, isTerminal: isTerminal)
            + (leftover.isUncertain ? "。下面的文字可能已经送到了，要再发之前先在 Mac 上看一眼。" : leftover.texts.isEmpty ? "，选好的文件没有发出去。" : "，下面的文字没有发出去。")
    }

    /// Whether the session in the menu is still the one behind that line. Pure, tested.
    static func isSame(_ shown: SessionCard, _ now: SessionCard?) -> Bool {
        now?.id == shown.id && now?.agent == shown.agent && now?.key == shown.key
    }

    static func whole(_ leftover: Leftover) -> String { leftover.texts.joined(separator: "\n\n") }

    /// Where it can go: into the draft of an assistant, never into a terminal. Pure, tested.
    static func targets(_ sessions: [SessionCard], for leftover: Leftover) -> [SessionCard] {
        targets(sessions, except: leftover.id)
    }

    static func targets(_ sessions: [SessionCard], except id: SessionID) -> [SessionCard] {
        sessions.filter { $0.canReceiveDraft && $0.id != id }
            .sorted { ($0.lastAt ?? $0.stateAt) > ($1.lastAt ?? $1.stateAt) }
    }

    /// An empty editor, or exactly the text the user agreed to append to.
    @MainActor static func insert(_ text: String, into shown: SessionCard, on store: AppStore, appendingTo draft: String, files: [String] = []) -> Bool {
        let id = shown.id
        guard !text.isEmpty, shown.canReceiveDraft, isSame(shown, store.card(id)), store.canAddToDraft(id),
              store.files(in: id).map(\.id) == files else { return false }
        let chat = store.conversation(id)
        guard chat.draft == draft else { return false }
        chat.draft = draft.isEmpty ? text : draft + "\n" + text
        return true
    }
}

private struct DraftDestinations: View {
    let targets: [SessionCard]
    let choose: (SessionCard, String, [String]) -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        ForEach(targets) { card in
            let mac = app.store.of(card.id)
            let draft = mac.drafts.contains(card.id) ? mac.conversation(card.id).draft : ""
            let files = mac.files(in: card.id).map(\.id)
            if draft.isEmpty && files.isEmpty {
                Button { choose(card, "", []) } label: { label(card) }
            } else {
                Menu {
                    Button(files.isEmpty ? "追加到已有草稿" : "放进已有附件的草稿", systemImage: "text.append") { choose(card, draft, files) }
                } label: { label(card) }
            }
        }
    }

    @ViewBuilder private func label(_ card: SessionCard) -> some View {
        Text(app.actions.title(card))
        Text(Words.whole(card))
    }
}

struct OtherSession: View {
    let text: String
    let from: SessionID
    let hasFiles: Bool
    @Environment(AppModel.self) private var app

    var body: some View {
        Menu {
            let targets = LeftoverWords.targets(app.store.sessions, except: from)
            if targets.isEmpty { Text("没有其他会话") }
            DraftDestinations(targets: targets) { card, draft, files in
                let store = app.store.of(card.id)
                guard LeftoverWords.insert(text, into: card, on: store, appendingTo: draft, files: files) else {
                    let changed = !LeftoverWords.isSame(card, store.card(card.id))
                    app.toaster.show(changed ? "会话刚刚变了，没有放进去" : "请先处理那边的草稿或附件", in: .session)
                    return
                }
                app.router.open(card.id)
                app.router.wantsKeyboard = card.id
                if hasFiles { app.toaster.show("只放入了文字，附件要重新选", in: .session) }
            }
        } label: {
            Text("放进另一会话")
            if hasFiles { Text("附件要重新选") }
            Image(systemName: "arrow.right.doc")
        }
        .accessibilityIdentifier("otherSession")
    }
}

/// One quiet line in the inbox.
struct LeftoverRow: View {
    let leftover: Leftover
    let isTerminal: Bool
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: leftover.agent, pose: .rest).padding(.top, 2)
                VStack(alignment: .leading, spacing: 1) {
                    Text(LeftoverWords.title(leftover)).role(.name).foregroundStyle(Tone.ink)
                    Text(leftover.texts.isEmpty ? LeftoverWords.files(leftover) ?? "" : RowText.flat(LeftoverWords.whole(leftover))).role(.live).foregroundStyle(Tone.dim).lines(1)
                    Text(LeftoverWords.place(leftover, isTerminal: isTerminal)).role(.note).foregroundStyle(Tone.quiet).lines(1)
                }
                Spacer(minLength: 0)
            }
            .padding(.vertical, Space.m).padding(.horizontal, Margin.text)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(RowStyle())
        .accessibilityElement(children: .combine)
        .accessibilityHint("读一读，再决定放到哪里")
        .accessibilityIdentifier("leftover-\(leftover.id)")
    }
}

/// Read, copy, put into another session, or throw away.
struct LeftoverPanel: View {
    let leftover: Leftover
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @State private var copied = false
    @State private var discarding = false
    @State private var problem: String?

    var body: some View {
        // What the store says now. More text may have come back meanwhile.
        let current = app.store.leftovers.first { $0.id == leftover.id }
        let shown = current ?? leftover
        let isTerminal = app.store.sessions.contains { $0.id == shown.id }
        VStack(alignment: .leading, spacing: Space.l) {
            Text(LeftoverWords.explanation(shown, isTerminal: isTerminal)).role(.live).foregroundStyle(Tone.dim)
                .fixedSize(horizontal: false, vertical: true)
            ViewThatFits(in: .vertical) {
                texts(shown)
                ScrollView { texts(shown) }.scrollBounceBehavior(.basedOnSize)
            }
            if let files = LeftoverWords.files(shown) { Label(files, systemImage: "paperclip").role(.live).foregroundStyle(Tone.dim) }
            if let problem {
                Text(problem).role(.note).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
            }
            if discarding { farewell(shown) } else { actions(shown) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .motion(.expand, value: discarding)
        // Settled somewhere else, or the session is back.
        .onChange(of: current == nil) { _, gone in if gone { done() } }
    }

    private func texts(_ shown: Leftover) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            ForEach(Array(shown.texts.enumerated()), id: \.offset) { _, text in
                Text(text).role(.said).foregroundStyle(Tone.ink).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(Space.l).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Tone.raised, in: RoundedRectangle.soft(Radius.option))
            }
        }
        .accessibilityIdentifier("leftoverText")
    }

    private func actions(_ shown: Leftover) -> some View {
        let targets = LeftoverWords.targets(app.store.sessions.filter { app.store.of($0.id) === app.store.of(shown.id) }, for: shown)
        return VStack(spacing: Space.s) {
            // What may have arrived is not offered for a second time.
            if !shown.isUncertain, !targets.isEmpty {
                Menu {
                    DraftDestinations(targets: targets) { card, draft, files in
                        guard app.store.conversation(card.id).draft == draft, app.store.files(in: card.id).map(\.id) == files,
                              app.store.of(card.id).desk.reading[card.id] == nil else {
                            problem = "草稿刚刚变了，请再看一眼。"
                            return
                        }
                        move(shown, to: card)
                    }
                } label: { Text("放进别的会话") }
                    .menuStyle(.button).buttonStyle(.pill(.ink)).accessibilityIdentifier("leftoverMove")
            }
            HStack(spacing: Space.s) {
                Button("丢掉") { discarding = true }.buttonStyle(.pill(.raised)).accessibilityIdentifier("leftoverDiscard")
                Button(copied ? "已复制" : "复制") {
                    UIPasteboard.general.string = LeftoverWords.whole(shown)
                    Haptic.tick.play()
                    copied = true
                    Task { try? await Task.sleep(for: .seconds(1.6)); copied = false }
                }
                .buttonStyle(.pill(.raised)).disabled(shown.texts.isEmpty).accessibilityIdentifier("leftoverCopy")
            }
        }
    }

    private func farewell(_ shown: Leftover) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            Text("丢掉后找不回来。").role(.live).foregroundStyle(Tone.ink)
            HStack(spacing: Space.s) {
                Button("返回") { discarding = false }.buttonStyle(.pill(.raised))
                Button(role: .destructive) {
                    if app.store.discardLeftover(shown.id) { done() } else { problem = "没有丢掉，文字还在这里。请再试一次。"; discarding = false }
                } label: { Text("丢掉").foregroundStyle(Tone.bad) }
                    .buttonStyle(.pill(.raised)).accessibilityIdentifier("leftoverDiscardConfirm")
            }
        }
    }

    /// Only into the draft. Sending it stays a second, visible decision. `card` is
    /// the line that was tapped: the core refuses when something else runs there now.
    private func move(_ shown: Leftover, to card: SessionCard) {
        guard app.store.moveLeftover(shown, to: card) else {
            let now = app.store.sessions.first { $0.id == card.id }
            problem = LeftoverWords.isSame(card, now) ? "没有放进去，文字还在这里。换一个会话，或者先复制。" : "会话刚刚变了，文字还在这里。"
            Haptic.failure.play()
            return
        }
        Haptic.tick.play()
        done()
        app.router.open(card.id)
    }
}

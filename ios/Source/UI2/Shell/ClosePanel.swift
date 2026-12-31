import SwiftUI

/// What closing a session really does, said before it happens. Pure, tested.
struct CloseNote: Equatable {
    var place: String
    /// In the order in which it matters to somebody who has to decide.
    var sentences: [String]
    /// The words above say that something stops. Exactly this is told to the Mac.
    var stopsWork: Bool

    var text: String { sentences.joined(separator: "") }

    init(_ card: SessionCard, unclear: Bool = false) {
        place = Words.whole(card)
        if card.agent == .shell {
            sentences = ["这个终端里还在运行的东西会一起停下。"]
            stopsWork = true
            return
        }
        // One that waits for the main session is at work as well.
        let workers = (card.crew?.running ?? 0) + (card.crew?.waiting ?? 0)
        var words: [String] = []
        switch card.state {
        case .needsYou: words.append("它在等你回答，还没有做完，关闭后工作就停在这里。")
        case .working: words.append("它还在工作，关闭后会马上停下。")
        case .done, .idle, .stopped, .shell: break
        }
        if workers > 0 { words.append(words.isEmpty ? "后台还有 \(workers) 个 worker 在跑，关闭后会一起停下。" : "后台的 \(workers) 个 worker 也会停下。") }
        // The Mac does not count these as work. A turn that begins now is still no part of what is said here.
        let tasks = card.background.flatMap { $0 > 0 ? Words.background($0) + "，关闭后可能会中断。" : nil }
        if unclear, words.isEmpty { words.append("不确定它是否还在工作。继续关闭，没做完的工作也会停下。") }
        stopsWork = !words.isEmpty
        sentences = words + [tasks].compactMap { $0 } + ["对话记录会留在 Mac 上，以后在“接着以前的”里就能找到。"]
    }
}

/// The one question before a session is closed. It follows the session while it
/// is open: what counts is what stands here when the finger comes down.
struct ClosePanel: View {
    let id: SessionID
    let column: Column
    /// The card that was chosen. Nil: the one with which the panel opens.
    var seen: SessionCard?
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type
    /// The conversation that the user means. Another one in this terminal is not closed.
    @State private var named: SessionCard?
    /// Only the warning that has been on screen long enough can be confirmed.
    @State private var ready: CloseNote?

    private var card: SessionCard? {
        guard var card = app.store.card(id) else { return nil }
        if card.mac == nil { card.mac = app.store.title(app.store.of(id)) }
        return card
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            if let card, card.goesOn(with: named ?? seen ?? card) {
                let unclear = app.actions.needsCloseWarning(card)
                let note = CloseNote(card, unclear: unclear)
                VStack(alignment: .leading, spacing: Space.s) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(app.actions.title(card)).role(.name).foregroundStyle(Tone.ink).lines(2).accessibilityAddTraits(.isHeader)
                        Text(note.place).role(.note).foregroundStyle(Tone.quiet).fixedSize(horizontal: false, vertical: true)
                    }
                    Text(note.text).role(.said).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("closeNote")
                }
                .task(id: note) {
                    ready = nil
                    try? await Task.sleep(for: .milliseconds(400))
                    if !Task.isCancelled { ready = note }
                }
                let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: Space.s)) : AnyLayout(HStackLayout(spacing: Space.s))
                row {
                    Button("取消", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("closeCancel")
                    Button(app.canAct(id) ? (unclear ? "仍要关闭" : "关闭") : "连上后才能关闭") {
                        guard ready == note, let current = self.card, current.goesOn(with: card),
                              CloseNote(current, unclear: app.actions.needsCloseWarning(current)) == note else { return }
                        app.actions.close(card, stopsWork: note.stopsWork, from: column)
                        done()
                    }
                    .buttonStyle(.pill(.danger)).disabled(!app.canAct(id) || ready != note).accessibilityIdentifier("closeConfirm")
                }
                .onChange(of: note) { _, note in
                    UIAccessibility.post(notification: .announcement, argument: note.text)
                }
            } else if let was = named ?? seen, card != nil {
                VStack(alignment: .leading, spacing: Space.s) {
                    Text(app.actions.title(was)).role(.name).foregroundStyle(Tone.ink).lines(2).accessibilityAddTraits(.isHeader)
                    Text("这个窗口里刚刚换成了另一个对话，没有关闭。要关的话，请重新选一次。").role(.said).foregroundStyle(Tone.dim)
                        .fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("closeNote")
                }
                Button("好", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("closeCancel")
            } else {
                Text("这个会话已经不在了。").role(.said).foregroundStyle(Tone.dim)
                Button("好", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("closeCancel")
            }
        }
        // Its lasting key can come while the question stands here.
        .onChange(of: card, initial: true) { _, card in
            guard let card, named.map(card.goesOn) ?? seen.map(card.goesOn) ?? true else { if named == nil { named = seen }; return }
            named = card
        }
    }
}

import SwiftUI

/// What the user said. Long messages fold, because the user knows them, and the
/// answer is what matters.
struct UserRow: View {
    let item: FeedItem
    let last: Bool
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    /// A step that asks once more, because the message may be there already.
    @State private var asking: (step: SendTrouble.Step, card: SessionCard)?

    var body: some View {
        let found = FileMarks.split(item.text ?? "")
        let ask = FeedWords.ask(found.text), store = app.store.of(chat.id)
        let files = store.files(of: item, in: chat.id)?.files ?? []
        VStack(alignment: .trailing, spacing: 6) {
            if !files.isEmpty { SentShelf(files: files, names: found.names, store: store) }
            else if !found.names.isEmpty { SentNames(names: found.names, store: store) }
            let shots = Shot.all([item])
            if files.isEmpty, !shots.isEmpty {
                PictureStrip(shots: shots, chat: chat, side: .trailing)
            } else if ask.pictures > 0, files.isEmpty {
                Label(ask.pictures == 1 ? "图片" : "\(ask.pictures) 张图片", systemImage: "photo").role(.note).foregroundStyle(Tone.dim)
                    .padding(.horizontal, Space.m).frame(minHeight: 30).background(Tone.raised.opacity(0.6), in: Capsule())
            }
            if !ask.text.isEmpty { bubble(ask).padding(.leading, ask.text.count > 60 ? 28 : 48) }
            if item.clipped == true { Text(FeedWords.remainder).role(.note).foregroundStyle(Tone.dim) }
            status
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
    }

    private func bubble(_ ask: FeedWords.Ask) -> some View {
        let key = "ask-" + item.id, open = memory.isOpen(key)
        return VStack(alignment: .leading, spacing: 0) {
            let words = LinkWords.text(ask.text, shown: PathWords.home)
            Text(words).role(.asked).foregroundStyle(Tone.ink).lineLimit(ask.isLong && !open ? 7 : nil)
                .fixedSize(horizontal: false, vertical: true).marksWords(words, .asked)
            if ask.isLong {
                Button { memory.toggle(key) } label: {
                    Text(open ? "收起" : item.clipped == true ? "展开" : "全部显示").role(.liveStrong).foregroundStyle(Tone.dim).frame(minHeight: Size.touch).padding(.trailing, Space.l)
                }
                .buttonStyle(.fade).padding(.bottom, -10).accessibilityIdentifier("askFold")
            }
        }
        .padding(.horizontal, 15).padding(.vertical, 9)
        // What waits for the end of the turn has not been said yet.
        .background(Tone.raised.opacity(item.waits ? 0.5 : 1), in: RoundedRectangle.soft(20))
        .contentShape(.contextMenuPreview, RoundedRectangle.soft(20))
        .contextMenu { menu(ask) }
        // A long press is hard to find with VoiceOver.
        .accessibilityActions { menu(ask, isSpoken: true) }
    }

    /// Without the marks of files, which mean nothing in another message.
    private func menu(_ ask: FeedWords.Ask, isSpoken: Bool = false) -> some View {
        let hasFiles = ask.pictures > 0 || item.pictures?.isEmpty == false || item.text?.contains("/link-files/") == true || app.store.of(chat.id).files(of: item, in: chat.id) != nil
        let canReuse = !item.recorded && !item.nonceEcho && !item.mayDuplicate
        return MessageMenu(text: hasFiles ? ask.text : item.text ?? "", chat: canReuse ? chat : nil, memory: memory,
                           clipped: item.clipped == true, isOwn: true, hasFiles: hasFiles, isSpoken: isSpoken)
    }

    @ViewBuilder private var status: some View {
        // Until that is answered nothing else about it can be decided.
        if item.recall != nil { line(DeliveryWords.arrived(item)) } else { way }
    }

    @ViewBuilder private var way: some View {
        switch item.delivery {
        case .queued, .sending:
            let isLoading = app.store.of(chat.id).files(of: item, in: chat.id)?.files.contains { app.store.of(chat.id).desk.progress[$0.id] != nil } == true
            let isOffline = app.isOffline(chat.id)
            line(DeliveryWords.moving(item, isOffline: isOffline, isLoading: isLoading)) {
                if DeliveryWords.canTakeBack(item, isOffline: isOffline, isLoading: isLoading, fromQueue: false) { takeBack }
            }
        case .delivered:
            if last || !item.isCommand {
                line(DeliveryWords.arrived(item, isOver: isOver)) {
                    if DeliveryWords.canTakeBack(item, fromQueue: app.store.of(chat.id).recallsQueued) { takeBack }
                }
            }
        case .failed, .unknown:
            let card = app.store.card(chat.id)
            if let trouble = SendTrouble(item, recovery: item.nonce.flatMap(chat.recovery), fallback: card?.fallback) { problem(trouble, card) }
        case nil:
            // The Mac has echoed it. The line stays, so that nothing moves.
            if last, item.nonce != nil { line(DeliveryWords.read(app.store.of(chat.id).landing(of: item.nonce, in: chat.id))) }
        }
    }

    @ViewBuilder private var takeBack: some View {
        action("撤回", id: "withdraw") { withdraw() }
        if item.canHurry { action("现在发", id: "sendNow") { sendNow() } }
    }

    private var isOver: Bool { chat.unavailable != nil && app.store.card(chat.id).map { $0.state != .needsYou && $0.state != .working } == true }

    /// The Mac's own words, and a second question when the message may be there already.
    @ViewBuilder private func problem(_ trouble: SendTrouble, _ card: SessionCard?) -> some View {
        if let asking, trouble.steps.contains(asking.step), card?.agent == asking.card.agent, card?.key == asking.card.key {
            line(SendTrouble.warning(app.actions.title(asking.card), isFill: item.isFill)) {
                action(item.isFill ? "不填" : "不发", id: "retryCancel") { self.asking = nil }
                action(item.isFill ? "再填一次" : "再发一次", id: "retryConfirm") { self.asking = nil; run(asking.step, asking.card, confirmed: true) }
            }
        } else if !trouble.screen.isEmpty || trouble.draft != nil {
            RefusalCard(trouble: trouble, code: item.deliveryCode, isFill: item.isFill) { run($0, card) }
        } else {
            line(trouble.reason, bad: !trouble.isQuiet) {
                ForEach(Array(trouble.steps.enumerated()), id: \.offset) { _, step in
                    action(SendTrouble.title(step, code: item.deliveryCode, isFill: item.isFill), id: step.id) { run(step, card) }
                }
            }
        }
    }

    private func run(_ step: SendTrouble.Step, _ card: SessionCard?, confirmed: Bool = false) {
        if step.isMain && item.mayDuplicate && !confirmed {
            guard let card else { return stale() }
            asking = (step, card)
            return
        }
        switch step {
        case .again, .go: resend(step)
        case .anyway:
            guard let nonce = item.nonce, let card, chat.retarget(nonce, to: card, confirmed: confirmed) else { return stale() }
            Haptic.send.play()
        case .putBack:
            memory.focus.commit()
            guard let nonce = item.nonce, chat.putBack(nonce) else { return stale() }
            memory.focus.focus()
        case .discard: if let nonce = item.nonce { Motion.move.run { _ = chat.discard(nonce) } }
        case .terminal: app.router.openTerminal()
        }
    }

    private func stale() { app.toaster.show("会话刚刚变了，请再看一眼", in: .session) }

    private func line(_ text: String, bad: Bool = false) -> some View { line(text, bad: bad) { EmptyView() } }

    private func line<Action: View>(_ text: String, bad: Bool = false, @ViewBuilder action: () -> Action) -> some View {
        // Beside each other when there is room, below each other for long reasons.
        let words = Text(text).foregroundStyle(bad ? Tone.bad : Tone.dim).accessibilityIdentifier("delivery")
        let actions = HStack(spacing: Space.xs) { action() }
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: Space.s) { words.lineLimit(1); actions }
            VStack(alignment: .trailing, spacing: 6) { words.multilineTextAlignment(.trailing); actions }
        }
        .role(.note).padding(.trailing, Space.xs).frame(minHeight: 18)
    }

    private func action(_ title: String, id: String, _ run: @escaping () -> Void) -> some View {
        // The place for the finger is a part of the key. Outside of it nothing would be touched.
        Button(action: run) { Text(title).fontWeight(.semibold).foregroundStyle(Tone.ink).padding(.horizontal, 6).frame(minWidth: Size.touch, minHeight: Size.touch) }
            .buttonStyle(.link).padding(.vertical, -13)
            .accessibilityIdentifier(id)
    }

    private func withdraw() {
        guard let nonce = item.nonce else { return }
        // The words of open Pinyin first. The message and the draft then change
        // places in one step, so that a crash cannot lose both.
        memory.focus.commit()
        if item.isHeld { return recall(nonce, now: false) }
        guard chat.withdraw(nonce, toDraft: true) else {
            // It left the phone, or the withdrawal could not be stored. The
            // bubble explains the second case itself.
            if case .failed = chat.items.last(where: { $0.nonce == nonce })?.delivery { return }
            app.toaster.show("已经发出，撤不回来了", in: .session)
            return
        }
        memory.focus.focus()
    }

    private func sendNow() {
        guard let nonce = item.nonce else { return }
        if !item.isHeld || app.store.of(chat.id).accepts { Haptic.send.play() }
        recall(nonce, now: true)
    }

    /// The Mac has to let go of it first. It is asked once more after a lost answer.
    private func recall(_ nonce: String, now: Bool) {
        guard !item.isHeld || app.store.of(chat.id).accepts else { return app.toaster.show(now ? "连上后才能改" : "连上后才能撤回", in: .session) }
        let isQueued = item.delivery == .delivered
        chat.recall(nonce, now: now) { [app, memory] end in
            switch end {
            case .back: if !now { memory.focus.focus() }
            // One that the Mac keeps goes out at this moment. That is what was wanted.
            case .gone: if !now || isQueued { app.toaster.show(now ? "已经读到了，改不了了" : "已经发出，撤不回来了", in: .session) }
            case .refused: app.toaster.show(now ? "这次没改成，可以再点一次" : "这次没撤回来，可以再点一次", in: .session)
            case .offline: app.toaster.show(now ? "刚才断线了，还没改，可以再点一次" : "刚才断线了，还没撤回，可以再点一次", in: .session)
            // The line below the message says it.
            case .unsure: break
            case .unsaved: app.toaster.show(now ? "手机没能保存，还没改" : "手机没能保存，还没撤回", in: .session)
            }
        }
    }

    private func resend(_ step: SendTrouble.Step) {
        guard let nonce = item.nonce else { return stale() }
        // The text from the Mac goes into the draft. The words of open Pinyin first.
        if step == .go(.aside) { memory.focus.commit() }
        if case .go(let way) = step { guard chat.retry(nonce, by: way) else { return stale() } }
        else { guard chat.retry(nonce) else { return stale() } }
        Haptic.send.play()
    }
}

/// A refused message: the reason, what the Mac shows, and the way on.
private struct RefusalCard: View {
    let trouble: SendTrouble
    let code: String?
    var isFill = false
    let run: (SendTrouble.Step) -> Void
    @State private var isWhole = false

    var body: some View {
        let main = trouble.steps.filter(\.isMain), rest = trouble.steps.filter { !$0.isMain }
        VStack(alignment: .leading, spacing: Space.m) {
            Text(trouble.reason).role(.live).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("delivery")
            if let draft = trouble.draft {
                let isLong = FeedWords.ask(draft).isLong
                VStack(alignment: .leading, spacing: 0) {
                    Text(draft).role(.asked).foregroundStyle(Tone.dim).lineLimit(isLong && !isWhole ? 4 : nil).fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled).accessibilityIdentifier("macDraft")
                    if isLong {
                        Button { isWhole.toggle() } label: { Text(isWhole ? "收起" : "全部显示").role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch, alignment: .leading) }
                            .buttonStyle(.link).padding(.bottom, -Space.m)
                    }
                }
                .padding(Space.m).frame(maxWidth: .infinity, alignment: .leading)
                .background(Tone.ground, in: RoundedRectangle.soft(Radius.code))
            } else { ScreenLines(lines: trouble.screen) }
            VStack(spacing: Space.s) {
                ForEach(Array(main.enumerated()), id: \.offset) { place, step in
                    Button(SendTrouble.title(step, code: code, isFill: isFill)) { run(step) }.buttonStyle(.pill(place == 0 ? .ink : .raised)).accessibilityIdentifier(step.id)
                }
                HStack(spacing: Space.s) {
                    ForEach(Array(rest.enumerated()), id: \.offset) { _, step in
                        Button { run(step) } label: {
                            Text(SendTrouble.title(step, code: code, isFill: isFill)).role(.live).fontWeight(.medium).foregroundStyle(Tone.dim).frame(maxWidth: .infinity, minHeight: Size.touch)
                        }
                        .buttonStyle(.link).accessibilityIdentifier(step.id)
                    }
                }
                .padding(.bottom, -Space.s)
            }
        }
        .padding(Space.l)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.card))
        .padding(.horizontal, -Space.s).padding(.top, Space.xs)
    }
}

/// The last lines on the Mac. A window onto its screen, so it stays dark.
struct ScreenLines: View {
    let lines: [String]
    var body: some View {
        if !lines.isEmpty {
            SideScroll(ground: Tone.screen) {
                Text(lines.joined(separator: "\n")).role(.diff).foregroundStyle(Tone.screenInk).fixedSize()
                    .padding(.horizontal, Space.m).padding(.vertical, 10)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Tone.screen, in: RoundedRectangle.soft(Radius.code))
            .clipShape(RoundedRectangle.soft(Radius.code))
            .accessibilityElement(children: .ignore).accessibilityLabel("Mac 上显示：" + lines.joined(separator: "\n"))
            .accessibilityIdentifier("screenLines")
        }
    }
}

struct AssistantRow: View {
    let item: FeedItem
    let page: MarkdownPages.Page
    let chat: Conversation
    let memory: FeedMemory
    @Environment(AppModel.self) private var app
    private var words: String { page.hasDrafts ? Markdown.unwrapped(item.text ?? "") : item.text ?? "" }
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            MarkdownView(text: item.text ?? "", prepared: page) { memory.reading = $0 }
            if item.clipped == true { Text(FeedWords.remainder).role(.note).foregroundStyle(Tone.dim).padding(.top, Space.xs) }
            // An older Mac cannot give them. There they stay links.
            let paths = app.store.of(chat.id).abilities.contains("feed.picture") ? page.pictures : []
            if !paths.isEmpty { PictureStrip(shots: paths.map { Shot(item: item.id, path: $0, label: page.pictureLabels[$0]) }, chat: chat) }
        }
            .frame(maxWidth: .infinity, alignment: .leading)
            .watchesLinks(page, row: item.id, in: chat.id, app.router.pages)
            .contentShape(Rectangle())
            .contextMenu { MessageMenu(text: words, chat: chat, memory: memory, clipped: item.clipped == true) }
            // A long press is hard to find with VoiceOver.
            .accessibilityActions { MessageMenu(text: words, chat: chat, memory: memory, clipped: item.clipped == true) }
    }
}

struct MessageMenu: View {
    let text: String
    /// nil: the message cannot be quoted.
    let chat: Conversation?
    let memory: FeedMemory
    var clipped = false
    var isOwn = false
    /// Pictures and files stay with the message that brought them.
    var hasFiles = false
    /// VoiceOver takes the last line of an entry for its name.
    var isSpoken = false

    var body: some View {
        let copy = FeedWords.copy(text, clipped: clipped)
        Button("复制", systemImage: "doc.on.doc") {
            UIPasteboard.general.string = copy
            Haptic.tick.play()
        }
        if let chat {
            if isOwn {
                Button {
                    memory.focus.commit()
                    chat.draft = chat.draft.isEmpty ? text : chat.draft + "\n" + text
                    Task { try? await Task.sleep(for: .milliseconds(350)); memory.focus.focus() }
                } label: {
                    let words = FeedWords.again(hasDraft: memory.hasDraft, hasFiles: hasFiles)
                    if isSpoken { Text(words.joined(separator: "，")) } else {
                        Text(words[0])
                        Text(words[1])
                        Image(systemName: "square.and.pencil")
                    }
                }
                // Among the actions of VoiceOver a menu would turn the whole message into a button. It has the long press.
                if !clipped, !isSpoken { OtherSession(text: text, from: chat.id, hasFiles: hasFiles) }
            } else { Button("引用", systemImage: "text.quote") { memory.quote(text, into: chat) } }
        }
        Button("选择文字", systemImage: "text.cursor") { memory.reading = Reading(title: "选择文字", kind: .words(copy)) }
        ShareLink(item: copy) { Label("分享", systemImage: "square.and.arrow.up") }
    }
}

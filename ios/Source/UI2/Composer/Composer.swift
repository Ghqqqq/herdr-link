import SwiftUI

/// What the bottom bar of a session offers right now. Pure, tested.
struct ComposerRules: Equatable {
    enum Send: Equatable {
        /// A new message. Works without a connection, it is queued then.
        case message
        /// The answer to the request on the screen. Needs a connection.
        case answer
    }
    enum Key: Hashable { case slash, stop, send }

    var placeholder: String
    /// The same in fewer words, for very large text beside the keys.
    var brief: String?
    var answerLabel = "发送回答"
    var answerNote: String?
    var fileNote: String?
    var send: Send?
    /// An explicit action can send a message instead of answering this question.
    var messageInstead: Prompt.ID?
    private var session: SessionID?
    private var recipient: DraftRecipient?
    private var fingerprint: String?
    private var selection: [String] = []
    var showsShortcuts = false
    var showsStop = false
    var canStop = false
    /// Why the text cannot be sent as it is.
    var issue: String?
    /// How much more fits, once that is not much.
    var rest: String?
    /// A message can call a command. An answer cannot.
    var takesCommands = false

    /// `gone`: the session was closed on the Mac. `target`: who would get the
    /// draft now. Only the assistant it was begun for may.
    init(card: SessionCard?, turn: Turn, draft: String, online: Bool, marked: Bool, gone: Bool = false, target: DraftTarget = .same,
         accepts: Bool = true, decision: String? = nil, files: [Attachment] = [], reading: Bool = false, preparing: Bool = false, stopping: Bool = false, refused: Bool = false) {
        let blank = draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        issue = blank ? nil : InputRule.issue(draft, submit: true)
        let bytes = draft.utf8.count, room = InputRule.capacity - bytes
        if !blank, room < InputRule.capacity / 10 {
            // The Mac counts bytes, a person counts characters: of the kind that this text is made of.
            // The beginning of a very long one is enough for that.
            let part = draft.prefix(InputRule.capacity), count = Double(abs(room)) * Double(part.count) / Double(part.utf8.count)
            if room < 0 { issue = "超出约 \(Int(count.rounded(.up))) 字，请分段发送" }
            else { rest = count < 1 ? "已经写满" : "还能写约 \(Int(count)) 字" }
        }
        if gone {
            placeholder = "会话已经在 Mac 上关闭"
            send = nil
            return
        }
        if card?.agent == .shell {
            // Text in a shell is a command. It never comes from here.
            placeholder = "助手已经退出，这里只剩终端"
            send = nil
            return
        }
        let ready = target == .same && !marked && !preparing
        let optional = card?.hasOptionalQuestion == true
        let working = optional ? card?.turn == .working : turn == .working && card?.turn != .idle
        showsShortcuts = draft.isEmpty && !marked && (!working || online)
        showsStop = working && online && (card?.state != .needsYou || optional)
        canStop = showsStop && !stopping
        let fileIssue = FileRules.issue(files, text: draft, limit: card?.messageLimit)
        let message = ready && (!blank || !files.isEmpty || reading) && issue == nil && fileIssue == nil
        if card?.state == .needsYou, !optional || card?.prompt?.freeText == true {
            if let prompt = card?.prompt, prompt.freeText {
                placeholder = decision ?? (!online ? "连上后才能回答" : prompt.kind == .choice ? "或者直接写回答" : prompt.writeAction ?? "直接回答")
                if decision == nil {
                    brief = !online ? "待连接" : prompt.kind == .approval ? "拒绝" : prompt.kind == .plan ? "怎么改" : "回答"
                }
                if prompt.kind == .approval, let action = prompt.writeAction {
                    answerLabel = action
                    if decision == nil, !blank { answerNote = "发送会拒绝这次请求，并附上理由" }
                } else if let action = prompt.batchAction { answerLabel = action.rawValue }
                if optional, message, online, accepts, !reading, !refused {
                    messageInstead = prompt.id
                    session = card?.id
                    recipient = DraftRecipient(agent: card?.agent, key: card?.key)
                    fingerprint = prompt.fp
                    selection = files.map(\.id)
                }
                // The dialogs of the agents take a single line.
                if issue == nil, draft.trimmingCharacters(in: .newlines).contains("\n") { issue = "这里只能写一行，请去掉换行" }
                send = ready && !blank && issue == nil && online && accepts ? .answer : nil
                if optional, let fileIssue { issue = fileIssue }
                if send == .answer {
                    fileNote = messageInstead == nil ? "只发送回答，文件会留着" : "只发送回答，文件会留着。长按发送，选「当普通消息发送」可带上文件"
                } else if messageInstead == nil { fileNote = "先处理上面的请求，文件会留着" }
            } else {
                // The draft stays until the request is settled.
                placeholder = decision ?? "先处理上面的请求"
                if decision == nil { brief = "待处理" }
                fileNote = "先处理上面的请求，文件会留着"
                send = nil
            }
            return
        }
        placeholder = !online ? "先写好，连上后送出" : working ? "补充一句" : "回一句"
        brief = !online ? "先写好" : working ? "补一句" : nil
        issue = issue ?? fileIssue
        // Files need no words. With them a “/” is one.
        send = message ? .message : nil
        if optional, message { fileNote = "发送会带上文件" }
        if message, let limit = card?.inlineLimitAfterTurn, FileRules.inlineIssue(files, text: draft, limit: limit) != nil {
            fileNote = "打断或等本轮结束再发时，请分两次发"
        }
        takesCommands = target == .same && files.isEmpty && !reading
    }

    /// A second tap on Send must never stop the turn that the first tap started.
    func keys(hasCommands: Bool) -> [Key] {
        var keys: [Key] = []
        if showsShortcuts && takesCommands && hasCommands { keys.append(.slash) }
        if showsStop { keys.append(.stop) }
        keys.append(.send)
        return keys
    }

    /// How many shortcuts have room beside the placeholder. With very large text it needs their place, and each of
    /// them has another way: a typed “/”, and the menu of the session.
    static func shortcuts(in room: CGFloat, beside words: CGFloat) -> Int { max(0, Int((room - words) / Size.touch)) }

    /// Typing under an optional button-only question starts a message, not an answer.
    static func draftRequest(_ prompt: Prompt?) -> Prompt.ID? {
        guard let prompt, prompt.optional != true || prompt.freeText else { return nil }
        return prompt.id
    }

    /// A menu can stay up while the question or the draft changes.
    @MainActor func sendAsMessage(_ draft: String, in chat: Conversation, on mac: AppStore) -> Bool {
        guard let messageInstead, session == chat.id, draft == chat.draft, mac.accepts, !chat.hasRefusedFile,
              let card = mac.card(chat.id), card.agent == recipient?.agent, card.key == recipient?.key,
              card.prompt?.fp == fingerprint, mac.desk.reading[chat.id] == nil, mac.files(in: chat.id).map(\.id) == selection,
              card.hasOptionalQuestion, card.prompt?.id == messageInstead, card.prompt?.freeText == true,
              CommandSearch.called(draft, in: mac.commands(in: chat.id) ?? [])?.careful != true else { return false }
        return chat.send(.submit)
    }
}

/// A draft belongs to the assistant it was begun for. When somebody else is at
/// the other end now, this says so and offers what can be done. Pure, tested.
struct DraftOwner: Equatable {
    enum Way: Equatable { case adopt, copy, drop }

    var sentence: String
    /// After “放着”.
    var brief: String
    var way: Way
    var action: String

    /// `leftBy`: who was there before the shell, when that is known. nil: nothing to say.
    /// `files`: they belong to the draft as well.
    init?(_ target: DraftTarget, card: SessionCard?, leftBy: AgentKind?, draft: String, files: Int = 0) {
        let isBlank = draft.allSatisfy(\.isWhitespace)
        guard let card, !isBlank || files > 0 else { return nil }
        let what = isBlank ? "这些文件" : "这段话", made = isBlank ? "选" : "写"
        var writer = leftBy
        if case .otherAgent(let agent) = target { writer = agent }
        let known = writer.flatMap { $0 == .shell ? nil : Words.agent($0) }
        brief = known.map { "草稿是写给 \($0) 的" } ?? "草稿是写给之前的助手的"
        if target == .shell || card.agent == .shell {
            sentence = (known.map { "\(what)是\(made)给 \($0) 的。" } ?? "") + "助手已经退出，这里只剩终端，不能从这里发。"
            way = isBlank ? .drop : .copy
            action = isBlank ? "移除" : "复制"
            return
        }
        let now = Words.agent(card.agent)
        switch target {
        case .same, .shell: return nil
        case .newConversation:
            sentence = "\(what)是在上一个对话里\(made)的。\(now) 已经开始新的对话。"
            brief = "草稿是上一个对话里的"
            way = .adopt
            action = "发到新的对话"
        case .otherAgent:
            sentence = "\(what)是\(made)给 \(known ?? "之前的助手") 的，现在这里是 \(now)。"
            way = .adopt
            action = "发给现在的助手"
        }
    }
}

/// The bar at the bottom of a session: editor, stop, send. A long draft can
/// have the whole column. It is the same editor then, only higher, so neither
/// the caret nor Pinyin is lost.
struct Composer: View {
    let chat: Conversation
    let card: SessionCard?
    let focus: EditorFocus
    /// Height of the conversation above it.
    let room: CGFloat
    let sent: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.dynamicTypeSize) private var type
    private var isTall: Bool { focus.isTall }
    /// “放着”: the user has read for whom the draft is.
    @State private var isLeft = false
    @State private var noteHeight: CGFloat = 0
    @State private var shelfHeight: CGFloat = 0
    @State private var width: CGFloat = 0
    /// A command that throws something away. The second tap sends it.
    @State private var asking: Command?
    @ScaledMetric(relativeTo: .subheadline) private var listHeight: CGFloat = 330

    private var rules: ComposerRules {
        let turn = FeedWords.turn(chat.turn, card, hasRecord: chat.unavailable == nil)
        return ComposerRules(card: card, turn: turn, draft: chat.draft, online: app.canAct, marked: focus.isMarked, gone: chat.isGone, target: chat.draftTarget,
                             accepts: app.decisions.accepts(chat.id), decision: app.decisions.phase(chat.id).heading, files: app.store.files(in: chat.id),
                             reading: app.store.of(chat.id).desk.reading[chat.id]?.isEmpty == false,
                             preparing: chat.isPreparing, stopping: app.actions.stopping.contains(chat.id),
                             refused: card?.hasOptionalQuestion == true && chat.hasRefusedFile)
    }

    var body: some View {
        @Bindable var chat = chat
        let rules = rules
        // What stands above at this moment. By the time a letter comes it may be another one.
        let shown = shownRequest
        let commands = commands(rules)
        let found = focus.isActive ? CommandSearch.word(chat.draft, for: card?.agent).map { CommandSearch.find($0, in: commands) } ?? [] : []
        let asking = rules.takesCommands ? asking : nil
        let lists = asking != nil || !found.isEmpty
        let takesFiles = !chat.isGone && app.store.takesFiles(card)
        // Keys to the left of the words.
        let left = CGFloat((takesFiles ? 1 : 0) + (focus.isActive ? 1 : 0)) * Size.touch
        let (hint, free) = hint(rules, left: left)
        let keys = rules.keys(hasCommands: !commands.isEmpty && free > 0)
        let showsEngine = rules.showsShortcuts && app.tuning.isOffered(card) && free > (keys.contains(.slash) ? 1 : 0)
        // Even at the largest text size the model symbol needs one place beside the placeholder.
        let right = CGFloat(keys.count + (showsEngine ? 1 : 0)) * Size.touch
        VStack(alignment: .leading, spacing: 6) {
            if !chat.isGone, let owner = DraftOwner(chat.draftTarget, card: card, leftBy: leftBy, draft: chat.draft, files: app.store.files(in: chat.id).count) {
                note(owner).onGeometryChange(for: CGFloat.self) { $0.size.height } action: { noteHeight = $0 + 6 }.onDisappear { noteHeight = 0 }
            }
            // A large editor has its place for the number below.
            if rules.send == nil, rules.messageInstead != nil {
                ordinaryMessage(rules, draft: chat.draft)
                    .buttonStyle(.pill(.raised)).padding(.horizontal, Space.l)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { noteHeight = $0 + 6 }.onDisappear { noteHeight = 0 }
            } else if let words = rules.issue ?? rules.answerNote ?? (isTall ? nil : rules.rest) {
                Text(words).role(.note).monospacedDigit().foregroundStyle(rules.issue == nil ? Tone.dim : Tone.bad).padding(.leading, Space.l).accessibilityIdentifier("draftIssue")
            }
            ZStack(alignment: .bottom) {
                MessageEditor(text: writing($chat.draft, under: shown), focus: focus, placeholder: hint,
                              // Five lines of very large text push the keys behind the keyboard.
                              maxLines: type.isAccessibilitySize ? 3 : 5, height: isTall ? tallHeight : nil,
                              onReturn: { returned(rules) }, composing: { composing($0, under: shown) },
                              onPicture: takesFiles ? { app.store.of(chat.id).desk.take(Clipboard.pictures(), for: chat.id) } : nil)
                    .padding(.leading, isTall || left == 0 ? Space.l - 3 : left + Space.xs)
                    .padding(.trailing, isTall ? Space.l - 3 : right + Space.xs)
                    .padding(.bottom, isTall ? Size.touch : 0)
                HStack(alignment: .bottom, spacing: 0) {
                    if takesFiles { FilesKey(id: chat.id, focus: focus) }
                    if focus.isActive {
                        BarKey(symbol: "keyboard.chevron.compact.down", label: "收起键盘", id: "dismissKeyboard") { focus.dismiss() }
                    }
                    // The placeholder comes first, the model takes what is left.
                    if showsEngine { Text(hint).role(.said).lineLimit(1).padding(.leading, focus.isActive ? 0 : Space.l).layoutPriority(1).hidden() }
                    Spacer(minLength: 0)
                    if isTall { Text(rules.rest ?? "\(chat.draft.count) 字").role(.note).monospacedDigit().foregroundStyle(Tone.quiet).frame(minHeight: Size.bar).padding(.trailing, Space.s) }
                    if showsEngine, let card { EngineKey(card: card) { focus.dismiss(); app.tuning.show(card.id) } }
                    HStack(spacing: 0) {
                        ForEach(keys, id: \.self) { key in
                            switch key {
                            case .slash:
                                BarKey(symbol: "line.diagonal", label: "命令", id: "slash", size: 18) { chat.draft = "/"; focus.focus() }
                            case .stop:
                                BarKey(symbol: "stop.fill", label: "停止", id: "stop", fill: Tone.raised) { if let card { app.actions.stop(card, from: .session) } }
                                    .disabled(!rules.canStop).opacity(rules.canStop ? 1 : 0.45)
                            case .send: sendKey(rules)
                            }
                        }
                    }
                    .transaction { $0.animation = nil }
                }
            }
            .overlay(alignment: .topTrailing) {
                if isTall || focus.overflows {
                    BarKey(symbol: isTall ? "arrow.down.right.and.arrow.up.left" : "arrow.up.left.and.arrow.down.right",
                           label: isTall ? "缩小输入框" : "放大输入框", id: "expandEditor", ink: Tone.dim, size: 13) {
                        Motion.expand.run { focus.isTall.toggle() }
                    }
                    .transition(.opacity)
                }
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
            .modifier(FileShelf(id: chat.id, message: rules.fileNote, height: $shelfHeight))
            .padding(.horizontal, 3)
            // The glass answers the finger at once, the keyboard takes its time. But a
            // menu that opens from such glass takes no finger once it is higher than one line.
            .floating(in: RoundedRectangle.soft(25), interactive: !takesFiles)
        }
        .overlay(alignment: .top) {
            // Stands on the upper edge and grows upwards.
            Color.clear.frame(height: 0).overlay(alignment: .bottom) {
                if lists {
                    CommandPanel(items: found, asking: asking, room: min(listHeight, max(120, room - Space.s)), choose: choose, answer: answer)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.bottom, Space.s)
                        .transition(.opacity)
                        .accessibilityAction(.escape) { answer(false) }
                }
            }
        }
        .motion(.strip, value: lists)
        .onChange(of: lists, initial: true) {
            focus.listsCommands = lists
            if lists, asking == nil { UIAccessibility.post(notification: .announcement, argument: "输入框上方有 \(found.count) 个命令") }
        }
        .onChange(of: chat.draft) { if let asking = self.asking, CommandSearch.called(chat.draft, in: [asking]) == nil { self.asking = nil } }
        .padding(.horizontal, Margin.bar)
        .motion(.strip, value: focus.isActive)
        .readingWidth()
        .background { EdgeFade(edge: .bottom).padding(.top, -20).ignoresSafeArea() }
        .onAppear(perform: takeFocus)
        .onChange(of: app.router.wantsKeyboard) { takeFocus() }
        .onChange(of: chat.draft.isEmpty, initial: true) { _, isEmpty in
            if isEmpty { app.decisions.began(false, in: chat.id, under: nil) } else { app.decisions.appeared(in: chat.id, under: nil) }
        }
        // An empty page has nothing to be large for.
        .onChange(of: chat.draft.isEmpty) { _, empty in if empty, isTall { Motion.expand.run { focus.isTall = false } } }
        .onChange(of: chat.draftTarget) { isLeft = false }
        .confirmationDialog("还要发送吗？", isPresented: Binding(get: { chat.sendCheck != nil }, set: { if !$0 { chat.sendCheck = nil } }),
                            titleVisibility: .visible, presenting: chat.sendCheck) { check in
            Button(check.action == .interrupt ? "打断并发送" : check.action == .later ? "等这轮结束再发" : check.action == .fill ? "仍然填入" : "再发一次") { confirm(check) }
            Button("不发", role: .cancel) {}
        } message: { check in
            Text(SendTrouble.warning(app.actions.title(check.card)))
        }
    }

    /// What the card above shows, also while the Mac cannot be asked.
    private var shownRequest: Prompt.ID? {
        guard let card, card.state == .needsYou else { return nil }
        return ComposerRules.draftRequest(app.decisions.shown(card).prompt)
    }

    /// Pinyin reaches the draft only when it is chosen. What counts is where it was begun.
    private func composing(_ isComposing: Bool, under shown: Prompt.ID?) {
        chat.isComposing = isComposing
        guard chat.draft.isEmpty else { return }
        app.decisions.began(isComposing, in: chat.id, under: shown)
    }

    /// Notes with the first character which request stood above it.
    private func writing(_ draft: Binding<String>, under shown: Prompt.ID?) -> Binding<String> {
        Binding { draft.wrappedValue } set: { text in
            let isFirst = draft.wrappedValue.isEmpty && !text.isEmpty
            draft.wrappedValue = text
            if isFirst { app.decisions.typed(in: chat.id, under: shown) }
        }
    }

    // MARK: For whom the draft is

    private var leftBy: AgentKind? {
        chat.draftTarget == .shell ? app.store.leftovers.first { $0.id == chat.id }?.agent : nil
    }

    @ViewBuilder private func note(_ owner: DraftOwner) -> some View {
        Group {
            if isLeft {
                Button { Motion.strip.run { isLeft = false } } label: {
                    HStack(spacing: Space.s) {
                        Text(owner.brief).role(.note).foregroundStyle(Tone.dim).lines(1)
                        Spacer(minLength: 0)
                        Image(systemName: "chevron.up").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet).accessibilityHidden(true)
                    }
                    .padding(.horizontal, Space.l).frame(minHeight: Size.touch)
                }
                .buttonStyle(.fade).accessibilityIdentifier("draftLeft")
            } else {
                VStack(alignment: .leading, spacing: Space.s) {
                    Text(owner.sentence).role(.live).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("draftOwner")
                    HStack(spacing: Space.s) {
                        Button("放着") { Motion.strip.run { isLeft = true } }.buttonStyle(.pill(.raised)).accessibilityIdentifier("draftLeave")
                        Button(owner.action) { act(owner) }.buttonStyle(.pill(.raised)).accessibilityIdentifier("draftAdopt")
                    }
                }
                .padding(Space.l)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.option))
    }

    private func act(_ owner: DraftOwner) {
        switch owner.way {
        case .drop: for file in app.store.files(in: chat.id) { app.store.of(chat.id).desk.remove(file.id, from: chat.id) }
        case .copy:
            UIPasteboard.general.string = chat.draft
            Haptic.tick.play()
            app.toaster.show("已复制", symbol: "checkmark", in: .session)
        case .adopt:
            focus.commit()
            // Exactly the conversation that the sentence was about.
            let now = app.store.sessions.first { $0.id == chat.id }
            guard let card, let now, now.agent == card.agent, now.key == card.key, chat.adoptDraft() else {
                app.toaster.show("会话刚刚变了，请再看一眼", in: .session)
                return
            }
            // A request or a missing connection can stand in the way. The draft
            // is an ordinary one then and waits for the key.
            let rules = rules
            if rules.send == .message { submit(rules) }
        }
    }

    // MARK: Commands

    private func commands(_ rules: ComposerRules) -> [Command] { rules.takesCommands ? app.store.commands(in: chat.id) ?? [] : [] }

    /// One that takes more words waits for them in the editor.
    private func choose(_ command: Command) {
        // A request can have come up in this moment. The text would answer it.
        guard rules.takesCommands else { return }
        focus.commit()
        if !command.edits, opensPast(command.name) { return }
        chat.draft = command.invocation
        if command.edits { Haptic.tick.play(); focus.focus() } else { submit(rules) }
    }

    /// The placeholder, and how many shortcuts have room between it and the keys that always stand there.
    private func hint(_ rules: ComposerRules, left: CGFloat) -> (String, Int) {
        guard rules.showsShortcuts, width > 0 else { return (rules.placeholder, 2) }
        let font = UIFont.preferredFont(forTextStyle: .body, compatibleWith: UITraitCollection(preferredContentSizeCategory: UIContentSizeCategory(type)))
        func wide(_ text: String) -> CGFloat { (text as NSString).size(withAttributes: [.font: font]).width }
        let lead = left == 0 ? Space.l - 3 : left + Space.xs
        let room = width - lead - CGFloat(rules.keys(hasCommands: false).count) * Size.touch - Space.xs
        let hint = wide(rules.placeholder) > room ? rules.brief ?? rules.placeholder : rules.placeholder
        return (hint, ComposerRules.shortcuts(in: room, beside: wide(hint)))
    }

    private func answer(_ isMeant: Bool) {
        if !isMeant { asking = nil; chat.draft = "" } else if rules.takesCommands { submit(rules) }
    }

    /// From below the header down to the keys.
    private var tallHeight: CGFloat {
        max(120, pane.size.height - pane.insets.top - Size.touch - 28 - max(max(pane.keyboard, pane.drawer) + 8, pane.insets.bottom) - Size.touch - noteHeight - shelfHeight)
    }

    private func ordinaryMessage(_ rules: ComposerRules, draft: String) -> some View {
        Button("当普通消息发送", systemImage: "paperplane") {
            guard app.decisions.accepts(chat.id), rules.sendAsMessage(draft, in: chat, on: app.store.of(chat.id)) else { return }
            Haptic.send.play()
            sent()
        }
        .accessibilityIdentifier("messageInstead")
    }

    /// Still, because the session goes on working while its menu is open.
    private func sendKey(_ rules: ComposerRules) -> some View {
        let interrupts = canInterrupt(rules), waits = canWait(rules), fills = rules.send == .message && app.canAct, draft = chat.draft
        return Still(state: ["\(rules)", interrupts, waits, fills, draft, card?.key, card?.stateAt, card?.prompt?.id]) {
            BarKey(symbol: "arrow.up", label: rules.send == .answer ? rules.answerLabel : "发送", id: "send",
                   fill: rules.send == nil ? nil : Tone.ink, ink: rules.send == nil ? Tone.quiet : Tone.ground) { submit(rules) }
                .disabled(rules.send == nil)
                // Holding a key is hard to find without seeing it.
                .accessibilityActions {
                    if rules.messageInstead != nil, rules.send == .answer { ordinaryMessage(rules, draft: draft) }
                    if waits { Button("等这轮结束再发", action: sendLater) }
                    if interrupts { Button("打断并发送", action: interrupt) }
                }
                .contextMenu {
                    if rules.messageInstead != nil, rules.send == .answer { ordinaryMessage(rules, draft: draft) }
                    if waits { Button("等这轮结束再发", systemImage: "clock", action: sendLater) }
                    if interrupts { Button("打断并发送", systemImage: "stop.circle", action: interrupt) }
                    if fills {
                        Button("只填入，不提交", systemImage: "text.cursor") {
                            guard chat.send(.fill) else { return }
                            Haptic.send.play()
                            sent()
                        }
                            .disabled(draft.contains("\n"))
                    }
                }
        }
        .equatable()
    }

    // MARK: Stop first

    private func canInterrupt(_ rules: ComposerRules) -> Bool { rules.send == .message && app.actions.canInterrupt(card, with: chat) }

    private func interrupt() {
        guard let card, canInterrupt(rules) else { return }
        guard app.decisions.isMessage(in: chat.id) else { app.toaster.show(Decisions.gone, in: .session); return }
        if app.actions.interrupt(card, with: chat) { sent() }
    }

    // MARK: After this turn

    private func canWait(_ rules: ComposerRules) -> Bool { rules.send == .message && app.actions.canSendLater(card, with: chat) }

    private func sendLater() {
        guard canWait(rules) else { return }
        guard app.decisions.isMessage(in: chat.id) else { app.toaster.show(Decisions.gone, in: .session); return }
        guard chat.sendLater() else { return }
        Haptic.send.play()
        sent()
    }

    /// Return on a real keyboard. A tap on the return key of the screen only
    /// begins a new line.
    private func returned(_ rules: ComposerRules) {
        if rules.send != nil { submit(rules) }
    }

    private func confirm(_ check: Conversation.SendCheck) {
        let accepted = chat.confirm(check) {
            let rules = rules
            switch check.action {
            case .interrupt: interrupt()
            case .later: sendLater()
            case .fill:
                if rules.send == .message, app.canAct, chat.send(.fill) { Haptic.send.play(); sent() }
            case .message:
                if rules.send == .message { submit(rules) }
                else if rules.sendAsMessage(check.text, in: chat, on: app.store.of(chat.id)) { Haptic.send.play(); sent() }
            case .answer: if rules.send == .answer { submit(rules) }
            }
        }
        if !accepted { app.toaster.show("内容或会话变了，请再看一眼", in: .session) }
    }

    /// “/resume” alone: the phone has that list itself, with everything in it and a search.
    private func opensPast(_ text: String) -> Bool {
        guard app.history.opens(for: text, from: card, in: pane.column) else { return false }
        focus.dismiss()
        asking = nil
        chat.draft = ""
        return true
    }

    private func submit(_ rules: ComposerRules) {
        switch rules.send {
        case .message:
            if opensPast(chat.draft) { return }
            guard app.decisions.isMessage(in: chat.id) else { app.toaster.show(Decisions.gone, in: .session); return }
            if let command = CommandSearch.called(chat.draft, in: commands(rules)) {
                if command.careful, asking != command { asking = command; return }
                chat.draft = chat.draft.trimmingCharacters(in: .whitespacesAndNewlines)
                // The card needs the room.
                if command.asks, chat.draft == command.name { focus.dismiss() }
            }
            // The core looks once more for whom it is.
            guard chat.send(.submit) else { return }
            asking = nil
            Haptic.send.play()
            sent()
        case .answer:
            guard let card, let prompt = card.prompt, chat.accepts(.answer) else { return }
            // The store takes the text out of the draft once it accepts the answer.
            let text = chat.draft.trimmingCharacters(in: .newlines)
            if chat.draft != text { chat.draft = text }
            if app.decisions.answer(prompt, on: card, with: .text(text), at: .session) { sent() } else { answerOnceItStands(prompt, on: card, with: text) }
        case nil: break
        }
    }

    /// The keyboard may still be moving the card, and the gate takes no answer then. The words
    /// were written for this request, so the tap counts as soon as it stands, unless anything
    /// has changed or the card itself says why not.
    private func answerOnceItStands(_ prompt: Prompt, on card: SessionCard, with text: String) {
        let ticks = app.decisions.ticked(prompt, in: card.id)
        func unchanged() -> Bool {
            app.decisions.phase(chat.id) == .open(nil) && chat.draft == text && !focus.isMarked
                && app.decisions.ticked(prompt, in: card.id) == ticks
        }
        Task {
            for _ in 0..<5 {
                guard unchanged() else { return }
                try? await Task.sleep(for: .milliseconds(200))
                guard unchanged() else { return }
                if app.decisions.answer(prompt, on: card, with: .text(text), at: .session) { return sent() }
            }
        }
    }

    private func takeFocus() {
        guard app.router.wantsKeyboard == chat.id else { return }
        app.router.wantsKeyboard = nil
        // After the column has started to move, so that both animations are smooth.
        Task { try? await Task.sleep(for: .milliseconds(320)); focus.focus() }
    }
}

/// Round key in a bottom bar: 34 points to see, 44 to touch, 50 high.
struct BarKey: View {
    let symbol: String
    let label: String
    let id: String
    var fill: Color?
    var ink: Color = Tone.ink
    var size: CGFloat = 16
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: size, weight: .semibold)).foregroundStyle(ink)
                .frame(width: Size.key, height: Size.key)
                .background(fill ?? .clear, in: Circle())
                .frame(width: Size.touch, height: Size.bar)
                .contentShape(Rectangle())
        }
        .buttonStyle(.fade).accessibilityLabel(label).accessibilityIdentifier(id).largeSymbol(symbol, label)
    }
}

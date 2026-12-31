import SwiftUI

/// One session. Equatable, so a new inbox message only touches the rows that
/// changed, and only their text. Its identity is the session id, always.
struct InboxRow: View, Equatable {
    @Environment(\.inboxStamp) private var stamp
    let card: SessionCard
    let title: String
    let unread: Bool
    var draft: String?
    /// Chosen for the next message.
    var files = 0
    var stuck: Stuck?
    let frozen: Date?
    let selected: Bool
    let stopping: Bool
    var closing = false
    var day = InboxDigest.Group.Day.recent
    let last: Bool
    let open: () -> Void

    nonisolated static func == (a: Self, b: Self) -> Bool {
        a.card == b.card && a.title == b.title && a.unread == b.unread && a.draft == b.draft && a.files == b.files && a.stuck == b.stuck && a.frozen == b.frozen
            && a.selected == b.selected && a.stopping == b.stopping && a.closing == b.closing && a.day == b.day && a.last == b.last
    }

    /// Half the height of a digit, so that sign and time stand on one line at every text size.
    @ScaledMetric(relativeTo: .subheadline) private var rise = 4.5

    private var isLive: Bool { card.state == .working }

    var body: some View {
        let text = RowText(card, title: title, unread: unread, draft: draft, files: files, stuck: stuck, day: day)
        Button(action: open) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: card.agent, pose: SceneModel.pose(card), fog: frozen != nil, beat: beat).padding(.top, 2)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(text.title).role(isLive || unread ? .name : .nameRead).foregroundStyle(Tone.ink).lines(1)
                            // The end of a path says more than its middle.
                            .truncationMode(text.title.contains("/") && !text.title.contains(" ") ? .middle : .tail)
                        Spacer(minLength: 0)
                        time(stamp ?? text.time)
                    }
                    if stopping || closing {
                        Text(closing ? "正在关闭" : "正在停止").role(.live).foregroundStyle(Tone.dim)
                    } else if text.line != nil || text.isDraft {
                        if let preview = text.preview { Text(preview).role(.live).foregroundStyle(Tone.dim).lines(1) }
                        Text("\(draftMark(text))\(text.line ?? "")").role(.live).foregroundStyle(Tone.dim)
                            .lines(isLive && (card.crew?.failed ?? 0) > 0 ? 2 : 1)
                    }
                    if let mac = card.mac {
                        HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                            footer(text).role(.note).foregroundStyle(Tone.quiet).lines(1)
                            Spacer(minLength: 0)
                            MacTag(name: mac).layoutPriority(1)
                        }
                    } else { footer(text).role(.note).foregroundStyle(Tone.quiet).lines(1) }
                }
            }
            .padding(.vertical, Space.m).padding(.horizontal, selected ? Space.m : Margin.text)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .disabled(closing).opacity(closing ? 0.45 : 1)
        .buttonStyle(RowStyle(selected: selected, radius: selected ? Radius.option : 0))
        .padding(.horizontal, selected ? Space.s : 0)
        .hairlineIf(!last && !selected)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(text.title)，\(text.alert ?? (text.isNew ? "新结果" : Words.state(card)))")
        .accessibilityValue(value(text))
        .accessibilityIdentifier("session-\(card.id)")
    }

    private func draftMark(_ text: RowText) -> Text {
        guard text.isDraft else { return Text("") }
        let word = Text("草稿 ").fontWeight(.semibold).foregroundStyle(Tone.ink)
        return text.files == 0 ? word : Text("\(word)\(clip(text.files)) ")
    }

    private func clip(_ count: Int) -> Text { Text("\(Image(systemName: "paperclip")) \(count)") }

    /// A new result is a word in the colour of the text, not a coloured dot.
    private func footer(_ text: RowText) -> Text {
        // While it works the line above says what it does.
        if text.files > 0, !text.isDraft { return Text("\(clip(text.files))  \(bare(text))") }
        return bare(text)
    }

    private func bare(_ text: RowText) -> Text {
        guard let lead = text.alert ?? (text.isNew ? "新结果" : nil) else { return Text(text.footer) }
        return Text("\(Text(lead).fontWeight(.semibold).foregroundStyle(text.alert == nil ? Tone.ink : Tone.bad))\(String(text.footer.dropFirst(lead.count)))")
    }

    private func value(_ text: RowText) -> String {
        [closing ? "正在关闭" : stopping ? "正在停止" : nil, text.preview, text.isDraft ? "草稿" : nil, text.files > 0 ? "\(text.files) 个文件" : nil, text.line, Words.whole(card), stamp ?? text.time].compactMap { $0 }.joined(separator: "，")
    }

    private func time(_ stamp: String?) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            MarkView(mark: mark, frozen: frozen != nil).alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + rise }
            Group {
                if let stamp { Text(stamp).lineLimit(1).minimumScaleFactor(0.75) } else { ElapsedText(start: card.began, frozen: frozen) }
            }.role(.live).monospacedDigit().foregroundStyle(Tone.quiet)
        }
        .layoutPriority(1)
    }

    private var mark: Mark {
        if stuck != nil && !isLive { return .failed }
        if let outcome = card.outcome { return outcome == .stopped ? .stopped : .failed }
        return Mark(card, unread: unread)
    }

    private var beat: Int {
        var hasher = Hasher()
        hasher.combine(card.activity)
        hasher.combine(card.lastItem)
        return hasher.finalize()
    }
}

private extension View {
    @ViewBuilder func hairlineIf(_ condition: Bool) -> some View {
        overlay(alignment: .bottom) {
            Rectangle().fill(Tone.line).frame(height: 0.5).padding(.leading, 68).padding(.trailing, Margin.text)
                .opacity(condition ? 1 : 0).allowsHitTesting(false)
        }
    }
}

struct RenamePanel: View {
    let card: SessionCard
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @State private var name = ""
    @State private var recipient: DraftRecipient?
    @FocusState private var focused: Bool

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var isSilent: Bool { app.store.of(card.id).isSilent }
    /// The name that it has already may be longer.
    private var issue: String? { trimmed == recipient?.title ? nil : Self.issue(trimmed) }

    /// The Mac takes 64 characters and counts the parts of an emoji one by one. Pure, tested.
    nonisolated static func issue(_ name: String) -> String? {
        var short = name
        while short.unicodeScalars.count > 64 { short.removeLast() }
        return short.count == name.count ? nil : "名称太长，还要去掉 \(name.count - short.count) 个字"
    }

    var body: some View {
        VStack(spacing: Space.l) {
            HStack(spacing: 0) {
                TextField("会话名称", text: $name, prompt: Text("会话名称").foregroundStyle(Tone.quiet))
                    .role(.said).submitLabel(.done).focused($focused).onSubmit(save)
                    .padding(.leading, Space.l).frame(minHeight: Size.bar)
                    .accessibilityIdentifier("renameField")
                    // A name from the Mac has at most 96 characters.
                    .onChange(of: name) { _, value in if value.count > 96 { name = String(value.prefix(96)) } }
                Button { name = ""; focused = true } label: {
                    Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim)
                        .frame(width: Size.touch, height: Size.touch)
                }
                .buttonStyle(.fade).accessibilityLabel("清空")
                .opacity(name.isEmpty ? 0 : 1).disabled(name.isEmpty)
            }
            .background(Tone.raised, in: Capsule())
            if let issue {
                Text(issue).role(.note).foregroundStyle(Tone.bad).frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, Space.l).padding(.top, -Space.s)
                    .accessibilityIdentifier("renameIssue")
            }
            Button(isSilent ? "连上后才能改名" : "保存名称", action: save).buttonStyle(.pill(.ink))
                .disabled(!app.canAct(card.id) || trimmed.isEmpty || issue != nil)
                .accessibilityIdentifier("renameSave")
        }
        .onAppear {
            if recipient == nil {
                name = app.actions.title(card)
                recipient = DraftRecipient(agent: card.agent, key: card.key, title: name)
            }
            focused = true
        }
    }

    private func save() {
        guard let recipient, app.canAct(card.id), !trimmed.isEmpty, issue == nil else { return }
        if trimmed != recipient.title { app.actions.rename(card.id, to: trimmed, from: .inbox, recipient: recipient) }
        done()
    }
}

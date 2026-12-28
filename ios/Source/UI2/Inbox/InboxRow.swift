import SwiftUI

/// One session. Equatable, so a new inbox message only touches the rows that
/// changed, and only their text. Its identity is the session id, always.
struct InboxRow: View, Equatable {
    let card: SessionCard
    let title: String
    let unread: Bool
    var draft: String?
    let frozen: Date?
    let selected: Bool
    let stopping: Bool
    var closing = false
    var day = InboxDigest.Group.Day.recent
    let last: Bool
    let open: () -> Void

    nonisolated static func == (a: Self, b: Self) -> Bool {
        a.card == b.card && a.title == b.title && a.unread == b.unread && a.draft == b.draft && a.frozen == b.frozen
            && a.selected == b.selected && a.stopping == b.stopping && a.closing == b.closing && a.day == b.day && a.last == b.last
    }

    /// Half the height of a digit, so that sign and time stand on one line at every text size.
    @ScaledMetric(relativeTo: .subheadline) private var rise = 4.5

    private var isLive: Bool { card.state == .working }

    var body: some View {
        let text = RowText(card, title: title, unread: unread, draft: draft, day: day)
        Button(action: open) {
            HStack(alignment: .top, spacing: Space.m) {
                AnimalView(kind: card.agent, pose: SceneModel.pose(card), fog: frozen != nil, beat: beat).padding(.top, 2)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(text.title).role(isLive || unread ? .name : .nameRead).foregroundStyle(Tone.ink).lines(1)
                            // The end of a path says more than its middle.
                            .truncationMode(text.title.contains("/") && !text.title.contains(" ") ? .middle : .tail)
                        Spacer(minLength: 0)
                        time(text.time)
                    }
                    if stopping || closing {
                        Text(closing ? "正在关闭" : "正在停止").role(.live).foregroundStyle(Tone.dim)
                    } else if let line = text.line {
                        Text("\(draftMark(text))\(line)").role(.live).foregroundStyle(Tone.dim).lines(1)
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
        .accessibilityLabel("\(text.title)，\(unread ? "新结果" : Words.state(card))")
        .accessibilityValue(value(text))
        .accessibilityIdentifier("session-\(card.id)")
    }

    private func draftMark(_ text: RowText) -> Text {
        text.isDraft ? Text("草稿 ").fontWeight(.semibold).foregroundStyle(Tone.ink) : Text("")
    }

    /// A new result is a word in the colour of the text, not a coloured dot.
    private func footer(_ text: RowText) -> Text {
        guard text.isNew else { return Text(text.footer) }
        return Text("\(Text("新结果").fontWeight(.semibold).foregroundStyle(Tone.ink))\(String(text.footer.dropFirst(3)))")
    }

    private func value(_ text: RowText) -> String {
        [closing ? "正在关闭" : stopping ? "正在停止" : nil, text.isDraft ? "草稿" : nil, text.line, Words.whole(card), text.time].compactMap { $0 }.joined(separator: "，")
    }

    private func time(_ stamp: String?) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            MarkView(mark: Mark(card, unread: unread), frozen: frozen != nil).alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + rise }
            Group {
                if let stamp { Text(stamp) } else { ElapsedText(start: card.stateAt, frozen: frozen) }
            }.role(.live).monospacedDigit().foregroundStyle(Tone.quiet)
        }
        .layoutPriority(1)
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
    @FocusState private var focused: Bool

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        VStack(spacing: Space.l) {
            HStack(spacing: 0) {
                TextField("会话名称", text: $name, prompt: Text("会话名称").foregroundStyle(Tone.quiet))
                    .role(.said).submitLabel(.done).focused($focused).onSubmit(save)
                    .padding(.leading, Space.l).frame(minHeight: Size.bar)
                    .accessibilityIdentifier("renameField")
                    // The Mac keeps 96 characters.
                    .onChange(of: name) { _, value in if value.count > 96 { name = String(value.prefix(96)) } }
                Button { name = ""; focused = true } label: {
                    Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim)
                        .frame(width: Size.touch, height: Size.touch)
                }
                .buttonStyle(.fade).accessibilityLabel("清空")
                .opacity(name.isEmpty ? 0 : 1).disabled(name.isEmpty)
            }
            .background(Tone.raised, in: Capsule())
            Button(app.canAct(card.id) ? "保存名称" : "连上后才能改名", action: save).buttonStyle(.pill(.ink))
                .disabled(!app.canAct(card.id) || trimmed.isEmpty)
                .accessibilityIdentifier("renameSave")
        }
        .onAppear { name = app.actions.title(card); focused = true }
    }

    private func save() {
        guard app.canAct(card.id), !trimmed.isEmpty else { return }
        if trimmed != app.actions.title(card) { app.actions.rename(card.id, to: trimmed, from: .inbox) }
        done()
    }
}

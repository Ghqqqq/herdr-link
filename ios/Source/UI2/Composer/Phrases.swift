import SwiftUI

/// The usual sentences: when they are offered, and which ones are kept. Pure, tested.
enum Phrases {
    static let key = "phrases"
    static let first = ["继续"]

    /// The assistant waits for the next word, or somebody is about to write one.
    static func fit(_ card: SessionCard?, isWriting: Bool) -> Bool {
        guard let card, card.canReceiveDraft, card.state != .needsYou, !card.isPage else { return false }
        return isWriting || card.state != .working
    }

    /// Without the empty ones and those that are there twice.
    static func clean(_ texts: [String]) -> [String] {
        var seen = Set<String>()
        return texts.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty && seen.insert($0).inserted }
    }

    static func summary(_ texts: [String]) -> String {
        texts.isEmpty ? "没有" : texts.count == 1 ? texts[0] : "\(texts.count) 句"
    }

    @MainActor static func insert(_ text: String, in chat: Conversation, for shown: SessionCard?, on store: AppStore) -> Bool {
        guard let shown, let card = store.card(chat.id), LeftoverWords.isSame(shown, card), fit(card, isWriting: true),
              chat.draft.isEmpty, !chat.isComposing, !chat.isPreparing, store.draftTarget(in: chat.id) == .same,
              store.draftRequest(in: chat.id) == nil else { return false }
        chat.draft = text
        return true
    }
}

/// One tap says it. Stands above the empty editor, over a place that the conversation leaves free.
struct PhraseRow: View {
    let say: (String) -> Void
    let insert: (String) -> Void
    let edit: () -> Void
    @Environment(AppModel.self) private var app

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: Space.s) {
                ForEach(app.phone.phrases, id: \.self) { text in
                    Button { say(text) } label: { Text(text).lineLimit(1).frame(maxWidth: 220).fixedSize().modifier(Chip()) }
                        .contextMenu {
                            Button("放进输入框", systemImage: "text.cursor") { insert(text) }
                            Button("编辑常用语", systemImage: "pencil", action: edit)
                        }
                        .accessibilityHint("马上发送").accessibilityIdentifier("phrase-\(text)")
                }
                // A word, not a sign: “＋” right below brings photos, and a small pencil looks like the key for “/”.
                Button(action: edit) { Text("编辑常用语").fontWeight(.regular).foregroundStyle(Tone.dim).modifier(Chip()) }
                    .accessibilityIdentifier("editPhrases")
            }
            .buttonStyle(.fade).padding(.horizontal, Margin.bar)
        }
        .scrollIndicators(.hidden)
        .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .readingWidth()
    }

    private struct Chip: ViewModifier {
        func body(content: Content) -> some View {
            content.role(.liveStrong).foregroundStyle(Tone.ink)
                .padding(.horizontal, 14).frame(minHeight: 34)
                .background(Tone.ground.opacity(0.6), in: Capsule()).floating(in: Capsule(), interactive: true)
                .padding(.vertical, 5)
        }
    }
}

/// All of them: write, add, take out, move.
struct PhrasesEditor: View {
    private struct Line: Identifiable { let id = UUID(); var text: String }
    @Environment(AppModel.self) private var app
    @State private var lines: [Line] = []
    @FocusState private var writing: UUID?

    var body: some View {
        List {
            ForEach($lines) { $line in
                TextField("写一句", text: $line.text, axis: .vertical).role(.said).foregroundStyle(Tone.ink)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .focused($writing, equals: line.id).frame(minHeight: 36)
                    .accessibilityIdentifier("phraseText-\(lines.firstIndex { $0.id == line.id } ?? 0)")
            }
            .onMove { lines.move(fromOffsets: $0, toOffset: $1); Haptic.tick.play() }
            .onDelete { lines.remove(atOffsets: $0) }
            .listRowBackground(Color.clear).listRowSeparatorTint(Tone.line)
            Button {
                let line = lines.last.flatMap { $0.text.isEmpty ? $0 : nil } ?? Line(text: "")
                if lines.last?.id != line.id { lines.append(line) }
                writing = line.id
            } label: { Label("加一句", systemImage: "plus").role(.name).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading) }
                .buttonStyle(.fade).listRowBackground(Color.clear).listRowSeparator(.hidden).accessibilityIdentifier("addPhrase")
        }
        .listStyle(.plain).scrollContentBackground(.hidden)
        // The handles and the minus of the system, without a mode to switch on first.
        .environment(\.editMode, .constant(.active))
        .onAppear { lines = app.phone.phrases.map { Line(text: $0) } }
        .onChange(of: lines.map(\.text)) { _, texts in
            let next = Phrases.clean(texts)
            if next != app.phone.phrases { app.phone.phrases = next }
        }
    }
}

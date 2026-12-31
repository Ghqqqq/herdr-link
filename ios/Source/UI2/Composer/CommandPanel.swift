import SwiftUI

extension Command {
    var edits: Bool { source != "builtin" || name.hasPrefix("$") || !hint.isEmpty && name != "/resume" }
    var invocation: String { edits ? name + " " : name }
    var action: String {
        if edits { return "放进输入框" }
        if name == "/resume" { return "选择会话" }
        return careful ? "会先问一次" : "马上发送"
    }
}

/// Finds a command while its name is being typed. Pure, tested.
enum CommandSearch {
    /// What follows the first “/”, for Codex also “$”. Nil: the text is not the name of a command.
    static func word(_ text: String, for agent: AgentKind?) -> String? {
        // Pinyin that is not chosen yet has narrow gaps between its syllables.
        let text = text.filter { $0 != "\u{2006}" }
        guard let first = text.first, first == "/" || first == "／" || first == "$" && agent == .codex, !text.contains(where: \.isWhitespace) else { return nil }
        return text.dropFirst().lowercased()
    }

    /// Names that begin like this, then other names, then explanations. Each in the order of the Mac.
    static func find(_ word: String, in items: [Command]) -> [Command] {
        guard !word.isEmpty else { return items }
        let names = items.map { $0.name.dropFirst().lowercased() }
        func rank(_ index: Int) -> Int? {
            if names[index] == word { return 0 }
            if names[index].hasPrefix(word) { return 1 }
            if names[index].contains(word) { return 2 }
            // A path is no question about what a command does.
            return !word.contains("/") && items[index].about.lowercased().contains(word) ? 3 : nil
        }
        let ranks = items.indices.map(rank)
        return (0...3).flatMap { place in items.indices.filter { ranks[$0] == place }.map { items[$0] } }
    }

    /// The command that a finished text calls.
    static func called(_ text: String, in items: [Command]) -> Command? {
        guard let name = text.split(whereSeparator: \.isWhitespace).first, text.hasPrefix(name) else { return nil }
        return items.first { $0.name == name }
    }
}

/// The commands of the assistant, directly above the editor. It floats, so nothing moves for it.
struct CommandPanel: View {
    let items: [Command]
    /// Throws something away, so it is asked about once.
    let asking: Command?
    /// Up to the header.
    let room: CGFloat
    let choose: (Command) -> Void
    let answer: (Bool) -> Void
    @State private var height: CGFloat?

    var body: some View {
        let shape = RoundedRectangle.soft(Radius.crew)
        ScrollView {
            Group {
                if let asking { question(asking) } else { LazyVStack(spacing: 0) { rows }.padding(.vertical, Space.xs) }
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
        }
        .id(items.map(\.id))
        .scrollBounceBehavior(.basedOnSize)
        // As high as it needs to be. It scrolls only beyond that.
        .frame(height: min(room, height ?? room))
        .scrollDismissesKeyboard(.never)
        .background(Tone.surface, in: shape).clipShape(shape)
        .overlay { shape.strokeBorder(Tone.edge, lineWidth: 0.5).allowsHitTesting(false) }
        .shadow(color: .black.opacity(0.18), radius: 16, y: 4)
        .accessibilityElement(children: .contain)
    }


    private var rows: some View {
        ForEach(items) { item in
            Button { choose(item) } label: {
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                        Text(item.name).role(.path).fontWeight(.semibold).foregroundStyle(Tone.ink).layoutPriority(1)
                        if !item.hint.isEmpty { Text(item.hint).role(.note).foregroundStyle(Tone.quiet) }
                        Spacer(minLength: 0)
                        Text(item.action).role(.note).foregroundStyle(Tone.dim).layoutPriority(1)
                    }
                    .lineLimit(1)
                    if !item.about.isEmpty { Text(item.about).role(.note).foregroundStyle(Tone.dim).lines(1) }
                }
                .padding(.horizontal, Space.l).padding(.vertical, Space.s)
                .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
                .accessibilityElement(children: .combine)
            }
            .buttonStyle(.fade).accessibilityIdentifier("command-\(item.name)")
            if item != items.last { Color.clear.frame(height: 0).hairline(leading: Space.l) }
        }
    }

    private func question(_ item: Command) -> some View {
        VStack(alignment: .leading, spacing: Space.m) {
            VStack(alignment: .leading, spacing: Space.xs) {
                Text("要发送 \(item.name) 吗？").role(.name).foregroundStyle(Tone.ink)
                if !item.about.isEmpty { Text(item.about).role(.live).foregroundStyle(Tone.dim) }
            }
            .fixedSize(horizontal: false, vertical: true).accessibilityElement(children: .combine).accessibilityIdentifier("commandQuestion")
            HStack(spacing: Space.s) {
                Button("不发") { answer(false) }.buttonStyle(.pill(.raised)).accessibilityIdentifier("commandNo")
                Button("发送") { answer(true) }.buttonStyle(.pill(.ink)).accessibilityIdentifier("commandYes")
            }
        }
        .padding(Space.l).frame(maxWidth: .infinity, alignment: .leading)
    }
}

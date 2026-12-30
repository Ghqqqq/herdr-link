import SwiftUI

/// What an update has taken away, in one sentence. Pure, tested.
struct HealthNote: Equatable {
    /// The program, its version and what is missing. Once read, exactly this is not said again.
    var key: String
    var text: String

    init?(_ card: SessionCard?) {
        guard let card, card.canReceiveDraft, let health = card.health, !health.lost.isEmpty else { return nil }
        key = ([card.agent.rawValue, health.version] + health.lost.map(\.rawValue)).joined(separator: " ")
        text = "\(Words.agent(card.agent)) 更新后，" + Self.words(health.lost)
    }

    /// `mac`: only when there are several.
    init?(_ loss: HerdrLoss?, on mac: String? = nil) {
        guard let loss else { return nil }
        key = "herdr " + loss.rawValue
        text = (mac.map { $0 + " 上的 " } ?? "") + "Herdr 更新后，"
        switch loss {
        case .sessions: text += "列表里可能少几个会话；看得到的照常用。"
        case .events: text += "新消息会晚几秒到；其他正常。"
        case .screen: text += "终端里的提问可能读不到；直接连接的会话正常。"
        }
    }

    private static func words(_ lost: [SessionCard.Health.Loss]) -> String {
        let terminal = [(SessionCard.Health.Loss.send, "发送"), (.ask, "回答"), (.model, "换模型")].filter { lost.contains($0.0) }.map(\.1)
        var parts: [String] = []
        if terminal.count == 1 { parts.append(terminal[0] + "改走终端") }
        else if let last = terminal.last { parts.append(terminal.dropLast().joined(separator: "、") + "和" + last + "改走终端") }
        if lost.contains(.queue) { parts.append("暂时不能排队") }
        if lost.contains(.history) { parts.append("新回复可能显示不全") }
        let well = lost.contains(.history) ? lost.contains(.send) ? "看终端最准" : "发送正常" : lost.contains(.send) ? "历史正常" : "发送和历史正常"
        return parts.joined(separator: "，") + "；" + well + "。"
    }
}

/// One calm line, until it was read or everything works again. While somebody writes nothing new comes in,
/// so the place of the words does not change.
struct HealthLine: View {
    private let note: HealthNote?
    private let isWriting: Bool
    private let isTall: Bool
    @State private var shown: HealthNote?
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type

    /// `isTall`: the editor has the whole column.
    init(_ note: HealthNote?, isWriting: Bool = false, isTall: Bool = false, seen: [String]) {
        let note = note.flatMap { seen.contains($0.key) ? nil : $0 }
        self.note = note
        self.isWriting = isWriting
        self.isTall = isTall
        _shown = State(initialValue: isWriting ? nil : note)
    }

    var body: some View {
        // Then there is no line to spare, and the editor would have to give way.
        let yields = isTall || isWriting && type.isAccessibilitySize
        VStack(spacing: 0) {
            if let shown, !yields {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Image(systemName: "info.circle").font(.system(.footnote, weight: .semibold)).foregroundStyle(Tone.dim).accessibilityHidden(true)
                    Text(shown.text).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("health")
                    Spacer(minLength: 0)
                    Button { app.phone.readHealth(shown.key) } label: {
                        Image(systemName: "xmark").font(.system(size: 12, weight: .semibold)).foregroundStyle(Tone.dim)
                            .frame(width: Size.touch, height: Size.touch).contentShape(Rectangle())
                    }
                    .buttonStyle(.fade).padding(.vertical, -13).padding(.trailing, -Space.m)
                    .accessibilityLabel("知道了").accessibilityIdentifier("healthRead").largeSymbol("xmark", "知道了")
                }
                .frame(minHeight: Size.strip).padding(.bottom, Space.xs)
                .transition(.opacity.animation(.easeOut(duration: 0.2)))
            }
        }
        // Its height comes at once and only the words fade in. A page that shrinks in steps loses its end.
        .transaction(value: shown) { $0.animation = nil }
        .transaction(value: yields) { $0.animation = nil }
        .onChange(of: note) { follow() }
        .onChange(of: isWriting) { follow() }
    }

    private func follow() {
        if note == nil || !isWriting { shown = note }
    }
}

import SwiftUI

/// Models as rows, effort as steps in one line. It knows neither the Mac nor a
/// session: what is in force comes in, what was tapped goes out. For a new start,
/// for the defaults of the Mac and for a session that runs.
struct EnginePicker: View {
    /// The first row, for where nothing has to be fixed.
    struct Follow: Equatable {
        var name: String
        var note: String?
        var model: String?
    }

    /// Nil until the Mac has said what there is.
    var models: [EngineModel]?
    var current: EngineChoice
    var follow: Follow?
    /// Chosen while the assistant works: in force when the turn has ended.
    var waiting: EngineChoice?
    /// When that will be, as its Mac has said it.
    var when = EngineWords.later
    /// The waiting one is only on its way to the Mac.
    var isSending = false
    /// The assistant can only keep it for all of its new sessions as well.
    var isShared = false
    var issue: String?
    var retry: (() -> Void)?
    let choose: (EngineChoice) -> Void
    @State private var isSlow = false

    var body: some View {
        let shown = waiting?.over(current) ?? current
        VStack(alignment: .leading, spacing: Space.m) {
            VStack(spacing: 0) {
                if let follow {
                    row(follow.name, follow.note, isOn: shown.model == nil, id: "model-follow") { choose(EngineChoice()) }
                }
                ForEach(models ?? []) { model in
                    let isPresent = waiting != nil && model.model == current.model
                    row(model.label, isPresent ? ["现在用的", current.effort.map(EngineWords.both)].compactMap { $0 }.joined(separator: " · ") : model.note, isOn: shown.model == model.model, id: "model-\(model.model)") {
                        // The present one takes the waiting change back.
                        choose(isPresent ? current : shown.picking(model))
                    }
                }
                if models == nil, issue == nil {
                    Text("正在问 Mac 有哪些模型").role(.live).foregroundStyle(Tone.dim).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
                        .opacity(isSlow ? 1 : 0)
                }
            }
            let efforts = shown.efforts(models ?? [], following: follow?.model)
            if !efforts.isEmpty {
                EffortSteps(efforts: efforts, chosen: shown.effort) { effort in
                    var next = shown
                    next.effort = effort
                    choose(next)
                }
            }
            // Keeps its line, so that nothing moves when it has something to say.
            HStack(spacing: Space.m) {
                Text(issue ?? note ?? " ").role(.note).foregroundStyle(issue == nil ? Tone.dim : Tone.bad).fixedSize(horizontal: false, vertical: true)
                    .accessibilityHidden(issue == nil && note == nil).accessibilityIdentifier("engineNote")
                if issue != nil, let retry { Button("再试一次", action: retry).role(.liveStrong).foregroundStyle(Tone.ink).buttonStyle(.link) }
            }
        }
        .task {
            try? await Task.sleep(for: .milliseconds(400))
            isSlow = true
        }
    }

    private var note: String? {
        let parts = [isSending ? "正在换" : waiting == nil ? nil : when, isShared ? "以后的新会话也会用它" : nil].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: "，")
    }

    private func row(_ name: String, _ note: String?, isOn: Bool, id: String, act: @escaping () -> Void) -> some View {
        Button { act(); Haptic.tick.play() } label: {
            HStack(spacing: Space.m) {
                VStack(alignment: .leading, spacing: 0) {
                    Text(name).role(.nameRead).foregroundStyle(Tone.ink)
                    if let note, !note.isEmpty { Text(note).role(.note).foregroundStyle(Tone.dim) }
                }
                .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: "checkmark").font(.system(.footnote, weight: .semibold)).foregroundStyle(Tone.ink).opacity(isOn ? 1 : 0)
            }
            .frame(maxWidth: .infinity, minHeight: Size.touch).contentShape(Rectangle())
        }
        .buttonStyle(.fade).hairline()
        .accessibilityAddTraits(isOn ? .isSelected : []).accessibilityIdentifier(id)
    }
}

private struct EffortSteps: View {
    let efforts: [String]
    let chosen: String?
    let choose: (String) -> Void
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        // Large text needs more than one line for all of them.
        let few = type.isAccessibilitySize ? 3 : max(1, efforts.count)
        VStack(alignment: .leading, spacing: Space.s) {
            HStack(alignment: .firstTextBaseline) {
                Text("思考深度").role(.live).foregroundStyle(Tone.dim)
                Spacer(minLength: Space.m)
                // The assistant's own word stands beside ours: elsewhere it is the only one.
                Text(chosen.map(EngineWords.both) ?? "跟随").role(.liveStrong).foregroundStyle(Tone.ink).accessibilityHidden(true)
            }
            VStack(spacing: 0) {
                ForEach(Array(stride(from: 0, to: efforts.count, by: few)), id: \.self) { start in
                    HStack(spacing: 0) { ForEach(efforts[start..<min(start + few, efforts.count)], id: \.self, content: step) }
                }
            }
            .background(Tone.raised, in: RoundedRectangle.soft(Size.button / 2))
        }
    }

    private func step(_ effort: String) -> some View {
        let isOn = effort == chosen
        return Button { choose(effort); Haptic.tick.play() } label: {
            Text(EngineWords.effort(effort)).role(.live).fontWeight(isOn ? .semibold : .regular)
                .foregroundStyle(isOn ? Tone.ground : Tone.dim).lineLimit(1).minimumScaleFactor(0.6).padding(.horizontal, 3)
                .frame(maxWidth: .infinity, minHeight: Size.button)
                .background(isOn ? Tone.ink : .clear, in: Capsule()).contentShape(Rectangle())
        }
        .buttonStyle(.fade)
        .accessibilityLabel("思考深度 \(EngineWords.effort(effort))").accessibilityAddTraits(isOn ? .isSelected : []).accessibilityIdentifier("effort-\(effort)")
    }
}

enum EngineWords {
    /// When a change counts that has to wait, as long as nobody has said more.
    static let later = "等一下就换"

    /// Levels of thinking in rising order. One that nobody here knows keeps its name. Pure, tested.
    static func effort(_ effort: String) -> String {
        switch effort {
        case "none": return "不想"
        case "minimal": return "极浅"
        case "low": return "浅"
        case "medium": return "中"
        case "high": return "深"
        case "xhigh": return "更深"
        case "max": return "最深"
        case "ultra": return "极限"
        default: return effort
        }
    }

    static func both(_ level: String) -> String { effort(level) == level ? level : "\(effort(level)) \(level)" }
}

/// One line of how a start goes: what it is, what it means, and a sign for the tap.
struct StartRow: View {
    let symbol: String
    let name: String
    let note: String
    let sign: String
    let action: () -> Void
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        Button(action: action) {
            HStack(spacing: Space.m) {
                // Very large text needs all of the width. Both facts have to be readable.
                if !type.isAccessibilitySize {
                    Image(systemName: symbol).font(.system(.subheadline, weight: .medium)).foregroundStyle(Tone.dim).frame(minWidth: 22)
                }
                VStack(alignment: .leading, spacing: 0) {
                    Text(name).role(.liveStrong).foregroundStyle(Tone.ink)
                    Text(note).role(.note).foregroundStyle(Tone.dim).lineLimit(type.isAccessibilitySize ? nil : 1).minimumScaleFactor(0.85)
                }
                .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Image(systemName: sign).font(.system(size: 13, weight: .semibold)).foregroundStyle(Tone.dim)
            }
            .padding(.horizontal, type.isAccessibilitySize ? Space.xs : Space.m).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.fade)
        .accessibilityElement(children: .ignore)
        .accessibilityValue(note).accessibilityAddTraits(.isButton)
    }
}

/// How the assistant starts. One tap changes it, and one line says what it means.
struct AccessRow: View {
    @Binding var access: LaunchAccess
    let agent: AgentKind

    var body: some View {
        let name = Launches.name(access)
        StartRow(symbol: access == .full ? "lock.open" : "lock", name: name, note: Launches.meaning(access, for: agent), sign: "arrow.left.arrow.right") {
            access = access == .full ? .ask : .full
            Haptic.tick.play()
        }
        .accessibilityLabel("启动方式，\(name)")
        .accessibilityHint("改成\(Launches.name(access == .full ? .ask : .full))")
        .accessibilityIdentifier("access")
    }
}

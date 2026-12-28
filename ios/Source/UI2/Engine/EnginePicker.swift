import SwiftUI

/// Models as rows, effort as steps in one line. It knows neither the Mac nor a
/// session: what is in force comes in, what was tapped goes out. For a new start,
/// for the defaults of the Mac and for a session that runs.
struct EnginePicker: View {
    /// The first row, for where nothing has to be fixed.
    struct Follow: Equatable {
        var name: String
        var note: String?
    }

    /// Nil until the Mac has said what there is.
    var models: [EngineModel]?
    var current: EngineChoice
    var follow: Follow?
    /// Chosen while the assistant works: in force when the turn has ended.
    var waiting: EngineChoice?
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
                    row(model.label, isPresent ? ["现在用的", current.effort].compactMap { $0 }.joined(separator: " · ") : model.note, isOn: shown.model == model.model, id: "model-\(model.model)") {
                        // The present one takes the waiting change back.
                        choose(isPresent ? current : shown.picking(model))
                    }
                }
                if models == nil, issue == nil {
                    Text("正在问 Mac 有哪些模型").role(.live).foregroundStyle(Tone.dim).frame(maxWidth: .infinity, minHeight: Size.touch, alignment: .leading)
                        .opacity(isSlow ? 1 : 0)
                }
            }
            let efforts = shown.efforts(models ?? [])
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
        let parts = [isSending ? "正在换" : waiting == nil ? nil : "这一轮结束后生效", isShared ? "以后的新会话也会用它" : nil].compactMap { $0 }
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

    var body: some View {
        VStack(alignment: .leading, spacing: Space.s) {
            HStack(alignment: .firstTextBaseline) {
                Text("思考深度").role(.live).foregroundStyle(Tone.dim)
                Spacer(minLength: Space.m)
                Text(chosen ?? "跟随").role(.liveStrong).foregroundStyle(Tone.ink).accessibilityHidden(true)
            }
            HStack(spacing: 0) {
                ForEach(efforts, id: \.self) { effort in
                    let isOn = effort == chosen
                    Button { choose(effort); Haptic.tick.play() } label: {
                        // The line above says it in the size of the user.
                        Text(effort).font(.footnote).fontWeight(isOn ? .semibold : .regular).dynamicTypeSize(...DynamicTypeSize.large)
                            .foregroundStyle(isOn ? Tone.ground : Tone.dim).lineLimit(1).minimumScaleFactor(0.6).padding(.horizontal, 3)
                            .frame(maxWidth: .infinity, minHeight: Size.button)
                            .background(isOn ? Tone.ink : .clear, in: Capsule()).contentShape(Rectangle())
                    }
                    .buttonStyle(.fade)
                    .accessibilityLabel("思考深度 \(effort)").accessibilityAddTraits(isOn ? .isSelected : []).accessibilityIdentifier("effort-\(effort)")
                }
            }
            .background(Tone.raised, in: Capsule())
        }
    }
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
        .accessibilityHint(access == .full ? "改成每次询问" : "改成完全放行")
        .accessibilityIdentifier("access")
    }
}

import SwiftUI

/// Asks before Claude Code is left and its conversation opened again with a direct link.
struct ReopenPanel: View {
    let id: SessionID
    let column: Column
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type

    private var card: SessionCard? { app.store.sessions.first { $0.id == id } }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            if let card, card.fallback == .reopen {
                let isReady = app.actions.canReopen(card)
                VStack(alignment: .leading, spacing: Space.s) {
                    Text(app.actions.title(card)).role(.name).foregroundStyle(Tone.ink).lines(2).accessibilityAddTraits(.isHeader)
                    Text(isReady ? "这个窗口现在靠模拟打字收发。Mac 会退出里面的 Claude，在旁边的新标签页里接着同一个对话，之后直接收发。文件夹、权限和内容都不变，大约十几秒。"
                                 : "它现在在忙，或者连接还没恢复。等它停下来再试。")
                        .role(.said).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("reopenNote")
                }
                let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(spacing: Space.s)) : AnyLayout(HStackLayout(spacing: Space.s))
                row {
                    Button("取消", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("reopenCancel")
                    Button("重新打开") {
                        app.actions.reopen(card, from: column)
                        done()
                    }
                    .buttonStyle(.pill(.lit)).disabled(!isReady).accessibilityIdentifier("reopenConfirm")
                }
            } else {
                Text(card == nil ? "这个会话已经不在了。" : "已经是直接连接了。").role(.said).foregroundStyle(Tone.dim)
                Button("好", action: done).buttonStyle(.pill(.raised)).accessibilityIdentifier("reopenCancel")
            }
        }
    }
}

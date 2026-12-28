import SwiftUI

/// The first Return in a shell is looked at before it runs, a rule since 1.2.
/// It takes one glance: the line stands above the keys, a second Return runs it.
/// Every other key ends the confirmation. Pure, tested.
struct FirstRun: Equatable {
    /// How long a line must have stood unchanged before it can be confirmed.
    static let glance: TimeInterval = 0.45

    /// The line at the cursor as the Mac shows it. Never a guess of the phone.
    private(set) var line: TerminalSession.CommandLine
    private var since: Date

    init(_ line: TerminalSession.CommandLine, now: Date = Date()) {
        self.line = line
        since = now
    }

    mutating func look(at line: TerminalSession.CommandLine, now: Date = Date()) {
        guard line != self.line else { return }
        self.line = line
        since = now
    }

    /// Only a complete line that has been on the screen for a moment.
    func canRun(_ now: Date = Date()) -> Bool { line.isSettled && line.isCertain && now.timeIntervalSince(since) >= Self.glance }

    /// Several lines may follow it. Nothing may be hidden in it then.
    func isKnown(_ now: Date = Date()) -> Bool { canRun(now) && line.isKnown }

    /// A line with something invisible in it can run, but proves nothing for the next ones.
    var earnsTrust: Bool { line.isSettled && line.isCertain && !line.hasUnseen }
}

/// Stands on the keys, so that the eyes and the thumb stay where they are.
struct FirstRunStrip: View {
    let check: FirstRun
    /// False when commands ran here before, but the line has just changed.
    let isFirst: Bool
    let cancel: () -> Void
    let run: () -> Void

    var body: some View {
        TimelineView(.periodic(from: .now, by: 0.25)) { context in
            VStack(alignment: .leading, spacing: Space.s) {
                ScrollView {
                    Text(Self.clean(check.line.text)).role(.command).foregroundStyle(Tone.screenInk).frame(maxWidth: .infinity, alignment: .leading)
                }
                .scrollBounceBehavior(.basedOnSize).frame(maxHeight: 96).fixedSize(horizontal: false, vertical: true)
                HStack(spacing: Space.s) {
                    Text(note).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Button("取消", action: cancel).buttonStyle(.pill(.raised)).fixedSize().accessibilityIdentifier("cancelExecution")
                    Button("执行", action: run).buttonStyle(.pill(.ink)).fixedSize().disabled(!check.canRun(context.date)).accessibilityIdentifier("approveExecution")
                }
            }
        }
        .padding(.horizontal, Space.m).padding(.top, Space.m).padding(.bottom, Space.xs)
        .accessibilityElement(children: .contain)
    }

    private var note: String {
        if !check.line.isSettled { return "正在等画面更新" }
        if !check.line.isCertain { return "看不全，请在 Mac 上执行" }
        if check.line.hasUnseen { return "刚输入的字没有显示在画面上，可能是密码。" }
        return isFirst ? "第一次在这里执行。再按一次回车也可以。" : "这一行刚刚变过。再按一次回车执行。"
    }

    /// Icons of a prompt theme mean nothing outside of the terminal.
    static func clean(_ text: String) -> String {
        let plain = String(text.unicodeScalars.filter { $0.properties.generalCategory != .privateUse }).trimmingCharacters(in: .whitespaces)
        return plain.isEmpty ? "空行" : Words.command(plain)
    }
}

import SwiftUI

/// What the thin line under a title says about the connection. Pure, tested.
enum LinkNotice: Equatable {
    case updating
    /// Full sentence, and what is left of it when there is little room.
    case reconnecting(String, short: String = "正在重新连接")
    case refused(String)
    case storage(String)

    init?(link: AppStore.Link, inboxAt: @autoclosure () -> Date?, storageIssue: String? = nil, reason: String? = nil) {
        if case .refused(let reason) = link { self = .refused(reason); return }
        if let storageIssue { self = .storage(storageIssue); return }
        switch link {
        case .connecting: self = .updating
        case .waiting:
            let inboxAt = inboxAt()
            // The phone reaches the Mac, but Herdr on it does not answer.
            if reason != nil {
                let time = inboxAt.map { "，内容截至 \(Words.clock($0))" } ?? ""
                self = .reconnecting("Mac 上的 Herdr 没有回应" + time, short: "Herdr 没有回应")
                return
            }
            self = .reconnecting(inboxAt.map { "正在重新连接，内容截至 \(Words.clock($0))" } ?? "正在连接 Mac，请确认它没有睡眠")
        case .none, .online, .refused: return nil
        }
    }

    var text: String {
        switch self {
        case .updating: return "正在更新"
        case .reconnecting(let text, _), .refused(let text), .storage(let text): return text
        }
    }

    var short: String { if case .reconnecting(_, let short) = self { return short } else { return text } }

    /// A short wait is not worth a line that flashes.
    var delay: Duration { self == .updating ? .milliseconds(400) : .zero }

    /// Ends by itself. It replaces the line under a title, so that nothing below
    /// moves when it comes and, above all, when it goes and the buttons work again.
    var isPassing: Bool {
        switch self {
        case .updating, .reconnecting: return true
        case .refused, .storage: return false
        }
    }
}

/// The notice that is on the screen right now, one for the whole app.
@MainActor @Observable final class LinkWatch {
    private(set) var notice: LinkNotice?

    /// Runs again whenever `next` changes, see `RootView`.
    func follow(_ next: LinkNotice?) async {
        if let next, next.delay > .zero, notice == nil {
            try? await Task.sleep(for: next.delay)
            if Task.isCancelled { return }
        }
        guard notice != next else { return }
        let old = notice
        notice = next
        guard UIAccessibility.isVoiceOverRunning else { return }
        if let next, next != .updating { UIAccessibility.post(notification: .announcement, argument: next.text) }
        else if next == nil, let old, old != .updating { UIAccessibility.post(notification: .announcement, argument: "已连上") }
    }
}

/// The line under a title. While the connection is being restored it says so in
/// the same place. Only for the leading column.
struct LinkCaption<Content: View>: View {
    var active = true
    /// In the inbox, which belongs to all Macs.
    var isHome = false
    @ViewBuilder var content: Content
    @Environment(AppModel.self) private var app

    var body: some View {
        let notice = active ? (isHome ? app.homeLink : app.link).notice.flatMap { $0.isPassing ? $0 : nil } : nil
        ZStack(alignment: .leading) {
            content.opacity(notice == nil ? 1 : 0).accessibilityHidden(notice != nil)
            if let notice {
                HStack(spacing: 5) {
                    MarkView(mark: .working).frame(height: 1)
                    ViewThatFits(in: .horizontal) {
                        Text(notice.text)
                        Text(notice.short)
                    }.foregroundStyle(Tone.dim).lineLimit(1)
                }
                .transition(.opacity)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("linkStrip")
            }
        }
        .motion(.strip, value: notice)
    }
}

/// 30 points high, for what the user has to settle: the device is not allowed,
/// or the phone cannot store anything.
struct LinkStrip: View {
    /// Also what passes by itself, once it has lasted so long that advice helps.
    var always = false
    var details: (() -> Void)?
    @Environment(AppModel.self) private var app

    var body: some View {
        let notice = app.link.notice.flatMap { $0.isPassing && !always ? nil : $0 }
        VStack(spacing: 0) {
            if let notice {
                HStack(spacing: Space.s) {
                    MarkView(mark: notice.isPassing ? .working : .failed)
                    Text(notice.text).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    if notice != .updating, let details {
                        Button("怎么办", action: details).role(.note).fontWeight(.semibold).foregroundStyle(Tone.ink)
                            .frame(minHeight: Size.touch).padding(.vertical, -7).buttonStyle(.link)
                            .accessibilityIdentifier("linkDetails")
                    }
                }
                .frame(minHeight: Size.strip)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("linkProblem")
                .transition(.opacity)
            }
        }
        .motion(.strip, value: notice)
    }
}

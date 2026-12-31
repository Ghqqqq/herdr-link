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

    /// Nil current means the whole inbox. Only the caption observes the delayed changes.
    @MainActor static func progress(_ macs: Macs, current: AppStore?) -> LinkNotice? {
        let waiting = (current.map { [$0] } ?? macs.all).compactMap { mac -> (AppStore, Connection.Wait)? in
            guard let wait = mac.linkWait, mac.storageIssue == nil, mac.waitingReason == nil else { return nil }
            if case .refused = mac.steadyLink { return nil }
            return (mac, wait)
        }
        guard !waiting.isEmpty else { return nil }
        var full: [String] = [], brief: [String] = []
        for stage in [Connection.Wait.checking, .sessions, .connecting] {
            let group = waiting.filter { $0.1 == stage }.map(\.0)
            guard !group.isEmpty else { continue }
            let names = group.map(macs.title).joined(separator: "、")
            switch stage {
            case .checking:
                full.append("正在检查与\(names)的连接")
                brief.append("检查\(names)")
            case .sessions:
                full.append("正在更新\(names)的会话")
                brief.append("更新\(names)")
            case .connecting:
                let again = group.contains(where: \.isAway)
                let time = group.count == 1 && again ? group.first?.inboxAt.map { "，内容截至 " + Words.clock($0) } : nil
                full.append((again ? "正在重新连接" : "正在连接") + names + (time ?? ""))
                brief.append((again ? "重新连接" : "连接") + names)
            }
        }
        return .reconnecting(full.joined(separator: "，"), short: brief.joined(separator: "，"))
    }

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
    @Environment(Pane.self) private var pane

    private var passing: LinkNotice? {
        guard active || isHome && pane.leads && app.store.several else { return nil }
        if let progress = LinkNotice.progress(app.store, current: isHome ? nil : app.current) { return progress }
        guard active else { return nil }
        return (isHome ? app.homeLink : app.link).notice.flatMap { $0.isPassing ? $0 : nil }
    }

    var body: some View {
        let notice = passing
        Group {
            if Content.self == EmptyView.self {
                if let notice { line(notice) }
            } else {
                content.opacity(notice == nil ? 1 : 0).accessibilityHidden(notice != nil)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .overlay(alignment: .leading) { if let notice { line(notice) } }
            }
        }
        .motion(.strip, value: notice)
    }

    private func line(_ notice: LinkNotice) -> some View {
        HStack(spacing: 5) {
            // A partial inbox keeps its count alongside the check.
            if !active { content.lineLimit(1).layoutPriority(1) }
            MarkView(mark: .working).frame(height: 1)
            ViewThatFits(in: .horizontal) {
                Text(notice.text)
                Text(notice.short)
            }.foregroundStyle(Tone.dim).lineLimit(1).truncationMode(.middle)
        }
        .transition(.opacity)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("linkStrip")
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

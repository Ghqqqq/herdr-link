import SwiftUI

/// An output or diff to be read, and what is known of it already.
struct PagedText: Equatable {
    var item: FeedItem
    /// Of a change of several files only this one.
    var path: String?
    var first: ShownPage?
}

/// One page, ready to be drawn. Pure, tested.
struct ShownPage: Equatable, Sendable {
    enum Content: Equatable, Sendable { case output(String), diff(DiffRows) }
    var content: Content
    /// From 1.
    var number: Int
    /// Where the next one begins. nil: this is the last one.
    var next: String?
    var tail: String?
    /// The record itself ends here, not the output.
    var isPart: Bool
    var cut: Bool
    /// First and last line of an output, in all of it.
    var lines = 1...1
    /// The last line goes on over there, and this was its first character.
    var opens: Character?
    /// The file that was asked for is not on this page.
    var isElsewhere = false

    /// `line`: the first line has begun on the page before, with this character. `isInside`: it does not begin where the body does.
    init(_ page: BodyPage, number: Int, goingOn line: Character? = nil, only path: String? = nil, among paths: [String] = [], isInside: Bool? = nil) {
        self.number = number
        next = page.next
        isPart = page.truncated
        cut = page.cut
        if page.next != nil, !page.body.hasSuffix("\n") {
            opens = page.body.lastIndex(of: "\n").flatMap { page.body[$0...].dropFirst().first } ?? line ?? page.body.first
        }
        if page.diff {
            // A page from the middle has no header. What comes before it is said by `from`.
            let diff = DiffRows(page.body, from: isInside ?? (number > 1) ? page.from : nil, goingOn: line, only: path, among: paths)
            content = .diff(diff)
            if path != nil {
                isElsewhere = diff.parts.isEmpty
                // Another file comes behind it. Then this one is complete, whatever becomes of the other.
                if !isElsewhere, !diff.isLast { (next, isPart) = (nil, false) }
                cut = cut && (diff.isFirst && number > 1 || next != nil)
            }
        } else {
            let text = OutputText.clean(page.body, isPage: number > 1 || page.next != nil), first = page.from?.line ?? 1
            content = .output(text)
            // Nothing in it says whose it is.
            isElsewhere = path != nil
            tail = page.tail.map { OutputText.clean($0) }.flatMap { $0.isEmpty ? nil : $0 }
            lines = first...first + text.utf8.reduce(0) { $0 + ($1 == 10 ? 1 : 0) }
        }
    }

    var isDiff: Bool { if case .diff = content { return true } else { return false } }

    /// What the copy key takes.
    var source: String {
        switch content {
        case .output(let text): return text
        case .diff(let diff): return diff.source
        }
    }

    /// “第 4001–5200 行”, “Cache.swift，第 131–260 行”
    var facts: String {
        switch content {
        case .output: return Self.range(lines)
        case .diff(let diff):
            guard let first = diff.parts.first else { return "" }
            return [PathWords.parts(first.path).name, first.numbers.map(Self.range), diff.parts.count > 1 ? "还有 \(diff.parts.count - 1) 个文件" : nil]
                .compactMap { $0 }.joined(separator: "，")
        }
    }

    private static func range(_ lines: ClosedRange<Int>) -> String {
        lines.count == 1 ? "第 \(lines.lowerBound) 行" : "第 \(lines.lowerBound)–\(lines.upperBound) 行"
    }

    var note: String? {
        if isPart, next == nil { return "Mac 的记录到这里为止，后面的没有留下" }
        return cut ? "有一行很长，分在两页" : nil
    }
}

/// Turns the pages of one body. No more than two of them are in memory: the one on the
/// screen, and the first one when the row has it, otherwise the one before the last turn.
/// For the others it knows where they begin. When only one file was asked for, the pages
/// without it are left out, and only the others count.
@MainActor @Observable final class PageTurner {
    enum Phase: Equatable {
        case resting, turning(Int), failed(Int, String)
        /// The file that was asked for is nowhere in it.
        case missing
    }

    let text: PagedText
    private(set) var page: ShownPage?
    private(set) var phase = Phase.resting
    /// The body had changed, so it began again.
    private(set) var restarted = false
    var showsEnd = false
    /// The end of the output. It came with the first page and stays.
    private(set) var tail: String?
    @ObservationIgnored private var other: ShownPage?
    /// What the row had, as long as the body is the same.
    @ObservationIgnored private var first: ShownPage?
    @ObservationIgnored private var starts: [(token: String?, line: Character?)] = [(nil, nil)]
    /// The last page with the file that was asked for, once all the others were looked through.
    @ObservationIgnored private var last: Int?
    @ObservationIgnored private var task: Task<Void, Never>?

    init(_ text: PagedText) {
        self.text = text
        first = text.first
        if let first { show(first) }
    }

    var hasNext: Bool { page?.next != nil }
    /// Known once the last page has been seen.
    var count: Int? { page.flatMap { $0.next == nil ? $0.number : nil } }
    var isPaged: Bool { hasNext || last != nil || (page?.number ?? 1) > 1 }
    #if DEBUG
    var held: Int { Set([page, other, first].compactMap { $0?.number }).count }
    #endif

    private func show(_ new: ShownPage) {
        if first != nil { other = first } else if let page, page.number != new.number { other = page }
        page = new
        if new.number == last { page?.next = nil }
        tail = new.tail ?? tail
        if new.number == starts.count, let next = page?.next { starts.append((next, new.opens)) }
        phase = .resting
    }

    func turn(to number: Int, in chat: Conversation) {
        guard number >= 1, number <= starts.count, page?.number != number else { return }
        if case .turning = phase { return }
        restarted = false
        showsEnd = false
        if let other, other.number == number { return show(other) }
        fetch(number, chat)
    }

    private func fetch(_ number: Int, _ chat: Conversation) {
        phase = .turning(number)
        let item = text.item, path = text.path, paths = item.files?.map(\.path) ?? [], start = starts[number - 1]
        task = Task {
            do {
                let raw: BodyPage
                if chat.pagesBodies { raw = try await chat.page(of: item, after: start.token) } else {
                    let whole = try await chat.detail(item)
                    raw = BodyPage(body: whole.body, diff: whole.diff, truncated: whole.truncated)
                }
                // Not while a finger moves.
                let new = await Task.detached(priority: .userInitiated) {
                    ShownPage(raw, number: number, goingOn: start.line, only: path, among: paths, isInside: start.token != nil)
                }.value
                guard !Task.isCancelled else { return }
                guard new.isElsewhere else { return show(new) }
                if let next = new.next {
                    starts[number - 1] = (next, new.opens)
                    return fetch(number, chat)
                }
                guard page != nil else { phase = .missing; return }
                // It has ended before.
                starts.removeLast()
                page?.next = nil
                (last, phase) = (number - 1, .resting)
            } catch {
                guard !Task.isCancelled else { return }
                // Another body than the one that was begun: from its beginning.
                if case LinkIssue.outdated = error, start.token != nil {
                    (starts, page, other, first, tail, last, restarted) = ([(nil, nil)], nil, nil, nil, nil, nil, true)
                    fetch(1, chat)
                } else { phase = .failed(number, error.localizedDescription) }
            }
        }
    }

    func again(in chat: Conversation) {
        if case .failed(let number, _) = phase { fetch(number, chat) }
    }

    func stop() { task?.cancel() }
}

// MARK: - On the screen

/// A long output or diff, one page after the other.
struct PagesPanel: View {
    let chat: Conversation
    @Binding var wraps: Bool
    @Binding var rawDiff: Bool
    let quote: (String) -> Void
    @State private var turner: PageTurner
    /// Only for what takes longer than a moment.
    @State private var isSlow = false
    @Environment(AppModel.self) private var app
    @Environment(\.dynamicTypeSize) private var type

    init(text: PagedText, chat: Conversation, wraps: Binding<Bool>, rawDiff: Binding<Bool>, quote: @escaping (String) -> Void) {
        self.chat = chat
        _wraps = wraps
        _rawDiff = rawDiff
        self.quote = quote
        _turner = State(initialValue: PageTurner(text))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let page = turner.page {
                let end = turner.showsEnd ? turner.tail : nil
                ReaderBar(facts: end.map { "最后 \($0.split(separator: "\n", omittingEmptySubsequences: false).count) 行" } ?? facts(page),
                          copy: end ?? page.source, copyLabel: end != nil ? "复制结尾" : isPaged ? "复制这一页" : page.isPart ? "复制收到的部分" : "全部复制", wraps: $wraps) {
                    if page.isDiff { DiffMode(raw: $rawDiff) }
                    if turner.tail != nil {
                        Button { turner.showsEnd.toggle() } label: {
                            Text(turner.showsEnd ? "回到这页" : "看结尾").role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch).padding(.horizontal, Space.xs)
                        }
                        .buttonStyle(.fade).accessibilityIdentifier("pagesEnd")
                    }
                }
                Group {
                    if let end { TextReader(source: end, style: .output, wraps: wraps, quote: quote, showsEnd: true) }
                    else {
                        switch page.content {
                        case .output(let text): TextReader(source: text, style: .output, wraps: wraps, quote: quote)
                        case .diff(let diff):
                            if rawDiff { TextReader(source: page.source, style: .code("diff"), wraps: wraps, quote: quote) }
                            else if diff.rows.isEmpty { words("没有可以显示的改动") }
                            else { DiffPage(diff: diff, wraps: wraps) }
                        }
                    }
                }
                // Another page begins at its top.
                .id(turner.showsEnd ? 0 : page.number)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                if isPaged {
                    if end == nil, let note = page.note { Text(note).role(.note).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).padding(.vertical, Space.s).accessibilityIdentifier("pagesNote") }
                    bar(page)
                }
            } else { waiting }
        }
        .onAppear { turner.turn(to: 1, in: chat) }
        .onChange(of: turner.page?.number) { old, number in
            if old != nil, let page = turner.page { AccessibilityNotification.Announcement("第 \(page.number) 页，\(page.facts)").post() }
        }
        .onDisappear { turner.stop() }
        .task(id: turner.phase) {
            isSlow = false
            try? await Task.sleep(for: .milliseconds(400))
            if !Task.isCancelled { isSlow = true }
        }
    }

    private var isPaged: Bool { turner.isPaged }

    private func facts(_ page: ShownPage) -> String {
        guard !isPaged, case .diff(let diff) = page.content else { return isPaged ? page.facts : "\(page.lines.count) 行" + part(page) }
        return "新增 \(diff.added) 行，删除 \(diff.deleted) 行" + part(page)
    }

    private func part(_ page: ShownPage) -> String { page.isPart ? "，太长，这里只有一部分" : "" }

    @ViewBuilder private var waiting: some View {
        if turner.phase == .missing {
            words("没有收到这个文件的改动，可以在 Mac 上看").frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).accessibilityIdentifier("pagesMissing")
        } else if case .failed(_, let reason) = turner.phase {
            VStack(alignment: .leading, spacing: Space.m) {
                words(app.canAct ? reason : "没有连上 Mac，连上后再试")
                Button("再试一次") { turner.again(in: chat) }.buttonStyle(.pill(.raised)).frame(maxWidth: 220).accessibilityIdentifier("pagesAgain")
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else { words("正在取内容").opacity(isSlow ? 1 : 0).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading) }
    }

    private func words(_ text: String) -> some View {
        Text(text).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true).padding(.vertical, Space.m)
    }

    /// Backwards, where this is, forwards. The middle also says what is going on, so nothing moves.
    private func bar(_ page: ShownPage) -> some View {
        HStack(spacing: Space.s) {
            key("上一页", "chevron.left", id: "pagesBack", isOn: page.number > 1) { Haptic.tick.play(); turner.turn(to: page.number - 1, in: chat) }
            Text(place(page)).role(.note).monospacedDigit().foregroundStyle(isFailed ? Tone.bad : Tone.dim).multilineTextAlignment(.center)
                .frame(maxWidth: .infinity).accessibilityIdentifier("pagesPlace")
            key("下一页", "chevron.right", id: "pagesNext", isOn: turner.hasNext) { Haptic.tick.play(); turner.turn(to: page.number + 1, in: chat) }
        }
        .padding(.top, Space.s).hairline(.top)
    }

    private var isFailed: Bool { if case .failed = turner.phase { return true } else { return false } }

    private func place(_ page: ShownPage) -> String {
        switch turner.phase {
        case .failed: return app.canAct ? "没有取到，再点一次" : "没有连上 Mac"
        case .turning(let number) where isSlow: return "正在取第 \(number) 页"
        default:
            if turner.restarted { return "内容变了，从头开始" }
            return "第 \(page.number) 页" + (turner.count.map { "，共 \($0) 页" } ?? "")
        }
    }

    private func key(_ title: String, _ symbol: String, id: String, isOn: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Group {
                if type.isAccessibilitySize { Image(systemName: symbol).font(.system(size: 19, weight: .semibold)) } else { Text(title).role(.liveStrong) }
            }
            .foregroundStyle(isOn ? Tone.ink : Tone.quiet.opacity(0.6)).padding(.horizontal, Space.l)
            .frame(minWidth: 84, minHeight: Size.touch).background(Tone.raised.opacity(isOn ? 1 : 0.5), in: Capsule())
        }
        .buttonStyle(.fade).disabled(!isOn).accessibilityLabel(title).accessibilityIdentifier(id)
    }
}

import SwiftUI

/// One picture of the conversation: which item, which of its pictures, and its size in pixels.
struct Shot: Identifiable, Equatable, Sendable {
    let item: FeedItem.ID
    let number: Int
    let w: Int
    let h: Int
    /// Not from the record: a reply names this file on the Mac. Nobody knows its shape before it is there.
    var path: String?
    var id: String { "\(item)/\(path ?? String(number))" }
    /// Written as a whole path. A bare name can mean something that does not exist, so it only shows when it does.
    var isCertain: Bool { path.map { $0.hasPrefix("/") || $0.hasPrefix("~") || $0.lowercased().hasPrefix("file:") } ?? true }

    init(item: FeedItem.ID, number: Int, w: Int, h: Int) { (self.item, self.number, self.w, self.h) = (item, number, w, h) }
    init(item: FeedItem.ID, path: String) { (self.item, number, w, h, self.path) = (item, 0, 4, 3, path) }
    var shape: CGFloat { CGFloat(w) / CGFloat(max(1, h)) }

    static func all(_ items: [FeedItem]) -> [Shot] {
        items.flatMap { item in (item.pictures ?? []).enumerated().map { Shot(item: item.id, number: $0.offset, w: $0.element.w, h: $0.element.h) } }
    }

    /// The place of a single one, and of one among others. Very long pictures are cut there, never in the viewer.
    var alone: CGSize {
        let shape = min(3, max(0.45, shape)), height = min(240, 300 / shape)
        return CGSize(width: (height * shape).rounded(), height: height.rounded())
    }
    var among: CGSize { CGSize(width: (Self.row * min(1.8, max(0.5, shape))).rounded(), height: Self.row) }
    static let row: CGFloat = 132

    /// One that is named: always as high, so that nothing below it moves when it comes.
    static func named(_ image: CGImage?) -> CGSize {
        let height: CGFloat = 188, shape = image.map { CGFloat($0.width) / CGFloat(max(1, $0.height)) } ?? 4 / 3
        return CGSize(width: (height * min(1.6, max(0.45, shape))).rounded(), height: height)
    }
}

/// Fetches pictures from the Mac, three at a time. What was asked for last comes first: that is what is in sight.
@MainActor enum ShotLine {
    private static var busy = 0
    private static var waiting: [CheckedContinuation<Void, Never>] = []
    private static let most = 3

    private static let small = PrivateCache<CGImage>("shots", limit: 160)
    private static let full = PrivateCache<Data>("shotsFull", limit: 12)

    /// By generation: a new one may use the same id for something else.
    private static func key(_ shot: Shot, _ chat: Conversation) -> String { "\(chat.id) \(chat.request.gen ?? "") \(shot.id)" }
    static func known(_ shot: Shot, in chat: Conversation) -> CGImage? { small[key(shot, chat)] }

    static func picture(_ shot: Shot, in chat: Conversation, side: CGFloat) async throws -> CGImage {
        let key = key(shot, chat), epoch = Purge.epoch
        if let known = small[key] { return known }
        let data = try await turn { try await fetch(shot, chat, .small) }
        guard let image = await Task.detached(priority: .userInitiated, operation: { PictureRules.small(data, side: side) }).value else { throw LinkIssue.unavailable }
        small.keep(image, for: key, since: epoch)
        return image
    }

    static func bytes(_ shot: Shot, in chat: Conversation) async throws -> Data {
        let key = key(shot, chat), epoch = Purge.epoch
        if let known = full[key] { return known }
        let data = try await turn { try await fetch(shot, chat, .full) }
        full.keep(data, for: key, since: epoch)
        return data
    }

    private static func fetch(_ shot: Shot, _ chat: Conversation, _ size: PictureSize) async throws -> Data {
        if let path = shot.path { return try await chat.picture(at: path, size) }
        return try await chat.picture(shot.item, shot.number, size)
    }

    private static func turn<Value>(_ work: () async throws -> Value) async throws -> Value {
        if busy >= most { await withCheckedContinuation { waiting.append($0) } } else { busy += 1 }
        defer { if let next = waiting.popLast() { next.resume() } else { busy -= 1 } }
        // It has left the screen meanwhile.
        try Task.checkCancellation()
        return try await work()
    }
}

/// The pictures of a message or of a few steps, below it. One shows its own shape. More of them
/// stand in a row that moves sideways and begins at its end, where the newest one is.
struct PictureStrip: View {
    let shots: [Shot]
    let chat: Conversation
    var side: HorizontalAlignment = .leading
    @State private var shown: Shot?

    var body: some View {
        Group {
            if shots.count == 1 { tile(shots[0], 1, shots[0].path == nil ? shots[0].alone : nil) }
            else if shots.count < 5 { ViewThatFits(in: .horizontal) { row; strip } }
            else { strip }
        }
        .frame(maxWidth: .infinity, alignment: side == .leading ? .leading : .trailing)
        .fullScreenCover(item: $shown) { first in
            PictureViewer(pages: shots.map { shot in
                PictureViewer.Page(id: shot.id, first: { ShotLine.known(shot, in: chat) }, data: { try await ShotLine.bytes(shot, in: chat) })
            }, first: first.id)
        }
    }

    private var row: some View {
        HStack(spacing: Space.s) { ForEach(Array(shots.enumerated()), id: \.element.id) { tile($0.element, $0.offset + 1, $0.element.path == nil ? $0.element.among : nil) } }
    }

    private var strip: some View {
        ScrollView(.horizontal) {
            LazyHStack(spacing: Space.s) { ForEach(Array(shots.enumerated()), id: \.element.id) { tile($0.element, $0.offset + 1, $0.element.path == nil ? $0.element.among : nil) } }
        }
        .scrollIndicators(.hidden).defaultScrollAnchor(shots.first?.path == nil ? .trailing : .leading).frame(height: shots.first?.path == nil ? Shot.row : Shot.named(nil).height)
        .clipShape(RoundedRectangle.soft(Radius.option))
        .accessibilityIdentifier("pictureStrip")
    }

    private func tile(_ shot: Shot, _ number: Int, _ size: CGSize?) -> some View {
        PictureTile(shot: shot, chat: chat, fixed: size) { shown = shot }
            .accessibilityLabel(shots.count == 1 ? "图片" : "第 \(number) 张图片，共 \(shots.count) 张").accessibilityHint("放大")
            .accessibilityIdentifier("picture-\(shot.id)")
    }
}

private struct PictureTile: View {
    let shot: Shot
    let chat: Conversation
    /// Nil for one that is named: its own shape decides.
    let fixed: CGSize?
    let open: () -> Void
    @Environment(AppModel.self) private var app
    @Environment(\.displayScale) private var scale
    @State private var image: CGImage?
    @State private var problem: Problem?
    @State private var tries = 0

    private enum Problem: Equatable {
        case line, file(WebFileProblem)
        var words: String {
            switch self {
            case .line, .file(.failed), .file(.lost): return "没有取到，再试一次"
            case .file(.access): return "Mac 还没允许读取这个文件夹"
            case .file(.missing): return "Mac 上已经没有这张图"
            case .file(.outside), .file(.kind): return "这张图手机看不了"
            }
        }
    }

    private struct Wish: Equatable { var id: String; var gen: String?; var canAsk: Bool; var tries: Int }

    var body: some View {
        let image = image ?? ShotLine.known(shot, in: chat), size = fixed ?? Shot.named(image)
        // A bare name in a sentence may be no file at all. It takes no room before it is there.
        let isHidden = image == nil && !shot.isCertain
        Button { tapped(image) } label: {
            Tone.raised.overlay {
                if let image {
                    // A drawing or a chart is shown whole, a screenshot fills its place.
                    Image(decorative: image, scale: scale).resizable().aspectRatio(contentMode: shot.path == nil ? .fill : .fit)
                        .allowsHitTesting(false).transition(.opacity)
                } else {
                    VStack(spacing: 6) {
                        Image(systemName: problem == .file(.access) ? "lock" : "photo").font(.system(.body, weight: .medium))
                        if let problem, size.width > 80 { Text(problem.words).role(.note).multilineTextAlignment(.center).padding(.horizontal, Space.m) }
                    }
                    .foregroundStyle(Tone.quiet)
                }
            }
            .frame(width: size.width, height: size.height)
            .clipShape(RoundedRectangle.soft(Radius.option))
            .overlay { RoundedRectangle.soft(Radius.option).strokeBorder(Tone.ink.opacity(0.08), lineWidth: 1) }
            .contentShape(Rectangle())
            .padding(.top, shot.path == nil ? 0 : Space.m)
        }
        .buttonStyle(FadeStyle(pressed: 0.8))
        .accessibilityValue(image != nil ? "" : problem?.words ?? "正在取")
        .frame(width: isHidden ? 0 : nil, height: isHidden ? 0 : nil).opacity(isHidden ? 0 : 1).accessibilityHidden(isHidden)
        .task(id: Wish(id: shot.id, gen: chat.request.gen, canAsk: app.canAct(chat.id), tries: tries)) {
            guard self.image == nil, ShotLine.known(shot, in: chat) == nil, app.canAct(chat.id) else { return }
            do {
                // Long enough that the shorter side fills the place.
                let size = fixed ?? CGSize(width: 300, height: 188)
                let long = max(size.width, size.height) * scale * max(1, max(shot.shape / (size.width / size.height), (size.width / size.height) / shot.shape))
                let new = try await ShotLine.picture(shot, in: chat, side: min(1400, long))
                Motion.strip.run { self.image = new }
            } catch is CancellationError {
            } catch LinkIssue.disconnected, LinkIssue.outdated {
                // It is asked for again with the next connection or generation.
            } catch let reason as WebFileProblem { problem = .file(reason)
            } catch { problem = .line }
        }
    }

    private func tapped(_ image: CGImage?) {
        guard image == nil else { return open() }
        guard let problem else { return }
        if problem == .file(.access) { app.toaster.show("在 Mac 上点“允许”，或在 Mac 的系统设置 → 隐私与安全性 → 文件和文件夹里打开 Herdr Link", in: .session) }
        self.problem = nil
        tries += 1
    }
}

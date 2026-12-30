import QuickLook
import SwiftUI
import UniformTypeIdentifiers

extension Attachment {
    enum Preview: Equatable { case open(URL), missing, unsupported }

    /// The same copies qualify for Quick Look on the shelf and in the conversation.
    @MainActor func preview(at url: URL) -> Preview {
        let type = UTType(filenameExtension: url.pathExtension)
        guard !isPicture, isPDF || type?.conforms(to: .text) == true || type?.conforms(to: .compositeContent) == true
                || ["doc", "docx", "xls", "xlsx", "ppt", "pptx"].contains(url.pathExtension.lowercased()) else { return .unsupported }
        guard FileManager.default.isReadableFile(atPath: url.path) else { return .missing }
        return QLPreviewController.canPreview(url as NSURL) ? .open(url) : .unsupported
    }
}

/// The chosen files above the text, in the same glass as the editor. The editor
/// itself never changes its place in the tree, so neither caret nor Pinyin is lost.
struct FileShelf: ViewModifier {
    let id: SessionID
    /// A request is open. What is chosen goes with the message after it.
    let waits: Bool
    @Binding var height: CGFloat
    @Environment(AppModel.self) private var app
    @State private var shown: Attachment?
    @State private var document: URL?

    func body(content: Content) -> some View {
        let desk = app.store.of(id).desk, files = app.store.files(in: id), reading = desk.reading[id] ?? []
        let note = desk.notes[id], problem = files.lazy.compactMap { desk.problems[$0.id]?.words }.first
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 0) {
                if let note {
                    HStack(alignment: .firstTextBaseline, spacing: 0) {
                        words(note, bad: true).accessibilityIdentifier("fileNote")
                        Spacer(minLength: 0)
                        Button { Motion.strip.run { desk.clearNote(id) } } label: {
                            Image(systemName: "xmark").font(.system(size: 12, weight: .bold)).foregroundStyle(Tone.dim).frame(width: Size.touch, height: Size.touch).contentShape(Rectangle())
                        }
                        .buttonStyle(.fade).padding(.vertical, -10).accessibilityLabel("知道了").accessibilityIdentifier("fileNoteClose")
                    }
                } else if let problem { words(problem, bad: true) } else if waits, !files.isEmpty { words("先处理上面的请求，文件会留着") }
                if !files.isEmpty || !reading.isEmpty { tiles(files, reading) }
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
            content
        }
        .motion(.strip, value: files.map(\.id) + reading.map(\.id) + [note ?? "", problem ?? ""])
        .looksAt($shown, of: files)
        .quickLookPreview($document)
        .onChange(of: note) { if let note { UIAccessibility.post(notification: .announcement, argument: note) } }
    }

    private func words(_ text: String, bad: Bool = false) -> some View {
        Text(text).role(.note).foregroundStyle(bad ? Tone.bad : Tone.dim).fixedSize(horizontal: false, vertical: true)
            .padding(.leading, Space.m).padding(.trailing, Space.s).padding(.top, Space.m)
    }

    private func tiles(_ files: [Attachment], _ reading: [FileDesk.Waiting]) -> some View {
        // A file keeps its place when it has been read.
        let desk = app.store.of(id).desk
        let places = (files.map { ($0.id, Optional($0), $0.isPicture) } + reading.map { ($0.id, nil, $0.isPicture) })
            .sorted { desk.position($0.0, in: id) < desk.position($1.0, in: id) }
        return ScrollView(.horizontal) {
            HStack(spacing: 0) {
                ForEach(Array(places.enumerated()), id: \.element.0) { index, place in
                    FileTile(file: place.1, isPicture: place.2, place: (index + 1, places.count), look: { file in
                        if file.isPicture { shown = file; return }
                        switch file.preview(at: app.store.of(id).place(of: file)) {
                        case .open(let url): document = url
                        case .missing: app.toaster.show("手机上已没有这个文件", in: .session)
                        case .unsupported: app.toaster.show("手机上不能预览这个文件", in: .session)
                        }
                    }) { desk.remove(place.0, from: id) }
                        .transition(.opacity)
                }
            }
            .padding(.horizontal, Space.xs)
        }
        .scrollIndicators(.hidden).scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .accessibilityElement(children: .contain).accessibilityIdentifier("fileShelf")
    }
}

/// One file on the shelf. nil: it is still being read.
private struct FileTile: View {
    let file: Attachment?
    let isPicture: Bool
    let place: (Int, Int)
    let look: (Attachment) -> Void
    let remove: () -> Void
    @Environment(AppModel.self) private var app
    @ScaledMetric(relativeTo: .footnote) private var wide: CGFloat = 160

    private static let side: CGFloat = 72

    var body: some View {
        let desk = app.current.desk, problem = file.flatMap { desk.problems[$0.id] }, part = file.map { desk.progress[$0.id] } ?? 0
        Button {
            guard let file else { return }
            if problem != nil { desk.again([file.id]) } else { look(file) }
        } label: {
            Group {
                if isPicture { SmallPicture(file: file, side: Self.side).frame(width: Self.side, height: Self.side) }
                else { FileName(name: file?.name ?? "", size: file?.size).padding(.horizontal, Space.m).frame(width: min(wide, 240)).frame(minHeight: Self.side).background(Tone.ink.opacity(0.08)) }
            }
            .overlay { cover(problem, part) }
            .clipShape(RoundedRectangle.soft(Radius.code))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label).accessibilityValue(state(problem, part)).accessibilityIdentifier("file-\(place.0)")
        // The key in the corner gets its 44 points here, and never the middle of the picture.
        .padding(.top, Space.s).padding(.trailing, Space.m).padding(.leading, Space.xs).padding(.bottom, 2)
        .overlay(alignment: .topTrailing) {
            Button(action: remove) {
                Image(systemName: "xmark").font(.system(size: 9, weight: .heavy)).foregroundStyle(Tone.ground)
                    .frame(width: 20, height: 20).background(Tone.ink, in: Circle()).padding(.trailing, Space.xs)
                    .frame(width: Size.touch, height: Size.touch, alignment: .topTrailing).contentShape(Rectangle())
            }
            .buttonStyle(.fade).accessibilityLabel("移除" + label).accessibilityIdentifier("removeFile-\(place.0)")
        }
        .accessibilityElement(children: .contain)
    }

    private func cover(_ problem: FileDesk.Problem?, _ part: Double?) -> some View {
        ZStack {
            if problem != nil {
                Color.black.opacity(0.62)
                VStack(spacing: 2) {
                    Image(systemName: "arrow.clockwise").font(.system(size: 15, weight: .bold))
                    Text("再试一次").font(.caption2.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.5).padding(.horizontal, 3)
                }
                .foregroundStyle(.white)
            } else if let part {
                Color.black.opacity(0.4)
                Ring(part: part)
            }
        }
        .animation(.easeOut(duration: 0.2), value: part == nil)
    }

    private var label: String { isPicture || file == nil ? "第 \(place.0) 个，图片" : file?.name ?? "文件" }

    private func state(_ problem: FileDesk.Problem?, _ part: Double?) -> String {
        if let problem { return problem.words + "，点一下再试一次" }
        if file == nil { return "正在读取" }
        return part.map { "已上传 \(Int($0 * 100))%" } ?? (file?.token == nil ? "连上后上传" : "已就绪")
    }
}

private struct Ring: View {
    let part: Double
    var body: some View {
        ZStack {
            Circle().stroke(.white.opacity(0.3), lineWidth: 3)
            Circle().trim(from: 0, to: max(0.04, part)).stroke(.white, style: StrokeStyle(lineWidth: 3, lineCap: .round)).rotationEffect(.degrees(-90))
        }
        .frame(width: 24, height: 24).animation(.linear(duration: 0.2), value: part)
    }
}

/// Name and size of anything that is not a picture.
private struct FileName: View {
    let name: String
    var size: Int?
    var body: some View {
        HStack(spacing: Space.s) {
            Image(systemName: "doc").font(.system(.body, weight: .medium)).foregroundStyle(Tone.dim)
            VStack(alignment: .leading, spacing: 0) {
                Text(name).role(.note).foregroundStyle(Tone.ink).lineLimit(2).truncationMode(.middle)
                if let size { Text(FileRules.words(size)).font(.caption2).monospacedDigit().foregroundStyle(Tone.dim).lineLimit(1) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// Read once in the size of its place, on another thread, and kept as long as the app runs.
private struct SmallPicture: View {
    let file: Attachment?
    let side: CGFloat
    @Environment(AppModel.self) private var app
    @Environment(\.displayScale) private var scale
    @State private var image: CGImage?

    private static let cache = PrivateCache<CGImage>("pictures", limit: 80)
    private var key: String { "\(file?.id ?? "") \(Int(side))" }

    var body: some View {
        // The picture fills its place without deciding how large that is. What is cut
        // off would still take the finger, also from the key of its neighbour.
        Tone.raised.overlay {
            if let image = image ?? Self.cache[key] { Image(decorative: image, scale: scale).resizable().scaledToFill().allowsHitTesting(false) }
        }
        .clipped()
        .task(id: key) {
            guard let file, Self.cache[key] == nil else { return }
            let url = app.store.place(of: file), epoch = Purge.epoch, shape = file.shape ?? 1
            // Long enough that the shorter side fills the place, also of a long page.
            let length = side * scale * min(6, max(shape, 1 / max(shape, 0.01)))
            guard let small = await Task.detached(priority: .userInitiated, operation: { PictureRules.small(url, side: length) }).value else { return }
            Self.cache.keep(small, for: key, since: epoch)
            image = small
        }
    }
}

// MARK: - In the conversation

/// The files of a sent message, above its words. One picture shows its own shape.
struct SentShelf: View {
    let files: [Attachment]
    let names: [String]
    let store: AppStore
    @Environment(AppModel.self) private var app
    @State private var shown: Attachment?

    var body: some View {
        let pictures = files.filter(\.isPicture), rest = files.filter { !$0.isPicture }
        VStack(alignment: .trailing, spacing: 6) {
            if pictures.count == 1, let file = pictures.first {
                let shape = min(2, max(0.5, file.shape ?? 1))
                picture(file, 1, shape < 1 ? CGSize(width: 180 * shape, height: 180) : CGSize(width: 180, height: 180 / shape))
            } else {
                ForEach(Array(stride(from: 0, to: pictures.count, by: 3)), id: \.self) { start in
                    HStack(spacing: 6) {
                        ForEach(Array(pictures[start..<min(start + 3, pictures.count)].enumerated()), id: \.element.id) { index, file in
                            picture(file, start + index + 1, CGSize(width: 84, height: 84))
                        }
                    }
                }
            }
            if !rest.isEmpty || !names.isEmpty { SentNames(names: FileMarks.names(names, beside: files), files: rest, store: store) }
        }
        .looksAt($shown, of: files)
    }

    private func picture(_ file: Attachment, _ number: Int, _ size: CGSize) -> some View {
        Button { shown = file } label: {
            SmallPicture(file: file, side: min(size.width, size.height)).frame(width: size.width, height: size.height)
                .overlay {
                    if let part = app.current.desk.progress[file.id] {
                        Color.black.opacity(0.4)
                        Ring(part: part)
                    }
                }
                .clipShape(RoundedRectangle.soft(Radius.option))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityLabel("第 \(number) 张图片").accessibilityHint("放大").accessibilityIdentifier("sentPicture-\(number)")
    }
}

/// Files that are no pictures, also those that the phone never had.
struct SentNames: View {
    let names: [String]
    var files: [Attachment] = []
    let store: AppStore
    @State private var document: URL?
    @State private var missing: Set<URL> = []

    var body: some View {
        ForEach(Array(names.enumerated()), id: \.offset) { index, name in
            let file = files.indices.contains(index) ? files[index] : nil
            let preview = file.map { $0.preview(at: store.place(of: $0)) } ?? .missing
            let label = Label {
                VStack(alignment: .leading, spacing: 0) {
                    Text(name).lineLimit(2).truncationMode(.middle)
                    if preview == .missing { Text("手机上没有副本") }
                }
            } icon: { Image(systemName: "doc") }
                .role(.note).foregroundStyle(Tone.dim)
                .padding(.horizontal, Space.m).padding(.vertical, 6).background(Tone.raised.opacity(0.6), in: RoundedRectangle.soft(15))
            if case .open(let url) = preview, !missing.contains(url) {
                Button {
                    if FileManager.default.isReadableFile(atPath: url.path) { document = url }
                    else { missing.insert(url) }
                } label: { label }
                .buttonStyle(.fade).accessibilityHint(file?.isPDF == true ? "打开 PDF" : "打开文件").accessibilityIdentifier("sentFile")
            } else { label.accessibilityIdentifier("sentFile") }
        }
        .padding(.leading, 48)
        .quickLookPreview($document)
    }
}

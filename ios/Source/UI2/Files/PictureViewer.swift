import SwiftUI

extension View {
    /// The pictures of one message over the whole screen, beginning with the one that was tapped.
    func looksAt(_ shown: Binding<Attachment?>, of files: [Attachment]) -> some View { modifier(LooksAtFiles(shown: shown, files: files)) }
}

private struct LooksAtFiles: ViewModifier {
    @Binding var shown: Attachment?
    let files: [Attachment]
    @Environment(AppModel.self) private var app

    func body(content: Content) -> some View {
        content.fullScreenCover(item: $shown) { first in
            PictureViewer(pages: files.filter(\.isPicture).map { file in
                let url = app.store.place(of: file)
                return PictureViewer.Page(id: file.id, first: { nil }, data: { try await Task.detached(priority: .userInitiated) { try Data(contentsOf: url) }.value })
            }, first: first.id)
        }
    }
}

/// A picture on its way to another app, made when it is really wanted.
private struct PictureExport: Transferable {
    let data: @Sendable () async throws -> Data
    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .jpeg) { export in
            let data = try await export.data()
            // Others take a JPEG everywhere. One that is none becomes one.
            if data.starts(with: [0xFF, 0xD8]) { return data }
            guard let new = UIImage(data: data)?.jpegData(compressionQuality: 0.92) else { throw LinkIssue.unavailable }
            return new
        }
        .suggestedFileName("图片.jpg")
    }
}

/// Black, and nothing but the picture and a way back. Two fingers or two taps make
/// it larger, pulling it down closes it.
struct PictureViewer: View {
    struct Page: Identifiable {
        let id: String
        /// What is there at once, until the large one has come.
        let first: @MainActor () -> CGImage?
        let data: @MainActor @Sendable () async throws -> Data
    }

    let pages: [Page]
    /// The one that was tapped.
    let first: Page.ID
    @State private var at: Page.ID?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        // A page is as wide as the screen, also where the clock stands beside it.
        GeometryReader { proxy in
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    LazyHStack(spacing: 0) {
                        ForEach(Array(pages.enumerated()), id: \.element.id) { index, page in
                            PicturePage(page: page, label: "第 \(index + 1) 张，共 \(pages.count) 张") { dismiss() }
                                .frame(width: proxy.size.width, height: proxy.size.height)
                        }
                    }
                    .scrollTargetLayout()
                }
                .scrollTargetBehavior(.paging).scrollPosition(id: $at).scrollIndicators(.hidden)
                // Before the first picture is drawn. A position that is there from the beginning is not looked at.
                .onAppear { reader.scrollTo(first, anchor: .leading); at = first }
            }
        }
        .background(.black)
        .ignoresSafeArea()
        .overlay(alignment: .bottom) {
            if pages.count > 1, let index = pages.firstIndex(where: { $0.id == at }) {
                Text("\(index + 1) / \(pages.count)").role(.note).monospacedDigit().foregroundStyle(Tone.ink)
                    .padding(.horizontal, Space.m).padding(.vertical, 6).floating(in: Capsule()).accessibilityHidden(true)
            }
        }
        .overlay(alignment: .topTrailing) {
            VStack(spacing: Space.s) {
                IconButton(symbol: "xmark", label: "关闭", id: "closePicture") { dismiss() }.floating(in: Circle(), interactive: true)
                if let page = pages.first(where: { $0.id == at }) {
                    ShareLink(item: PictureExport(data: page.data), preview: SharePreview("图片")) { IconGlyph(symbol: "square.and.arrow.up") }
                        .buttonStyle(.fade).accessibilityLabel("共享或存储").accessibilityIdentifier("sharePicture")
                        .floating(in: Circle(), interactive: true)
                }
            }
            .padding(.trailing, Margin.bar).padding(.top, Space.s)
        }
        .environment(\.colorScheme, .dark)
        .accessibilityAction(.escape) { dismiss() }
    }
}

private struct PicturePage: View {
    let page: PictureViewer.Page
    let label: String
    let close: () -> Void
    @State private var image: CGImage?
    @State private var problem = false
    @State private var isLate = false
    @State private var tries = 0

    var body: some View {
        ZoomedPicture(image: image ?? page.first(), label: label, close: close)
            .overlay {
                if problem {
                    Button { problem = false; tries += 1 } label: {
                        Text("没有取到，再试一次").role(.liveStrong).foregroundStyle(Tone.ink).padding(.horizontal, Space.l).frame(minHeight: Size.touch)
                    }
                    .buttonStyle(.fade).floating(in: Capsule(), interactive: true).accessibilityIdentifier("pictureAgain")
                } else if image == nil, isLate {
                    ProgressView().controlSize(.large).tint(.white).accessibilityLabel("正在取大图")
                }
            }
            .task(id: tries) {
                guard image == nil else { return }
                let late = Task { try? await Task.sleep(for: .milliseconds(500)); if !Task.isCancelled { isLate = true } }
                defer { late.cancel(); isLate = false }
                do {
                    let data = try await page.data()
                    // Large enough for four times the screen, and never as large as a whole photo.
                    guard let new = await Task.detached(priority: .userInitiated, operation: { PictureRules.small(data, side: 4096) }).value else { problem = true; return }
                    image = new
                } catch is CancellationError {
                } catch { problem = true }
            }
    }
}

/// UIKit zooms where the fingers are.
private struct ZoomedPicture: UIViewRepresentable {
    let image: CGImage?
    let label: String
    let close: () -> Void

    func makeUIView(context: Context) -> Zoom {
        let view = Zoom()
        view.picture.isAccessibilityElement = true
        view.picture.accessibilityTraits = .image
        view.picture.accessibilityLabel = label
        return view
    }

    func updateUIView(_ view: Zoom, context: Context) {
        view.close = close
        // The large one takes the place of the small one, also while somebody zooms.
        if view.shown !== image { view.shown = image; view.picture.image = image.map { UIImage(cgImage: $0) } }
    }

    final class Zoom: UIScrollView, UIScrollViewDelegate {
        let picture = UIImageView()
        var shown: CGImage?
        var close: () -> Void = {}
        private var last = CGSize.zero

        init() {
            super.init(frame: .zero)
            picture.contentMode = .scaleAspectFit
            addSubview(picture)
            delegate = self
            maximumZoomScale = 6
            alwaysBounceVertical = true
            contentInsetAdjustmentBehavior = .never
            showsVerticalScrollIndicator = false
            showsHorizontalScrollIndicator = false
            let twice = UITapGestureRecognizer(target: self, action: #selector(tapped))
            twice.numberOfTapsRequired = 2
            addGestureRecognizer(twice)
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }

        override func layoutSubviews() {
            super.layoutSubviews()
            guard bounds.size != last else { return }
            last = bounds.size
            zoomScale = 1
            picture.frame = CGRect(origin: .zero, size: bounds.size)
            contentSize = bounds.size
        }

        @objc private func tapped(_ tap: UITapGestureRecognizer) {
            if zoomScale > 1 { return setZoomScale(1, animated: true) }
            let place = tap.location(in: picture), size = CGSize(width: bounds.width / 2.5, height: bounds.height / 2.5)
            zoom(to: CGRect(x: place.x - size.width / 2, y: place.y - size.height / 2, width: size.width, height: size.height), animated: true)
        }

        func viewForZooming(in scrollView: UIScrollView) -> UIView? { picture }
        func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
            if zoomScale == 1, contentOffset.y < -80 { close() }
        }
    }
}

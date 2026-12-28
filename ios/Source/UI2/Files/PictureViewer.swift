import SwiftUI

extension View {
    /// The pictures of one message over the whole screen, beginning with the one that was tapped.
    func looksAt(_ shown: Binding<Attachment?>, of files: [Attachment]) -> some View {
        fullScreenCover(item: shown) { PictureViewer(pictures: files.filter(\.isPicture), first: $0.id) }
    }
}

/// Black, and nothing but the picture and a way back. Two fingers or two taps make
/// it larger, pulling it down closes it.
private struct PictureViewer: View {
    let pictures: [Attachment]
    /// The one that was tapped.
    let first: Attachment.ID
    @State private var at: Attachment.ID?
    @Environment(\.dismiss) private var dismiss
    @Environment(AppModel.self) private var app

    var body: some View {
        // A page is as wide as the screen, also where the clock stands beside it.
        GeometryReader { proxy in
            ScrollViewReader { reader in
                ScrollView(.horizontal) {
                    HStack(spacing: 0) {
                        ForEach(Array(pictures.enumerated()), id: \.element.id) { index, file in
                            ZoomedPicture(url: app.store.place(of: file), label: "第 \(index + 1) 张，共 \(pictures.count) 张") { dismiss() }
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
            if pictures.count > 1, let index = pictures.firstIndex(where: { $0.id == at }) {
                Text("\(index + 1) / \(pictures.count)").role(.note).monospacedDigit().foregroundStyle(Tone.ink)
                    .padding(.horizontal, Space.m).padding(.vertical, 6).floating(in: Capsule()).accessibilityHidden(true)
            }
        }
        .overlay(alignment: .topTrailing) {
            IconButton(symbol: "xmark", label: "关闭", id: "closePicture") { dismiss() }
                .floating(in: Circle(), interactive: true).padding(.trailing, Margin.bar).padding(.top, Space.s)
        }
        .environment(\.colorScheme, .dark)
        .accessibilityAction(.escape) { dismiss() }
    }
}

/// UIKit zooms where the fingers are.
private struct ZoomedPicture: UIViewRepresentable {
    let url: URL
    let label: String
    let close: () -> Void

    func makeUIView(context: Context) -> Zoom {
        let view = Zoom()
        view.close = close
        view.picture.isAccessibilityElement = true
        view.picture.accessibilityTraits = .image
        view.picture.accessibilityLabel = label
        Task {
            // Large enough for four times the screen, and never as large as a whole photo.
            guard let image = await Task.detached(priority: .userInitiated, operation: { PictureRules.small(url, side: 4096) }).value else { return }
            view.picture.image = UIImage(cgImage: image)
            view.setNeedsLayout()
        }
        return view
    }

    func updateUIView(_ view: Zoom, context: Context) { view.close = close }

    final class Zoom: UIScrollView, UIScrollViewDelegate {
        let picture = UIImageView()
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

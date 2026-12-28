import SwiftUI

/// One animal. Decorative images are not part of the accessibility tree, the
/// words next to them say the same. Avatar in lists (`cell` 3), next to a title (2) or in the sky.
/// Give it a `beat` when it should take a few steps each time the Mac reports
/// something new. A task that is stuck stands still.
struct AnimalView: View {
    let kind: AgentKind
    let pose: SceneData.Pose
    var cell: CGFloat = 3
    /// Colour of the land, only in the sky: keeps an orange dog visible at sunset.
    var outline: UInt32? = nil
    var fog = false
    var beat = 0
    @State private var other = false
    @State private var lastBeat: Int?
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduced

    static func size(_ cell: CGFloat) -> CGSize {
        CGSize(width: CGFloat(SceneData.columns) * cell, height: CGFloat(SceneData.rows) * cell)
    }

    var body: some View {
        let size = Self.size(cell)
        SpriteView(recipe: .init(figure: .animal(kind, walks && other ? .b : pose), dark: scheme != .light, fog: fog, outline: outline), cell: cell)
            .padding(-cell)
            .frame(width: size.width, height: size.height)
            .task(id: beat) { await walk() }
            .allowsHitTesting(false)
    }

    private var walks: Bool { pose == .a && !reduced }

    private func walk() async {
        // The first appearance is not news. Only a later change makes it walk.
        guard let last = lastBeat else { lastBeat = beat; return }
        guard last != beat else { return }
        lastBeat = beat
        guard walks else { return }
        for _ in 0..<5 {
            other.toggle()
            try? await Task.sleep(for: .milliseconds(270))
            if Task.isCancelled { return }
        }
        other = false
    }
}

/// A small bitmap, enlarged without smoothing by the render server. Not an
/// `Image`, because even decorative ones turn up as unnamed elements for tests
/// and for the accessibility audit.
struct PixelImage: UIViewRepresentable {
    let image: CGImage

    func makeUIView(context: Context) -> UIView {
        let view = UIView()
        view.isUserInteractionEnabled = false
        view.isAccessibilityElement = false
        view.layer.magnificationFilter = .nearest
        view.layer.minificationFilter = .nearest
        view.layer.contentsGravity = .resize
        return view
    }

    func updateUIView(_ view: UIView, context: Context) {
        guard view.layer.contents as! CGImage? !== image else { return }
        // The next pose appears at once and never fades.
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        view.layer.contents = image
        CATransaction.commit()
    }
}

/// A cached bitmap at whole multiples of its pixels, never smoothed.
struct SpriteView: View {
    let recipe: ScenePainter.SpriteRecipe
    var cell: CGFloat
    var body: some View {
        let cells = ScenePainter.cells(recipe.figure)
        if let image = ScenePainter.sprite(recipe) {
            PixelImage(image: image)
                .frame(width: CGFloat(cells.width) * cell, height: CGFloat(cells.height) * cell)
        }
    }
}

/// The workers of one session in a row, for the crew strip. At most 8.
struct FlockView: View {
    let workers: [Worker]
    var cell: CGFloat = 2
    static let limit = 8

    var body: some View {
        HStack(spacing: -2) {
            ForEach(workers.prefix(Self.limit)) { worker in
                AnimalView(kind: SceneModel.kind(worker.backend), pose: SceneModel.pose(worker.state), cell: cell,
                           beat: (worker.activity ?? "").hashValue)
            }
        }
    }
}

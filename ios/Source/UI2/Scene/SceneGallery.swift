import SwiftUI

#if DEBUG
/// `--screen gallery`: every sky and every animal at once, for a look by eye.
struct SceneGallery: View {
    var body: some View {
        ScrollView {
            VStack(spacing: Space.l) {
                ForEach(SceneModel.Light.allCases, id: \.self) { light in
                    GallerySky(light: light, fog: false)
                }
                GallerySky(light: .sunset, fog: true)
                Grid(horizontalSpacing: Space.xl, verticalSpacing: Space.l) {
                    ForEach(AgentKind.allCases, id: \.self) { kind in
                        GridRow { ForEach(SceneData.Pose.allCases, id: \.self) { AnimalView(kind: kind, pose: $0) } }
                    }
                }
            }
        }
        .ignoresSafeArea(edges: .horizontal)
    }
}

private struct GallerySky: View {
    let light: SceneModel.Light
    let fog: Bool
    @State private var sky = Sky()
    @State private var width: CGFloat = 402
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let states: [SessionCard.State] = light == .sunset ? [.needsYou, .working, .needsYou, .shell] : light == .blue ? [.working, .working, .done, .shell] : [.done, .idle, .done, .shell]
        let kinds: [AgentKind] = [.claude, .codex, .agy, .shell]
        let cards = zip(states, kinds).enumerated().map { index, pair in
            SessionCard(id: "\(index)", agent: pair.1, title: "", folder: "", state: pair.0, stateAt: 0, feed: .ready,
                        crew: index == 0 && light != .night ? CrewCounts(running: 2, waiting: 1, done: 1, failed: 0) : nil)
        }
        let model = SceneModel(sessions: cards, link: fog ? .waiting(since: .now) : .online(.init(kind: .direct, rtt: 1)), unread: ["2"])
        let herd = HerdLayout(model.animals, width: width)
        SkyView(sky: sky, height: 150, herd: herd, fog: fog)
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
            .onChange(of: "\(width)\(scheme)", initial: true) {
                sky.aim(.init(size: CGSize(width: width, height: 150), plain: 60, sunX: herd.sunX, moon: CGPoint(x: herd.sunX, y: 105), light: model.light,
                              sun: model.sun, fog: fog, dark: scheme != .light, ground: scheme != .light ? Tone.Role.ground.dark : Tone.Role.ground.light), reduced: true)
            }
    }
}
#endif

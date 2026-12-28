import SwiftUI

/// Owns the bitmap of one sky and moves it from one state to the next: the sun
/// by 1/16 and the colours by 1/12 every 90 milliseconds, then it stops.
/// Painting happens in the background. Nothing runs while nothing changes.
@MainActor @Observable final class Sky {
    struct Aim: Equatable {
        var size: CGSize
        /// Height of the plain part under the text.
        var plain: CGFloat
        var sunX: CGFloat
        var moon: CGPoint
        var light: SceneModel.Light
        var sun: Double
        var fog: Bool
        var dark: Bool
        var ground: UInt32
    }

    /// Land below the horizon, in cells.
    static let land = 5

    private(set) var image: CGImage?
    private(set) var zenith: UInt32 = Tone.Role.ground.dark
    /// Height of the sky, for everything that starts at the horizon.
    private(set) var height: CGFloat = 188
    @ObservationIgnored private var shown: ScenePainter.SkyRecipe?
    @ObservationIgnored private var goal: ScenePainter.SkyRecipe?
    @ObservationIgnored private var work: Task<Void, Never>?

    func aim(_ aim: Aim, reduced: Bool) {
        let cell = HerdLayout.cell
        let height = Int((aim.size.height / cell).rounded(.up))
        var next = ScenePainter.SkyRecipe(
            width: Int((aim.size.width / cell).rounded(.up)), height: height, base: height - Self.land,
            flat: Int((aim.plain / cell).rounded(.up)), sunX: Int(aim.sunX / cell), sun: Int((aim.sun * 16).rounded()),
            moonX: Int(aim.moon.x / cell), moonY: Int(aim.moon.y / cell), from: aim.light, to: aim.light, blend: 12,
            fog: aim.fog, dark: aim.dark, ground: aim.ground)
        if self.height != aim.size.height { self.height = aim.size.height }
        guard next != goal else { return }
        goal = next
        zenith = SceneData.shared.zenith(aim.light, dark: aim.dark, fog: aim.fog)
        if let shown, !reduced, shown.dark == next.dark, shown.sun != next.sun || shown.to != next.to {
            // Start from what is visible, but already with the new size and place.
            next.sun = shown.sun
            if shown.to != next.to { next.from = shown.to; next.blend = 0 } else { next.from = shown.from; next.blend = shown.blend }
        }
        work?.cancel()
        if let hit = ScenePainter.cachedSky(next) { image = hit; shown = next }
        work = Task { [weak self] in await self?.run(next) }
    }

    private func run(_ start: ScenePainter.SkyRecipe) async {
        var step = start
        while !Task.isCancelled {
            let recipe = step
            let began = ContinuousClock.now
            let picture = await Task.detached(priority: .userInitiated) { ScenePainter.sky(recipe) }.value
            guard !Task.isCancelled, let goal else { return }
            image = picture
            shown = step
            if step.sun == goal.sun, step.blend == 12 { return }
            step.sun += (goal.sun - step.sun).signum()
            step.blend = min(12, step.blend + 1)
            if step.blend == 12 { step.from = step.to }
            try? await Task.sleep(until: began + .milliseconds(90))
        }
    }
}

/// The sky with its animals. It never takes a tap and VoiceOver skips it:
/// title and rows say the same in words.
struct SkyView: View {
    let sky: Sky
    let height: CGFloat
    /// Part of a wider sky that this column shows.
    var offset: CGFloat = 0
    var herd: HerdLayout?
    var fog = false
    @Environment(\.colorScheme) private var scheme
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        let ground = Tone.Role.ground.value(dark: scheme != .light, more: contrast == .increased)
        // The bitmap may be wider than this column, so it must not take part in the layout.
        Color(uiColor: UIColor(rgb: sky.zenith)).overlay(alignment: .topLeading) {
            ZStack(alignment: .topLeading) {
                if let image = sky.image {
                    PixelImage(image: image)
                        .frame(width: CGFloat(image.width) * HerdLayout.cell, height: CGFloat(image.height) * HerdLayout.cell)
                        .offset(x: -offset)
                }
                if let herd {
                    ForEach(herd.spots) { spot in
                        SkyAnimal(spot: spot, base: Int((height / HerdLayout.cell).rounded(.up)) - Sky.land, ground: ground, fog: fog)
                    }
                }
            }
        }
        .frame(height: height)
        .clipped()
        .allowsHitTesting(false)
    }
}

private struct SkyAnimal: View {
    let spot: HerdLayout.Spot
    let base: Int
    let ground: UInt32
    let fog: Bool
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let animal = spot.animal
        let floor = CGFloat(Self.floor(spot.x, base: base)) * HerdLayout.cell
        let lift: CGFloat = animal.kind == .agy && animal.pose == .a ? 15 : 0
        ForEach(Array(zip(animal.followers, spot.followers)), id: \.0.id) { follower, x in
            AnimalView(kind: follower.kind, pose: follower.pose, cell: 2, outline: ground, fog: fog, beat: animal.beat)
                .offset(x: x, y: CGFloat(Self.floor(x, base: base)) * HerdLayout.cell - 20)
        }
        AnimalView(kind: animal.kind, pose: animal.pose, outline: ground, fog: fog, beat: animal.beat)
            .offset(x: spot.x, y: floor - 30 - lift)
        if animal.alert {
            SpriteView(recipe: .init(figure: .alert, dark: scheme != .light, fog: fog), cell: HerdLayout.cell)
                .offset(x: spot.x + 15, y: floor - 48)
        } else if animal.star {
            SpriteView(recipe: .init(figure: .star, dark: scheme != .light, fog: fog), cell: HerdLayout.cell)
                .offset(x: spot.x + 15, y: floor - 42)
        }
    }

    static func floor(_ x: CGFloat, base: Int) -> Int {
        let column = Int(x / HerdLayout.cell)
        return (2..<10).map { ScenePainter.ridge(column + $0, base: base) }.max() ?? base
    }
}

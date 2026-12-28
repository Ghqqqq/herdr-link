import Foundation
import simd

typealias Pixel = SIMD3<Float>

extension SIMD3 where Scalar == Float {
    init(rgb: UInt32) {
        self.init(Float((rgb >> 16) & 255), Float((rgb >> 8) & 255), Float(rgb & 255))
    }
    init(hex: String) { self.init(rgb: UInt32(hex.dropFirst(), radix: 16) ?? 0) }
    var rgb: UInt32 {
        let v = simd_clamp(self, SIMD3(repeating: 0), SIMD3(repeating: 255)).rounded(.toNearestOrAwayFromZero)
        return UInt32(v.x) << 16 | UInt32(v.y) << 8 | UInt32(v.z)
    }
    func mixed(_ other: Self, _ t: Float) -> Self { self + (other - self) * t }
    /// Moves a colour towards its own grey, for the fog while offline.
    func faded(_ t: Float) -> Self { mixed(Self(repeating: (x + y + z) / 3), t) }
}

/// assets/scene.json, shared with the Mac side. Loaded once, immutable.
struct SceneData {
    enum Pose: String, CaseIterable { case look, a, b, rest }

    struct Palette {
        var sky: [Pixel]
        var sun: [Pixel]
        var far: Pixel
        var star: Pixel
        var dust: Pixel

        func mixed(_ other: Palette, _ t: Float) -> Palette {
            if t <= 0 { return self }
            if t >= 1 { return other }
            return Palette(sky: zip(sky, other.sky).map { $0.mixed($1, t) }, sun: zip(sun, other.sun).map { $0.mixed($1, t) },
                           far: far.mixed(other.far, t), star: star.mixed(other.star, t), dust: dust.mixed(other.dust, t))
        }
    }

    static let columns = 12
    static let rows = 10

    private let sprites: [String: [String: [[UInt8]]]]
    private let inks: [Bool: [UInt8: Pixel]]
    private let skies: [Bool: [String: Palette]]

    static let shared: SceneData = {
        guard let url = Bundle.main.url(forResource: "scene", withExtension: "json"),
              let data = try? Data(contentsOf: url), let scene = SceneData(data) else {
            assertionFailure("scene.json is missing or damaged")
            return SceneData(sprites: [:], inks: [:], skies: [:])
        }
        return scene
    }()

    private init(sprites: [String: [String: [[UInt8]]]], inks: [Bool: [UInt8: Pixel]], skies: [Bool: [String: Palette]]) {
        self.sprites = sprites
        self.inks = inks
        self.skies = skies
    }

    init?(_ data: Data) {
        struct File: Decodable {
            struct Sky: Decodable { var sky: [String]; var sun: [String]; var far: String; var star: String; var dust: String }
            var grid: [Int]
            var sprites: [String: [String: [String]]]
            var inks: [String: [String: String]]
            var skies: [String: [String: Sky]]
        }
        guard let file = try? JSONDecoder().decode(File.self, from: data), file.grid == [Self.columns, Self.rows] else { return nil }
        sprites = file.sprites.mapValues { $0.mapValues { $0.map { Array($0.utf8) } } }
        for poses in sprites.values {
            for drawing in poses.values where drawing.count != Self.rows || drawing.contains(where: { $0.count != Self.columns }) { return nil }
        }
        inks = Dictionary(uniqueKeysWithValues: file.inks.map { theme, values in
            (theme == "dark", Dictionary(uniqueKeysWithValues: values.compactMap { key, hex in
                key.utf8.first.map { ($0, Pixel(hex: hex)) }
            }))
        })
        skies = Dictionary(uniqueKeysWithValues: file.skies.map { theme, values in
            (theme == "dark", values.mapValues { sky in
                Palette(sky: sky.sky.map(Pixel.init(hex:)), sun: sky.sun.map(Pixel.init(hex:)), far: Pixel(hex: sky.far),
                        star: Pixel(hex: sky.star), dust: Pixel(hex: sky.dust))
            })
        })
    }

    func drawing(_ kind: AgentKind, _ pose: Pose) -> [[UInt8]] { sprites[kind.rawValue]?[pose.rawValue] ?? [] }
    func ink(_ key: UInt8, dark: Bool) -> Pixel? { inks[dark]?[key] }

    func palette(_ light: SceneModel.Light, dark: Bool) -> Palette {
        skies[dark]?[light.rawValue] ?? Palette(sky: Array(repeating: Pixel(rgb: 0x161722), count: 6),
                                                sun: Array(repeating: Pixel(rgb: 0xFFFFFF), count: 2),
                                                far: Pixel(rgb: 0x161722), star: Pixel(rgb: 0xFFFFFF), dust: Pixel(rgb: 0x9397B1))
    }

    /// The plain colour behind title and status bar.
    func zenith(_ light: SceneModel.Light, dark: Bool, fog: Bool) -> UInt32 {
        let top = palette(light, dark: dark).sky.first ?? Pixel(rgb: 0)
        return (fog ? top.faded(0.72) : top).rgb
    }
}

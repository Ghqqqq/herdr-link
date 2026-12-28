import CoreGraphics
import Foundation
import simd

/// Paints skies and animals into small bitmaps, one pixel per 3 point cell.
/// Pure and thread-safe. Results are cached, so an unchanged sky costs nothing.
enum ScenePainter {
    struct SkyRecipe: Hashable {
        var width: Int
        var height: Int
        /// Row of the horizon.
        var base: Int
        /// Rows from the top that stay plain, because text stands there.
        var flat: Int
        var sunX: Int
        /// Sixteenths of the sun above the horizon.
        var sun: Int
        var moonX: Int
        var moonY: Int
        var from: SceneModel.Light
        var to: SceneModel.Light
        /// Twelfths on the way from `from` to `to`.
        var blend: Int
        var fog: Bool
        var dark: Bool
        /// The land has exactly the colour of the page, so there is no seam.
        var ground: UInt32
    }

    struct SpriteRecipe: Hashable {
        enum Figure: Hashable { case animal(AgentKind, SceneData.Pose), alert, star }
        var figure: Figure
        var dark: Bool
        var fog = false
        /// One cell in the land colour around the animal, for use in the sky.
        var outline: UInt32?
    }

    private final class Entry { let image: CGImage; init(_ image: CGImage) { self.image = image } }
    private final class Key: NSObject {
        let value: AnyHashable
        init(_ value: AnyHashable) { self.value = value }
        override var hash: Int { value.hashValue }
        override func isEqual(_ object: Any?) -> Bool { (object as? Key)?.value == value }
    }
    private static let cache: NSCache<Key, Entry> = {
        let cache = NSCache<Key, Entry>()
        cache.countLimit = 260
        return cache
    }()

    // MARK: Sky

    static func cachedSky(_ recipe: SkyRecipe) -> CGImage? { cache.object(forKey: Key(recipe))?.image }

    static func sky(_ recipe: SkyRecipe) -> CGImage? {
        let key = Key(recipe)
        if let hit = cache.object(forKey: key) { return hit.image }
        guard recipe.width > 0, recipe.height > 0, let image = bitmap(paint(recipe), width: recipe.width) else { return nil }
        cache.setObject(Entry(image), forKey: key)
        return image
    }

    private static let bayer: [Float] = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5].map { (Float($0) + 0.5) / 16 }
    private static func threshold(_ x: Int, _ y: Int) -> Float { bayer[(y & 3) * 4 + (x & 3)] }

    private static func noise(_ x: Int, _ y: Int) -> Float {
        var n = UInt32(truncatingIfNeeded: x) &* 374_761_393 &+ UInt32(truncatingIfNeeded: y) &* 668_265_263
        n = (n ^ (n >> 13)) &* 1_274_126_177
        return Float((n ^ (n >> 16)) & 65_535) / 65_535
    }

    /// The same hills at every width. Used for painting and for placing animals.
    static func ridge(_ x: Int, base: Int) -> Int {
        let x = Double(x)
        return Int((Double(base) + 1.5 * sin(x * 0.062 + 0.6) + sin(x * 0.151 + 3.4)).rounded())
    }

    static func paint(_ o: SkyRecipe) -> [Pixel] {
        let w = o.width, h = o.height, base = Float(o.base)
        let colors = SceneData.shared.palette(o.from, dark: o.dark).mixed(SceneData.shared.palette(o.to, dark: o.dark), Float(o.blend) / 12)
        let steps = Float(colors.sky.count - 1)
        let radius: Float = 8
        let sun = Float(o.sun) / 16, sunX = Float(o.sunX), sunY = base + radius - (sun * radius * 2).rounded()
        let lit = o.sun > 0
        let flat = min(0.92, Float(o.flat) / max(1, base))
        var grid = [Pixel](repeating: colors.sky[0], count: w * h)

        for y in 0..<h {
            let rise = (Float(y) / base - flat) / (1 - flat)
            let level = rise <= 0 ? 0 : pow(min(1, rise), 1.15) * steps
            for x in 0..<w {
                var t = level
                if lit, rise > 0 {
                    let dx = Float(x) - sunX, dy = (Float(y) - sunY) * 1.25
                    t += max(0, 1 - (dx * dx + dy * dy).squareRoot() / (radius * 3.6)) * 1.5
                }
                t = min(steps, t)
                let index = Int(t), part = t - Float(index)
                grid[y * w + x] = colors.sky[min(Int(steps), part > threshold(x, y) ? index + 1 : index)]
            }
        }
        // Dust is quiet on purpose. Only a cross means an unread result.
        for y in 1..<max(2, Int(base * 0.72)) where y < h {
            for x in 0..<w where noise(x + 11, y + 5) > 0.992 { grid[y * w + x] = grid[y * w + x].mixed(colors.dust, 0.6) }
        }
        if lit {
            let r = Int(radius)
            for y in max(0, Int(sunY) - r)...max(0, min(h - 1, Int(sunY) + r)) {
                for x in (o.sunX - r)...(o.sunX + r) where x >= 0 && x < w {
                    let dx = Float(x) - sunX, dy = Float(y) - sunY
                    guard (dx * dx + dy * dy).squareRoot() <= radius + 0.25 else { continue }
                    grid[y * w + x] = colors.sun[dy / radius + 0.2 > threshold(x, y) * 1.1 ? 1 : 0]
                }
            }
        }
        if o.to == .night, o.blend >= 12 {
            let r: Float = 4
            for y in (o.moonY - 4)...(o.moonY + 4) where y >= 0 && y < h {
                for x in (o.moonX - 4)...(o.moonX + 4) where x >= 0 && x < w {
                    let dx = Float(x - o.moonX), dy = Float(y - o.moonY)
                    let cutX = dx - r * 0.55, cutY = dy + r * 0.35
                    if (dx * dx + dy * dy).squareRoot() <= r + 0.2, (cutX * cutX + cutY * cutY).squareRoot() > r * 0.86 {
                        grid[y * w + x] = colors.sun[0]
                    }
                }
            }
        }
        for x in 0..<w {
            let position = Float(x)
            let top = Int((base - 3.5 - 2.8 * sin(position * 0.043 + 2.2) - 1.8 * sin(position * 0.105 + 0.4)).rounded())
            for y in max(0, top)..<max(max(0, top), h) { grid[y * w + x] = colors.far }
            if noise(x, 77) > 0.86 {
                for k in 1...(2 + Int(noise(x, 78) * 2.2)) where top - k >= 0 && top - k < h { grid[(top - k) * w + x] = colors.far }
            }
        }
        if o.fog {
            let mist = Pixel(rgb: o.dark ? 0x8A8794 : 0xFFFFFF)
            for y in 0..<h {
                let row = Float(y)
                let band = row < base * 0.66 ? 0 : max(0, 1 - abs(row - base * 0.9) / (base * 0.3))
                for x in 0..<w {
                    var c = grid[y * w + x].faded(0.72)
                    if band * (0.75 + 0.35 * sin(Float(x) * 0.05 + row * 1.7)) > threshold(x, y) { c = c.mixed(mist, 0.42) }
                    grid[y * w + x] = c
                }
            }
        }
        let land = Pixel(rgb: o.ground)
        for x in 0..<w {
            let top = ridge(x, base: o.base)
            for y in max(0, top)..<max(max(0, top), h) { grid[y * w + x] = land }
            if noise(x, 31) > 0.8, top > 0, top <= h { grid[(top - 1) * w + x] = land }
        }
        return grid
    }

    private static func bitmap(_ pixels: [Pixel], width: Int) -> CGImage? {
        let bytes = pixels.map { pixel -> UInt32 in
            let rgb = pixel.rgb
            return ((rgb & 0xFF) << 16 | (rgb & 0xFF00) | rgb >> 16 | 0xFF00_0000).littleEndian
        }
        return image(bytes, width: width)
    }

    /// `bytes` are RGBA in memory order.
    private static func image(_ bytes: [UInt32], width: Int) -> CGImage? {
        let data = bytes.withUnsafeBytes { Data($0) }
        guard width > 0, let provider = CGDataProvider(data: data as CFData), let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        return CGImage(width: width, height: bytes.count / width, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: width * 4,
                       space: space, bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedLast.rawValue),
                       provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }

    // MARK: Sprites

    /// Size in cells, including the outline margin of one cell on every side.
    static func cells(_ figure: SpriteRecipe.Figure) -> (width: Int, height: Int) {
        switch figure {
        case .animal: return (SceneData.columns + 2, SceneData.rows + 2)
        case .alert: return (2, 5)
        case .star: return (3, 3)
        }
    }

    /// A few hundred pixels, and already in the cache after `warmUp()`.
    static func sprite(_ recipe: SpriteRecipe) -> CGImage? {
        let key = Key(recipe)
        if let hit = cache.object(forKey: key) { return hit.image }
        let (width, height) = cells(recipe.figure)
        var bytes = [UInt32](repeating: 0, count: width * height)
        func put(_ x: Int, _ y: Int, _ color: Pixel, alpha: Float = 1) {
            let c = (recipe.fog ? color.faded(0.7) : color) * alpha
            let rgb = c.rgb
            bytes[y * width + x] = ((rgb & 0xFF) << 16 | (rgb & 0xFF00) | rgb >> 16 | UInt32(alpha * 255) << 24).littleEndian
        }
        switch recipe.figure {
        case .alert:
            for y in [0, 1, 2, 4] { for x in 0..<2 { put(x, y, Pixel(rgb: recipe.dark ? 0xFFF4D6 : 0x8A2F08)) } }
        case .star:
            let star = SceneData.shared.palette(.night, dark: recipe.dark).star
            put(1, 1, star)
            for (x, y) in [(0, 1), (2, 1), (1, 0), (1, 2)] { put(x, y, star, alpha: 0.6) }
        case .animal(let kind, let pose):
            let drawing = SceneData.shared.drawing(kind, pose)
            guard !drawing.isEmpty else { return nil }
            let empty = UInt8(ascii: ".")
            func filled(_ x: Int, _ y: Int) -> Bool {
                y >= 0 && y < SceneData.rows && x >= 0 && x < SceneData.columns && drawing[y][x] != empty
            }
            for y in -1...SceneData.rows {
                for x in -1...SceneData.columns {
                    if filled(x, y) {
                        if let ink = SceneData.shared.ink(drawing[y][x], dark: recipe.dark) { put(x + 1, y + 1, ink) }
                    } else if let outline = recipe.outline, filled(x - 1, y) || filled(x + 1, y) || filled(x, y - 1) || filled(x, y + 1) {
                        put(x + 1, y + 1, recipe.dark ? Pixel(rgb: outline).mixed(Pixel(rgb: 0), 0.15) : Pixel(rgb: outline))
                    }
                }
            }
        }
        guard let image = image(bytes, width: width) else { return nil }
        cache.setObject(Entry(image), forKey: key)
        return image
    }

    /// Draws every animal once in the background, before the first screen needs it.
    static func warmUp() {
        DispatchQueue.global(qos: .userInitiated).async {
            for dark in [true, false] {
                let ground = dark ? Tone.Role.ground.dark : Tone.Role.ground.light
                for kind in AgentKind.allCases {
                    for pose in SceneData.Pose.allCases {
                        for outline in [nil, ground] { _ = sprite(SpriteRecipe(figure: .animal(kind, pose), dark: dark, outline: outline)) }
                    }
                }
                _ = sprite(SpriteRecipe(figure: .alert, dark: dark))
                _ = sprite(SpriteRecipe(figure: .star, dark: dark))
            }
        }
    }
}

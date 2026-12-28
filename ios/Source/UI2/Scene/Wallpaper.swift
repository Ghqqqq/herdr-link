import SwiftUI

/// The wallpaper of the terminal, behind the pages of the phone as well. The three pastures are
/// in the app. A picture of the user's own comes from the Mac once and is kept until it changes.
@MainActor @Observable final class Wallpaper {
    /// What lies behind the pages: the picture on the Mac, one for this phone alone, or none.
    enum Choice: String, CaseIterable {
        case mac, night, dusk, dawn, plain

        var name: String {
            switch self {
            case .mac: return "跟随 Mac"
            case .night: return "牧场 夜"
            case .dusk: return "牧场 黄昏"
            case .dawn: return "牧场 清晨"
            case .plain: return "纯色"
            }
        }
    }

    /// Asked for again when one of these changes.
    struct Wish: Equatable {
        var id: String?
        var canAsk: Bool
        /// The picture was thrown away meanwhile.
        var turn = 0
    }

    /// Around every word there is about as much of the picture as one of these. Red, green, blue, 0 to 255.
    typealias Tiles = [SIMD3<Double>]

    struct Paper {
        var image: UIImage
        /// Large pixels, which stay pixels.
        var isDrawn: Bool
        var opacity: Double
        /// Which part of a wide picture an upright page shows, 0 is its left edge.
        var focus: CGFloat
    }

    private struct Note: Codable {
        var id: String
        var stamp: String
    }

    @ObservationIgnored private let macs: Macs
    /// With several Macs the phone looks like the first one, whichever session is open.
    private var store: AppStore { macs.all[0] }
    @ObservationIgnored private let phone: PhoneSettings
    @ObservationIgnored private let folder: URL
    /// The user's own picture, and which one it is.
    private var own: (id: String, stamp: String, picture: Picture)?
    @ObservationIgnored private static var drawn: [String: Picture] = [:]

    struct Picture {
        var image: UIImage
        var tiles: Tiles
    }

    init(store: Macs, phone: PhoneSettings, folder: URL = URL.cachesDirectory.appending(path: "HerdrLink-paper", directoryHint: .isDirectory)) {
        macs = store
        self.phone = phone
        self.folder = folder
    }

    private func setting(_ key: String) -> String? { store.look?.items.first { $0.key == key }?.value }

    /// The pasture or the picture that is wanted now. Nil: plain.
    private var wanted: String? {
        switch phone.paper {
        case .plain: return nil
        case .night, .dusk, .dawn: return phone.paper.rawValue
        // A Mac that has not said yet, or cannot say it, has the night, like its installer.
        case .mac: let id = setting("wallpaper") ?? "night"; return id == "plain" ? nil : id
        }
    }

    private static func isDrawn(_ id: String) -> Bool { ["night", "dusk", "dawn"].contains(id) }

    var wish: Wish {
        let id = wanted.flatMap { Self.isDrawn($0) ? nil : $0 }
        return Wish(id: id, canAsk: id != nil && store.accepts && store.abilities.contains("look.picture"), turn: turn)
    }

    func paper(dark: Bool) -> Paper? {
        guard let id = wanted else { return nil }
        // As on the Mac: more, and quiet words could no longer be read where a picture is brightest.
        let step = phone.paper == .mac ? ["light": 0, "medium": 1, "strong": 2][setting("strength") ?? "medium"] ?? 1 : 1
        if Self.isDrawn(id) {
            guard let seen = Self.drawing(id, dark: dark) else { return nil }
            return Paper(image: seen.image, isDrawn: true, opacity: Self.opacity((dark ? [0.24, 0.36, 0.42] : [0.55, 0.8, 1])[step], on: seen.tiles, dark: dark), focus: 0.76)
        }
        guard let own, own.id == id else { return nil }
        return Paper(image: own.picture.image, isDrawn: false, opacity: Self.opacity([0.24, 0.36, 0.42][step], on: own.picture.tiles, dark: dark), focus: 0.5)
    }

    // MARK: Words stand on it

    /// As much as is wanted, and no more than leaves the quiet words readable, where the picture comes closest to them.
    /// Nobody knows what the user's own picture looks like.
    static func opacity(_ wanted: Double, on tiles: Tiles, dark: Bool) -> Double {
        let word = Tone.Role.quiet.value(dark: dark, more: false), ground = rgb(Tone.Role.ground.value(dark: dark, more: false)), ink = light(rgb(word))
        // A few tiles may be worse: a moon, a lamp.
        let near = tiles.map(light).sorted(by: dark ? { $0 > $1 } : { $0 < $1 })
        guard !near.isEmpty else { return wanted }
        let line = near[min(near.count - 1, near.count / 50)]
        guard let tile = tiles.min(by: { abs(light($0) - line) < abs(light($1) - line) }) else { return wanted }
        var much = wanted
        while much > 0.02 {
            let there = light(ground + (tile - ground) * much)
            if (max(there, ink) + 0.05) / (min(there, ink) + 0.05) >= 4.5 { break }
            much -= 0.02
        }
        return max(0, much)
    }

    private static func rgb(_ value: UInt32) -> SIMD3<Double> { .init(Double(value >> 16 & 255), Double(value >> 8 & 255), Double(value & 255)) }

    /// Relative luminance, as WCAG has it.
    private static func light(_ c: SIMD3<Double>) -> Double {
        func one(_ v: Double) -> Double { v / 255 <= 0.04045 ? v / 255 / 12.92 : pow((v / 255 + 0.055) / 1.055, 2.4) }
        return 0.2126 * one(c.x) + 0.7152 * one(c.y) + 0.0722 * one(c.z)
    }

    nonisolated static func tiles(_ image: UIImage) -> Tiles {
        let wide = 48, high = 30
        var bytes = [UInt8](repeating: 0, count: wide * high * 4)
        guard let source = image.cgImage, let space = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(data: &bytes, width: wide, height: high, bitsPerComponent: 8, bytesPerRow: wide * 4, space: space,
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return [] }
        context.interpolationQuality = .high
        context.draw(source, in: CGRect(x: 0, y: 0, width: wide, height: high))
        return stride(from: 0, to: bytes.count, by: 4).map { SIMD3(Double(bytes[$0]), Double(bytes[$0 + 1]), Double(bytes[$0 + 2])) }
    }

    private static func drawing(_ id: String, dark: Bool) -> Picture? {
        let name = "pasture-\(id)-\(dark ? "dark" : "light")"
        if let known = drawn[name] { return known }
        guard let url = Bundle.main.url(forResource: name, withExtension: "png"), let image = UIImage(contentsOfFile: url.path) else { return nil }
        let picture = Picture(image: image, tiles: tiles(image))
        drawn[name] = picture
        return picture
    }

    /// Shows what is kept, then asks whether it is still the same.
    func follow(_ wish: Wish) async {
        guard let id = wish.id else { return }
        if own?.id != id, let kept = await Self.kept(in: folder), kept.0.id == id, !Task.isCancelled { own = (id, kept.0.stamp, kept.1) }
        guard wish.canAsk, !Task.isCancelled else { return }
        let epoch = Purge.epoch
        let answer = await store.picture(id, stamp: own?.id == id ? own?.stamp : nil)
        guard !Task.isCancelled, epoch == Purge.epoch, let answer, answer.type == "look.picture", let stamp = answer.stamp else { return }
        guard let text = answer.jpeg else { return }           // The same as before.
        guard let bytes = Data(base64Encoded: text), let image = await Self.image(bytes), !Task.isCancelled, epoch == Purge.epoch else { return }
        own = (id, stamp, image)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try? bytes.write(to: folder.appending(path: "picture.jpg"), options: .atomic)
        try? JSONEncoder().encode(Note(id: id, stamp: stamp)).write(to: folder.appending(path: "note"), options: .atomic)
    }

    /// The picture goes with the Mac that it came from.
    private var turn = 0

    func forget() {
        own = nil
        turn += 1
        try? FileManager.default.removeItem(at: folder)
    }

    private nonisolated static func kept(in folder: URL) async -> (Note, Picture)? {
        guard let note = try? JSONDecoder().decode(Note.self, from: Data(contentsOf: folder.appending(path: "note"))),
              let bytes = try? Data(contentsOf: folder.appending(path: "picture.jpg")), let image = await image(bytes) else { return nil }
        return (note, image)
    }

    private nonisolated static func image(_ bytes: Data) async -> Picture? {
        guard let image = await UIImage(data: bytes)?.byPreparingForDisplay() else { return nil }
        return Picture(image: image, tiles: tiles(image))
    }
}

/// The background of a page. In several columns every one shows its part of the same picture.
struct PageGround: View {
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.colorScheme) private var scheme
    @Environment(\.colorSchemeContrast) private var contrast
    @Environment(\.accessibilityReduceTransparency) private var opaque
    @Environment(\.displayScale) private var density

    var body: some View {
        Tone.ground.overlay {
            if contrast != .increased, !opaque, let paper = app.wallpaper.paper(dark: scheme != .light) {
                GeometryReader { proxy in picture(paper, proxy.size) }.allowsHitTesting(false).accessibilityHidden(true)
            }
        }
    }

    private func picture(_ paper: Wallpaper.Paper, _ size: CGSize) -> some View {
        // The bars stand on plain ground. The meadow begins above them.
        let room = CGSize(width: max(size.width, pane.isSingle ? 0 : pane.windowWidth), height: size.height - pane.insets.bottom - 22)
        let place = Self.place(paper, in: room, density: density)
        let start = pane.column == .inbox ? app.sky.height : pane.insets.top + 40
        return Image(uiImage: paper.image).resizable().interpolation(paper.isDrawn ? .none : .medium)
            .frame(width: place.width, height: place.height)
            .offset(x: place.minX - (pane.isSingle ? 0 : pane.origin), y: place.minY)
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .mask {
                // It begins softly below the sky or the header, and ends in the ground.
                VStack(spacing: 0) {
                    Color.clear.frame(height: max(0, start))
                    LinearGradient(colors: [.clear, .black], startPoint: .top, endPoint: .bottom).frame(height: 110)
                    Color.black
                    LinearGradient(colors: [.black, .clear], startPoint: .top, endPoint: .bottom).frame(height: 46)
                    Color.clear.frame(height: pane.insets.bottom + 22)
                }
            }
            .opacity(paper.opacity)
            .clipped()
    }

    /// Fills the room and stands on its lower edge. A drawing grows by whole pixels of the screen.
    static func place(_ paper: Wallpaper.Paper, in room: CGSize, density: CGFloat) -> CGRect {
        let own = CGSize(width: paper.image.size.width * paper.image.scale, height: paper.image.size.height * paper.image.scale)
        guard own.width > 0, own.height > 0, room.width > 0, room.height > 0 else { return .zero }
        var scale = max(room.width / own.width, room.height / own.height)
        if paper.isDrawn { scale = (scale * density).rounded(.up) / density }
        let size = CGSize(width: own.width * scale, height: own.height * scale)
        return CGRect(x: -(size.width - room.width) * paper.focus, y: room.height - size.height, width: size.width, height: size.height)
    }
}

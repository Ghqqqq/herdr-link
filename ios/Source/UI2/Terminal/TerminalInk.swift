import CoreText
import UIKit

/// Sizes and colours of the cells, and how one line is drawn.
@MainActor final class TerminalInk {
    static let sizes = 8...24

    /// 13 points, larger or smaller with the text size of the system, until
    /// somebody chooses a size in the terminal itself.
    static func standard(_ category: UIContentSizeCategory = UITraitCollection.current.preferredContentSizeCategory) -> Int {
        let scaled = UIFontMetrics(forTextStyle: .footnote).scaledValue(for: 13, compatibleWith: UITraitCollection(preferredContentSizeCategory: category))
        return min(20, max(11, Int(scaled.rounded())))
    }

    /// The size that was chosen, also in 1.2, or the one of the system.
    static func current(_ category: UIContentSizeCategory = UITraitCollection.current.preferredContentSizeCategory) -> Int {
        let chosen = UserDefaults.standard.integer(forKey: "consoleFont")
        return sizes.contains(chosen) ? chosen : standard(category)
    }

    let size: Int
    let pointSize: CGFloat
    let scale: CGFloat
    let cell: CGSize
    private let baseline: CGFloat
    private let fonts: [CTFont]
    private let faces: [CGFont]
    private let glyphs: [[CGGlyph]]
    private var special: [UInt64: Drawn] = [:]
    private var colours: [UInt64: CGColor] = [:]
    private let highContrast: Bool

    private struct Drawn {
        /// Most characters are one glyph of one font. Emoji and clusters are drawn as a line.
        var font: CGFont?
        var size: CGFloat
        var glyph: CGGlyph
        var line: CTLine
        var width: CGFloat
        var ascent: CGFloat
        var descent: CGFloat
        /// An emoji brings its own colours.
        var isIcon: Bool
    }

    init(size: Int, scale: CGFloat, highContrast: Bool = false, width: CGFloat = .infinity) {
        self.size = min(Self.sizes.upperBound, max(Self.sizes.lowerBound, size))
        self.scale = max(1, scale)
        self.highContrast = highContrast
        // The Mac needs at least 24 columns. Keep the choice for when the
        // column opens out again, but fit the whole font while it is narrow.
        let room = (width * self.scale).rounded(.down) / self.scale / 24
        let chosen = CGFloat(self.size)
        let advanceAtSize = ("M" as NSString).size(withAttributes: [.font: UIFont.monospacedSystemFont(ofSize: chosen, weight: .regular)]).width
        let points = chosen * min(1, room / advanceAtSize)
        pointSize = points
        let plain = UIFont.monospacedSystemFont(ofSize: points, weight: .regular)
        let bold = UIFont.monospacedSystemFont(ofSize: points, weight: .semibold)
        func slanted(_ font: UIFont) -> UIFont { font.fontDescriptor.withSymbolicTraits(font.fontDescriptor.symbolicTraits.union(.traitItalic)).map { UIFont(descriptor: $0, size: points) } ?? font }
        fonts = [plain, bold, slanted(plain), slanted(bold)].map { $0 as CTFont }
        faces = fonts.map { CTFontCopyGraphicsFont($0, nil) }
        glyphs = fonts.map { font in
            let units = (0..<128).map { UniChar($0) }
            var result = [CGGlyph](repeating: 0, count: 128)
            CTFontGetGlyphsForCharacters(font, units, &result, 128)
            return result
        }
        var advance = CGSize.zero
        var letter = glyphs[0][77]
        CTFontGetAdvancesForGlyphs(fonts[0], .horizontal, &letter, &advance, 1)
        let ascent = CTFontGetAscent(fonts[0]), descent = CTFontGetDescent(fonts[0])
        let height = (max(ascent + descent, points * 1.3) * self.scale).rounded(.up) / self.scale
        cell = CGSize(width: min(room, advance.width), height: height)
        baseline = (((height - ascent - descent) / 2 + ascent) * self.scale).rounded() / self.scale
    }

    /// Columns stand on whole pixels, so that neighbouring backgrounds touch.
    func x(_ col: Int) -> CGFloat { (CGFloat(col) * cell.width * scale).rounded() / scale }

    func columns(in width: CGFloat) -> Int { Int(((width + 0.01) / cell.width).rounded(.down)) }
    func rows(in height: CGFloat) -> Int { Int(((height + 0.01) / cell.height).rounded(.down)) }

    // MARK: Colours

    private static let screen: UInt32 = 0x1B1C30, text: UInt32 = 0xE4E6F4, echo: UInt32 = 0x9BA0BE, tint: UInt32 = 0xB1BAFF
    private static let base: [UInt32] = [
        0x20263B, 0xFE9EB1, 0x8BE4C9, 0xFFCF92, 0x94C1FF, 0xCBB2FC, 0x8AD9E8, 0xD7DDEF,
        0x8A91B4, 0xFFB9C6, 0xA9F0DB, 0xFFE0B3, 0xB6D5FF, 0xDDCCFF, 0xB0E9F3, 0xF6F7FF
    ]

    static func rgb(_ colour: UInt32, ink: Bool) -> UInt32 {
        if colour & TerminalCell.exactBit != 0 { return colour & 0xFF_FFFF }
        guard colour & TerminalCell.paletteBit != 0 else { return ink ? text : screen }
        let index = Int(colour & 255)
        if index < 16 { return base[index] }
        if index >= 232 { let grey = UInt32(8 + (index - 232) * 10); return grey << 16 | grey << 8 | grey }
        let levels: [UInt32] = [0, 95, 135, 175, 215, 255], cube = index - 16
        return levels[cube / 36] << 16 | levels[cube / 6 % 6] << 8 | levels[cube % 6]
    }

    /// Ink and background of a cell as they are shown. Background nil is the screen itself.
    static func colours(of cell: TerminalCell, highContrast: Bool) -> (ink: UInt32, back: UInt32?) {
        if cell.flags.contains(.guess) { return (echo, nil) }
        if cell.flags.contains(.marked) { return (text, 0x3A3D63) }
        var ink = rgb(cell.ink, ink: true), back = rgb(cell.back, ink: false)
        var filled = cell.back != 0
        if cell.flags.contains(.inverse) { swap(&ink, &back); filled = true }
        // Herdr sends inverse text as plain black on white. That is too bright here.
        if cell.back == TerminalCell.exactBit | 0xFF_FFFF, cell.ink == TerminalCell.exactBit { ink = screen; back = text; filled = true }
        // Lines of a frame may be faint, words may not.
        if !cell.isFrame, cell.code != 32 {
            let least = highContrast ? 7.0 : cell.flags.contains(.dim) ? 3.0 : 4.5
            if cell.flags.contains(.dim) { ink = mix(ink, back, 0.42) }
            ink = readable(ink, on: back, least)
        } else if cell.flags.contains(.dim) { ink = mix(ink, back, 0.42) }
        return (ink, filled ? back : nil)
    }

    static func mix(_ a: UInt32, _ b: UInt32, _ part: Double) -> UInt32 {
        func channel(_ shift: UInt32) -> UInt32 {
            let x = Double((a >> shift) & 255), y = Double((b >> shift) & 255)
            return UInt32((x + (y - x) * part).rounded()) << shift
        }
        return channel(16) | channel(8) | channel(0)
    }

    static func readable(_ ink: UInt32, on back: UInt32, _ least: Double) -> UInt32 {
        guard Contrast.ratio(ink, back) < least else { return ink }
        let goal: UInt32 = Contrast.luminance(back) > 0.35 ? 0x000000 : 0xFFFFFF
        for step in 1...10 {
            let next = mix(ink, goal, Double(step) / 10)
            if Contrast.ratio(next, back) >= least { return next }
        }
        return goal
    }

    /// Colours without a profile. With one, Core Graphics compares profiles at
    /// every change of colour, which took nine tenths of the time.
    static func paint(_ rgb: UInt32, alpha: CGFloat = 1) -> CGColor {
        let parts = [CGFloat((rgb >> 16) & 255) / 255, CGFloat((rgb >> 8) & 255) / 255, CGFloat(rgb & 255) / 255, alpha]
        return CGColor(colorSpace: space, components: parts) ?? UIColor(rgb: rgb, alpha: Double(alpha)).cgColor
    }
    private static let space = CGColorSpaceCreateDeviceRGB()
    private static let ground = paint(screen), choice = paint(tint, alpha: 0.32), linkLine = paint(tint, alpha: 0.75)

    private func shown(_ cell: TerminalCell) -> (ink: CGColor, back: CGColor?) {
        // Everything that decides about the colour, in one number. The highest bit is for the background.
        var key = UInt64(cell.ink) << 26 | UInt64(cell.back)
        for flag in [TerminalCell.Flags.dim, .inverse, .guess, .marked] { key = key << 1 | (cell.flags.contains(flag) ? 1 : 0) }
        key = key << 2 | (cell.isFrame ? 1 : 0) | (cell.code == 32 ? 2 : 0)
        let ground = key | 1 << 63
        if let ink = colours[key] { return (ink, colours[ground]) }
        if colours.count > 4000 { colours.removeAll() }
        let value = Self.colours(of: cell, highContrast: highContrast)
        let ink = Self.paint(value.ink), back = value.back.map { Self.paint($0) }
        colours[key] = ink
        colours[ground] = back
        return (ink, back)
    }

    // MARK: Drawing

    /// `links` and `chosen` are columns of this line.
    func draw(_ line: TerminalRow, in context: CGContext, width: CGFloat, links: [Range<Int>], chosen: Range<Int>?) {
        let height = cell.height
        context.setFillColor(Self.ground)
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        let end = min(line.count, Int(width / cell.width) + 1)
        guard end > 0 else { return }

        // Backgrounds first, because glyphs may reach over the edge of their cell.
        var col = 0
        while col < end {
            guard line[col].back != 0 || !line[col].flags.isDisjoint(with: [.inverse, .marked]) else { col += 1; continue }
            let back = shown(line[col]).back, first = col
            while col < end, line[col].back == line[first].back, line[col].ink == line[first].ink, line[col].flags == line[first].flags { col += 1 }
            guard let back else { continue }
            context.setFillColor(back)
            context.fill(CGRect(x: x(first), y: 0, width: x(col) - x(first), height: height))
        }
        if let chosen, !chosen.isEmpty {
            context.setFillColor(Self.choice)
            context.fill(CGRect(x: x(chosen.lowerBound), y: 0, width: x(chosen.upperBound) - x(chosen.lowerBound), height: height))
        }

        var run: [CGGlyph] = [], places: [CGPoint] = []
        run.reserveCapacity(end)
        places.reserveCapacity(end)
        var face = -1
        // It turns letters around, and with them the places that they are given.
        let upright = CGAffineTransform(scaleX: 1, y: -1)
        col = 0
        while col < end {
            let cell = line[col]
            guard !cell.isBlank, !cell.flags.contains(.hidden) else { col += 1; continue }
            let ink = shown(cell).ink
            guard cell.code < 128 else {
                character(cell, at: col, in: line, ink: ink, context)
                face = -1
                col += max(1, Int(cell.width))
                continue
            }
            // Letters of one colour in one go.
            let variant = (cell.flags.contains(.bold) ? 1 : 0) + (cell.flags.contains(.italic) ? 2 : 0)
            run.removeAll(keepingCapacity: true)
            places.removeAll(keepingCapacity: true)
            let letters = glyphs[variant]
            while col < end {
                let next = line[col]
                guard next.code < 128, next.ink == cell.ink, next.back == cell.back, next.flags == cell.flags else { break }
                if next.code != 32 {
                    run.append(letters[Int(next.code)])
                    places.append(CGPoint(x: CGFloat(col) * self.cell.width, y: -baseline))
                }
                col += 1
            }
            if face != variant {
                context.setFont(faces[variant])
                context.setFontSize(pointSize)
                context.textMatrix = upright
                face = variant
            }
            context.setFillColor(ink)
            context.showGlyphs(run, at: places)
        }
        lines(line, end, links, context)
    }

    private func lines(_ line: TerminalRow, _ end: Int, _ links: [Range<Int>], _ context: CGContext) {
        let thin = max(1 / scale, (cell.height / 17 * scale).rounded() / scale)
        func rule(_ first: Int, _ last: Int, _ y: CGFloat, _ colour: CGColor) {
            context.setFillColor(colour)
            context.fill(CGRect(x: x(first), y: (y * scale).rounded() / scale, width: x(last) - x(first), height: thin))
        }
        var col = 0
        while col < end {
            let flags = line[col].flags
            guard !flags.isDisjoint(with: [.underline, .strike, .guess, .marked]) else { col += 1; continue }
            let first = col, ink = shown(line[col]).ink
            while col < end, line[col].flags == flags, line[col].ink == line[first].ink, line[col].back == line[first].back { col += 1 }
            if !flags.isDisjoint(with: [.underline, .guess, .marked]) { rule(first, col, baseline + 2, ink) }
            if flags.contains(.strike) { rule(first, col, baseline - pointSize * 0.27, ink) }
        }
        for link in links where link.lowerBound < end { rule(link.lowerBound, min(end, link.upperBound), baseline + 2, Self.linkLine) }
    }

    /// Everything beyond ASCII: frames as geometry, the rest through font fallback.
    private func character(_ cell: TerminalCell, at col: Int, in line: TerminalRow, ink: CGColor, _ context: CGContext) {
        let left = x(col), right = x(col + max(1, Int(cell.width)))
        let box = CGRect(x: left, y: 0, width: right - left, height: self.cell.height)
        if TerminalFrames.draw(cell.code, in: box, scale: scale, size: pointSize, context, ink) { return }
        let variant = (cell.flags.contains(.bold) ? 1 : 0) + (cell.flags.contains(.italic) ? 2 : 0)
        let drawn = self.drawn(cell.code, variant)
        var room = box.width
        // Symbols are often wider than one cell. They may use an empty neighbour.
        if drawn.isIcon, cell.width == 1, col + 1 < line.count, line[col + 1].isBlank, line[col + 1].back == cell.back { room = self.cell.width * 1.9 }
        let factor = min(1, room / max(1, drawn.width))
        let shift = cell.width == 2 || drawn.isIcon && room == box.width ? max(0, (box.width - drawn.width * factor) / 2) : 0
        let y = drawn.isIcon ? (box.height + (drawn.ascent - drawn.descent) * factor) / 2 : baseline
        context.setFillColor(ink)
        context.textMatrix = CGAffineTransform(scaleX: factor, y: -factor)
        if let font = drawn.font {
            context.setFont(font)
            context.setFontSize(drawn.size)
            context.showGlyphs([drawn.glyph], at: [CGPoint(x: (left + shift) / factor, y: -y / factor)])
        } else {
            context.textPosition = CGPoint(x: left + shift, y: y)
            CTLineDraw(drawn.line, context)
        }
    }

    private func drawn(_ code: UInt32, _ variant: Int) -> Drawn {
        let key = UInt64(code) << 2 | UInt64(variant)
        if let known = special[key] { return known }
        if special.count > 6000 { special.removeAll() }
        let isPrivate = (0xE000...0xF8FF).contains(code) || (0xF0000...0x10FFFF).contains(code) && code < Graphemes.first
        var font = fonts[variant]
        if isPrivate, let icons = Self.icons { font = CTFontCreateCopyWithAttributes(icons, pointSize * 1.05, nil, nil) }
        // Chinese at the size of the letters looks small and lonely in its two cells.
        else if code < Graphemes.first, let scalar = Unicode.Scalar(code), CellWidth.of(scalar) == 2, !scalar.properties.isEmojiPresentation {
            font = CTFontCreateCopyWithAttributes(font, pointSize * 1.1, nil, nil)
        }
        // ⏺ or ✳ are signs here, as on the Mac, and only pictures when somebody asks for them.
        var characters = Graphemes.text(code)
        if code > 0xFF, code < Graphemes.first, let scalar = Unicode.Scalar(code), scalar.properties.isEmoji, !scalar.properties.isEmojiPresentation { characters += "\u{FE0E}" }
        let text = NSAttributedString(string: characters, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font,
            NSAttributedString.Key(kCTForegroundColorFromContextAttributeName as String): true
        ])
        let line = CTLineCreateWithAttributedString(text)
        var ascent: CGFloat = 0, descent: CGFloat = 0
        let width = CTLineGetTypographicBounds(line, &ascent, &descent, nil)
        if isPrivate {
            // Icons fill their cell from edge to edge. Their own bounds are what counts.
            let bounds = CTLineGetBoundsWithOptions(line, .useGlyphPathBounds)
            if !bounds.isNull, bounds.width > 0 { ascent = bounds.maxY; descent = -bounds.minY }
        }
        var font1: CGFont?, glyph = CGGlyph(), points = pointSize
        if let runs = CTLineGetGlyphRuns(line) as? [CTRun], runs.count == 1, CTRunGetGlyphCount(runs[0]) == 1,
           let used = (CTRunGetAttributes(runs[0]) as NSDictionary)[kCTFontAttributeName as String] {
            let used = used as! CTFont
            if !CTFontGetSymbolicTraits(used).contains(.traitColorGlyphs) {
                CTRunGetGlyphs(runs[0], CFRange(location: 0, length: 1), &glyph)
                font1 = CTFontCopyGraphicsFont(used, nil)
                points = CTFontGetSize(used)
            }
        }
        let result = Drawn(font: font1, size: points, glyph: glyph, line: line, width: CGFloat(width), ascent: ascent, descent: descent, isIcon: isPrivate || code >= 0x2190 && width > cell.width * 1.02 && code < 0x2E80)
        special[key] = result
        return result
    }

    /// Symbols of the prompt themes that many shells use. See Icons-LICENSE.txt.
    private static let icons: CTFont? = {
        guard let url = Bundle.main.url(forResource: "Icons", withExtension: "ttf"),
              let found = CTFontManagerCreateFontDescriptorsFromURL(url as CFURL) as? [CTFontDescriptor], let first = found.first else { return nil }
        return CTFontCreateWithFontDescriptor(first, 13, nil)
    }()
}

import Foundation

/// How many cells a character takes on the Mac's screen, and a number for every
/// character that does not fit into one scalar.
enum CellWidth {
    /// East Asian wide and full width, from Unicode 16. Emoji are asked separately.
    private static let wide: [ClosedRange<UInt32>] = [
        0x1100...0x115F, 0x2E80...0x303E, 0x3041...0x33FF, 0x3400...0x4DBF, 0x4E00...0x9FFF, 0xA000...0xA4CF, 0xA960...0xA97F,
        0xAC00...0xD7A3, 0xF900...0xFAFF, 0xFE10...0xFE19, 0xFE30...0xFE6F, 0xFF00...0xFF60, 0xFFE0...0xFFE6, 0x16FE0...0x18DFF,
        0x1AFF0...0x1B2FF, 0x1D300...0x1D376, 0x1F200...0x1F265, 0x20000...0x3FFFD
    ]

    static func of(_ scalar: Unicode.Scalar) -> Int {
        let value = scalar.value
        if value < 0x300 { return value < 32 || (0x7F..<0xA0).contains(value) || value == 0xAD ? 0 : 1 }
        switch scalar.properties.generalCategory {
        case .nonspacingMark, .enclosingMark, .control, .surrogate: return 0
        case .format: return 0
        default: break
        }
        if (0x1160...0x11FF).contains(value) { return 0 }
        if scalar.properties.isEmojiPresentation { return 2 }
        if value < 0x1100 { return 1 }
        var low = 0, high = wide.count - 1
        while low <= high {
            let middle = (low + high) / 2, range = wide[middle]
            if value < range.lowerBound { high = middle - 1 } else if value > range.upperBound { low = middle + 1 } else { return 2 }
        }
        return 1
    }

    static func of(_ character: Character) -> Int {
        let scalars = character.unicodeScalars
        guard let first = scalars.first else { return 0 }
        let own = of(first)
        guard scalars.count > 1 else { return own }
        for scalar in scalars.dropFirst() {
            if scalar.value == 0xFE0F { return 2 }
            if scalar.value == 0xFE0E { return min(own, 1) }
        }
        // Flags, families and Indic clusters: several parts that count, but never more than two cells.
        return min(2, scalars.reduce(0) { $0 + of($1) })
    }
}

/// Characters made of several scalars get a number above every scalar, so that
/// a cell stays small and is compared without touching a string. Main thread only.
enum Graphemes {
    static let first: UInt32 = 0x8000_0000
    private static var texts: [String] = { Purge.register("graphemes") { purge() }; return [] }()
    private static var numbers: [String: UInt32] = [:]
    /// Numbers given out before the last purge. They are never used again, so a
    /// cell that is still around cannot turn into other text.
    private static var retired: UInt32 = 0

    /// Another Mac, or none. Nothing that was on the old one may stay.
    static func purge() {
        retired += UInt32(texts.count)
        texts = []
        numbers = [:]
    }

    static func code(_ character: Character) -> UInt32 {
        let scalars = character.unicodeScalars
        if scalars.count == 1, let scalar = scalars.first { return scalar.value }
        let text = String(character)
        if let known = numbers[text] { return known }
        // Only a stream of nonsense gets this far.
        guard texts.count < 20_000, retired < 0x4000_0000 else { return 0xFFFD }
        let number = first + retired + UInt32(texts.count)
        texts.append(text)
        numbers[text] = number
        return number
    }

    static func text(_ code: UInt32) -> String {
        if code >= first {
            let index = Int(code - first) - Int(retired)
            return texts.indices.contains(index) ? texts[index] : "\u{FFFD}"
        }
        return Unicode.Scalar(code).map(String.init) ?? "\u{FFFD}"
    }
}

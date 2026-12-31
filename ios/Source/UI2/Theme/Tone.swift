import SwiftUI
import UIKit

/// Every colour of the interface. Values come from docs/design/a/spec.md.
/// Warm colours belong to requests that wait for a decision and to nothing else.
enum Tone {
    /// One role with its four values. `darkMore` and `lightMore` apply when the
    /// user asks for increased contrast and default to the normal value.
    struct Swatch {
        var dark: UInt32
        var light: UInt32
        var darkMore: UInt32
        var lightMore: UInt32
        var darkAlpha: Double = 1
        var lightAlpha: Double = 1

        init(_ dark: UInt32, _ light: UInt32, more: (UInt32, UInt32)? = nil, alpha: (Double, Double) = (1, 1)) {
            self.dark = dark
            self.light = light
            darkMore = more?.0 ?? dark
            lightMore = more?.1 ?? light
            darkAlpha = alpha.0
            lightAlpha = alpha.1
        }

        func value(dark isDark: Bool, more: Bool) -> UInt32 {
            isDark ? (more ? darkMore : dark) : (more ? lightMore : light)
        }

        var uiColor: UIColor {
            UIColor { traits in
                let isDark = traits.userInterfaceStyle != .light
                let more = traits.accessibilityContrast == .high
                let alpha = isDark ? darkAlpha : lightAlpha
                return UIColor(rgb: value(dark: isDark, more: more), alpha: more && alpha < 1 ? min(1, alpha * 2.6) : alpha)
            }
        }
    }

    enum Role {
        static let ground = Swatch(0x161722, 0xF4F4F9, more: (0x0E0F17, 0xFFFFFF))
        static let surface = Swatch(0x20212E, 0xFFFFFF, more: (0x1A1B27, 0xF0F0F6))
        static let raised = Swatch(0x2D2F40, 0xE4E5EE)
        static let ink = Swatch(0xF1F1F7, 0x1A1B26, more: (0xFFFFFF, 0x000000))
        static let dim = Swatch(0xB0B3C8, 0x4F5268, more: (0xD6D9E8, 0x2E3042))
        static let quiet = Swatch(0x9397B1, 0x5F627A, more: (0xC3C6DA, 0x3C3F54))
        /// `quiet` on glass over a dark sky stays below 4.5 to 1.
        static let hint = Swatch(dim.dark, quiet.light, more: (dim.darkMore, quiet.lightMore))
        static let lit = Swatch(0x33292A, 0xFFF2DF)
        static let litFill = Swatch(0x4B3D3A, 0xFAE0BF)
        static let lamp = Swatch(0xFFBE5C, 0xFFB547)
        static let onLamp = Swatch(0x2A1900, 0x2A1900, more: (0x000000, 0x000000))
        static let lampInk = Swatch(0xFFC673, 0x854C00, more: (0xFFDDA8, 0x5C3400))
        static let tint = Swatch(0xB1BAFF, 0x3F49C0, more: (0xD0D6FF, 0x2A339C))
        static let bad = Swatch(0xFF9A92, 0xB3261E, more: (0xFFC2BD, 0x8C1610))
        static let add = Swatch(0x86D6A6, 0x17653A, more: (0xB2EBC8, 0x0B4726))
        static let addBack = Swatch(0x1F3330, 0xDCF0E3)
        static let deleteBack = Swatch(0x3A2530, 0xFBE3E1)
        static let line = Swatch(0xE1E4FF, 0x1E203C, alpha: (0.11, 0.12))
        static let edge = Swatch(0xFFFFFF, 0x282A50, alpha: (0.13, 0.12))
        // The terminal is a window onto the Mac screen and stays dark.
        static let screen = Swatch(0x1B1C30, 0x1B1C30)
        static let screenInk = Swatch(0xE4E6F4, 0xE4E6F4)
        static let screenKey = Swatch(0x33354F, 0x33354F)
        static let echo = Swatch(0x8D92AE, 0x8D92AE)
    }

    /// Page background. The land in the sky uses exactly this colour.
    static let ground = Color(uiColor: Role.ground.uiColor)
    /// Code blocks, panels, cards that were already answered.
    static let surface = Color(uiColor: Role.surface.uiColor)
    /// The user's bubble, the selected row, the stop key.
    static let raised = Color(uiColor: Role.raised.uiColor)
    /// Body text, titles, the send key.
    static let ink = Color(uiColor: Role.ink.uiColor)
    /// Secondary text and live activity.
    static let dim = Color(uiColor: Role.dim.uiColor)
    /// Times, project names, placeholders on a panel.
    static let quiet = Color(uiColor: Role.quiet.uiColor)
    /// Placeholders in fields that float.
    static let hint = Color(uiColor: Role.hint.uiColor)
    /// A card that waits for a decision.
    static let lit = Color(uiColor: Role.lit.uiColor)
    /// Secondary buttons and choices on such a card.
    static let litFill = Color(uiColor: Role.litFill.uiColor)
    /// The one solid button. Its text is `onLamp`.
    static let lamp = Color(uiColor: Role.lamp.uiColor)
    static let onLamp = Color(uiColor: Role.onLamp.uiColor)
    /// The diamond of “等你确认”.
    static let lampInk = Color(uiColor: Role.lampInk.uiColor)
    /// Caret, selection, strings in code, links.
    static let tint = Color(uiColor: Role.tint.uiColor)
    static let bad = Color(uiColor: Role.bad.uiColor)
    static let add = Color(uiColor: Role.add.uiColor)
    static let addBack = Color(uiColor: Role.addBack.uiColor)
    static let deleteBack = Color(uiColor: Role.deleteBack.uiColor)
    /// Hairlines between rows.
    static let line = Color(uiColor: Role.line.uiColor)
    /// Rim of floating material before iOS 26.
    static let edge = Color(uiColor: Role.edge.uiColor)
    static let screen = Color(uiColor: Role.screen.uiColor)
    static let screenInk = Color(uiColor: Role.screenInk.uiColor)
    static let screenKey = Color(uiColor: Role.screenKey.uiColor)
    static let echo = Color(uiColor: Role.echo.uiColor)
}

extension UIColor {
    convenience init(rgb: UInt32, alpha: Double = 1) {
        self.init(red: CGFloat((rgb >> 16) & 255) / 255, green: CGFloat((rgb >> 8) & 255) / 255,
                  blue: CGFloat(rgb & 255) / 255, alpha: CGFloat(alpha))
    }
}

/// WCAG contrast, used by the unit tests that guard the palette.
enum Contrast {
    static func luminance(_ rgb: UInt32) -> Double {
        func channel(_ shift: UInt32) -> Double {
            let value = Double((rgb >> shift) & 255) / 255
            return value <= 0.03928 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * channel(16) + 0.7152 * channel(8) + 0.0722 * channel(0)
    }

    static func ratio(_ a: UInt32, _ b: UInt32) -> Double {
        let x = luminance(a), y = luminance(b)
        return (max(x, y) + 0.05) / (min(x, y) + 0.05)
    }
}

import SwiftUI

enum Space {
    static let xs: CGFloat = 4
    static let s: CGFloat = 8
    static let m: CGFloat = 12
    static let l: CGFloat = 16
    static let xl: CGFloat = 20
    static let xxl: CGFloat = 28
}

/// Page margins. Bars sit closer to the edge than text.
enum Margin {
    static let list: CGFloat = 16
    static let text: CGFloat = 20
    static let bar: CGFloat = 12
}

enum Radius {
    static let card: CGFloat = 24
    static let option: CGFloat = 18
    static let bubble: CGFloat = 21
    static let code: CGFloat = 14
    static let panel: CGFloat = 32
    static let crew: CGFloat = 22
    static let menu: CGFloat = 22
}

enum Size {
    /// Smallest area that may react to a finger.
    static let touch: CGFloat = 44
    static let button: CGFloat = 44
    static let bar: CGFloat = 50
    static let key: CGFloat = 34
    static let strip: CGFloat = 30
    /// Longest comfortable line of text.
    static let reading: CGFloat = 680
    /// Avatar cell in the inbox: 12 × 3 points.
    static let avatar: CGFloat = 36
}

extension RoundedRectangle {
    /// Continuous corners everywhere, never the default circular ones.
    static func soft(_ radius: CGFloat) -> RoundedRectangle {
        RoundedRectangle(cornerRadius: radius, style: .continuous)
    }
}

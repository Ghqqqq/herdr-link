import CoreGraphics

/// Lines and blocks of text tables. Drawn as geometry, because glyphs of a font
/// leave gaps between the rows.
enum TerminalFrames {
    /// Weight of the arms up, right, down and left for U+2500 to U+257F.
    /// 0 none, 1 light, 2 heavy, 3 double. Arcs and diagonals are drawn separately.
    private static let arms: [UInt8] = Array(("01010202101020200101020210102020010102021010202001100210012002200011001200210022110012002100220010011002200120021110121021101120"
        + "21202210122022201011101220111021202120121022202201110112021102120121012202210222110111021201120221012102220122021111111212111212"
        + "21111121212121122211112212212212122221222221222201010202101020200303303003100130033000130031003313003100330010033001300313103130"
        + "33301013303130330313013103331303310133031313313133330000000000000000000000000000000110000100001000022000020000200201102001022010").utf8).map { $0 - 48 }

    /// False when this is not a character of a frame.
    static func draw(_ code: UInt32, in box: CGRect, scale: CGFloat, size: CGFloat, _ context: CGContext, _ ink: CGColor) -> Bool {
        switch code {
        case 0x2500...0x257F: line(code, box, scale, size, context, ink)
        case 0x2580...0x259F: block(code, box, scale, context, ink)
        case 0xE0B0...0xE0B7: arrow(code, box, context, ink)
        default: return false
        }
        return true
    }

    private static func line(_ code: UInt32, _ box: CGRect, _ scale: CGFloat, _ size: CGFloat, _ context: CGContext, _ ink: CGColor) {
        func snap(_ value: CGFloat) -> CGFloat { (value * scale).rounded() / scale }
        let light = max(1, (size / 13 * scale).rounded()) / scale
        let x = snap(box.midX - light / 2) + light / 2, y = snap(box.midY - light / 2) + light / 2
        context.setFillColor(ink)
        context.setStrokeColor(ink)
        context.setLineWidth(light)

        if (0x256D...0x2570).contains(code) {
            // Quarter circles that meet straight neighbours exactly.
            let down = code == 0x256D || code == 0x256E, right = code == 0x256D || code == 0x2570
            let radius = min(box.width, box.height) / 2
            let end = CGPoint(x: right ? box.maxX : box.minX, y: y)
            context.move(to: CGPoint(x: x, y: down ? box.maxY : box.minY))
            context.addArc(tangent1End: CGPoint(x: x, y: y), tangent2End: end, radius: radius)
            context.addLine(to: end)
            context.strokePath()
            return
        }
        if (0x2571...0x2573).contains(code) {
            if code != 0x2572 { context.move(to: CGPoint(x: box.minX, y: box.maxY)); context.addLine(to: CGPoint(x: box.maxX, y: box.minY)) }
            if code != 0x2571 { context.move(to: CGPoint(x: box.minX, y: box.minY)); context.addLine(to: CGPoint(x: box.maxX, y: box.maxY)) }
            context.strokePath()
            return
        }

        let index = Int(code - 0x2500) * 4
        let up = arms[index], right = arms[index + 1], down = arms[index + 2], left = arms[index + 3]
        let dashes = (0x2504...0x2507).contains(code) ? 3 : (0x2508...0x250B).contains(code) ? 4 : (0x254C...0x254F).contains(code) ? 2 : 0
        func thickness(_ weight: UInt8) -> CGFloat { weight == 2 ? light * 2 : light }
        let gap = light * 1.5

        func horizontal(_ from: CGFloat, _ to: CGFloat, _ weight: UInt8) {
            guard weight > 0, to > from else { return }
            let thick = thickness(weight)
            for offset in weight == 3 ? [-gap, gap] : [0] {
                let top = snap(y + offset - thick / 2)
                if dashes > 0 {
                    let step = box.width / CGFloat(dashes)
                    for part in 0..<dashes { context.fill(CGRect(x: box.minX + CGFloat(part) * step + step * 0.15, y: top, width: step * 0.7, height: thick)) }
                } else { context.fill(CGRect(x: from, y: top, width: to - from, height: thick)) }
            }
        }
        func vertical(_ from: CGFloat, _ to: CGFloat, _ weight: UInt8) {
            guard weight > 0, to > from else { return }
            let thick = thickness(weight)
            for offset in weight == 3 ? [-gap, gap] : [0] {
                let edge = snap(x + offset - thick / 2)
                if dashes > 0 {
                    let step = box.height / CGFloat(dashes)
                    for part in 0..<dashes { context.fill(CGRect(x: edge, y: box.minY + CGFloat(part) * step + step * 0.15, width: thick, height: step * 0.7)) }
                } else { context.fill(CGRect(x: edge, y: from, width: thick, height: to - from)) }
            }
        }
        if dashes > 0 {
            horizontal(box.minX, box.maxX, right)
            vertical(box.minY, box.maxY, down)
            return
        }
        // Arms reach far enough over the middle to close the corner.
        func reach(_ a: UInt8, _ b: UInt8) -> CGFloat {
            let most = max(a, b)
            return most == 3 ? gap + light / 2 : thickness(most) / 2
        }
        let across = reach(up, down), along = reach(left, right)
        horizontal(box.minX, x + across, left)
        horizontal(x - across, box.maxX, right)
        vertical(box.minY, y + along, up)
        vertical(y - along, box.maxY, down)
    }

    private static func block(_ code: UInt32, _ box: CGRect, _ scale: CGFloat, _ context: CGContext, _ ink: CGColor) {
        func snap(_ value: CGFloat) -> CGFloat { (value * scale).rounded() / scale }
        context.setFillColor(ink)
        func part(_ x0: CGFloat, _ y0: CGFloat, _ x1: CGFloat, _ y1: CGFloat) {
            let left = snap(box.minX + box.width * x0), top = snap(box.minY + box.height * y0)
            context.fill(CGRect(x: left, y: top, width: snap(box.minX + box.width * x1) - left, height: snap(box.minY + box.height * y1) - top))
        }
        switch code {
        case 0x2580: part(0, 0, 1, 0.5)
        case 0x2581...0x2588: part(0, 1 - CGFloat(code - 0x2580) / 8, 1, 1)
        case 0x2589...0x258F: part(0, 0, CGFloat(0x2590 - code) / 8, 1)
        case 0x2590: part(0.5, 0, 1, 1)
        case 0x2591...0x2593:
            context.saveGState()
            context.setAlpha([0.25, 0.5, 0.75][Int(code - 0x2591)])
            part(0, 0, 1, 1)
            context.restoreGState()
        case 0x2594: part(0, 0, 1, 0.125)
        case 0x2595: part(0.875, 0, 1, 1)
        default:
            // Quarters: upper left, upper right, lower left, lower right.
            let quarters: [UInt8] = [0b0010, 0b0001, 0b1000, 0b1011, 0b1001, 0b1110, 0b1101, 0b0100, 0b0110, 0b0111]
            let set = quarters[Int(code - 0x2596)]
            if set & 8 != 0 { part(0, 0, 0.5, 0.5) }
            if set & 4 != 0 { part(0.5, 0, 1, 0.5) }
            if set & 2 != 0 { part(0, 0.5, 0.5, 1) }
            if set & 1 != 0 { part(0.5, 0.5, 1, 1) }
        }
    }

    /// Ends of the coloured segments in a prompt.
    private static func arrow(_ code: UInt32, _ box: CGRect, _ context: CGContext, _ ink: CGColor) {
        let left = code == 0xE0B0 || code == 0xE0B1 || code == 0xE0B4 || code == 0xE0B5
        let base = left ? box.minX : box.maxX, tip = left ? box.maxX : box.minX
        context.setFillColor(ink)
        context.setStrokeColor(ink)
        context.setLineWidth(1)
        context.move(to: CGPoint(x: base, y: box.minY))
        if code < 0xE0B4 { context.addLine(to: CGPoint(x: tip, y: box.midY)); context.addLine(to: CGPoint(x: base, y: box.maxY)) }
        else {
            context.addCurve(to: CGPoint(x: base, y: box.maxY), control1: CGPoint(x: base + (tip - base) * 1.33, y: box.minY),
                             control2: CGPoint(x: base + (tip - base) * 1.33, y: box.maxY))
        }
        if code % 2 == 0 { context.closePath(); context.fillPath() } else { context.strokePath() }
    }
}

import SwiftMath
import SwiftUI
import UIKit

/// A formula that is drawn. It has no colour of its own, and it may be in pieces: between them a line can end.
final class FormulaPicture: Sendable {
    struct Piece: Sendable {
        let image: UIImage
        let width: CGFloat
        /// What follows is still between brackets, so a line rather ends elsewhere.
        var isInside = false
    }

    let pieces: [Piece]
    let height: CGFloat
    /// From the lower edge up to the line on which the letters stand.
    let drop: CGFloat
    var width: CGFloat { pieces.reduce(0) { $0 + $1.width } }

    static let scale: CGFloat = 3
    /// Letters of this font are smaller than those around them.
    static let ratio: CGFloat = 1.08

    private static let cache = PrivateCache<FormulaPicture?>("formulas", limit: 600)

    /// The size of the last text, for those that are drawn before they are seen.
    nonisolated(unsafe) static var lastSize: CGFloat = 17

    /// nil: it can not be read as a formula, so it is shown as it was written. From any thread.
    /// `size`: of the letters around it.
    static func of(_ formula: Formula, size: CGFloat, since epoch: Int = Purge.epoch) -> FormulaPicture? {
        let key = "\(Int((size * 10).rounded())) \(formula.isDisplay) \(formula.source)"
        if let hit = cache[key] { return hit }
        let new = MathLayout(formula.prepared, size: size * ratio, isDisplay: formula.isDisplay, breaksFrom: size * 7)
            .flatMap { FormulaPicture($0, isDisplay: formula.isDisplay, size: size) }
        cache.keep(new, for: key, since: epoch)
        return new
    }

    private init?(_ layout: MathLayout, isDisplay: Bool, size: CGFloat) {
        func whole(_ value: CGFloat) -> CGFloat { (value * Self.scale).rounded(.up) / Self.scale }
        // Slanted letters reach a little over their width. Above and below every bit would push the lines apart.
        let edge: CGFloat = 1, rim = 1 / Self.scale, drop = whole(layout.descent) + rim, height = whole(layout.ascent) + rim + drop
        let end = whole(layout.width) + 2 * edge
        // Something this large is no formula for a phone, and a picture of it would take all the memory.
        guard end < 6_000, height < 2_000, end * height < 2_000_000 else { return nil }
        var cuts: [(x: CGFloat, isInside: Bool)] = []
        for (index, place) in layout.breaks.enumerated() {
            let x = whole(place.x), last = cuts.last?.x ?? 0
            guard x - last > size * 0.8, end - x > size * 0.8 else { continue }
            // Within a line of words brackets stay together, when that is possible at all.
            if !isDisplay, place.isInside {
                let next = layout.breaks[index...].first { !$0.isInside }?.x ?? end
                if next - last < size * 11 { continue }
            }
            cuts.append((x, place.isInside))
        }
        var start: CGFloat = 0
        var pieces: [Piece] = []
        for cut in cuts + [(end, false)] {
            let width = cut.x - start
            guard let image = Self.image(layout, from: start, width: width, height: height, edge: edge, drop: drop) else { return nil }
            pieces.append(Piece(image: image, width: width, isInside: cut.isInside))
            start = cut.x
        }
        self.pieces = pieces
        self.height = height
        self.drop = drop
    }

    /// Only how much there is at each point. The colour comes from the text.
    private static func image(_ layout: MathLayout, from start: CGFloat, width: CGFloat, height: CGFloat, edge: CGFloat, drop: CGFloat) -> UIImage? {
        let size = (width: Int((width * scale).rounded()), height: Int((height * scale).rounded()))
        guard size.width > 0, size.height > 0, let context = CGContext(data: nil, width: size.width, height: size.height, bitsPerComponent: 8, bytesPerRow: 0,
                                                                       space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.alphaOnly.rawValue) else { return nil }
        context.scaleBy(x: scale, y: scale)
        layout.draw(in: context, at: CGPoint(x: edge - start, y: drop))
        return context.makeImage().map { UIImage(cgImage: $0, scale: scale, orientation: .up).withRenderingMode(.alwaysTemplate) }
    }

    /// Draws what a text has, so that it is there when the text comes into view.
    static func prepare(_ text: AttributedString, since epoch: Int) {
        for (formula, _) in text.runs[FormulaAttribute.self] { if let formula { _ = of(formula, size: lastSize, since: epoch) } }
    }
}

extension Formula {
    /// The letters that stand for it, marked like those within a text.
    var text: AttributedString {
        var result = AttributedString(words.isEmpty ? source : words)
        result[FormulaAttribute.self] = self
        return result
    }
}

/// Words by an assistant, with the formulas in them.
struct ProseText: View {
    let text: AttributedString
    let role: TextRole

    init(_ text: AttributedString, _ role: TextRole) {
        self.text = text
        self.role = role
    }

    var body: some View {
        if text.runs.contains(where: { $0[FormulaAttribute.self] != nil }) { FormulaWords(text: text, role: role) } else { Text(text).role(role) }
    }
}

private struct FormulaWords: View {
    let text: AttributedString
    let role: TextRole
    @ScaledMetric private var size: CGFloat

    init(text: AttributedString, role: TextRole) {
        self.text = text
        self.role = role
        let base: CGFloat = switch role.style { case .title3: 20; case .callout: 16; case .subheadline: 15; case .footnote: 13; default: 17 }
        _size = ScaledMetric(wrappedValue: base, relativeTo: role.style)
    }

    var body: some View {
        let parts = Self.parts(text)
        if parts.count == 1, case .line(let line) = parts[0] { words(line) } else {
            VStack(alignment: .leading, spacing: 10) {
                ForEach(Array(parts.enumerated()), id: \.offset) { _, part in
                    switch part {
                    case .line(let line): words(line)
                    case .display(let formula): FormulaBlock(formula: formula, role: role)
                    }
                }
            }
        }
    }

    enum Part: Equatable {
        case line(AttributedString)
        case display(Formula)
    }

    /// A formula that wants its own line gets it, also in the middle of a sentence. Pure, tested.
    static func parts(_ text: AttributedString) -> [Part] {
        var result: [Part] = [], start = text.startIndex
        func close(_ end: AttributedString.Index) {
            var line = text[start..<end]
            while let first = line.characters.first, first.isWhitespace { line = line[line.characters.index(after: line.startIndex)...] }
            while let last = line.characters.last, last.isWhitespace { line = line[..<line.characters.index(before: line.endIndex)] }
            // A full stop behind it does not get a line of its own.
            if !result.isEmpty, line.characters.count == 1, let only = line.characters.first, ".,;。，；".contains(only) { return }
            if !line.characters.isEmpty { result.append(.line(AttributedString(line))) }
        }
        for (formula, range) in text.runs[FormulaAttribute.self] {
            guard let formula, formula.isDisplay else { continue }
            close(range.lowerBound)
            result.append(.display(formula))
            start = range.upperBound
        }
        close(text.endIndex)
        return result
    }

    private static let most = 120
    private static let closers = Set("，。、；：！？）】》」”’…,.;:!?)]}%"), openers = Set("（【《「“‘([{")

    private func words(_ line: AttributedString) -> some View {
        var result = Text(verbatim: ""), count = 0, follows = false
        for (formula, range) in line.runs[FormulaAttribute.self] {
            let part = AttributedString(line[range])
            guard let formula, count < Self.most else {
                // No line begins with a comma or ends with a bracket because of the picture beside it.
                let hasCloser = follows && part.characters.first.map(Self.closers.contains) == true
                let hasOpener = range.upperBound < line.endIndex && part.characters.last.map(Self.openers.contains) == true
                result = result + Text(verbatim: hasCloser ? "\u{2060}" : "") + Text(part) + Text(verbatim: hasOpener ? "\u{2060}" : "")
                follows = false
                continue
            }
            count += 1
            follows = true
            guard let picture = FormulaPicture.of(formula, size: size) else {
                result = result + Text(verbatim: formula.source).font(.callout.monospaced())
                continue
            }
            for piece in picture.pieces {
                guard let drawn = piece.image.cgImage else { continue }
                result = result + Text(Image(decorative: drawn, scale: FormulaPicture.scale).renderingMode(.template)).baselineOffset(-picture.drop)
            }
        }
        // Pictures within a text are never said, whatever they are called, so the letters are there for VoiceOver.
        return result.role(role).accessibilityRepresentation { Text(line) }
            .onChange(of: size, initial: true) { if role == .body { FormulaPicture.lastSize = size } }
    }
}

/// A formula on lines of its own. It gets a little smaller before it breaks, and only what has no place to break moves sideways.
struct FormulaBlock: View {
    let formula: Formula
    var role = TextRole.body
    var ground: Color = Tone.ground
    @ScaledMetric(relativeTo: .body) private var unit: CGFloat = 1

    var body: some View {
        let size = (role.style == .subheadline ? 15 : role.style == .footnote ? 13 : 17) * unit
        Group {
            if let picture = FormulaPicture.of(formula, size: size) {
                ViewThatFits(in: .horizontal) {
                    FormulaLines(picture: picture, indent: size * 1.5) {
                        // Their place tells them how large they are.
                        ForEach(picture.pieces.indices, id: \.self) { Image(uiImage: picture.pieces[$0].image).renderingMode(.template).resizable() }
                    }
                    SideScroll(ground: ground) {
                        HStack(spacing: 0) { ForEach(picture.pieces.indices, id: \.self) { Image(uiImage: picture.pieces[$0].image).renderingMode(.template) } }
                    }
                }
                .alignmentGuide(.firstTextBaseline) { _ in picture.height - picture.drop }
            } else {
                SideScroll(ground: ground) { Text(verbatim: formula.source).role(.code).fixedSize() }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .contextMenu { Button("复制公式", systemImage: "doc.on.doc") { UIPasteboard.general.string = formula.source } }
        .accessibilityElement(children: .ignore).accessibilityLabel(formula.words).accessibilityIdentifier("formula")
    }
}

/// The pieces side by side, and in the next line when there is no more room.
struct FormulaLines: Layout {
    let picture: FormulaPicture
    var indent: CGFloat = 24
    /// Smaller letters are hard to read.
    static let smallest: CGFloat = 0.7, shrinks: CGFloat = 0.84, gap: CGFloat = 6

    struct Plan: Equatable {
        var scale: CGFloat
        var rows: [Range<Int>]
    }

    /// Pure, tested.
    static func plan(_ widths: [CGFloat], inside: [Bool], width: CGFloat, indent: CGFloat) -> Plan {
        let all = widths.reduce(0, +)
        if all <= width { return Plan(scale: 1, rows: [0..<widths.count]) }
        if all * shrinks <= width || widths.count == 1 { return Plan(scale: max(smallest, width / all), rows: [0..<widths.count]) }
        let widest = widths.enumerated().map { $1 + ($0 == 0 ? 0 : indent) }.max() ?? 0
        let scale = max(smallest, min(1, width / max(1, widest)))
        var rows: [Range<Int>] = [], start = 0
        while start < widths.count {
            let room = width / scale - (start == 0 ? 0 : indent)
            var used: CGFloat = 0, end = start, outside: (end: Int, used: CGFloat)?
            while end < widths.count, end == start || used + widths[end] <= room {
                used += widths[end]
                end += 1
                if !inside[end - 1] { outside = (end, used) }
            }
            // Brackets stay together, unless most of the line would be empty.
            if end < widths.count, let outside, outside.used > room * 0.4 { end = outside.end }
            rows.append(start..<end)
            start = end
        }
        return Plan(scale: scale, rows: rows)
    }

    private func plan(_ width: CGFloat) -> Plan { Self.plan(picture.pieces.map(\.width), inside: picture.pieces.map(\.isInside), width: width, indent: indent) }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        // Without a width this is the least that it needs, by which `ViewThatFits` decides.
        let least = (picture.pieces.enumerated().map { $1.width + ($0 == 0 ? 0 : indent) }.max() ?? 0) * Self.smallest
        let width = proposal.width ?? least, plan = plan(width)
        let widths = plan.rows.enumerated().map { row, range in ((row == 0 ? 0 : indent) + picture.pieces[range].reduce(0) { $0 + $1.width }) * plan.scale }
        return CGSize(width: proposal.width == nil ? least : widths.max() ?? 0, height: CGFloat(plan.rows.count) * (picture.height * plan.scale + Self.gap) - Self.gap)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        let plan = plan(proposal.width ?? bounds.width), height = picture.height * plan.scale
        for (row, range) in plan.rows.enumerated() {
            // On whole points of the screen, or the letters are blurred.
            var x = bounds.minX + (row == 0 ? 0 : (indent * plan.scale * FormulaPicture.scale).rounded() / FormulaPicture.scale)
            for index in range where index < subviews.count {
                let width = picture.pieces[index].width * plan.scale
                subviews[index].place(at: CGPoint(x: x, y: bounds.minY + CGFloat(row) * (height + Self.gap)), proposal: ProposedViewSize(width: width, height: height))
                x += width
            }
        }
    }
}

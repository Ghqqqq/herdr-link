import CoreGraphics
import Foundation
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// One formula, laid out in one line. What Herdr Link uses of this library.
///
/// The library keeps a few things for all formulas, so only one is made or drawn at a time.
public final class MathLayout: @unchecked Sendable {
    public let width: CGFloat, ascent: CGFloat, descent: CGFloat
    /// Places where a line may end: at a sign like “=” or “+”, and behind a comma. `isInside`: between brackets.
    /// On lines of its own a formula goes on with the sign, within words the sign ends the line.
    public let breaks: [(x: CGFloat, isInside: Bool)]
    private let display: MTMathListDisplay
    private static let lock = NSLock()

    /// nil: this is no formula, or one that nobody can read.
    /// `breaksFrom`: a shorter one never ends within a line.
    public init?(_ source: String, size: CGFloat, isDisplay: Bool, breaksFrom: CGFloat = .infinity) {
        Self.lock.lock()
        defer { Self.lock.unlock() }
        guard let list = Self.list(source), !list.atoms.isEmpty else { return nil }
        let font = MathFont.latinModernFont.mtfont(size: size), style: MTLineStyle = isDisplay ? .display : .text
        guard let line = MTTypesetter.createLineForMathList(list, font: font, style: style),
              line.width.isFinite, line.ascent.isFinite, line.descent.isFinite, line.width > 0 else { return nil }
        line.textColor = .black
        display = line
        width = line.width
        ascent = max(0, line.ascent)
        descent = max(0, line.descent)
        breaks = line.width <= breaksFrom ? [] : Self.ends(list.atoms).prefix(60).compactMap { end, isInside in
            // An empty letter behind the sign keeps it a sign between two things.
            let first = MTMathList(atoms: Array(list.atoms[...end]) + [MTMathAtom(type: .ordinary, value: "")])
            guard let part = MTTypesetter.createLineForMathList(first, font: font, style: style), part.width > 0 else { return nil }
            // The space of TeX around such a sign, in eighteenths of the size.
            let type = list.atoms[end].type, space: CGFloat = switch type { case .relation: 5; case .binaryOperator: 4; default: 3 }
            var x = part.width + space * size / 18
            if isDisplay, type != .punctuation {
                guard end > 0, let before = MTTypesetter.createLineForMathList(MTMathList(atoms: Array(list.atoms[..<end])), font: font, style: style), before.width > 0 else { return nil }
                x = before.width + space * size / 36
            }
            return x < line.width - 1 ? (x, isInside) : nil
        }
    }

    /// The formula begins at `point`, which lies on its base line. The y axis of the context points up.
    public func draw(in context: CGContext, at point: CGPoint) {
        Self.lock.lock()
        defer { Self.lock.unlock() }
        // Lines go to the context that is current, not to the one that is given.
        #if os(iOS)
        UIGraphicsPushContext(context)
        defer { UIGraphicsPopContext() }
        #else
        let current = NSGraphicsContext.current
        NSGraphicsContext.current = NSGraphicsContext(cgContext: context, flipped: false)
        defer { NSGraphicsContext.current = current }
        #endif
        display.position = point
        // Lines and large signs take the colour that is there.
        context.setFillColor(gray: 0, alpha: 1)
        context.setStrokeColor(gray: 0, alpha: 1)
        display.draw(context)
    }

    /// A command that is not known is shown by its name, and the rest stays a formula.
    private static func list(_ source: String) -> MTMathList? {
        var source = source
        for _ in 0..<6 {
            var error: NSError?
            let list = MTMathListBuilder.build(fromString: source, error: &error)
            guard let error else { return list }
            guard error.code == MTParseErrors.invalidCommand.rawValue,
                  let range = error.localizedDescription.range(of: #"\\[A-Za-z]+"#, options: .regularExpression) else { return nil }
            let name = String(error.localizedDescription[range])
            let known = source.replacingOccurrences(of: NSRegularExpression.escapedPattern(for: name) + "(?![A-Za-z])", with: "\\\\mathrm{\(name.dropFirst())}", options: .regularExpression)
            guard known != source else { return nil }
            source = known
        }
        return nil
    }

    private static func ends(_ atoms: [MTMathAtom]) -> [(Int, Bool)] {
        var result: [(Int, Bool)] = [], depth = 0
        for (index, atom) in atoms.enumerated().dropLast() {
            switch atom.type {
            case .open: depth += 1
            case .close: depth = max(0, depth - 1)
            case .relation: result.append((index, depth > 0))
            case .binaryOperator:
                // The sign of a number stays with it.
                guard index > 0, ![.open, .relation, .binaryOperator, .punctuation, .largeOperator].contains(atoms[index - 1].type) else { continue }
                result.append((index, depth > 0))
            case .punctuation:
                // “10,000” is one number.
                if index > 0, atoms[index - 1].type == .number, atoms[index + 1].type == .number { continue }
                result.append((index, depth > 0))
            default: break
            }
        }
        return result
    }
}

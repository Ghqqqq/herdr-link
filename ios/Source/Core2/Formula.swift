import Foundation

/// A formula in a text, as it was written between its signs: `$…$`, `$$…$$`, `\(…\)`, `\[…\]`.
struct Formula: Hashable, Sendable {
    var source: String
    /// It stands on lines of its own.
    var isDisplay: Bool

    /// Longer ones, and deeper ones, are left as they were written.
    static let longest = 4_000, deepest = 24

    /// The same in letters, for lists, notices, search and VoiceOver: “rₜ(θ)”.
    var words: String { Self.words(source) }
}

/// Lies on the letters that stand for a formula.
enum FormulaAttribute: AttributedStringKey {
    typealias Value = Formula
    static let name = "HerdrLink.Formula"
}

// MARK: Is it one?

extension Formula {
    typealias Bytes = ArraySlice<UInt8>

    private static func isSpace(_ b: UInt8) -> Bool { b == 32 || b == 9 || b == 10 || b == 13 }
    private static func isLetter(_ b: UInt8) -> Bool { (65...90).contains(b) || (97...122).contains(b) }
    private static func isDigit(_ b: UInt8) -> Bool { (48...57).contains(b) }

    static func trimmed(_ bytes: Bytes) -> Bytes {
        var value = bytes
        while let first = value.first, isSpace(first) { value = value.dropFirst() }
        while let last = value.last, isSpace(last) { value = value.dropLast() }
        return value
    }

    /// The formula that begins at `start`, and where the text goes on. Prices and names of a shell
    /// have the same sign, so in doubt it is none.
    static func found(in bytes: Bytes, at start: Int) -> (formula: Formula, end: Int)? {
        let end = bytes.endIndex
        guard start + 2 < end else { return nil }
        switch (bytes[start], bytes[start + 1]) {
        case (92, 40): // \( … \)
            guard let close = closing([92, 41], in: bytes, from: start + 2) else { return nil }
            return made(bytes[(start + 2)..<close], isDisplay: false, isSure: false).map { ($0, close + 2) }
        case (92, 91): // \[ … \]
            guard let close = closing([92, 93], in: bytes, from: start + 2) else { return nil }
            return made(bytes[(start + 2)..<close], isDisplay: true, isSure: false, needsSign: true).map { ($0, close + 2) }
        case (36, 36):
            guard let close = closing([36, 36], in: bytes, from: start + 2) else { return nil }
            return made(bytes[(start + 2)..<close], isDisplay: true, isSure: false).map { ($0, close + 2) }
        case (36, let first):
            // “US$5”, “A$B”: a sign within a word opens nothing, and a blank behind it needs another
            // one at the end, and a command between them.
            let isLoose = first == 32
            guard isLoose || !isSpace(first), start == bytes.startIndex || !(isLetter(bytes[start - 1]) || isDigit(bytes[start - 1]) || bytes[start - 1] == 36) else { return nil }
            var i = start + 1, depth = 0
            while i < end, i - start <= longest {
                switch bytes[i] {
                case 92: i += 1
                case 123: depth += 1
                case 125: depth -= 1
                case 36:
                    // Within braces it belongs to words: `\text{if $x$}`.
                    if depth > 0 { break }
                    guard isLoose == isSpace(bytes[i - 1]), !isLoose || zip(bytes[start..<i], bytes[(start + 1)..<i]).contains(where: { $0 == 92 && isLetter($1) }) else { return nil }
                    // “$A:$B” goes on with a name.
                    if i + 1 < end, isLetter(bytes[i + 1]) || isDigit(bytes[i + 1]) || [36, 95, 123].contains(bytes[i + 1]) { return nil }
                    return made(bytes[(start + 1)..<i], isDisplay: false, isSure: false).map { ($0, i + 1) }
                default: break
                }
                i += 1
            }
            return nil
        default: return nil
        }
    }

    private static func closing(_ mark: [UInt8], in bytes: Bytes, from start: Int) -> Int? {
        var i = start
        let end = min(bytes.endIndex, start + longest + 1)
        while i + 1 < end {
            if bytes[i] == mark[0], bytes[i + 1] == mark[1] { return i }
            i += bytes[i] == 92 ? 2 : 1
        }
        return nil
    }

    /// `isSure`: its signs stand on lines of their own, or it has the name of an environment.
    /// `needsSign`: brackets are also escaped to show them, as in `\[1\]`.
    static func made(_ bytes: Bytes, isDisplay: Bool, isSure: Bool, needsSign: Bool = false) -> Formula? {
        var inside = trimmed(bytes)
        // Some write $`…`$, so that nothing else touches it.
        if inside.count > 2, inside.first == 96, inside.last == 96 { inside = trimmed(inside.dropFirst().dropLast()) }
        guard !inside.isEmpty, inside.count <= longest, !inside.contains(96), isBalanced(inside) else { return nil }
        guard isSure || looksRight(inside, needsSign: needsSign) else { return nil }
        return Formula(source: String(decoding: inside, as: UTF8.self), isDisplay: isDisplay)
    }

    private static func isBalanced(_ bytes: Bytes) -> Bool {
        var depth = 0, i = bytes.startIndex
        while i < bytes.endIndex {
            switch bytes[i] {
            case 92: i += 1
            case 123: depth += 1; if depth > deepest { return false }
            case 125: depth -= 1; if depth < 0 { return false }
            default: break
            }
            i += 1
        }
        return depth == 0
    }

    private static func looksRight(_ bytes: Bytes, needsSign: Bool) -> Bool {
        guard let first = bytes.first, let last = bytes.last else { return false }
        var hasCommand = false, hasSign = false, isStrong = false, isForeign = false, breaks = 0, brackets = 0
        /// Letters of this word, and whether only blanks are between it and a long one before it.
        var letters = 0, follows = false, isProse = false
        var i = bytes.startIndex
        while i < bytes.endIndex {
            let b = bytes[i]
            if isLetter(b) {
                letters += 1
                if letters == 3 { if follows { isProse = true }; follows = true }
            } else {
                if !isSpace(b) || letters > 0 && letters < 3 { follows = false }
                letters = 0
            }
            switch b {
            case 92:
                if i + 1 < bytes.endIndex, isLetter(bytes[i + 1]) { hasCommand = true }
                i += 1
            case 94, 95, 61: hasSign = true; isStrong = true
            case 60, 62, 43: hasSign = true
            case 40, 91: brackets += 1
            case 41, 93: brackets -= 1
            case 10: breaks += 1
            case 128...: isForeign = true
            default: break
            }
            i += 1
        }
        if hasCommand { return true }
        // What ends with a sign that joins, or begins like a path, was cut out of something else.
        if bytes.count > 1, [47, 58, 59, 95, 94, 38, 64].contains(last) { return false }
        if first == 47 || first == 46 && !(bytes.count > 1 && isDigit(bytes[bytes.startIndex + 1])) { return false }
        // “5 per month or 10”, “5 (US”, and Chinese between two prices.
        if isProse || brackets != 0 || isForeign && !isStrong || breaks > 0 && !isStrong { return false }
        return !needsSign || hasSign
    }

    /// Environments that are formulas also without signs around them.
    private static let environments: Set<String> = ["equation", "align", "gather", "multline", "eqnarray", "flalign", "alignat", "aligned", "gathered", "split", "cases",
                                                    "matrix", "pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix", "array"]

    /// The name in a line that begins with `\begin{name}`.
    static func environment(_ line: Bytes) -> String? {
        guard line.starts(with: #"\begin{"#.utf8), let close = line.prefix(40).firstIndex(of: 125) else { return nil }
        let name = String(decoding: line[(line.startIndex + 7)..<close], as: UTF8.self)
        return environments.contains(name.last == "*" ? String(name.dropLast()) : name) ? name : nil
    }
}

// MARK: For the library

extension Formula {
    private static let drops: Set<String> = ["nonumber", "notag", "hline", "displaylimits", "allowbreak", "nobreak", "relax", "centering", "noindent", "strut"]
    private static let dropsOne: Set<String> = ["label", "vspace", "vphantom", "cline", "ref", "eqref"]
    private static let gaps: Set<String> = ["hfill", "hfil", "hspace", "hskip", "phantom", "hphantom"]
    private static let others: [String: String] = [
        "mathds": #"\mathbb"#, "mathbbm": #"\mathbb"#, "dotsc": #"\ldots"#, "dotso": #"\ldots"#, "dotsb": #"\cdots"#, "dotsm": #"\cdots"#, "dotsi": #"\cdots"#,
        "argmax": #"\operatorname*{argmax}"#, "argmin": #"\operatorname*{argmin}"#, "softmax": #"\operatorname{softmax}"#,
        "triangleq": #"\overset{\triangle}{=}"#, "coloneqq": #"\coloneq"#, "textnormal": #"\text"#, "middle": #"\big"#,
    ]
    private static let wordy: Set<String> = ["text", "textbf", "textit", "textrm", "textsf", "texttt", "textnormal", "mbox", "emph"]

    /// The formula in the commands that the library knows.
    var prepared: String {
        let source = Array(source.utf8)
        var result: [UInt8] = []
        result.reserveCapacity(source.count)
        /// Depths at which words began, and whether a formula is open in them.
        var words: [(depth: Int, isOpen: Bool)] = []
        var depth = 0, i = 0
        func group(at start: Int) -> (inside: Bytes, end: Int)? {
            var i = start
            while i < source.count, Self.isSpace(source[i]) { i += 1 }
            guard i < source.count, source[i] == 123 else { return nil }
            let first = i + 1
            var level = 0
            while i < source.count {
                if source[i] == 92 { i += 2; continue }
                if source[i] == 123 { level += 1 }
                if source[i] == 125 { level -= 1; if level == 0 { return (source[first..<i], i + 1) } }
                i += 1
            }
            return nil
        }
        while i < source.count {
            let b = source[i]
            if b == 92, i + 1 < source.count, Self.isLetter(source[i + 1]) {
                var end = i + 1
                while end < source.count, Self.isLetter(source[end]) { end += 1 }
                let name = String(decoding: source[(i + 1)..<end], as: UTF8.self)
                let afterStar = end < source.count && source[end] == 42 ? end + 1 : end
                i = end
                if Self.drops.contains(name) { result.append(32) }
                else if name == "limits" || name == "nolimits" {
                    // Only signs like a sum take it here. Names with something below have it anyway.
                    if let last = result.last(where: { !Self.isSpace($0) }), last != 125 { result += Array(("\\" + name + " ").utf8) }
                } else if Self.dropsOne.contains(name) {
                    if let one = group(at: afterStar) { i = one.end }
                } else if Self.gaps.contains(name) {
                    if let one = group(at: afterStar) { i = one.end }
                    result += Array(#"\quad "#.utf8)
                } else if name == "tag", let one = group(at: afterStar) {
                    i = one.end
                    result += Array(#"\qquad\text{("#.utf8) + one.inside + Array(")}".utf8)
                } else if name == "prescript", let up = group(at: end), let down = group(at: up.end) {
                    i = down.end
                    result += Array("{}^{".utf8) + up.inside + Array("}_{".utf8) + down.inside + Array("}".utf8)
                } else if name == "begin" || name == "end", let one = group(at: end), one.inside.elementsEqual("array".utf8) {
                    // Its columns stand in the middle, and without lines between them.
                    i = name == "begin" ? group(at: one.end)?.end ?? one.end : one.end
                    result += Array("\\\(name){matrix}".utf8)
                } else {
                    if Self.wordy.contains(name) { words.append((depth, false)) }
                    result += Array((Self.others[name] ?? "\\" + name).utf8)
                    // A name that was replaced must not grow together with the letter behind it.
                    if Self.others[name] != nil, i < source.count, Self.isLetter(source[i]) { result.append(32) }
                }
                continue
            }
            switch b {
            case 92:
                result.append(b)
                if i + 1 < source.count { result.append(source[i + 1]) }
                i += 1
            case 123: depth += 1; result.append(b)
            case 125:
                depth -= 1
                if let last = words.last, last.depth >= depth { words.removeLast() }
                result.append(b)
            case 36:
                // A formula within words ends the words for a moment.
                guard let last = words.last, last.depth < depth else { break }
                result += Array((last.isOpen ? #"\text{"# : "}").utf8)
                words[words.count - 1].isOpen.toggle()
            case 37, 35: result += [92, b]
            case 95, 38:
                // In words they are letters: `\text{loss_fn}`.
                if let last = words.last, last.depth < depth, !last.isOpen { result.append(92) }
                result.append(b)
            case 10, 13, 9: result.append(32)
            default: result.append(b)
            }
            i += 1
        }
        return String(decoding: result, as: UTF8.self)
    }
}

// MARK: In letters

extension Formula {
    private static let signs: [String: String] = [
        "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "θ", "iota": "ι",
        "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ",
        "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
        "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓", "ast": "*", "star": "⋆", "circ": "∘", "oplus": "⊕", "otimes": "⊗", "odot": "⊙",
        "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠", "approx": "≈", "equiv": "≡", "sim": "∼", "propto": "∝", "ll": "≪", "gg": "≫", "triangleq": "≜",
        "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆", "cup": "∪", "cap": "∩", "setminus": "∖", "emptyset": "∅", "varnothing": "∅", "forall": "∀", "exists": "∃",
        "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←", "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒", "mapsto": "↦",
        "uparrow": "↑", "downarrow": "↓", "sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "oint": "∮", "partial": "∂", "nabla": "∇", "infty": "∞", "sqrt": "√",
        "mid": " | ", "parallel": "∥", "perp": "⊥", "top": "ᵀ", "dagger": "†", "prime": "′", "ell": "ℓ", "hbar": "ℏ", "land": "∧", "lor": "∨", "neg": "¬", "lnot": "¬",
        "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "lvert": "|", "rvert": "|", "lVert": "‖", "rVert": "‖", "Vert": "‖", "vert": "|",
        "ldots": "…", "dots": "…", "cdots": "…", "dotsc": "…", "dotsb": "…", "vdots": "⋮", "ddots": "⋱", "quad": " ", "qquad": " ", "hline": "", "nonumber": "", "notag": "",
        "left": "", "right": "", "middle": "", "big": "", "Big": "", "bigg": "", "Bigg": "", "bigl": "", "bigr": "", "Bigl": "", "Bigr": "", "biggl": "", "biggr": "", "Biggl": "", "Biggr": "",
        "lbrace": "{", "rbrace": "}", "hat": "", "bar": "", "tilde": "", "vec": "", "dot": "", "ddot": "", "widehat": "", "widetilde": "", "overline": "", "underline": "",
        "rm": "", "bf": "", "it": "", "cal": "", "boxed": "", "limits": "", "nolimits": "", "displaystyle": "", "textstyle": "", "scriptstyle": "",
    ]
    private static let raised: [Character: Character] = ["0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
                                                         "n": "ⁿ", "i": "ⁱ", "k": "ᵏ", "t": "ᵗ", "T": "ᵀ", "ᵀ": "ᵀ", "x": "ˣ", "∗": "*", "*": "*", "′": "′", "∘": "°", "a": "ᵃ", "b": "ᵇ", "d": "ᵈ", "m": "ᵐ", "l": "ˡ", "j": "ʲ"]
    private static let lowered: [Character: Character] = ["0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎",
                                                          "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ", "l": "ₗ", "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ", "t": "ₜ", "u": "ᵤ", "v": "ᵥ", "x": "ₓ"]

    private static func words(_ source: String) -> String {
        var rest = Substring(source)
        let text = letters(&rest, level: 0)
        return text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    /// Up to the brace that ends this group.
    private static func letters(_ rest: inout Substring, level: Int) -> String {
        var result = ""
        while let next = rest.first {
            if next == "}" { if level > 0 { return result }; rest.removeFirst(); continue }
            result += piece(&rest, level: level)
        }
        return result
    }

    /// One letter, one command with what belongs to it, or one group.
    private static func piece(_ rest: inout Substring, level: Int) -> String {
        guard level <= deepest else { defer { rest = "" }; return String(rest) }
        let next = rest.removeFirst()
        func group() -> String {
            rest = rest.drop { $0.isWhitespace }
            return rest.isEmpty ? "" : piece(&rest, level: level + 1)
        }
        switch next {
        case "{":
            let inside = letters(&rest, level: level + 1)
            if rest.first == "}" { rest.removeFirst() }
            return inside
        case "^", "_":
            let inside = group().trimmingCharacters(in: .whitespaces), table = next == "^" ? raised : lowered
            let small = inside.compactMap { table[$0] }
            if !inside.isEmpty, small.count == inside.count { return String(small) }
            return inside.count <= 1 ? "\(next)\(inside)" : "\(next)(\(inside))"
        case "~", "&": return " "
        case "$": return ""
        case "\\": break
        default: return String(next)
        }
        guard let sign = rest.first else { return "" }
        guard sign.isASCII, sign.isLetter else {
            rest.removeFirst()
            switch sign {
            case "\\": return " "
            case ",", ";", ":", "!", " ", ">": return sign == "!" ? "" : " "
            case "|": return "‖"
            default: return String(sign)
            }
        }
        let name = String(rest.prefix { $0.isASCII && $0.isLetter })
        rest = rest.dropFirst(name.count)
        switch name {
        case "frac", "dfrac", "tfrac", "cfrac":
            let above = group(), below = group()
            func whole(_ text: String) -> String { text.count > 1 && text.contains { !$0.isLetter && !$0.isNumber } ? "(\(text))" : text }
            return whole(above) + "/" + whole(below)
        case "sqrt":
            var root = ""
            if rest.first == "[", let close = rest.firstIndex(of: "]") { root = String(rest[rest.index(after: rest.startIndex)..<close]); rest = rest[rest.index(after: close)...] }
            let inside = group()
            return root.compactMap { raised[$0] }.map(String.init).joined() + "√" + (inside.count > 1 ? "(\(inside))" : inside)
        case "begin", "end", "label", "color", "textcolor", "colorbox", "hspace", "vspace", "phantom":
            _ = group()
            // The columns of a table.
            if name == "begin", rest.first == "{" { _ = group() }
            return " "
        case "tag": return " (\(group()))"
        default:
            // Names like “log” are words, and styles like “mathbb” hold what is meant.
            if let known = signs[name] { return known }
            rest = rest.first == "*" ? rest.dropFirst() : rest
            if rest.first == "{" { return group() }
            return " " + name + (rest.first.map { "_^([".contains($0) } == true ? "" : " ")
        }
    }
}

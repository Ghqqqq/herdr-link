import Foundation

/// Text from the clipboard, made safe for a terminal. Pure, tested.
struct TerminalPaste: Equatable {
    static let mostLines = 200, mostBytes = 1_000_000
    /// The review shows this many characters. What it cannot show is not run.
    static let mostShown = 20_000

    let text: String
    let lineCount: Int
    private(set) var convertedTabs = false

    init?(_ raw: String) {
        // Far beyond what anybody would paste into a terminal. Not worth the work.
        guard raw.utf8.count <= Self.mostBytes else { text = ""; lineCount = .max; return }
        convertedTabs = raw.utf8.contains(9)
        let plain = raw.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n").replacingOccurrences(of: "\t", with: "    ")
        let clean = String(String.UnicodeScalarView(plain.unicodeScalars.filter { $0.value == 10 || $0.properties.generalCategory != .control }))
        let trimmed = clean.trimmingCharacters(in: .newlines)
        guard !trimmed.trimmingCharacters(in: .whitespaces).isEmpty else { return nil }
        text = trimmed
        lineCount = trimmed.utf8.reduce(1) { $0 + ($1 == 10 ? 1 : 0) }
    }

    /// Several lines act at once. A very long one cannot be checked at the cursor.
    var needsReview: Bool { convertedTabs || lineCount > 1 || text.count > 400 }

    /// What the whole of it does in a shell, or nothing when a part could not be
    /// sent. A part of a paste is never sent instead.
    var steps: [PasteStep] {
        guard problem == nil else { return [] }
        guard lineCount > 1 else { return [.text(text)] }
        return text.split(separator: "\n", omittingEmptySubsequences: false).flatMap { line -> [PasteStep] in
            line.isEmpty ? [.enter] : [.text(String(line)), .enter]
        }
    }

    /// Why nothing of it can be sent to a shell.
    var problem: String? {
        if text.isEmpty { return "这段超过了 1 MB，没有发出去。请分几次粘贴。" }
        if lineCount > Self.mostLines { return "一次最多 \(Self.mostLines) 行。请分几次粘贴，或在 Mac 上放进文件里执行。" }
        if text.count > Self.mostShown { return PasteStep.tooLong }
        return PasteStep.problem(text.components(separatedBy: "\n").filter { !$0.isEmpty }.map { .text($0) })
    }
}

enum PasteStep: Equatable {
    case text(String), enter

    static let tooLong = "这段太长，这里看不全，所以没有发出去。请分几次粘贴，或在 Mac 上放进文件里执行。"

    static func problem(_ steps: [PasteStep]) -> String? {
        if steps.count > TerminalPaste.mostLines * 2 { return "行数太多，没有发出去。" }
        if steps.text.count > TerminalPaste.mostShown { return tooLong }
        let bad = steps.contains { if case .text(let line) = $0 { return InputRule.issue(line, submit: false) != nil } else { return false } }
        return bad ? "有一行太长，这段一点也没有发出去。请分几次粘贴。" : nil
    }
}

/// For whom a paste was looked at. One difference, and it is over.
struct PasteTarget: Equatable {
    /// The number of the opening.
    var view: Int
    var agent: AgentKind?
    var key: String?
    var isShell: Bool { agent == .shell }
    /// What the Mac compares before every write. Nothing is pasted without it.
    var recipient: TerminalLink.Recipient? { if let agent, let key { return .init(agent: agent, key: key) } else { return nil } }
}

/// How a paste ended.
struct PasteResult: Equatable {
    enum Reason: Equatable {
        case done
        /// A line was not passed on for certain. Everything from it on is left.
        case refused
        /// The user stopped it, or pressed something else.
        case stopped
        /// Nobody knows whether the last line has arrived, or it stands there
        /// without its Return. What is left is only shown.
        case uncertain
        /// The terminal is another one by now.
        case moved
        /// Nobody can tell what stands at the cursor. Nothing was sent.
        case unclear
    }
    var reason: Reason
    var rest: [PasteStep] = []

    /// Only what certainly did not arrive, in front of the same terminal.
    var canGoOn: Bool {
        guard reason == .refused || reason == .stopped || reason == .unclear, case .text? = rest.first else { return false }
        return true
    }

    var note: String? {
        switch reason {
        case .done: return nil
        case .refused, .stopped: return canGoOn ? "停下了。下面这些还没有发出去。" : "停下了。还有回车没有送到。下面是剩下的内容，需要的话可以拷贝。"
        case .uncertain: return "停下了。最后一行可能已经送到，请先看终端。下面是剩下的，需要的话可以拷贝。"
        case .unclear: return "没有发出去。光标前面的内容刚刚变过，或者还看不清。请再看一次。"
        case .moved: return "停下了，终端已经不是刚才那个。下面是没发出去的，需要的话可以拷贝。"
        }
    }
}

extension Array where Element == PasteStep {
    var text: String {
        var value = ""
        for step in dropLast(last == .enter ? 1 : 0) {
            switch step {
            case .text(let line): value += line
            case .enter: value += "\n"
            }
        }
        return value
    }
    var lineCount: Int { reduce(last == nil || last == .enter ? 0 : 1) { $0 + ($1 == .enter ? 1 : 0) } }
}

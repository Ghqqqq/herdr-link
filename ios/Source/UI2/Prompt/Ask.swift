import Foundation

extension Prompt {
    /// Codex also numbers questions whose answers go out one at a time.
    enum BatchAction: String { case next = "下一题", submit = "全部提交" }
    var batchAction: BatchAction? {
        guard batch != nil, assurance == .bound, kind == .choice, let (at, of) = Trail.place(self), of > 1 else { return nil }
        return at < of ? .next : .submit
    }

    var writeAction: String? {
        guard freeText else { return nil }
        switch kind {
        case .approval: return "拒绝并说明理由"
        case .plan: return "说说怎么改"
        default: return batchAction?.rawValue
        }
    }
}

/// What a request says, in the words of mac/desktop/desk/asks.py. Fixed titles
/// of the agents are translated when they match exactly. Everything else stays
/// as it was sent. Pure, tested.
struct Ask: Equatable {
    /// One line of the answers that are about to be handed in.
    struct Reply: Equatable {
        var question: String
        var answer: String
    }

    /// What it wants. Empty when the question says it itself.
    var lead = ""
    /// The exact command, file or question.
    var body = ""
    enum Shape { case command, file, words }
    var shape = Shape.words
    /// What the agent says about it: “环境：local”, a purpose, a reason.
    var notes: [String] = []
    /// A warning of the agent. It is never folded away.
    var warning: String?
    /// Lines of a change that came as text, below the name of the file.
    var code: [String] = []
    var plan = ""
    /// The plan as the Mac sent it, before lines were joined. Only this may be decided on.
    var source: String?
    var replies: [Reply] = []
    /// File of a diff when neither title nor detail name it.
    var file: String?
    enum Preview: String { case overwrite, append, replace }
    var preview: Preview?
    /// “2/3”
    var step: String?
    /// The Mac could not send the text that this is about.
    var isIncomplete = false
    /// An edit whose lines the phone does not get.
    var lacksChanges = false
    /// Somebody has started to write an answer on the Mac.
    var draft: String?

    init(_ prompt: Prompt, agent: AgentKind? = nil) {
        let title = prompt.title
        let detail = (prompt.detail ?? "").trimmingCharacters(in: .newlines)
        step = prompt.step == "1/1" || prompt.step?.isEmpty == true ? nil : prompt.step
        body = title
        notes = Self.lines(prompt.note ?? "").filter { !Self.empty.contains($0) }.map(Self.note)
        draft = Self.draft(in: &notes)
        warning = prompt.warning.flatMap { $0.isEmpty ? nil : Self.warnings[$0] ?? $0 }
        if prompt.kind == .approval, prompt.assurance == .bound {
            // Older bridges give the same operation in the title alone.
            preview = prompt.preview.flatMap(Preview.init(rawValue:)) ?? Self.fragments[title]
        }
        let isEdit = preview != nil || Self.edits[title] != nil || Self.made(title) != nil
        if prompt.kind == .plan {
            lead = "计划写好了，照着做吗？"
            body = Self.plans.contains(title) ? "" : title
            plan = Self.unbroken(detail)
            isIncomplete = detail.allSatisfy(\.isWhitespace)
            source = isIncomplete ? nil : detail
        } else if Self.commands.contains(title) {
            lead = "想运行"
            shape = .command
            body = detail
            isIncomplete = body.allSatisfy(\.isWhitespace)
        } else if isEdit {
            lead = Self.edits[title] ?? Self.made(title)?.0 ?? ""
            shape = .file
            switch preview {
            case .overwrite:
                lead = "想覆盖整个文件"
                notes.append("原内容会被替换，手机上看不到原文。")
            case .append:
                lead = "想追加到文件"
                notes.append("只显示追加到末尾的内容，手机上看不到原文。")
            case .replace:
                lead = "想替换文件中的内容"
                notes.append("只显示要替换的片段，看不到上下文。")
            case nil: break
            }
            // The first line is the file. What follows are lines of the change.
            var lines = Self.lines(detail)
            body = Self.made(title)?.1 ?? (lines.isEmpty ? "" : lines.removeFirst())
            code = lines.filter { $0 != body }
            let preview = title == "Would you like to make the following edits?" ? code.contains { $0.wholeMatch(of: #/ +\d+ [+-].*/#) != nil } : !code.isEmpty
            lacksChanges = (prompt.diff ?? "").allSatisfy(\.isWhitespace) && !preview
            isIncomplete = lacksChanges || body.isEmpty || body == "unavailable"
        } else if let known = Self.others[title] {
            lead = known
            body = Self.unwrapped(detail)
            shape = .command
            isIncomplete = body.isEmpty
        } else if let host = Self.host(title) {
            (lead, body, shape) = ("想访问", host, .command)
            notes = Self.lines(detail) + notes
        } else if title == "Submit answers" {
            body = "提交这些回答吗？"
            replies = Self.lines(detail).map(Self.reply)
        } else if prompt.kind == .choice || prompt.kind == .text {
            choice(detail, prompt: prompt, agent: agent)
        } else {
            // An unknown title says itself what it wants. The detail is what it is about.
            lead = title
            body = detail
            shape = .command
        }
        if prompt.kind != .menu, prompt.more == true { isIncomplete = true }
        if let name = Self.file(of: prompt.diff), !title.contains(name), !detail.contains(name) { file = name }
    }

    /// One line for a list and for VoiceOver.
    var summary: String {
        let text = body.isEmpty ? (notes.first ?? plan) : body
        let line = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        if lead.isEmpty { return line }
        if !plan.isEmpty || lead.hasPrefix("计划") { return "计划写好了，等你看" }
        return line.isEmpty ? lead : "\(lead) \(line)"
    }

    // MARK: Parts

    private static func bare(_ text: String) -> String { String(text.filter { !$0.isWhitespace && $0 != "…" }) }

    private mutating func choice(_ detail: String, prompt: Prompt, agent: AgentKind?) {
        guard !detail.isEmpty else { return }
        // A long question stands whole in the detail, and the title is only its beginning.
        if Self.bare(detail).hasPrefix(Self.bare(body)) {
            body = detail
            return
        }
        var lines = Self.lines(detail)
        if lines.last == "Submit All" { lines.removeLast() }
        draft = Self.draft(in: &lines) ?? draft
        // Claude Code shows it without a label. It is the only text that a question has there.
        if agent == .claude, prompt.kind == .choice, !prompt.freeText, !lines.isEmpty {
            draft = lines.joined(separator: "\n")
            lines = []
        }
        if let first = lines.first, first.hasPrefix("Notes for: ") {
            lines[0] = "写的话会作为「\(first.dropFirst(11))」的备注。"
        }
        notes = lines + notes
    }

    private static func draft(in lines: inout [String]) -> String? {
        guard let index = lines.firstIndex(where: { $0.hasPrefix("Draft: ") }) else { return nil }
        defer { lines.removeSubrange(index...) }
        return ([String(lines[index].dropFirst(7))] + lines[(index + 1)...]).joined(separator: "\n")
    }

    static let commands: Set = ["Bash command", "Run this command?", "Would you like to run the following command?"]
    static let edits = ["Would you like to make the following edits?": "想修改文件", "Accept this file edit?": "想修改文件",
                        "Allow creation of this file?": "想新建文件", "Edit notebook": "想修改文件"]
    private static let fragments: [String: Preview] = ["Overwrite this file?": .overwrite, "Append to this file?": .append,
                                                        "Accept this file edit?": .replace]
    static let others = ["Fetch": "想读取网页", "Read file": "想读取文件"]
    static let plans: Set = ["Would you like to proceed?", "Implement this plan?"]
    private static let leads = ["Environment": "环境："]
    /// Sentences that say nothing.
    private static let empty: Set = ["Apply proposed file edits"]
    private static let warnings = ["Quoted text in this command can't be checked before it runs": "引号里的内容，运行前检查不了。"]

    private static func lines(_ text: String) -> [String] {
        text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init).filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
    }

    private static func note(_ line: String) -> String {
        for (name, word) in leads where line.hasPrefix(name + ": ") { return word + line.dropFirst(name.count + 2) }
        return line
    }

    private static func made(_ title: String) -> (String, String)? {
        for (start, word) in [("Do you want to make this edit to ", "想修改"), ("Do you want to create ", "想新建"), ("Do you want to overwrite ", "想覆盖")]
        where title.hasPrefix(start) && title.hasSuffix("?") && title.count > start.count + 1 {
            return (word, String(title.dropFirst(start.count).dropLast()))
        }
        return nil
    }

    private static func host(_ title: String) -> String? {
        title.wholeMatch(of: #/Do you want to approve network access to "([^"]+)"\?/#).map { String($0.1) }
    }

    /// “Read(/a/b)” is only a different way to write the path.
    private static func unwrapped(_ detail: String) -> String {
        if detail.hasPrefix("Read("), detail.hasSuffix(")"), !detail.contains("\n") { return String(detail.dropFirst(5).dropLast()) }
        if detail.hasPrefix("url: ") { return String(detail.dropFirst(5)).replacingOccurrences(of: "\nprompt: ", with: "\n") }
        return detail
    }

    /// A plan can come from a terminal that has broken its lines. “plus(2,” and
    /// “3) == 5” below it is one sentence, not a third step.
    static func unbroken(_ text: String) -> String {
        var lines: [String] = []
        var last: Int?
        var isCode = false
        for line in text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init) {
            let words = line.drop { $0 == " " }
            if words.hasPrefix("```") { isCode.toggle() }
            let digits = words.prefix { $0.isASCII && $0.isNumber }
            if !isCode, let number = Int(digits), digits.count < 4, words.dropFirst(digits.count).hasPrefix(") ") {
                if number != 1, last.map({ $0 + 1 == number }) != true, let before = lines.last, !before.trimmingCharacters(in: .whitespaces).isEmpty {
                    lines[lines.count - 1] = before + " " + words
                    continue
                }
                last = number
            }
            lines.append(line)
        }
        return lines.joined(separator: "\n")
    }

    private static func reply(_ line: String) -> Reply {
        guard let match = line.wholeMatch(of: #/(.+?):\s+(.*)/#) else { return Reply(question: "", answer: line) }
        return Reply(question: String(match.1), answer: String(match.2))
    }

    static func file(of diff: String?) -> String? {
        guard let diff else { return nil }
        let head = diff.split(separator: "\n", maxSplits: 2, omittingEmptySubsequences: false)
        guard head.count >= 2, head[0].hasPrefix("--- "), head[1].hasPrefix("+++ ") else { return nil }
        let names = head.prefix(2).map { $0.dropFirst(4).trimmingCharacters(in: .whitespaces) }
        let name = names[1] == "/dev/null" ? names[0] : names[1]
        return name.hasPrefix("a/") || name.hasPrefix("b/") ? String(name.dropFirst(2)) : name
    }
}

/// What the options of an agent mean. Exact matches of fixed labels only.
enum OptionWords {
    /// Labels that 批准 and 拒绝 say completely.
    private static let plain: Set = ["yes", "no", "approve", "reject", "yes, proceed", "yes, run command", "yes, just this once",
                                     "yes, accept this change", "yes, allow creation", "no, cancel", "no, decline",
                                     "no, deny creation", "no, reject this change", "允许这一次", "拒绝"]
    private static let controls = ["Submit": "提交", "Submit All": "全部提交", "Next": "下一题", "Select": "选好了", "Submit answers": "提交回答", "Cancel": "取消"]

    static func isPlain(_ option: Prompt.Option) -> Bool { plain.contains(option.label.lowercased()) }

    static func label(_ option: Prompt.Option) -> String { controls[option.label] ?? option.text }

    /// Agents mark the option that they would take themselves.
    static func recommended(_ text: String) -> (text: String, isRecommended: Bool) {
        for mark in ["(Recommended)", "（推荐）", "(推荐)"] {
            if text.hasPrefix(mark) { return (text.dropFirst(mark.count).trimmingCharacters(in: .whitespaces), true) }
            if text.hasSuffix(mark) { return (text.dropLast(mark.count).trimmingCharacters(in: .whitespaces), true) }
        }
        return (text, false)
    }

    /// A single letter is only the key that the agent would take itself.
    static func hint(_ option: Prompt.Option, in prompt: Prompt?) -> String? {
        guard let hint = option.hint, !hint.isEmpty, hint != option.text else { return nil }
        let isKey = hint.count == 1 || ["esc", "enter", "tab", "shift+tab"].contains(hint)
        // A picture made of letters comes in one line, with a sign for each line break.
        return isKey && prompt?.kind != .choice ? nil : hint.replacingOccurrences(of: "\u{FFFD}", with: "\n")
    }

    /// One sentence for the options that every user of these agents meets.
    static func meaning(_ option: Prompt.Option) -> String? {
        let words = explanation(option)
        guard option.role == .acceptMore, let scope = hint(option, in: nil), scope != words else { return words }
        return [words, scope].compactMap { $0 }.joined(separator: "\n")
    }

    /// The full label and scope stay directly below this action.
    static func action(_ option: Prompt.Option) -> String? {
        guard option.role == .acceptMore else { return nil }
        let label = option.label.replacingOccurrences(of: "’", with: "'")
        switch label {
        case "Yes, and always allow in this conversation", "Yes, and allow this host for this conversation",
             "Yes, and don't ask again for this command in this session", "Yes, and don't ask again for these files",
             "Yes, and allow these permissions for this session", "Yes, grant these permissions for this session",
             "Allow for this session": return "本次会话允许"
        case "Yes, and always allow (Persist to settings.json)", "Yes, and allow this host in the future",
             "Yes, and always allow non-workspace access", "Always allow": return "始终允许"
        case "Yes, and switch to auto mode · auto mode handles these prompts for you": return "切换到自动模式"
        case "Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)":
            return "本次会话自动允许编辑"
        default:
            guard explanation(option) != nil else { return nil }
            if label.hasPrefix("Yes, and always allow in this conversation for commands that start with ")
                || label.hasPrefix("Yes, allow reading from ") { return "本次会话允许" }
            if label.hasPrefix("Yes, and always allow ") { return "始终允许" }
            if label.hasPrefix("Yes, and don't ask again for ") || label.hasPrefix("Yes, and don't ask again for: ") { return "允许并记住" }
            return nil
        }
    }

    private static func explanation(_ option: Prompt.Option) -> String? {
        let label = option.label.replacingOccurrences(of: "’", with: "'")
        if let exact = fixed[label] { return exact }
        func has(_ start: String, _ end: String = "") -> Bool { label.hasPrefix(start) && label.hasSuffix(end) && label.count > start.count + end.count }
        if has("Yes, and don't ask again for commands that start with ") { return "以后这样开头的命令直接运行，不再问你。" }
        if label.hasPrefix("Yes, and don't ask again for "), label.contains(" commands in ") { return "以后在这个目录里，这类命令直接运行，不再问你。" }
        if has("Yes, and don't ask again for: ") { return "以后这类命令直接运行，不再问你。" }
        if has("Yes, and don't ask again for ") { return "以后遇到它不再问你。" }
        if has("Yes, and always allow access to ", " from this project") { return "以后这个项目可以随时读写那里，不再问你。" }
        if has("Yes, allow reading from ", " during this session") { return "这次会话里，可以随时读取那里的文件。" }
        if has("Yes, and always allow in this conversation for commands that start with ") { return "这次对话里，这样开头的命令直接运行，不再问你。" }
        if has("Yes, and always allow for commands that start with ", ")") { return "写进它的设置。以后所有对话里，这样开头的命令都直接运行。" }
        if has("No, and always deny for commands that start with ", " in this conversation") { return "这次对话里，这样开头的命令一律拒绝，不再问你。" }
        if has("No, and always deny for commands that start with ", ")") { return "写进它的设置。以后所有对话里，这样开头的命令一律拒绝。" }
        return nil
    }

    private static let fixed = [
        "Yes, and switch to auto mode · auto mode handles these prompts for you": "以后由它自己判断，大多数操作不再问你。",
        "Yes, and use auto mode": "照计划开始，之后由它自己判断，大多数操作不再问你。",
        "Yes, auto-accept edits": "照计划开始，之后改文件不再问你。",
        "Yes, manually approve edits": "批准后，每次改文件还会先问你。",
        "Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)":
            "这次会话里，改文件和常用的文件命令不再问你。",
        "Yes, and don't ask again for this command in this session": "这次会话里，同一条命令不再问你。",
        "Yes, and don't ask again for these files": "这次会话里，改这些文件不再问你。",
        "Yes, and allow this host for this conversation": "这次对话里，可以一直访问这个网站。",
        "Yes, and allow this host in the future": "以后都可以访问这个网站，不再问你。",
        "Yes, and always allow non-workspace access": "以后可以动项目以外的文件，不再问你。",
        "Yes, implement this plan": "批准后，它照计划开始改代码。",
        "Yes, clear context and implement": "清空前面的对话，只带着这份计划重新开始。",
        "No, stay in Plan mode": "拒绝后，它留在计划阶段，等你说怎么改。",
        "No, and tell Codex what to do differently": "拒绝后，它会停下来，等你说怎么做。",
        "No, and tell Claude what to do differently": "拒绝后，它会停下来，等你说怎么做。",
        "No, continue without running it": "拒绝后，它跳过这条命令，继续往下做。"
    ]
}

/// Sorts the options of a request. Pure, tested.
struct PromptChoices: Equatable {
    var accept: Prompt.Option?
    var reject: Prompt.Option?
    /// Equal answers to a question.
    var picks: [Prompt.Option]
    /// Grants more than this one request, or is another way to say yes or no.
    /// Never a main button, asks again.
    var wider: [Prompt.Option]
    /// Hands in what was ticked, or goes on to the next question.
    var submit: Prompt.Option?

    init(_ prompt: Prompt) {
        let options = prompt.options
        picks = []
        wider = []
        if prompt.kind == .choice || prompt.kind == .text {
            if prompt.title == "Submit answers" {
                accept = options.first { $0.role != .reject && $0.role != .acceptMore }
                reject = options.first { $0.role == .reject }
            } else if prompt.multi == true {
                submit = options.first { $0.checked == nil && $0.role != .reject && $0.role != .acceptMore }
            }
            let taken = [accept, reject, submit].compactMap { $0?.id }
            wider = options.filter { $0.role == .acceptMore }
            picks = options.filter { $0.role != .acceptMore && !taken.contains($0.id) }
        } else {
            accept = options.first { $0.role == .accept }
            reject = options.first { $0.role == .reject }
            wider = options.filter { $0.id != accept?.id && $0.id != reject?.id }
        }
    }

    func label(_ option: Prompt.Option, in prompt: Prompt) -> String {
        switch (prompt.kind, option.role) {
        case (.approval, .accept): return "批准"
        case (.approval, .reject), (.plan, .reject): return "拒绝"
        case (.plan, .accept):
            // A short label of its own says more than 批准.
            return OptionWords.isPlain(option) || OptionWords.meaning(option) != nil || option.label.count > 8 ? "批准" : option.label
        default: return OptionWords.label(option)
        }
    }

    /// What 批准 and 拒绝 leave out, if they leave something out.
    func remarks(in prompt: Prompt) -> [String] {
        [accept, reject].compactMap { $0 }.compactMap { option in
            guard prompt.kind != .choice, !OptionWords.isPlain(option), option.label != label(option, in: prompt) else { return nil }
            let word = label(option, in: prompt)
            let own = "\(word)：\(option.label)" + (OptionWords.hint(option, in: prompt).map { "，\($0)" } ?? "")
            return OptionWords.meaning(option) ?? own
        }
    }

    /// Two short answers fit next to each other.
    var isPair: Bool {
        picks.count == 2 && picks.allSatisfy { OptionWords.recommended($0.text).text.count <= 10 && ($0.hint?.count ?? 0) <= 14 }
    }
}

/// Ticks of a question with several answers. They change on the phone at once
/// and go to the Mac together. They belong to one appearance of the question:
/// when it comes again, the ticks of the Mac count. Pure, tested.
struct Ticks: Equatable {
    let prompt: Prompt.ID
    private(set) var chosen: Set<Prompt.Option.ID>

    init(_ prompt: Prompt) {
        self.prompt = prompt.id
        chosen = Set(prompt.options.filter { $0.checked == true }.map(\.id))
    }

    mutating func toggle(_ id: Prompt.Option.ID) { if chosen.remove(id) == nil { chosen.insert(id) } }

    /// In the order of the question.
    func ids(_ prompt: Prompt) -> [Prompt.Option.ID] { prompt.options.filter { $0.checked != nil && chosen.contains($0.id) }.map(\.id) }
}

/// Answers of a row of questions, 1/3 to 3/3. Pure, tested.
struct Trail: Equatable {
    struct Step: Equatable, Identifiable {
        var id: Int
        var question: String
        var answer: String
    }
    private(set) var total = 0
    private var batch: String?
    private(set) var steps: [Step] = []

    static func place(_ prompt: Prompt) -> (Int, Int)? {
        guard let parts = prompt.step?.split(separator: "/"), parts.count == 2, let at = Int(parts[0]), let of = Int(parts[1]), at > 0, at <= of else { return nil }
        return (at, of)
    }

    mutating func answered(_ prompt: Prompt, with answer: String) {
        guard let (at, of) = Self.place(prompt), of > 1 else { return }
        if of != total || batch != prompt.batch { self = Trail(); total = of; batch = prompt.batch }
        steps.removeAll { $0.id >= at }
        steps.append(Step(id: at, question: prompt.title, answer: answer))
    }

    /// What was answered before this question of the same row.
    func before(_ prompt: Prompt) -> [Step] {
        guard let (at, of) = Self.place(prompt), of == total, batch == prompt.batch else { return [] }
        return steps.filter { $0.id < at }
    }
}

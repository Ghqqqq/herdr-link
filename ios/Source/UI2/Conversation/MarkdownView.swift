import SwiftUI

/// Text by an assistant. `MarkdownPages` has everything prepared.
struct MarkdownView: View {
    let text: String
    var prepared: MarkdownPages.Page?
    /// What the text stands on. Fades of wide code and tables end in it.
    var ground: Color = Tone.ground
    /// Headings that stand below a title of their own, in plans and reports.
    var isPart = false
    /// Opens long code in the reader.
    var read: ((Reading) -> Void)?

    @Environment(\.showsAllCode) private var showsAll

    var body: some View {
        let page = prepared ?? MarkdownPages.page(text, exact: showsAll)
        VStack(alignment: .leading, spacing: Space.m) {
            MarkdownColumn(blocks: page.blocks, ground: ground, isPart: isPart, read: read).foregroundStyle(Tone.ink)
            if page.isCut {
                Text("很长，这里只显示开头。").role(.note).foregroundStyle(Tone.dim)
                if let read {
                    Button { read(Reading(title: "全文", kind: .words(page.hasDrafts ? Markdown.unwrapped(text) : text))) } label: { Text("看全部").role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch, alignment: .leading) }
                        .buttonStyle(.fade).accessibilityIdentifier("readAll")
                }
            }
        }
    }

    /// A heading belongs to what follows it, so it stands further from what was before.
    static func gap(_ kind: MarkdownPages.Kind) -> CGFloat {
        switch kind {
        case .heading(let level, _): return level <= 2 ? 24 : 20
        case .rule: return 18
        case .formula: return 14
        default: return 12
        }
    }
}

private struct MarkdownColumn: View {
    let blocks: [MarkdownPages.Block]
    let ground: Color
    let isPart: Bool
    let read: ((Reading) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(blocks) { block in
                MarkdownBlock(block: block, ground: ground, isPart: isPart, read: read)
                    .padding(.top, block.id == blocks.first?.id ? 0 : MarkdownView.gap(block.kind) * (isPart ? 0.8 : 1))
            }
        }
    }
}

private struct MarkdownBlock: View {
    let block: MarkdownPages.Block
    let ground: Color
    let isPart: Bool
    let read: ((Reading) -> Void)?

    var body: some View {
        switch block.kind {
        case .heading(let level, let text):
            let role = level <= 2 && !isPart ? TextRole.section : .name
            ProseText(text, role).fixedSize(horizontal: false, vertical: true).marksWords(text, role).accessibilityAddTraits(.isHeader)
        case .paragraph(let text): ProseText(text, .body).fixedSize(horizontal: false, vertical: true).marksWords(text, .body)
        case .list(let items):
            VStack(alignment: .leading, spacing: 6) { ForEach(items) { MarkdownItem(item: $0) } }
        case .code(let code): CodeBlock(code: code, read: read)
        case .quote(let blocks):
            MarkdownColumn(blocks: blocks, ground: ground, isPart: true, read: read).foregroundStyle(Tone.dim).padding(.leading, 14)
                .overlay(alignment: .leading) { Capsule().fill(Tone.raised).frame(width: 3) }
        case .table(let table): MarkdownTable(table: table, ground: ground, read: read)
        case .draft(let draft, let blocks): DraftCard(draft: draft, blocks: blocks, read: read)
        case .formula(let formula): FormulaBlock(formula: formula, ground: ground).marksWords(formula.text, .body)
        case .rule: Rectangle().fill(Tone.line).frame(height: 0.5).padding(.bottom, 6)
        }
    }
}

/// A text for somebody else. Its key takes only the text, so that nothing has to be cut off elsewhere.
private struct DraftCard: View {
    let draft: Markdown.Draft
    let blocks: [MarkdownPages.Block]
    let read: ((Reading) -> Void)?

    var body: some View {
        let name = AttributedString(draft.name)
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(name).role(.name).foregroundStyle(Tone.ink).marksWords(name, .name).accessibilityAddTraits(.isHeader)
                    if let recipient = draft.recipient { Text("收件人：\(recipient)").role(.note).foregroundStyle(Tone.dim) }
                }
                .fixedSize(horizontal: false, vertical: true)
                if !blocks.isEmpty { MarkdownColumn(blocks: blocks, ground: Tone.surface, isPart: true, read: read) }
            }
            .padding(.horizontal, 14).padding(.vertical, 12)
            // Half of a text looks like all of it once it is pasted.
            if draft.isComplete, !draft.text.isEmpty { CopyRow(text: draft.text) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.code))
        .overlay { RoundedRectangle.soft(Radius.code).stroke(Tone.line, lineWidth: 0.5) }
        .clipShape(RoundedRectangle.soft(Radius.code))
        .accessibilityElement(children: .contain)
    }
}

private struct CopyRow: View {
    let text: String
    @State private var copied = false

    var body: some View {
        Button {
            UIPasteboard.general.string = text
            Haptic.tick.play()
            copied = true
        } label: {
            Label(copied ? "已复制" : "复制正文", systemImage: copied ? "checkmark" : "doc.on.doc").role(.liveStrong).foregroundStyle(Tone.ink)
                .contentTransition(.symbolEffect(.replace))
                .frame(maxWidth: .infinity, minHeight: Size.touch).hairline(.top)
        }
        .buttonStyle(.fade).accessibilityIdentifier("copyDraft")
        .task(id: copied) {
            guard copied else { return }
            try? await Task.sleep(for: .seconds(1.6))
            copied = false
        }
    }
}

private struct MarkdownItem: View {
    let item: Markdown.ListItem
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Group {
                if let checked = item.checked {
                    Image(systemName: checked ? "checkmark.square" : "square").font(.footnote).accessibilityLabel(checked ? "已完成" : "未完成")
                } else if let number = item.number { Text("\(number).").role(.body).monospacedDigit() }
                else { Text(item.depth == 0 ? "•" : "◦").role(.body) }
            }
            .foregroundStyle(Tone.quiet).fixedSize().frame(minWidth: item.number == nil ? 12 : 20, alignment: .trailing)
            ProseText(item.text, .body).fixedSize(horizontal: false, vertical: true).marksWords(item.text, .body)
        }
        .padding(.leading, CGFloat(min(4, item.depth)) * 20)
        .accessibilityElement(children: .combine)
    }
}

/// Code moves sideways. Long code shows its beginning, and all of it is one tap
/// away, as it is when lines are wider than the column.
struct CodeBlock: View {
    let code: CodeText
    var read: ((Reading) -> Void)?
    @Environment(\.showsAllCode) private var showsAll

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if showsAll {
                WholeCode(source: code.source).padding(.leading, 14).padding(.trailing, 44).padding(.vertical, 12)
            } else {
                SideScroll(ground: Tone.surface, open: read.map { read in { read(code.whole) } }) {
                    Text(code.text).role(.code).foregroundStyle(Tone.ink).fixedSize().marksWords(code.text, .code, breaks: false, of: code.isCut ? code.source : nil)
                        .padding(.leading, 14).padding(.trailing, 44).padding(.vertical, 12)
                }
            }
            if !showsAll, code.isCut, let read {
                Button { read(code.whole) } label: {
                    Text(code.hidden > 0 ? "看全部 \(code.lines) 行" : "看全部").role(.liveStrong).foregroundStyle(Tone.ink)
                        .frame(maxWidth: .infinity, minHeight: Size.touch).hairline(.top)
                }
                .buttonStyle(.fade)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.code))
        .overlay(alignment: .topTrailing) { CopyKey(text: code.source, label: "复制代码", ground: Tone.surface) }
        .clipShape(RoundedRectangle.soft(Radius.code))
        .contextMenu {
            if let read {
                Button("选择文字", systemImage: "text.cursor") { read(code.whole) }
                Button("复制代码", systemImage: "doc.on.doc") { UIPasteboard.general.string = code.source }
            }
        }
    }
}

/// All of a text, with broken lines. In parts, because one picture has a limit.
struct WholeCode: View {
    let source: String

    /// Together they are the text again. Pure, tested.
    static func parts(_ source: String) -> [String] {
        var parts: [String] = [], part: [Substring] = [], count = 0
        func close() { if !part.isEmpty { parts.append(part.joined(separator: "\n")); part = []; count = 0 } }
        for line in source.split(separator: "\n", omittingEmptySubsequences: false) {
            if part.count == 12 || count + line.count > 1200 { close() }
            guard line.count > 1200 else { part.append(line); count += line.count; continue }
            var rest = line
            while !rest.isEmpty { parts.append(String(rest.prefix(1200))); rest = rest.dropFirst(1200) }
        }
        close()
        return parts
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(Self.parts(source).enumerated()), id: \.offset) { _, part in
                Text(verbatim: part.isEmpty ? " " : part).role(.code).foregroundStyle(Tone.ink)
                    .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

/// Copies with one tap and says so in place.
struct CopyKey: View {
    let text: String
    var label = "复制"
    /// Keeps the symbol readable above text that moves below it.
    var ground: Color = .clear
    @State private var copied = false

    var body: some View {
        Button {
            UIPasteboard.general.string = text
            Haptic.tick.play()
            copied = true
        } label: {
            Image(systemName: copied ? "checkmark" : "doc.on.doc").font(.system(size: 13, weight: .medium)).foregroundStyle(Tone.dim)
                .contentTransition(.symbolEffect(.replace))
                .frame(width: 30, height: 30)
                .background(ground.opacity(0.92), in: Circle())
                .frame(width: Size.touch, height: Size.touch)
        }
        .buttonStyle(.fade).accessibilityLabel(copied ? "已复制" : label)
        .task(id: copied) {
            guard copied else { return }
            try? await Task.sleep(for: .seconds(1.6))
            copied = false
        }
    }
}

extension TableText.Document {
    /// Keep the original link across a break, even in a single very long cell.
    var parts: [AttributedString] {
        let body = linked, plain = body.string as NSString
        var offset = 0
        return WholeCode.parts(text).map { part in
            let range = NSRange(location: offset, length: part.utf16.count)
            offset = range.upperBound
            if offset < body.length, plain.character(at: offset) == 10 { offset += 1 }
            return AttributedString(body.attributedSubstring(from: range))
        }
    }
}

/// Fits into the text when it can. A really wide table moves sideways.
private struct MarkdownTable: View {
    let table: TableText
    let ground: Color
    let read: ((Reading) -> Void)?
    @Environment(\.showsAllCode) private var showsAll

    var body: some View {
        let whole = showsAll || read == nil
        VStack(alignment: .leading, spacing: 0) {
            if let rows = table.gridRows(whole: whole) {
                ViewThatFits(in: .horizontal) {
                    grid(rows, floor: 88)
                    if whole { document }
                    else { SideScroll(ground: ground, open: read.map { read in { read(table.whole) } }) { grid(rows, floor: 190) } }
                }
            } else { document }
            if !whole, table.source != nil, let read {
                Button { read(table.whole) } label: { Text("看全部 \(table.total) 行").role(.liveStrong).foregroundStyle(Tone.ink).frame(minHeight: Size.touch) }
                    .buttonStyle(.fade)
            }
        }
        .contextMenu {
            if let read {
                Button("查看表格", systemImage: "tablecells") { read(table.whole) }
                Button("复制表格", systemImage: "doc.on.doc") { UIPasteboard.general.string = table.full.text }
            }
        }
    }

    private var document: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(table.full.parts.enumerated()), id: \.offset) { _, part in
                Text(part.characters.isEmpty ? AttributedString(" ") : part).role(.code).foregroundStyle(Tone.ink)
                    .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .tint(Tone.tint)
    }

    private func grid(_ rows: [[AttributedString]], floor: CGFloat) -> some View {
        ColumnsLayout(columns: table.header.count, spacing: 14, floor: floor) {
            ForEach(Array(table.header.enumerated()), id: \.offset) {
                ProseText($1, .note).foregroundStyle(Tone.quiet).marksWords($1, .note).padding(.bottom, 6)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                Rectangle().fill(Tone.line)
                ForEach(Array(row.enumerated()), id: \.offset) {
                    ProseText($1, .live).monospacedDigit().marksWords($1, .live).padding(.vertical, 9)
                }
            }
        }
        .marksWords(AttributedString(), .live, of: table.source)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("表格，\(table.total) 行")
    }
}

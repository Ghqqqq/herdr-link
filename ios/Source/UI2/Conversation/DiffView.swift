import SwiftUI

/// Changes with line numbers. Long lines move sideways, all rows together. A
/// long diff shows its beginning, the rest opens in the reader, and so do lines
/// that are wider than the column.
struct DiffView: View {
    let diff: DiffRows
    /// Lines that are shown here.
    var limit = 40
    /// The Mac sent only a part of it.
    var isPart = false
    /// This is the first page of a longer one.
    var isLong = false
    var select: (() -> Void)?
    /// Opens everything. Without it the diff grows in place.
    var open: (() -> Void)?
    @State private var width: CGFloat = 0
    @State private var more = 0
    @ScaledMetric(relativeTo: .footnote) private var column: CGFloat = 7.85

    var body: some View {
        let count = limit + more
        // Five hidden lines are not worth a button.
        let shown = diff.rows.count > count + 5 || isLong ? Array(diff.rows.prefix(count)) : diff.rows
        VStack(alignment: .leading, spacing: 0) {
            SideScroll(ground: Tone.surface, open: open) {
                let gutter = DiffLine.gutter(diff, column: column)
                VStack(alignment: .leading, spacing: 0) { ForEach(shown) { DiffLine(row: $0, gutter: gutter).equatable() } }
                    .frame(width: DiffLine.width(diff, column: column, least: width), alignment: .leading)
                    .padding(.vertical, Space.s)
            }
            if isPart {
                Text("这里只收到部分改动").role(.note).foregroundStyle(Tone.dim)
                    .padding(.horizontal, 14).padding(.vertical, Space.s).frame(maxWidth: .infinity, alignment: .leading).hairline(.top)
            }
            if diff.rows.count > shown.count || isLong {
                Button { if let open { open() } else { more += 200 } } label: {
                    Text(isLong ? "分页看全部" : open == nil ? "再显示 \(min(200, diff.rows.count - shown.count)) 行" : (isPart ? "看收到的 " : "看全部 ") + "\(diff.rows.count) 行")
                        .role(.liveStrong).foregroundStyle(Tone.ink).frame(maxWidth: .infinity, minHeight: Size.touch).hairline(.top)
                }
                .buttonStyle(.fade).accessibilityIdentifier("diffAll")
            }
        }
        .background(Tone.surface, in: RoundedRectangle.soft(Radius.code))
        .clipShape(RoundedRectangle.soft(Radius.code))
        .contextMenu {
            if let select { Button("选择文字", systemImage: "text.cursor", action: select) }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(isLong ? "很长的改动" : "改动，新增 \(diff.added) 行，删除 \(diff.deleted) 行")
    }
}

struct DiffMode: View {
    @Binding var raw: Bool

    var body: some View {
        Button { raw.toggle() } label: {
            Text(raw ? "行号" : "原文").role(.liveStrong).foregroundStyle(Tone.ink).frame(minWidth: Size.touch, minHeight: Size.touch)
        }
        .buttonStyle(.fade).accessibilityLabel(raw ? "显示行号" : "选择文字").accessibilityIdentifier("diffMode")
    }
}

/// One line of a diff.
struct DiffLine: View, Equatable {
    let row: DiffRows.Row
    var wraps = false
    /// Room for the numbers. The same for all lines, or the signs would not stand below each other.
    var gutter: CGFloat = 34

    /// The end of a longer line is marked with “…”.
    static let columns = 1_000

    static func width(_ diff: DiffRows, column: CGFloat, least: CGFloat) -> CGFloat {
        max(least, gutter(diff, column: column) + 26 + CGFloat(min(diff.columns, Double(columns))) * column + 14)
    }

    static func gutter(_ diff: DiffRows, column: CGFloat) -> CGFloat {
        max(34, CGFloat(String(diff.highest).count) * column + 8)
    }

    var body: some View {
        Group {
            switch row.kind {
            case .file:
                Text(PathWords.home(row.text)).fontWeight(.semibold).foregroundStyle(Tone.ink)
                    .padding(.leading, 14).padding(.top, row.id == 1 ? 2 : 12).padding(.bottom, 4)
            case .skip: Rectangle().fill(Tone.line).frame(height: 0.5).padding(.vertical, 7)
            case .added, .deleted, .context: code
            }
        }
        .role(.diff).lineLimit(wraps ? nil : 1)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(row.kind == .added ? Tone.addBack : row.kind == .deleted ? Tone.deleteBack : .clear)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel((row.kind == .added ? "新增：" : row.kind == .deleted ? "删除：" : "") + row.text)
        .accessibilityHidden(row.kind == .skip)
    }

    private var code: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            Text(row.number.map(String.init) ?? "").monospacedDigit().foregroundStyle(Tone.dim).frame(minWidth: gutter, alignment: .trailing)
            Text(row.isMore ? " " : row.kind == .added ? "+" : row.kind == .deleted ? "−" : " ").fontWeight(.semibold)
                .foregroundStyle(row.kind == .added ? Tone.add : row.kind == .deleted ? Tone.bad : Tone.dim)
                .frame(width: 26)
            Text(row.text.isEmpty ? " " : row.text.utf8.count > Self.columns && row.text.count > Self.columns ? row.text.prefix(Self.columns - 1) + "…" : row.text).foregroundStyle(row.kind == .context ? Tone.dim : Tone.ink)
            Spacer(minLength: 0)
        }
        .padding(.vertical, 1.5)
    }
}

import SwiftUI

/// Wide content that moves sideways on its own: code, tables, output. A soft
/// edge says that there is more on that side.
struct SideScroll<Content: View>: View {
    /// Background that the content fades into.
    var ground: Color
    /// A tap shows all of it, when it is wider than its place.
    var open: (() -> Void)?
    @ViewBuilder var content: Content
    @State private var hasMore = false
    @State private var isWide = false

    var body: some View {
        ScrollView(.horizontal) {
            content.onGeometryChange(for: [Bool].self) { proxy in
                guard let seen = proxy.bounds(of: .scrollView) else { return [false, false] }
                return [proxy.size.width > seen.maxX + 6, proxy.size.width > seen.width + 6]
            } action: { hasMore = $0[0]; isWide = $0[1] }
                .contentShape(Rectangle())
                .gesture(open.flatMap { open in isWide ? TapGesture().onEnded(open) : nil })
        }
        .scrollIndicators(.hidden)
        .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .overlay(alignment: .trailing) {
            LinearGradient(colors: [ground.opacity(0), ground], startPoint: .leading, endPoint: .trailing)
                .frame(width: 26).opacity(hasMore ? 1 : 0).allowsHitTesting(false).accessibilityHidden(true)
        }
    }
}

/// Rows and columns that use the width they get. Long texts share what the short
/// columns leave, so that most tables need no sideways scrolling at all.
/// Children: the cells of the first row, then for every other row a line and
/// its cells.
struct ColumnsLayout: Layout {
    var columns: Int
    var spacing: CGFloat = 16
    /// A long text is still readable in this width.
    var floor: CGFloat = 112

    struct Cache { var ideal: [CGFloat] = []; var width: CGFloat = -1; var widths: [CGFloat] = []; var heights: [CGFloat] = [] }
    func makeCache(subviews: Subviews) -> Cache { Cache() }
    func updateCache(_ cache: inout Cache, subviews: Subviews) { cache = Cache() }

    /// Widths of all columns. Pure, tested.
    static func fit(_ ideal: [CGFloat], into width: CGFloat, floor: CGFloat) -> [CGFloat] {
        guard ideal.reduce(0, +) > width else { return ideal }
        var result = ideal.map { min($0, floor) }
        var left = width - result.reduce(0, +)
        // Never wider than what is there, whatever the caller asks for.
        guard left > 0 else { return result.map { $0 * max(0, width) / max(1, result.reduce(0, +)) } }
        var open = Set(ideal.indices.filter { ideal[$0] > floor })
        // Each longer column may grow by the same amount. What a column does not
        // need goes to the others.
        while !open.isEmpty, left > 0.5 {
            let share = left / CGFloat(open.count)
            for index in open {
                let more = min(share, ideal[index] - result[index])
                result[index] += more
                left -= more
            }
            open = open.filter { ideal[$0] - result[$0] > 0.5 }
        }
        return result
    }

    private func isRule(_ index: Int) -> Bool { index >= columns && (index - columns) % (columns + 1) == 0 }
    private func column(_ index: Int) -> Int { index < columns ? index : (index - columns) % (columns + 1) - 1 }

    private func measure(_ width: CGFloat?, _ subviews: Subviews, _ cache: inout Cache) {
        if cache.ideal.isEmpty {
            cache.ideal = [CGFloat](repeating: 0, count: columns)
            for (index, view) in subviews.enumerated() where !isRule(index) {
                cache.ideal[column(index)] = max(cache.ideal[column(index)], view.sizeThatFits(.unspecified).width.rounded(.up))
            }
        }
        let gaps = spacing * CGFloat(max(0, columns - 1))
        let target = width ?? least(cache)
        guard cache.width != target else { return }
        cache.width = target
        cache.widths = Self.fit(cache.ideal, into: max(0, target - gaps), floor: floor)
        cache.heights = []
        var height: CGFloat = 0
        for (index, view) in subviews.enumerated() {
            if isRule(index) { cache.heights.append(height); height = 0; continue }
            height = max(height, view.sizeThatFits(ProposedViewSize(width: cache.widths[column(index)], height: nil)).height)
        }
        cache.heights.append(height)
    }

    /// The narrowest width that is still pleasant.
    private func least(_ cache: Cache) -> CGFloat {
        cache.ideal.reduce(0) { $0 + min($1, floor) } + spacing * CGFloat(max(0, columns - 1))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) -> CGSize {
        guard columns > 0 else { return .zero }
        measure(proposal.width.flatMap { $0.isFinite && $0 > 0 ? $0 : nil }, subviews, &cache)
        let used = cache.widths.reduce(0, +) + spacing * CGFloat(columns - 1)
        return CGSize(width: max(used, proposal.width.map { $0.isFinite ? $0 : 0 } ?? 0), height: cache.heights.reduce(0, +) + CGFloat(cache.heights.count - 1))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) {
        guard columns > 0 else { return }
        measure(bounds.width, subviews, &cache)
        var y = bounds.minY, x = bounds.minX, row = 0
        for (index, view) in subviews.enumerated() {
            if isRule(index) {
                y += cache.heights[row]
                row += 1
                view.place(at: CGPoint(x: bounds.minX, y: y), proposal: ProposedViewSize(width: bounds.width, height: 0.5))
                y += 1
                x = bounds.minX
                continue
            }
            let width = cache.widths[column(index)]
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(width: width, height: cache.heights[row]))
            x += width + spacing
        }
    }
}

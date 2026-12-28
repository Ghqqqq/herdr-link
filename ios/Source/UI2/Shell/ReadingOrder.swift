import UIKit

#if DEBUG
/// `--reading-order`: writes what VoiceOver would read, in its order, into the
/// log. Only works while a UI test is attached, because the tree is built then.
@MainActor enum ReadingOrder {
    static func log(_ window: UIWindow) {
        var lines: [String] = []
        walk(window, &lines, depth: 0)
        for (index, line) in lines.enumerated() { NSLog("ORDER %02d %@", index, line) }
        NSLog("ORDER end %d", lines.count)
    }

    private static func walk(_ object: NSObject, _ lines: inout [String], depth: Int) {
        guard depth < 60 else { return }
        if let view = object as? UIView, view.isHidden || view.alpha < 0.01 { return }
        if object.accessibilityElementsHidden { return }
        if object.isAccessibilityElement {
            lines.append(describe(object))
            return
        }
        if let elements = object.accessibilityElements, !elements.isEmpty {
            for case let element as NSObject in elements { walk(element, &lines, depth: depth + 1) }
            return
        }
        let count = object.accessibilityElementCount()
        if count > 0, count != NSNotFound {
            for index in 0..<count { if let element = object.accessibilityElement(at: index) as? NSObject { walk(element, &lines, depth: depth + 1) } }
            return
        }
        if let view = object as? UIView {
            // VoiceOver sorts plain views by their place.
            let places = view.subviews.map { ($0, $0.convert($0.bounds, to: nil).origin) }
            for (child, _) in places.sorted(by: { abs($0.1.y - $1.1.y) > 4 ? $0.1.y < $1.1.y : $0.1.x < $1.1.x }) { walk(child, &lines, depth: depth + 1) }
        }
    }

    private static func describe(_ object: NSObject) -> String {
        let traits = object.accessibilityTraits
        let names: [(UIAccessibilityTraits, String)] = [(.header, "标题"), (.button, "按钮"), (.image, "图像"), (.selected, "已选中"), (.notEnabled, "变暗"),
                                                        (.staticText, "文字"), (.adjustable, "可调整"), (.link, "链接"), (.allowsDirectInteraction, "直接触控")]
        let words = names.filter { traits.contains($0.0) }.map(\.1).joined(separator: " ")
        let actions = (object.accessibilityCustomActions ?? []).map(\.name).joined(separator: "/")
        let frame = object.accessibilityFrame
        return "[\(object.accessibilityLabel ?? "NO NAME")] = [\(object.accessibilityValue ?? "")] \(words) \(actions.isEmpty ? "" : "{\(actions)} ")"
            + "@\(Int(frame.minX)),\(Int(frame.minY)) \(Int(frame.width))x\(Int(frame.height))"
    }
}
#endif

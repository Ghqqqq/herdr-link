import SwiftUI

/// The columns. On a phone they lie on top of each other like cards, on an
/// unfolded Duo two of them are side by side. They are never created again when
/// that changes, so focus, draft, scroll position and marked text survive. A web
/// page comes last: it lies on whatever its link was tapped in, or beside it.
enum Column: Int, CaseIterable { case inbox, session, terminal, page }

/// Size of the window and what the hardware takes away from it.
struct Screenful: Equatable {
    var size: CGSize = .zero
    var insets = EdgeInsets()
    /// The hinge, in window coordinates. Only set when it runs from top to bottom.
    var division: CGRect?
    var typingRoom = Drawer.room(keys: KeyBar.typing(extra: false), line: 17, hasRail: false)
}

/// Where the user is.
struct Route: Equatable {
    var session: SessionID?
    /// A shell has no conversation. It goes straight to its terminal.
    var isShell = false
    var terminal = false
    /// A web page is open, and this is the column whose link was tapped.
    var page: Column?
    /// How much of the height the terminal takes from its conversation where both
    /// lie on top of each other. 1 is all of it, less is a drawer.
    var share: CGFloat = 1

    /// The terminal is on the screen or right below a page that came from it.
    var showsTerminal: Bool { base.last == .terminal && (page == nil || page == .terminal) }

    private var base: [Column] {
        guard session != nil else { return [.inbox] }
        if isShell { return [.inbox, .terminal] }
        return terminal ? [.inbox, .session, .terminal] : [.inbox, .session]
    }

    /// Columns after the one of the link wait until the page has gone.
    var stack: [Column] {
        guard let page else { return base }
        guard let index = base.firstIndex(of: page) else { return base + [.page] }
        return Array(base[...index]) + [.page]
    }
}

/// Where the terminal comes to rest over its conversation. Pure, tested.
enum Drawer {
    static let half: CGFloat = 0.5
    /// Lower it only moves away. Higher it is the whole screen.
    static let low: CGFloat = 0.38, high: CGFloat = 0.72
    /// A phone on its side is too low for both.
    static let least: CGFloat = 560
    static let gap: CGFloat = 6

    /// The handle, both margins of the canvas, and the lift above the keyboard.
    static func room(keys: CGFloat, line: CGFloat, hasRail: Bool) -> CGFloat {
        let handle = (hasRail ? 26 : Size.touch) + Space.xs
        return (handle + 2 * gap + 8 * line + keys + Space.s).rounded(.up)
    }

    /// The finger has left it at `share` and moved down with `speed` screens in a second. 0: it closes.
    static func rest(_ share: CGFloat, speed: CGFloat) -> CGFloat {
        if speed < -0.9 { return 1 }
        if speed > 0.9 { return share > high - 0.1 ? half : 0 }
        return share < low * 0.75 ? 0 : share > high ? 1 : max(low, share)
    }
}

/// Turns window and route into frames. Pure, tested.
struct Arrangement: Equatable {
    enum Mode: Equatable { case single, pair, triple }

    struct Slot: Equatable {
        enum Place: Equatable {
            case shown
            /// Covered by a column that came after it.
            case under
            /// Waiting beyond the right edge.
            case aside
            /// A drawer, waiting below its conversation.
            case below
        }
        var frame: CGRect
        var insets: EdgeInsets
        var place: Place
        /// Height of the drawer that this column is, or that covers the end of it.
        var drawer: CGFloat = 0
    }

    static let gap: CGFloat = 24

    let mode: Mode
    let slots: [Column: Slot]

    static func mode(_ screen: Screenful) -> Mode {
        // The keyboard changes the free height, never the arrangement.
        guard screen.size.width >= 720, screen.size.height >= 560 else { return .single }
        return screen.size.width >= 1180 && screen.division == nil ? .triple : .pair
    }

    /// `typing`: height of the keyboard while it writes into the terminal.
    init(_ screen: Screenful, route: Route, typing: CGFloat = 0) {
        let mode = Self.mode(screen)
        self.mode = mode
        let stack = route.stack
        let full = CGRect(origin: .zero, size: screen.size)
        guard mode != .single else {
            let isDrawer = route.share < 1 && !route.isShell && screen.size.height >= Drawer.least
            let ceiling = full.height - screen.insets.top - Size.touch
            let lifted = typing > 0 ? min(ceiling, typing + screen.typingRoom) : 0
            let height = isDrawer ? max(full.height * route.share, lifted).rounded() : 0
            slots = Dictionary(uniqueKeysWithValues: Column.allCases.map { column in
                var slot = Slot(frame: full, insets: screen.insets, place: column == stack.last ? .shown : stack.contains(column) ? .under : .aside)
                guard isDrawer else { return (column, slot) }
                if column == .terminal {
                    slot.frame = CGRect(x: 0, y: full.height - height, width: full.width, height: height)
                    slot.drawer = height
                    if stack.contains(.session), !stack.contains(.terminal) { slot.place = .below }
                } else if column == .session, stack.contains(.terminal) {
                    slot.drawer = height
                    if stack.last == .terminal { slot.place = .shown }
                }
                return (column, slot)
            })
            return
        }

        // Without a session the second column shows a resting place.
        var visible = stack.count > 1 ? stack : [.inbox, .session]
        visible = Array(visible.suffix(mode == .pair ? 2 : 3))

        var edges: [CGFloat] = [0]
        let half: CGFloat
        if visible.count == 2 {
            let middle = mode == .triple ? min(420, screen.size.width * 0.36) : screen.division?.midX ?? screen.size.width / 2
            half = max(screen.division?.width ?? 0, Self.gap) / 2
            edges.append(middle)
        } else {
            half = Self.gap / 2
            let first = min(360, screen.size.width * 0.28)
            edges += [first, first + (screen.size.width - first) / 2]
        }
        edges.append(screen.size.width)

        var slots: [Column: Slot] = [:]
        for (index, column) in visible.enumerated() {
            let frame = CGRect(x: edges[index], y: 0, width: edges[index + 1] - edges[index], height: screen.size.height)
            var insets = screen.insets
            if index > 0 { insets.leading = half }
            if index < visible.count - 1 { insets.trailing = half }
            slots[column] = Slot(frame: frame, insets: insets, place: .shown)
        }
        for column in Column.allCases where slots[column] == nil {
            // Hidden columns keep a useful size, so that they are ready when they come in.
            let before = column.rawValue < (visible.first?.rawValue ?? 0)
            guard var slot = before ? visible.first.flatMap({ slots[$0] }) : visible.last.flatMap({ slots[$0] }) else { continue }
            slot.place = before ? .under : .aside
            slots[column] = slot
        }
        self.slots = slots
    }
}

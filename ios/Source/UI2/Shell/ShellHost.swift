import SwiftUI
import UIKit

/// Puts the columns on the screen. UIKit moves them, because then sliding
/// is done by the render server, a hidden column costs nothing, and a fold only
/// changes frames. The SwiftUI content of a column is created exactly once.
struct ShellHost: UIViewControllerRepresentable {
    let app: AppModel
    let screen: Screenful
    let route: Route
    /// Here so that the columns hear of a change.
    let scheme: ColorScheme?

    func makeUIViewController(context: Context) -> ShellController {
        let controller = ShellController(app: app)
        controller.apply(screen: screen, route: route, animated: false)
        return controller
    }

    func updateUIViewController(_ controller: ShellController, context: Context) { update(controller) }

    /// Asks the router itself. The route here only tells SwiftUI that there is a new one: it
    /// can be older, see `followRoute`, and once closed the terminal in the moment it opened.
    func update(_ controller: ShellController) {
        controller.apply(screen: screen, route: app.router.route, animated: true)
        controller.keepAppearance()
    }
}

@MainActor
final class ShellController: UIViewController, UIGestureRecognizerDelegate {
    private final class ColumnView: UIView {
        let dim = UIView()
        var hiddenChanged: ((Bool) -> Void)?
        override init(frame: CGRect) {
            super.init(frame: frame)
            dim.backgroundColor = .black
            dim.alpha = 0
            dim.isUserInteractionEnabled = false
            clipsToBounds = true
        }
        required init?(coder: NSCoder) { fatalError("No storyboard") }
        /// Glass of the system follows a finger by its place alone, also in a hidden column.
        /// It glowed below the screen that was touched, so its keys go far away.
        override var isHidden: Bool {
            didSet {
                layer.sublayerTransform = isHidden ? CATransform3DMakeTranslation(0, 20_000, 0) : CATransform3DIdentity
                if isHidden != oldValue { hiddenChanged?(isHidden) }
            }
        }
    }

    private let app: AppModel
    private var holders: [Column: ColumnView] = [:]
    private var hosts: [Column: UIViewController] = [:]
    private var screen = Screenful()
    private var route = Route()
    private var arrangement = Arrangement(Screenful(), route: Route())
    private var animator: UIViewPropertyAnimator?
    private var pan: (from: Route, to: Route)?
    private weak var pullsBar: UIPanGestureRecognizer?
    /// A page is being pulled down. The column below it is already there.
    private var pulls = false
    private weak var pullsDrawer: UIPanGestureRecognizer?
    /// Share of the drawer while a finger moves it, and its height when that began.
    private var held: CGFloat?
    private var grip: CGFloat = 0
    private var keyboard: CGFloat = 0
    /// Height of the keyboard while it writes into the terminal.
    private var typing: CGFloat = 0
    /// The conversation stands still while its drawer grows over it.
    private var isCovered = false
    private var rail: Rail?
    /// The window as SwiftUI measured it, and the room its buttons need.
    private var given = Screenful()
    private var controls: CGFloat = 0

    init(app: AppModel) {
        self.app = app
        super.init(nibName: nil, bundle: nil)
    }
    required init?(coder: NSCoder) { fatalError("No storyboard") }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = Tone.Role.ground.uiColor
        view.clipsToBounds = true
        add(.inbox, InboxScreen())
        add(.session, SessionColumn())
        add(.terminal, TerminalColumn())
        add(.page, PageColumn())
        hosts[.terminal]?.overrideUserInterfaceStyle = .dark

        for (edge, action) in [(UIRectEdge.left, #selector(panBack)), (.right, #selector(panForward))] {
            let recognizer = UIScreenEdgePanGestureRecognizer(target: self, action: action)
            recognizer.edges = edge
            recognizer.delegate = self
            view.addGestureRecognizer(recognizer)
        }
        // On the page itself its own scrolling decides whether it is a pull.
        app.router.pages.pulled = { [weak self] in self?.pull($0) }
        let pull = UIPanGestureRecognizer(target: self, action: #selector(pullBar))
        pull.delegate = self
        holders[.page]?.addGestureRecognizer(pull)
        pullsBar = pull
        let drawer = UIPanGestureRecognizer(target: self, action: #selector(pullDrawer))
        drawer.delegate = self
        holders[.terminal]?.addGestureRecognizer(drawer)
        pullsDrawer = drawer
        // The keyboard can go from one column to the other without moving.
        app.terminals.typingChanged = { [weak self] in DispatchQueue.main.async { self?.feelKeyboard() } }
        followRoute()
    }

    /// SwiftUI is told of a change just before it is made. When it draws at that very
    /// moment it still reads the old route and never hears of the new one. So the
    /// shell looks for itself as well.
    private func followRoute() {
        withObservationTracking { _ = app.router.route } onChange: { [weak self] in
            DispatchQueue.main.async {
                guard let self else { return }
                self.followRoute()
                if self.given != Screenful() { self.apply(screen: self.given, route: self.app.router.route, animated: true) }
            }
        }
    }

    /// The terminal turns the window dark for the sake of the status bar. The
    /// other columns keep the appearance that the user chose.
    fileprivate func keepAppearance() {
        let chosen: UIUserInterfaceStyle = switch app.scheme {
        case .dark: .dark
        case .light: .light
        // Not the scene: it already follows the dark window.
        default: view.window?.windowScene?.screen.traitCollection.userInterfaceStyle ?? .unspecified
        }
        // A web page is told what the user chose, not what its own colour does to the window.
        for column in [Column.inbox, .session, .page] where hosts[column]?.overrideUserInterfaceStyle != chosen {
            hosts[column]?.overrideUserInterfaceStyle = chosen
        }
    }

    override func viewIsAppearing(_ animated: Bool) {
        super.viewIsAppearing(animated)
        keepAppearance()
        #if DEBUG
        if app.options.meter, let window = view.window { TapMeter.install(in: window) }
        if app.options.readingOrder {
            Task { try? await Task.sleep(for: .seconds(4)); if let window = view.window { ReadingOrder.log(window) } }
        }
        if app.options.silent { Task { try? await Task.sleep(for: .seconds(1)); app.store.simulateDemoStale() } }
        #endif
        view.window?.windowScene?.registerForTraitChanges([UITraitUserInterfaceStyle.self]) { [weak self] (_: UIWindowScene, _) in
            self?.keepAppearance()
        }
        NotificationCenter.default.addObserver(self, selector: #selector(returned), name: UIApplication.didBecomeActiveNotification, object: nil)
        for name in [UITextView.textDidBeginEditingNotification, UITextField.textDidBeginEditingNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(beganEditing), name: name, object: nil)
        }
        NotificationCenter.default.addObserver(self, selector: #selector(keyboardMoves), name: UIResponder.keyboardWillChangeFrameNotification, object: nil)
    }

    @objc private func returned() { keepAppearance() }

    /// An editor may ask for the keyboard with a delay, and its column may have
    /// left meanwhile. The keyboard belongs to the columns that are shown.
    @objc private func beganEditing(_ note: Notification) {
        guard let editor = note.object as? UIView, isAway(editor) else { return }
        // Not while UIKit is still handing it over.
        DispatchQueue.main.async { [weak self, weak editor] in
            guard let self, let editor, self.isAway(editor) else { return }
            editor.endEditing(true)
        }
    }

    @objc private func keyboardMoves(_ note: Notification) {
        guard let end = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect else { return }
        keyboard = max(0, view.bounds.height - view.convert(end, from: nil).minY)
        feelKeyboard()
    }

    /// The keyboard of a drawer lifts it. The one of the conversation lies on it.
    private func feelKeyboard() {
        let isOwn = app.terminals.isTyping
        app.pane(.terminal).isBelowKeyboard = keyboard > 0 && !isOwn
        guard typing != (isOwn ? keyboard : 0) else { return }
        typing = isOwn ? keyboard : 0
        let before = arrangement
        arrangement = arranged(route)
        guard arrangement != before else { return }
        // Not against a finger that moves the columns.
        if held == nil, pan == nil { move(from: before, animated: true) } else { place() }
    }

    private func isAway(_ editor: UIView) -> Bool {
        holders.contains { column, holder in isAway(column) && editor.isDescendant(of: holder) }
    }

    /// A session that opened by itself leaves again when the Duo folds. Until the
    /// router has done that, it covers the inbox, where someone may be typing.
    private func isAway(_ column: Column) -> Bool {
        arrangement.slots[column]?.place != .shown && !(arrangement.mode == .single && app.router.isAutomatic)
    }

    /// Tells the router about the first touch in a column. Watches only.
    private final class TouchWatcher: UIGestureRecognizer, UIGestureRecognizerDelegate {
        var touched: (() -> Void)?
        override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
            super.touchesBegan(touches, with: event)
            touched?()
            state = .failed
        }
        func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }
    }

    private func add<Content: View>(_ column: Column, _ content: Content) {
        let host = UIHostingController(rootView: ColumnRoot(pane: app.pane(column), app: app) { content })
        // Insets come from `Pane`, so they do not change while a column slides.
        host.safeAreaRegions = .keyboard
        host.view.backgroundColor = .clear
        let holder = ColumnView()
        if column == .terminal {
            // A finger can uncover the terminal before the route changes.
            holder.hiddenChanged = { [terminals = app.terminals] in terminals.isHidden = $0 }
            holder.layer.cornerCurve = .continuous
            holder.layer.borderColor = Tone.Role.screenInk.uiColor.withAlphaComponent(0.16).cgColor
            holder.layer.maskedCorners = [.layerMinXMinYCorner, .layerMaxXMinYCorner]
        }
        if column == .session {
            let watcher = TouchWatcher(target: nil, action: nil)
            watcher.cancelsTouchesInView = false
            watcher.delaysTouchesEnded = false
            watcher.delegate = watcher
            watcher.touched = { [app] in app.router.engage() }
            holder.addGestureRecognizer(watcher)
        }
        addChild(host)
        holder.addSubview(host.view)
        holder.addSubview(holder.dim)
        view.addSubview(holder)
        host.didMove(toParent: self)
        holders[column] = holder
        hosts[column] = host
    }

    // MARK: Layout

    private func arranged(_ route: Route) -> Arrangement {
        var route = route
        if let held { route.share = held }
        return Arrangement(screen, route: route, typing: typing)
    }

    func apply(screen: Screenful, route: Route, animated: Bool) {
        loadViewIfNeeded()
        given = screen
        var screen = screen
        screen.insets.top = max(screen.insets.top, controls)
        guard screen != self.screen || route != self.route else { return }
        let resized = screen != self.screen
        let before = arrangement
        self.screen = screen
        self.route = route
        arrangement = arranged(route)
        keepAppearance()
        if resized {
            rail = measureRail()
            animator?.stopAnimation(true)
            animator = nil
            isCovered = false
            place()
            finish()
        } else if arrangement != before {
            move(from: before, animated: animated)
        }
        if resized && (before.mode != arrangement.mode || before.slots.isEmpty) || arrangement.mode != .single && route.session == nil && route.page == nil { modeChanged() }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        let controls = measureControls()
        if controls != self.controls {
            self.controls = controls
            apply(screen: given, route: route, animated: false)
        }
        // The regions are only known once the view is in its window.
        let next = measureRail()
        guard next != rail else { return }
        rail = next
        tellPanes()
    }

    /// On an iPad a window can have its three buttons in the corner. The top of
    /// every column then starts below them.
    private func measureControls() -> CGFloat {
        guard traitCollection.userInterfaceIdiom == .pad, view.window != nil else { return 0 }
        if #available(iOS 26.0, *) { return view.edgeInsets(for: .safeArea(cornerAdaptation: .vertical)).top }
        return 0
    }

    private func measureRail() -> Rail? {
        guard screen.insets.trailing >= Rail.width else { return nil }
        #if compiler(>=6.4)
        if #available(iOS 27.1, *), view.window != nil,
           let rail = Rail(side: view.edgeInsets(for: .bar(onEdge: UIRectEdge.right, extent: Rail.circle)),
                           bottom: view.edgeInsets(for: .bar(onEdge: UIRectEdge.bottom, extent: Rail.circle)), size: view.bounds.size) {
            return rail.fits(screen.insets.trailing) ? rail : nil
        }
        #endif
        return Rail.measured.fits(screen.insets.trailing) ? .measured : nil
    }

    private func modeChanged() {
        let mode = arrangement.mode
        // Not during a SwiftUI update.
        DispatchQueue.main.async { [app] in app.router.adapt(to: mode) }
    }

    /// `motion` is for what the columns do inside while UIKit moves them.
    private func place(_ motion: Animation? = nil) {
        for (column, planned) in arrangement.slots {
            guard let holder = holders[column] else { continue }
            let pane = app.pane(column)
            var slot = planned
            if isCovered, column == .session { slot.place = .shown; slot.drawer = pane.drawer }
            set(holder, slot)
            // Also a drawer is laid out for the whole height.
            let size = CGSize(width: slot.frame.width, height: screen.size.height)
            if pane.insets != slot.insets { pane.insets = slot.insets }
            if pane.size != size { pane.size = size }
            let isTypedOver = column == .session && slot.drawer > 0 && typing > 0
            if pane.drawer != slot.drawer || pane.isTypedOver != isTypedOver { withAnimation(motion) { pane.drawer = slot.drawer; pane.isTypedOver = isTypedOver } }
            if pane.origin != slot.frame.minX { pane.origin = slot.frame.minX }
            if pane.windowWidth != screen.size.width { pane.windowWidth = screen.size.width }
            if pane.mode != arrangement.mode { pane.mode = arrangement.mode }
            let shown = slot.place == .shown
            if pane.isShown != shown { pane.isShown = shown }
            let leads = shown && slot.frame.minX < 1 && slot.frame.minY < 1
            if pane.leads != leads { pane.leads = leads }
        }
        tellPanes()
    }

    private func tellPanes() {
        for (column, slot) in arrangement.slots {
            let pane = app.pane(column)
            let own = slot.insets.trailing >= Rail.width ? rail : nil
            if pane.rail != own { pane.rail = own }
            if pane.barLine != rail?.first { pane.barLine = rail?.first }
        }
    }

    private func set(_ holder: ColumnView, _ slot: Arrangement.Slot) {
        holder.bounds = CGRect(origin: .zero, size: slot.frame.size)
        holder.center = CGPoint(x: slot.frame.midX, y: slot.frame.midY)
        holder.dim.frame = holder.bounds
        // Its keys stand still while a drawer changes its height.
        holder.subviews.first?.frame = CGRect(x: 0, y: slot.frame.height - screen.size.height, width: slot.frame.width, height: screen.size.height)
        if holder === holders[.terminal] {
            holder.layer.cornerRadius = slot.drawer > 0 ? Radius.panel : 0
            holder.layer.borderWidth = slot.drawer > 0 ? 1 / max(1, traitCollection.displayScale) : 0
        }
        pose(holder, slot.place)
    }

    private func pose(_ holder: ColumnView, _ place: Arrangement.Slot.Place) {
        switch place {
        case .shown:
            holder.transform = .identity
            holder.dim.alpha = 0
        case .under:
            holder.transform = CGAffineTransform(translationX: -holder.bounds.width * 0.3, y: 0)
            holder.dim.alpha = 0.3
        case .aside:
            holder.transform = CGAffineTransform(translationX: holder.bounds.width, y: 0)
            holder.dim.alpha = 0
        case .below:
            holder.transform = CGAffineTransform(translationX: 0, y: holder.bounds.height)
            holder.dim.alpha = 0
        }
    }

    private func finish() {
        for (column, slot) in arrangement.slots {
            // A fold comes here directly. Letters must not go to an editor that
            // nobody sees, and the others keep the keyboard.
            if isAway(column) { holders[column]?.endEditing(true) }
            holders[column]?.isHidden = slot.place != .shown
            holders[column]?.alpha = 1
            // VoiceOver leaves a column with the two-finger gesture.
            hosts[column]?.view.accessibilityViewIsModal = false
        }
        holders[.page]?.layer.cornerRadius = 0
    }

    private func move(from before: Arrangement, animated: Bool, velocity: CGFloat = 0) {
        let entering = arrangement.slots.filter { $0.value.place == .shown && before.slots[$0.key]?.place != .shown }.map(\.key)
        let leaving = before.slots.filter { $0.value.place == .shown && arrangement.slots[$0.key]?.place != .shown }.map(\.key)
        // Only the column that leaves loses the keyboard. Someone may be typing
        // in the other one while a fold takes this one away.
        for column in leaving { holders[column]?.endEditing(true) }
        // A drawer comes in where the keyboard of the conversation stands.
        let opensDrawer = entering.contains(.terminal) && arrangement.slots[.session]?.place == .shown && arrangement.mode == .single
        if opensDrawer { holders[.session]?.endEditing(true) }
        animator?.stopAnimation(true)
        isCovered = animated && view.window != nil && arrangement.mode == .single && leaving == [.session] && arrangement.slots[.terminal]?.place == .shown && !entering.contains(.terminal)
        for column in entering {
            guard let holder = holders[column] else { continue }
            if holder.isHidden, let slot = arrangement.slots[column] {
                // Start where it waited, already with its final size.
                set(holder, slot)
                pose(holder, before.slots[column]?.place ?? .aside)
            }
            holder.isHidden = false
        }
        guard animated, view.window != nil else {
            place()
            finish()
            return
        }
        if UIAccessibility.isReduceMotionEnabled {
            place()
            for column in leaving { holders[column]?.isHidden = true }
            for column in entering { holders[column]?.alpha = 0 }
            let fade = UIViewPropertyAnimator(duration: 0.2, curve: .easeOut) { for column in entering { self.holders[column]?.alpha = 1 } }
            run(fade)
        } else {
            // response 0.42, damping fraction 1
            let stiffness = pow(2 * Double.pi / 0.42, 2)
            let timing = UISpringTimingParameters(mass: 1, stiffness: stiffness, damping: 2 * stiffness.squareRoot(),
                                                  initialVelocity: CGVector(dx: velocity, dy: 0))
            let slide = UIViewPropertyAnimator(duration: 0, timingParameters: timing)
            slide.addAnimations { self.place(.interpolatingSpring(mass: 1, stiffness: stiffness, damping: 2 * stiffness.squareRoot(), initialVelocity: velocity)) }
            // SwiftUI needs two frames to begin, and the editor must not end up behind the drawer.
            run(slide, after: opensDrawer ? 0.035 : 0)
        }
        if !entering.isEmpty || !leaving.isEmpty { UIAccessibility.post(notification: .screenChanged, argument: opensDrawer ? holders[.terminal] : nil) }
    }

    private func run(_ next: UIViewPropertyAnimator, after delay: TimeInterval = 0) {
        next.addCompletion { [weak self, weak next] _ in
            guard let self, self.animator === next else { return }
            self.animator = nil
            // A swipe that was given up leaves the terminal in the shape of the whole screen.
            self.isCovered = false
            self.arrangement = self.arranged(self.route)
            self.place()
            self.finish()
        }
        animator = next
        next.startAnimation(afterDelay: delay)
    }

    // MARK: Gestures that follow the finger

    func gestureRecognizerShouldBegin(_ recognizer: UIGestureRecognizer) -> Bool {
        guard arrangement.mode == .single else { return false }
        // Also while it still moves.
        if recognizer === pullsDrawer { return canPull(recognizer) }
        guard animator == nil else { return false }
        if let bar = recognizer as? UIPanGestureRecognizer, bar === pullsBar { return isPull(bar) }
        guard let edge = recognizer as? UIScreenEdgePanGestureRecognizer, !app.terminals.isComposing else { return false }
        return edge.edges == .left ? route.session != nil || route.page != nil : route.stack.last == .session
    }

    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldBeRequiredToFailBy other: UIGestureRecognizer) -> Bool {
        recognizer is UIScreenEdgePanGestureRecognizer && other is UIPanGestureRecognizer
    }

    func gestureRecognizer(_ recognizer: UIGestureRecognizer, shouldReceive touch: UITouch) -> Bool {
        guard recognizer === pullsBar, let web = app.router.pages.current?.web, app.router.pages.current?.problem == nil else { return true }
        return touch.view?.isDescendant(of: web) != true
    }

    @objc private func panBack(_ recognizer: UIScreenEdgePanGestureRecognizer) {
        var target = route
        // A drawer goes along with its conversation.
        let whole = app.pane(.session).drawer > 0
        if route.page != nil { target.page = nil } else if route.terminal, !route.isShell, !whole { target.terminal = false } else { target = Route(share: route.share) }
        follow(recognizer, to: target) { [app] in app.router.back(whole: whole) }
    }

    @objc private func panForward(_ recognizer: UIScreenEdgePanGestureRecognizer) {
        // From this edge it comes as the whole screen.
        if recognizer.state == .began { held = 1; arrangement = arranged(route); place() }
        var target = route
        target.terminal = true
        target.share = 1
        follow(recognizer, to: target) { [app] in app.router.openTerminal(); app.router.pull(to: 1) }
        if pan == nil { held = nil }
    }

    private func follow(_ recognizer: UIScreenEdgePanGestureRecognizer, to target: Route, commit: () -> Void) {
        let width = max(1, view.bounds.width)
        let distance = abs(recognizer.translation(in: view).x)
        switch recognizer.state {
        case .began:
            pan = (route, target)
            view.endEditing(true)
            if target.terminal { app.router.prepareTerminal() }
            for column in arranged(target).slots where column.value.place == .shown {
                guard let holder = holders[column.key], let slot = arrangement.slots[column.key] else { continue }
                set(holder, slot)
                holder.isHidden = false
            }
        case .changed:
            guard let pan else { return }
            progress(min(1, max(0, distance / width)), from: pan.from, to: pan.to)
        case .ended, .cancelled, .failed:
            guard let pan else { return }
            self.pan = nil
            let speed = abs(recognizer.velocity(in: view).x)
            let forward = recognizer.edges == .left ? recognizer.velocity(in: view).x >= 0 : recognizer.velocity(in: view).x <= 0
            let completes = recognizer.state == .ended && forward && (distance > width * 0.42 || speed > 520)
            let before = arrangement
            let remaining = max(1, completes ? width - distance : distance)
            if completes {
                // The router reports the same route afterwards, which is then nothing new.
                route = pan.to
                arrangement = arranged(route)
                commit()
            }
            let from = completes ? before : arranged(pan.to)
            settle(from: from, velocity: min(12, speed / remaining))
        default: break
        }
    }

    // MARK: Pulling a page down

    private func isPull(_ recognizer: UIPanGestureRecognizer) -> Bool {
        let speed = recognizer.velocity(in: view)
        return speed.y > 0 && speed.y > abs(speed.x) * 1.4
    }

    @objc private func pullBar(_ recognizer: UIPanGestureRecognizer) { pull(recognizer, begins: recognizer.state == .began) }

    /// The page's own scrolling. It is a pull when the page stood at its top and
    /// the finger goes down. Boxes that scroll inside of a page never get here.
    private func pull(_ recognizer: UIPanGestureRecognizer) {
        guard let page = app.router.pages.current else { return }
        let begins = recognizer.state == .began && page.isAtTop && isPull(recognizer) && page.web.scrollView.zoomScale <= page.web.scrollView.minimumZoomScale + 0.01
        pull(recognizer, begins: begins)
        if pulls { page.holdTop() }
    }

    private func pull(_ recognizer: UIPanGestureRecognizer, begins: Bool) {
        guard let holder = holders[.page] else { return }
        let height = max(1, view.bounds.height), distance = max(0, recognizer.translation(in: view).y)
        if begins, arrangement.mode == .single, animator == nil, route.page != nil {
            pulls = true
            view.endEditing(true)
            for below in below {
                guard let under = holders[below], let slot = arrangement.slots[below] else { continue }
                set(under, slot)
                under.transform = .identity
                under.isHidden = false
            }
            holder.layer.cornerCurve = .continuous
        }
        guard pulls else { return }
        switch recognizer.state {
        case .began, .changed:
            holder.transform = CGAffineTransform(translationX: 0, y: distance)
            holder.layer.cornerRadius = min(Radius.panel, distance / 2)
            for below in below { holders[below]?.dim.alpha = 0.3 * (1 - distance / height) }
        case .ended, .cancelled, .failed:
            pulls = false
            let speed = recognizer.velocity(in: view).y
            let closes = recognizer.state == .ended && speed > -80 && (distance > 150 || distance > 24 && speed > 900)
            let below = below
            if closes {
                // The router reports the same route afterwards, which is then nothing new.
                route.page = nil
                arrangement = arranged(route)
                app.router.closePage()
            }
            let remaining = max(1, closes ? height - distance : distance)
            let stiffness = pow(2 * Double.pi / 0.38, 2)
            let timing = UISpringTimingParameters(mass: 1, stiffness: stiffness, damping: 2 * stiffness.squareRoot(),
                                                  initialVelocity: CGVector(dx: 0, dy: min(14, abs(speed) / remaining)))
            let slide = UIViewPropertyAnimator(duration: 0, timingParameters: timing)
            slide.addAnimations {
                holder.transform = CGAffineTransform(translationX: 0, y: closes ? height : 0)
                for below in below { self.holders[below]?.dim.alpha = closes ? 0 : 0.3 }
            }
            slide.addCompletion { _ in self.place() }
            run(slide)
            if closes { UIAccessibility.post(notification: .screenChanged, argument: nil) }
        default: break
        }
    }

    /// What is there again without the page: one column, or a conversation with its drawer.
    private var below: [Column] {
        guard route.page != nil else { return [] }
        var route = route
        route.page = nil
        return arranged(route).slots.filter { $0.value.place == .shown }.map(\.key)
    }

    // MARK: Pulling the terminal

    /// Only at its header. Everything below belongs to the terminal.
    private func canPull(_ recognizer: UIGestureRecognizer) -> Bool {
        guard let pan = recognizer as? UIPanGestureRecognizer, let holder = holders[.terminal], route.stack.last == .terminal, !route.isShell, screen.size.height >= Drawer.least else { return false }
        let speed = pan.velocity(in: view), top = app.pane(.terminal).drawer > 0 ? 0 : screen.insets.top
        return abs(speed.y) > abs(speed.x) && pan.location(in: holder).y - pan.translation(in: holder).y < top + Size.touch + Space.s
    }

    @objc private func pullDrawer(_ recognizer: UIPanGestureRecognizer) {
        guard let holder = holders[.terminal] else { return }
        let full = max(1, screen.size.height), height = min(full, grip - recognizer.translation(in: view).y)
        switch recognizer.state {
        case .began:
            // Its header stays under the finger, and on the whole screen that is lower.
            grip = full - (holder.layer.presentation()?.frame.minY ?? holder.frame.minY) - (app.pane(.terminal).drawer > 0 ? 0 : screen.insets.top)
            animator?.stopAnimation(true)
            animator = nil
            isCovered = false
            app.pane(.terminal).isPulled = true
            fallthrough
        case .changed:
            held = min(0.999, max(Drawer.low, height / full))
            arrangement = arranged(route)
            holders[.session]?.isHidden = false
            place()
            // Lower than it can be used it moves away as it is, and the conversation follows.
            let rest = arrangement.slots[.terminal]?.frame.height ?? height
            holder.transform = CGAffineTransform(translationX: 0, y: max(0, rest - height))
            if height < rest { app.pane(.session).drawer = max(0, height) }
        case .ended, .cancelled, .failed:
            app.pane(.terminal).isPulled = false
            held = nil
            let speed = recognizer.velocity(in: view).y, before = arrangement
            // Above a keyboard it cannot be lower, so there only the way down counts.
            let lowest = arrangement.slots[.terminal]?.frame.height ?? height
            // Frames are whole points.
            let share = height < lowest - 1 ? Drawer.low * height / lowest : height / full
            let rest = recognizer.state == .ended ? Drawer.rest(share, speed: speed / full) : route.share
            app.router.pull(to: rest > 0 ? rest : route.share < 1 ? route.share : Drawer.half)
            if rest == 0 { app.router.back() }
            // The router reports the same route afterwards, which is then nothing new.
            route = app.router.route
            arrangement = arranged(route)
            let end = rest == 0 ? 0 : arrangement.slots[.terminal]?.frame.height ?? full
            move(from: before, animated: true, velocity: min(12, abs(speed) / max(40, abs(end - height))))
        default: break
        }
    }

    // MARK: Keyboard

    /// Here and not in the page, because the keys may belong to the column beside it.
    override var keyCommands: [UIKeyCommand]? {
        guard route.page != nil else { return super.keyCommands }
        let keys: [(String, String, Selector)] = [("r", "刷新", #selector(reloadPage)), ("[", "后退", #selector(pageBack)), ("]", "前进", #selector(pageForward)),
                                                  ("l", "修改网址", #selector(editAddress)), ("w", "关闭网页", #selector(closePage))]
        return keys.map { key, title, action in
            let command = UIKeyCommand(title: title, action: action, input: key, modifierFlags: .command)
            command.wantsPriorityOverSystemBehavior = true
            return command
        }
    }

    @objc private func reloadPage() { app.router.pages.current?.reload() }
    @objc private func pageBack() { app.router.pages.current?.goBack() }
    @objc private func pageForward() { app.router.pages.current?.goForward() }
    @objc private func editAddress() { app.router.pages.current?.isEditing = true }
    @objc private func closePage() { app.router.closePage() }

    private func settle(from before: Arrangement, velocity: CGFloat) {
        for column in Column.allCases where arrangement.slots[column]?.place == .shown { holders[column]?.isHidden = false }
        move(from: before, animated: true, velocity: velocity)
    }

    private func progress(_ value: CGFloat, from: Route, to: Route) {
        let start = arranged(from), end = arranged(to)
        func values(_ place: Arrangement.Slot.Place, _ width: CGFloat) -> (CGFloat, CGFloat) {
            switch place {
            case .shown: return (0, 0)
            case .under: return (-width * 0.3, 0.3)
            case .aside, .below: return (width, 0)
            }
        }
        for (column, holder) in holders {
            guard let a = start.slots[column]?.place, let b = end.slots[column]?.place, a != b else { continue }
            let x = values(a, holder.bounds.width), y = values(b, holder.bounds.width)
            holder.transform = CGAffineTransform(translationX: x.0 + (y.0 - x.0) * value, y: 0)
            holder.dim.alpha = x.1 + (y.1 - x.1) * value
        }
    }
}

import SwiftUI
import WebKit

/// A web page with as little around it as possible. The room beside it takes on
/// its colour, and the buttons float where the thumb is.
struct PageScreen: View {
    let page: WebPage
    @Environment(AppModel.self) private var app
    @Environment(Pane.self) private var pane
    @Environment(\.colorScheme) private var scheme
    @Environment(\.dynamicTypeSize) private var type
    @State private var isLate = false
    @State private var export: PageExport?
    @State private var copying: Task<Void, Never>?
    private var isEditing: Bool { page.isEditing }

    /// Height of the buttons, and the room that they take away from the page.
    private var barHeight: CGFloat { type.isAccessibilitySize ? 58 : 48 }
    private var barRest: CGFloat { ColumnRoot<EmptyView>.lift(pane.insets.bottom, 0, line: pane.barLine) + (Size.bar - 48) / 2 }
    /// Above a keyboard while the address is edited. For a form in the page the
    /// bar stays below the keyboard, and the page has all of the room.
    private var barBottom: CGFloat { isEditing && pane.keyboard > 0 ? pane.keyboard + Space.s : barRest }
    private var paint: WebPage.Paint? { page.problem == nil && page.hasPainted && !formatted ? page.paint : nil }
    private var formatted: Bool { page.markdown != nil && !page.source }
    private var ground: Color { paint.map { Color(uiColor: $0.ground) } ?? Tone.ground }
    private var ink: ColorScheme { paint.map { $0.isDark ? .dark : .light } ?? scheme }

    var body: some View {
        // Laid out by hand in the whole column, because the keyboard must not
        // squeeze the page.
        GeometryReader { _ in surface }.ignoresSafeArea()
        // The circles in the side strip stand on the colour of the page.
        .rail(rail, scheme: ink)
        .overlay(alignment: .topLeading) { meter }
        .task(id: page.isLoading) {
            isLate = false
            guard page.isLoading else { return }
            try? await Task.sleep(for: .milliseconds(450))
            if !Task.isCancelled { isLate = true }
        }
        .sheet(item: $export) { item in
            if item.save { item.ignoresSafeArea() }
            else { item.ignoresSafeArea().presentationDetents([.medium, .large]) }
        }
        .onChange(of: app.router.pages.isOpen) { _, open in
            if !open { copying?.cancel(); copying = nil }
        }
        .onDisappear { copying?.cancel(); copying = nil }
        .accessibilityElement(children: .contain)
        .accessibilityAction(.escape) { app.router.closePage() }
    }

    private var surface: some View {
        ZStack(alignment: .topLeading) {
            ground
            // Beside another column on an iPad the status bar keeps the colours of the app.
            if pane.insets.top > 0, let top = paint?.top {
                (pane.isSingle ? Color(uiColor: top) : Tone.ground).frame(height: pane.insets.top)
            }
            content
                .frame(width: max(0, pane.size.width - pane.insets.leading - pane.insets.trailing),
                       height: max(0, pane.size.height - pane.insets.top - barRest - barHeight - Space.s))
                .clipped()
                .overlay(alignment: .bottom) { edge }
                .offset(x: pane.insets.leading, y: pane.insets.top)
            if isEditing {
                Color.black.opacity(0.32).contentShape(Rectangle()).onTapGesture { endEditing() }
                    .accessibilityLabel("取消修改网址").accessibilityAddTraits(.isButton).transition(.opacity)
            }
            bar
        }
        .frame(width: pane.size.width, height: pane.size.height, alignment: .topLeading)
        .animation(.easeOut(duration: 0.18), value: paint)
        .motion(.strip, value: isEditing)
    }

    // MARK: Page

    private var content: some View {
        VStack(spacing: 0) {
            if page.problem == nil, page.part != nil || page.markdown != nil { textBar }
            ZStack {
                WebHolder(web: page.web)
                    .opacity(page.hasPainted && page.problem == nil && !formatted ? 1 : 0)
                    .animation(.easeOut(duration: 0.16), value: page.hasPainted)
                    .accessibilityHidden(!page.hasPainted || page.problem != nil || isEditing || formatted)
                if let report = page.markdownDocument, formatted, page.problem == nil {
                    ScrollView {
                        MarkdownView(text: "", prepared: report.page)
                            .environment(\.showsAllCode, true)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(Space.l).readingWidth()
                    }
                    .environment(\.openURL, OpenURLAction { url in
                        guard let link = app.router.pages.link(url, session: page.origin) else { return .systemAction }
                        page.open(page.resolved(link.address, beside: report.path))
                        return .handled
                    })
                }
                if let problem = page.problem { trouble(problem) }
            }
        }
    }

    private var textBar: some View {
        HStack(spacing: Space.s) {
            if let part = page.part {
                Text(part == .tail ? "只显示末尾 1 MB" : "只显示开头 1 MB").role(.note).foregroundStyle(Tone.dim)
                    .accessibilityIdentifier("pagePart")
                if part != .head {
                    Button(part == .tail ? "看开头" : "看末尾") { page.showEnd(part != .tail) }
                        .disabled(page.isLoading).accessibilityIdentifier("pageEnd")
                }
            }
            Spacer(minLength: 0)
            if page.markdown != nil {
                Button(page.source ? "排版" : "源码") { page.source.toggle() }
                    .accessibilityIdentifier("pageSource")
            }
        }
        .buttonStyle(.link).role(.liveStrong).foregroundStyle(Tone.ink)
        .padding(.horizontal, Space.l).frame(minHeight: Size.touch)
        .background(Tone.surface).hairline(.bottom)
    }

    /// The line between page and buttons. It grows while a slow page is loading.
    private var edge: some View {
        GeometryReader { proxy in
            ZStack(alignment: .bottomLeading) {
                Rectangle().fill(Tone.line).frame(height: 0.5).opacity(page.hasPainted || isLate ? 1 : 0)
                Capsule().fill(Tone.tint).frame(width: proxy.size.width * max(0.08, page.progress), height: 2.5)
                    .opacity(isLate && page.isLoading ? 1 : 0)
                    .animation(.easeOut(duration: 0.25), value: page.progress)
            }
            .frame(maxHeight: .infinity, alignment: .bottom)
        }
        .animation(.easeOut(duration: 0.2), value: isLate)
        .environment(\.colorScheme, ink)
        .allowsHitTesting(false).accessibilityHidden(true)
    }

    private func trouble(_ problem: PageProblem) -> some View {
        VStack(spacing: Space.l) {
            Text(problem.text).role(.said).foregroundStyle(Tone.ink).multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("pageProblem")
            let returns = page.isBelowProblem && problem.remedy == .retry
            Button(returns ? "返回原网页" : Self.words(problem.remedy, isFile: page.isFile)) {
                if returns { page.goBack() } else { apply(problem.remedy) }
            }
            .buttonStyle(.pill(.ink)).fixedSize().accessibilityIdentifier("pageRemedy")
        }
        .frame(maxWidth: 320).padding(Space.xxl)
        .frame(maxWidth: .infinity, maxHeight: .infinity).background(Tone.ground)
        .transition(.opacity)
    }

    private static func words(_ remedy: PageProblem.Remedy, isFile: Bool) -> String {
        switch remedy {
        case .retry: return "再试一次"
        case .reconnect: return "重新连接"
        case .close: return "关闭网页"
        case .copy: return isFile ? "拷贝路径" : "拷贝网址"
        case .safari: return "用 Safari 打开"
        }
    }

    private func apply(_ remedy: PageProblem.Remedy) {
        switch remedy {
        case .retry: page.reload()
        case .reconnect: app.reconnect(app.store.front)
        case .close: app.router.closePage()
        case .copy: copy()
        case .safari(let url): UIApplication.shared.open(url)
        }
    }

    private func copy() {
        UIPasteboard.general.string = page.address
        Haptic.tick.play()
        page.say(page.isFile ? "已拷贝路径" : "已拷贝网址")
    }

    // MARK: Buttons

    private var closeItem: BarItem { BarItem("xmark", "关闭网页", id: "pageClose") { app.router.closePage() } }

    private var reloadItem: BarItem {
        page.isLoading && isLate ? BarItem("stop.fill", "停止加载", id: "pageReload") { page.stop() }
            : BarItem("arrow.clockwise", "刷新", id: "pageReload") { page.reload() }
    }

    private var moreItem: BarItem {
        BarItem(menu: "ellipsis", "网页选项", id: "pageMore", state: [page.isFile, page.outside, page.address, page.isWide, page.canExport, copying != nil]) {
            Button(page.isFile ? "拷贝路径" : "拷贝网址", systemImage: "doc.on.doc", action: copy)
            if let url = page.outside { Button("用 Safari 打开", systemImage: "safari") { UIApplication.shared.open(url) } }
            if let url = page.outside { ShareLink(item: url) { Label("分享", systemImage: "square.and.arrow.up") } }
            else if page.canExport {
                if page.isFile {
                    fileActions { save in prepare(save: save) }
                } else {
                    Button("分享网页 PDF", systemImage: "square.and.arrow.up") { prepare(save: false) }
                        .disabled(copying != nil)
                }
            }
            Toggle("按电脑宽度显示", systemImage: "macwindow", isOn: Binding { page.isWide } set: { page.setWide($0) })
        }
    }

    @ViewBuilder private func fileActions(_ use: @escaping (Bool) -> Void) -> some View {
        Button("分享文件", systemImage: "square.and.arrow.up") { use(false) }.disabled(copying != nil)
        Button("存到“文件”", systemImage: "folder") { use(true) }.disabled(copying != nil)
    }

    private func prepare(save: Bool) {
        guard copying == nil else { return }
        if page.part != nil { page.say("只取到了部分内容，完整文件请在 Mac 上打开。"); return }
        let isFile = page.isFile
        copying = Task {
            let late = Task {
                try? await Task.sleep(for: .milliseconds(450))
                if !Task.isCancelled { page.say("正在准备文件…") }
            }
            defer { late.cancel(); copying = nil }
            do {
                let copy = try await (isFile ? page.fileCopy() : page.snapshot())
                late.cancel()
                guard !Task.isCancelled, app.router.pages.shows(page) else { return }
                page.clearNote()
                export = PageExport(copy: copy, save: save) { if export?.id == copy.url { export = nil } }
            } catch PageCopy.Issue.changed {
                // The page explains the change when its replacement arrives.
                return
            } catch PageCopy.Issue.truncated {
                if !Task.isCancelled { page.say("只取到了部分内容，完整文件请在 Mac 上打开。") }
            } catch {
                if !Task.isCancelled { page.say(isFile ? "没取到完整文件，请刷新后再试。" : "没生成网页 PDF，请再试一次。") }
            }
        }
    }

    private func downloaded(_ copy: PageCopy) -> some View {
        HStack(spacing: Space.s) {
            Menu {
                fileActions { save in
                    export = PageExport(copy: copy, save: save) { if export?.id == copy.url { export = nil } }
                }
            } label: {
                Label(copy.url.lastPathComponent, systemImage: "arrow.down.circle")
                    .role(.liveStrong).lineLimit(1).truncationMode(.middle).frame(minHeight: Size.touch)
            }
            .accessibilityIdentifier("pageDownload")
            IconButton(symbol: "xmark", label: "关闭下载", id: "downloadClose") { page.downloaded = nil }
        }
        .foregroundStyle(Tone.ink).padding(.leading, Space.l)
        .background(Tone.surface, in: Capsule())
        .overlay { Capsule().strokeBorder(Tone.edge, lineWidth: 0.5) }
        .shadow(color: .black.opacity(0.18), radius: 14, y: 4)
        .transition(.opacity)
    }

    private var rail: BarSet { BarSet(top: closeItem, second: moreItem, first: reloadItem) }

    private var bar: some View {
        VStack(spacing: Space.s) {
            Spacer(minLength: 0)
            if !isEditing, let copy = page.downloaded { downloaded(copy) }
            if let note = page.note {
                Text(note).role(.live).foregroundStyle(Tone.ink).multilineTextAlignment(.center)
                    .padding(.horizontal, Space.l).padding(.vertical, 10)
                    .background(Tone.surface, in: RoundedRectangle.soft(Radius.option))
                    .overlay { RoundedRectangle.soft(Radius.option).strokeBorder(Tone.edge, lineWidth: 0.5) }
                    .shadow(color: .black.opacity(0.18), radius: 14, y: 4)
                    .transition(.opacity).allowsHitTesting(false).accessibilityIdentifier("pageNote")
            }
            Group {
                if isEditing { AddressField(page: page, height: barHeight, done: endEditing) } else { buttons }
            }
            .frame(maxWidth: Size.reading)
        }
        .padding(.horizontal, Margin.bar)
        .padding(.leading, pane.insets.leading).padding(.trailing, pane.insets.trailing)
        .padding(.bottom, barBottom)
        // A form in the page has the keyboard, and WebKit its own buttons above it.
        .opacity(pane.keyboard > 0 && !isEditing ? 0 : 1)
        .animation(.easeOut(duration: 0.12), value: pane.keyboard > 0)
        .accessibilityHidden(pane.keyboard > 0 && !isEditing)
        .motion(.strip, value: page.note)
        .motion(.strip, value: page.downloaded?.url)
        .motion(.strip, value: page.canGoForward)
        .environment(\.colorScheme, ink)
    }

    private var buttons: some View {
        HStack(spacing: Space.s) {
            if pane.rail == nil { BarItemView(item: closeItem, size: barHeight).floating(in: Circle(), interactive: true) }
            HStack(spacing: 0) {
                step("chevron.left", "后退", id: "pageBack", isOn: page.canGoBack, page.goBack)
                if page.canGoForward { step("chevron.right", "前进", id: "pageForward", isOn: true, page.goForward).transition(.opacity) }
            }
            .floating(in: Capsule(), interactive: true)
            AddressPill(page: page, height: barHeight, reload: pane.rail == nil ? reloadItem : nil) { page.isEditing = true }
            if pane.rail == nil { BarItemView(item: moreItem, size: barHeight).floating(in: Circle(), interactive: true) }
        }
    }

    private func step(_ symbol: String, _ label: String, id: String, isOn: Bool, _ action: @escaping () -> Void) -> some View {
        BarItemView(item: BarItem(symbol, label, id: id, action: action), size: barHeight).disabled(!isOn).opacity(isOn ? 1 : 0.32)
    }

    private func endEditing() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
        page.isEditing = false
    }

    @ViewBuilder private var meter: some View {
        #if DEBUG
        if app.options.meter {
            Color.clear.frame(width: 2, height: 2).accessibilityElement().accessibilityIdentifier("pageMeter").accessibilityLabel(app.router.pages.meter)
        }
        #endif
    }
}

/// What the page is called and where it is. A tap changes the address in place.
private struct AddressPill: View {
    let page: WebPage
    let height: CGFloat
    let reload: BarItem?
    let edit: () -> Void
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        HStack(spacing: 0) {
            Button(action: edit) {
                VStack(spacing: 0) {
                    if let name = page.name { Text(name).role(.liveStrong).foregroundStyle(Tone.ink).lineLimit(1) }
                    if page.name == nil || !type.isAccessibilitySize {
                        Text(page.place).role(page.name == nil ? .liveStrong : .note).foregroundStyle(page.name == nil ? Tone.ink : Tone.dim)
                            .lineLimit(1).truncationMode(.middle)
                    }
                }
                .padding(.leading, Space.l).padding(.trailing, reload == nil ? Space.l : 0)
                .frame(maxWidth: .infinity, minHeight: height, maxHeight: height)
                .contentShape(Rectangle())
            }
            .buttonStyle(.fade)
            .dynamicTypeSize(...DynamicTypeSize.accessibility2)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel([page.name, page.place].compactMap { $0 }.joined(separator: "，"))
            .accessibilityHint("修改网址").accessibilityAddTraits(.isButton).accessibilityIdentifier("pageAddress")
            if let reload { BarItemView(item: reload, size: Size.touch) }
        }
        .floating(in: Capsule(), interactive: true)
    }
}

/// The whole address, ready to be replaced.
private struct AddressField: View {
    let page: WebPage
    let height: CGFloat
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @State private var text = ""
    @State private var isWrong = false

    var body: some View {
        VStack(alignment: .leading, spacing: Space.s) {
            if isWrong {
                Text("这不是网址，也不是可打开的文件路径。").role(.note).foregroundStyle(Tone.bad)
                    .padding(.horizontal, Space.m).padding(.vertical, 6).background(Tone.surface, in: Capsule())
                    .accessibilityIdentifier("addressProblem")
            }
            HStack(spacing: Space.s) {
                HStack(spacing: 0) {
                    AddressInput(text: $text, start: page.address, go: go, leave: done)
                        .padding(.leading, Space.l).frame(height: height)
                    if !text.isEmpty {
                        Button { text = "" } label: {
                            Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.quiet)
                                .frame(width: Size.touch, height: Size.touch).contentShape(Rectangle())
                        }
                        .buttonStyle(.fade).accessibilityLabel("清空").accessibilityIdentifier("addressClear")
                    }
                }
                .frame(height: height)
                .background(Tone.surface, in: Capsule())
                .overlay { Capsule().strokeBorder(isWrong ? Tone.bad : Tone.edge, lineWidth: isWrong ? 1 : 0.5) }
                Button(action: done) {
                    Text("取消").role(.name).foregroundStyle(Tone.ink).padding(.horizontal, Space.l).frame(height: height)
                        .background(Tone.surface, in: Capsule())
                        .overlay { Capsule().strokeBorder(Tone.edge, lineWidth: 0.5) }
                }
                    .buttonStyle(.fade).accessibilityIdentifier("addressCancel")
            }
        }
        .dynamicTypeSize(...DynamicTypeSize.accessibility1)
        .onChange(of: text) { isWrong = false }
    }

    private func go(_ raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed == page.address { done(); page.reload(); return }
        guard let address = PageAddress.typed(trimmed, hosts: app.store.webHosts, beside: page.isFile ? page.address : nil) else {
            isWrong = true
            return
        }
        done()
        page.open(address)
    }
}

/// Takes the keyboard when it appears, with everything selected: typing replaces
/// the address, a tap goes on editing it. A field of its own, because only that
/// hears the Escape key.
private struct AddressInput: UIViewRepresentable {
    @Binding var text: String
    let start: String
    let go: (String) -> Void
    let leave: () -> Void

    final class Field: UITextField {
        var leave: (() -> Void)?
        private var isNew = true

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard window != nil, isNew else { return }
            isNew = false
            becomeFirstResponder()
            selectAll(nil)
        }

        override func pressesBegan(_ presses: Set<UIPress>, with event: UIPressesEvent?) {
            if presses.first?.key?.keyCode == .keyboardEscape { leave?() } else { super.pressesBegan(presses, with: event) }
        }
    }

    @MainActor final class Coordinator: NSObject, UITextFieldDelegate {
        var input: AddressInput
        /// The first text has arrived outside.
        var hasStarted = false
        init(_ input: AddressInput) { self.input = input }
        @objc func changed(_ field: UITextField) { input.text = field.text ?? "" }
        func textFieldShouldReturn(_ field: UITextField) -> Bool {
            let current = field.text ?? ""
            input.text = current
            input.go(current)
            return false
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> Field {
        let field = Field()
        field.text = start
        field.font = .preferredFont(forTextStyle: .body)
        field.adjustsFontForContentSizeCategory = true
        field.textColor = Tone.Role.ink.uiColor
        field.tintColor = Tone.Role.tint.uiColor
        field.attributedPlaceholder = NSAttributedString(string: "网址，或 localhost:5173", attributes: [.foregroundColor: Tone.Role.quiet.uiColor])
        field.keyboardType = .URL
        field.textContentType = .URL
        field.returnKeyType = .go
        field.autocapitalizationType = .none
        field.autocorrectionType = .no
        field.smartDashesType = .no
        field.smartQuotesType = .no
        field.accessibilityLabel = "网址"
        field.accessibilityIdentifier = "addressField"
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        field.delegate = context.coordinator
        field.addTarget(context.coordinator, action: #selector(Coordinator.changed), for: .editingChanged)
        DispatchQueue.main.async { text = start }
        return field
    }

    func updateUIView(_ field: Field, context: Context) {
        context.coordinator.input = self
        field.leave = leave
        // Only the button that empties it writes from outside.
        if text.isEmpty, field.text?.isEmpty == false, context.coordinator.hasStarted { field.text = "" }
        if !text.isEmpty { context.coordinator.hasStarted = true }
    }
}

/// The web view belongs to its page, so it survives every change of the layout.
private struct WebHolder: UIViewRepresentable {
    let web: WKWebView

    final class Holder: UIView {
        func hold(_ web: WKWebView) {
            guard web.superview !== self else { return }
            web.frame = bounds
            web.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            addSubview(web)
        }
    }

    func makeUIView(context: Context) -> Holder {
        let holder = Holder()
        holder.hold(web)
        return holder
    }

    func updateUIView(_ view: Holder, context: Context) { view.hold(web) }
}

/// The name belongs to the file. A private folder makes two equal names safe.
/// Releasing the last owner (including the system sheet) discards the copy.
final class PageCopy: Sendable {
    enum Issue: Error, Equatable { case incomplete, truncated, changed }

    static let folder: URL = {
        let folder = URL.temporaryDirectory.appending(path: "HerdrLink-exports", directoryHint: .isDirectory)
        // A process that was killed could not discard its copies.
        try? FileManager.default.removeItem(at: folder)
        return folder
    }()

    let url: URL

    init(name: String) throws {
        let last = (name.replacingOccurrences(of: "\\", with: "/") as NSString).lastPathComponent
        guard !last.isEmpty, !last.hasPrefix("."), last != "/", !last.unicodeScalars.contains(where: { $0.properties.generalCategory == .control }) else {
            throw Issue.incomplete
        }
        let dir = Self.folder.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        url = dir.appending(component: last, directoryHint: .notDirectory)
    }

    deinit { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }

    func check(length: Int64) throws {
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
        guard info.isRegularFile == true, let size = info.fileSize, length < 0 || length == size else { throw Issue.incomplete }
    }

    static func length(_ response: URLResponse, allowEncoded: Bool = false) throws -> Int64 {
        if let http = response as? HTTPURLResponse {
            if http.value(forHTTPHeaderField: "X-Herdr-Truncated") != nil { throw Issue.truncated }
            guard http.statusCode == 200, http.value(forHTTPHeaderField: "Content-Range") == nil else { throw Issue.incomplete }
            if let encoding = http.value(forHTTPHeaderField: "Content-Encoding")?.trimmingCharacters(in: .whitespaces).lowercased(),
               !encoding.isEmpty, encoding != "identity" {
                guard allowEncoded else { throw Issue.incomplete }
                return -1
            }
        }
        return response.expectedContentLength
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }

    /// Fetch the mounted file to disk, without WebKit's cache, PDF ranges or a
    /// text conversion. The Mac always gives a length, including for empty text.
    static func fetch(_ url: URL, name: String, version: String? = nil) async throws -> PageCopy {
        guard url.scheme == "http", url.host == "localhost", url.port != nil else { throw Issue.incomplete }
        let config = SecureChannel.configuration()
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 300
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        let (temp, response) = try await session.download(for: request, delegate: NoRedirect())
        defer { try? FileManager.default.removeItem(at: temp) }
        guard let http = response as? HTTPURLResponse else { throw Issue.incomplete }
        if http.statusCode == 200, let version, let latest = http.value(forHTTPHeaderField: "X-Herdr-File-Version"),
           version != latest { throw Issue.changed }
        let length = try length(response, allowEncoded: false)
        guard length >= 0 else { throw Issue.incomplete }
        try Task.checkCancellation()
        let copy = try PageCopy(name: name)
        try FileManager.default.moveItem(at: temp, to: copy.url)
        try copy.check(length: length)
        return copy
    }
}

/// Both system controllers receive the same local file URL.
private struct PageExport: UIViewControllerRepresentable, Identifiable {
    let copy: PageCopy
    let save: Bool
    let done: () -> Void
    var id: URL { copy.url }

    final class Coordinator: NSObject, UIDocumentPickerDelegate {
        let done: () -> Void
        init(_ done: @escaping () -> Void) { self.done = done }
        func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) { done() }
        func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) { done() }
    }

    func makeCoordinator() -> Coordinator { Coordinator(done) }

    func makeUIViewController(context: Context) -> UIViewController {
        if save {
            let picker = UIDocumentPickerViewController(forExporting: [copy.url], asCopy: true)
            picker.delegate = context.coordinator
            return picker
        }
        let share = UIActivityViewController(activityItems: [copy.url], applicationActivities: nil)
        share.completionWithItemsHandler = { _, _, _, _ in done() }
        return share
    }

    func updateUIViewController(_ controller: UIViewController, context: Context) {}
}

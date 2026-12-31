import SwiftUI

/// A folder as the Mac names it while somebody walks through them.
struct FolderSpot: Codable, Equatable, Identifiable {
    enum Place: String, Codable { case home, desktop, documents, downloads, volume }
    /// Made by the Mac, valid until its worker starts anew.
    var ref: String
    var name: String
    var path: String
    var place: Place?
    var repo: Bool?
    var id: String { ref }

    /// As the Finder calls it.
    var title: String {
        switch place {
        case .home: "主目录"
        case .desktop: "桌面"
        case .documents: "文稿"
        case .downloads: "下载"
        case .volume, nil: FolderWalk.title(of: path, else: name)
        }
    }

    var symbol: String {
        switch place {
        case .home: "house"
        case .desktop: "menubar.dock.rectangle"
        case .documents: "doc"
        case .downloads: "arrow.down.circle"
        case .volume: "externaldrive"
        case nil: "folder"
        }
    }
}

extension FolderSpot {
    /// A place that this version does not know is a folder like others.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ref = try c.decode(String.self, forKey: .ref)
        name = try c.decode(String.self, forKey: .name)
        path = try c.decode(String.self, forKey: .path)
        place = try? c.decode(Place.self, forKey: .place)
        repo = try? c.decode(Bool.self, forKey: .repo)
    }
}

/// What is in one folder. Without `here` these are the places to begin.
struct FolderPage: Codable, Equatable {
    var here: FolderSpot?
    var up: FolderSpot?
    var items: [FolderSpot] = []
    var more = false

    /// A line that cannot be read does not cost the others.
    static func message(_ data: Data) -> HostMessage? {
        struct Line: Decodable {
            var spot: FolderSpot?
            init(from decoder: Decoder) throws { spot = try? FolderSpot(from: decoder) }
        }
        struct Answer: Decodable { var type: String, nonce: String?, here: FolderSpot?, up: FolderSpot?, items: [Line]?, more: Bool? }
        guard let answer = try? JSONDecoder().decode(Answer.self, from: data), answer.type == "folders.list" else { return nil }
        var message = HostMessage(type: answer.type, nonce: answer.nonce)
        message.walk = FolderPage(here: answer.here, up: answer.up, items: (answer.items ?? []).compactMap(\.spot), more: answer.more == true)
        return message
    }
}

/// Goes through the folders of one Mac, one request at a time. The last tap counts.
@MainActor @Observable final class FolderWalk {
    enum Trouble: Equatable { case offline, denied, waiting, gone, failed }
    private(set) var page: FolderPage?
    private(set) var trouble: Trouble?
    private(set) var isLoading = false
    /// Why the new folder was not made.
    private(set) var note: String?
    var filter = ""
    @ObservationIgnored private let mac: AppStore
    @ObservationIgnored private var tap = 0
    @ObservationIgnored private var again: PhoneMessage?

    init(_ mac: AppStore) { self.mac = mac }

    var shown: [FolderSpot] {
        let word = filter.trimmingCharacters(in: .whitespaces), items = page?.items ?? []
        return word.isEmpty ? items : items.filter { $0.title.localizedStandardContains(word) }
    }

    /// Where somebody was, or the places when that is not there any more.
    func begin(at path: String?) async {
        guard let path, await load(PhoneMessage(type: "folders.list", path: path)) != .gone else { return await places() }
    }

    func places() async { await load(PhoneMessage(type: "folders.list")) }
    func enter(_ spot: FolderSpot) async {
        // The Mac may have a new name for it since.
        if await load(PhoneMessage(type: "folders.list", ref: spot.ref)) == .gone { await load(PhoneMessage(type: "folders.list", path: spot.path)) }
    }
    func go(to path: String) async { await load(PhoneMessage(type: "folders.list", path: path)) }
    func retry() async { if let again { await load(again) } }

    @discardableResult private func load(_ question: PhoneMessage) async -> Trouble? {
        tap += 1
        let mine = tap
        (isLoading, again, note) = (true, question, nil)
        let answer = await mac.ask(question, for: 7)
        guard mine == tap else { return nil }
        isLoading = false
        if let next = answer?.walk {
            (page, trouble, filter) = (next, nil, "")
        } else { trouble = Self.trouble(answer) }
        return trouble
    }

    nonisolated static func trouble(_ answer: HostMessage?) -> Trouble {
        switch answer?.code {
        case "denied": .denied
        case "waiting": .waiting
        case "folder_gone", "gone": .gone
        default: answer == nil ? .offline : .failed
        }
    }

    /// Makes it and goes in. One of that name that is there already is as good.
    func make(_ name: String) async -> Bool {
        guard let here = page?.here else { return false }
        note = nil
        let name = name.trimmingCharacters(in: .whitespaces)
        let answer = await mac.ask(PhoneMessage(type: "folders.make", ref: here.ref, name: name), for: 7)
        guard page?.here == here else { return false }
        if let made = answer?.folder, answer?.status == "delivered" || answer?.code == "exists" {
            await enter(made)
            return true
        }
        if answer?.status == "unknown" {
            // A slow disk. What is there now tells it best.
            await enter(here)
            note = "还不确定有没有建好，先看看上面的列表里有没有它"
            return false
        }
        note = switch answer?.code {
        case "invalid": "这个名字不能用，不要带 / 和 : ，也不要以点开头"
        case "denied": "Mac 没有允许在这里新建"
        case "folder_gone", "gone": "这个文件夹已经不在了"
        case nil: "没有收到 Mac 的回应，刷新看看有没有建好"
        default: "没有建成，再试一次"
        }
        return false
    }

    // MARK: Pure, tested

    nonisolated static func title(of path: String, else name: String) -> String { path == "~" ? "主目录" : path == "/" ? "整个磁盘" : name }

    struct Crumb: Equatable, Identifiable { var title: String, path: String; var id: String { path } }

    /// Every folder on the way, each with its own path.
    nonisolated static func crumbs(_ path: String) -> [Crumb] {
        let parts = path.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        var way = path.hasPrefix("/") ? "/" : "", result = path.hasPrefix("/") ? [Crumb(title: title(of: "/", else: "/"), path: "/")] : []
        for part in parts {
            way += way.isEmpty || way.hasSuffix("/") ? part : "/" + part
            result.append(Crumb(title: title(of: way, else: part), path: way))
        }
        return result
    }
}

/// The page over the panel of a new task: one folder at a time, in as in the Finder.
struct FolderBrowser: View {
    @State var walk: FolderWalk
    let start: String?
    /// Back to the open and the recent ones.
    let back: () -> Void
    let choose: (FolderSpot) -> Void
    @State private var name = ""
    @State private var names = false
    @State private var isSlow = false
    @FocusState private var field: Field?
    @Environment(\.dynamicTypeSize) private var type
    private enum Field { case filter, name }
    /// From this many on a word finds it faster than a finger.
    private static let many = 12

    var body: some View {
        let page = walk.page, here = page?.here
        VStack(spacing: 0) {
            head(here, page?.up)
            // Beside the keyboard the room belongs to what is found.
            if let here, field != .filter { way(here.path) }
            if let page, page.items.count > Self.many { search }
            ScrollView {
                LazyVStack(spacing: 0) {
                    if names { newName }
                    if let trouble = walk.trouble { say(trouble) }
                    ForEach(walk.shown) { row($0) }
                    if let page, walk.trouble == nil, !walk.isLoading, walk.shown.isEmpty, !names {
                        words(walk.filter.isEmpty ? "里面没有文件夹" : page.more ? "前 500 个里没有这样的名字" : "没有这样的名字")
                    } else if page?.more == true, walk.filter.isEmpty { words("只显示前 500 个") }
                }
                .padding(.bottom, 14)
            }
            .scrollIndicators(.hidden).scrollDismissesKeyboard(.immediately)
            // What stands there stays until the next is here.
            .opacity(isSlow ? 0.45 : 1).animation(.easeOut(duration: 0.12), value: isSlow)
            .allowsHitTesting(!walk.isLoading)
            .overlay { if page == nil, isSlow { Text("正在读取").role(.live).foregroundStyle(Tone.dim) } }
            if let here, field != .filter { foot(here) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Tone.surface)
        .task { await walk.begin(at: start) }
        .task(id: walk.isLoading) {
            isSlow = false
            guard walk.isLoading else { return }
            try? await Task.sleep(for: .milliseconds(250))
            if !Task.isCancelled { isSlow = true }
        }
        .onChange(of: here?.path) { (names, name, field) = (false, "", nil) }
        .accessibilityAction(.escape) { back() }
    }

    private func go(_ act: @escaping () async -> Void) {
        field = nil
        Haptic.tick.play()
        Task { await act() }
    }

    private func head(_ here: FolderSpot?, _ up: FolderSpot?) -> some View {
        BackLine(title: here?.title ?? "Mac 上的文件夹", id: "folderUp") {
            if let up { go { await walk.enter(up) } } else if here != nil { go { await walk.places() } } else { back() }
        }
        .accessibilityLabel(up.map { "上一级，\($0.title)" } ?? "返回")
    }

    /// The whole way. A tap goes back several at once.
    private func way(_ path: String) -> some View {
        let crumbs = FolderWalk.crumbs(path)
        return ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 2) {
                    Button { go { await walk.places() } } label: { Image(systemName: "desktopcomputer").frame(minWidth: Size.touch, minHeight: Size.touch) }
                        .accessibilityLabel("全部位置").accessibilityIdentifier("folderPlaces")
                    ForEach(crumbs) { crumb in
                        Image(systemName: "chevron.right").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet).accessibilityHidden(true)
                        Button { go { await walk.go(to: crumb.path) } } label: {
                            Text(crumb.title).lineLimit(1).padding(.horizontal, Space.xs).frame(minWidth: Size.touch, minHeight: Size.touch)
                        }
                        .disabled(crumb == crumbs.last).foregroundStyle(crumb == crumbs.last ? Tone.ink : Tone.dim).id(crumb.path)
                    }
                }
                .role(.live).foregroundStyle(Tone.dim).buttonStyle(.fade)
            }
            .onChange(of: path, initial: true) { proxy.scrollTo(path, anchor: .trailing) }
        }
    }

    private var search: some View {
        HStack(spacing: Space.s) {
            Image(systemName: "magnifyingglass").font(.system(.subheadline, weight: .medium)).foregroundStyle(Tone.dim)
            TextField("在这里找", text: $walk.filter, prompt: Text("在这里找").foregroundStyle(Tone.quiet))
                .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.done).focused($field, equals: .filter)
                .accessibilityIdentifier("folderFilter")
        }
        .padding(.horizontal, Space.l).frame(minHeight: Size.button).background(Tone.raised, in: Capsule()).padding(.bottom, Space.xs)
    }

    private func row(_ spot: FolderSpot) -> some View {
        Button { go { await walk.enter(spot) } } label: {
            HStack(spacing: Space.m) {
                Image(systemName: spot.symbol).font(.system(.subheadline)).foregroundStyle(Tone.dim).frame(minWidth: 22)
                Text(spot.title).role(.nameRead).foregroundStyle(Tone.ink).lineLimit(type.isAccessibilitySize ? 2 : 1).truncationMode(.middle)
                Spacer(minLength: 0)
                // Mostly these are the ones that are looked for.
                if spot.repo == true { Text("Git").role(.note).foregroundStyle(Tone.quiet) }
                Image(systemName: "chevron.right").font(.system(.caption2, weight: .bold)).foregroundStyle(Tone.quiet)
            }
            .padding(.horizontal, Space.xs).frame(minHeight: Size.touch).contentShape(Rectangle())
        }
        .buttonStyle(.fade).hairline(leading: 38)
        .accessibilityLabel(spot.title).accessibilityHint("打开").accessibilityIdentifier("spot-\(spot.name)")
    }

    private func foot(_ here: FolderSpot) -> some View {
        HStack(spacing: Space.s) {
            Button { names.toggle(); field = names ? .name : nil } label: {
                Image(systemName: "folder.badge.plus").font(.system(size: 18, weight: .medium)).foregroundStyle(Tone.ink)
                    .frame(width: Size.touch, height: Size.touch).background(Tone.raised, in: Circle())
            }
            .buttonStyle(.fade).accessibilityLabel("新建文件夹").accessibilityIdentifier("folderNew")
            Button { choose(here) } label: { Text("就在「\(here.title)」").lineLimit(1).truncationMode(.middle).frame(maxWidth: .infinity) }
                .buttonStyle(.pill(.ink)).disabled(walk.isLoading || walk.trouble != nil).accessibilityIdentifier("folderChoose")
        }
        .padding(.top, Space.s)
    }

    private var newName: some View {
        VStack(alignment: .leading, spacing: Space.xs) {
            HStack(spacing: Space.s) {
                TextField("新文件夹的名字", text: $name, prompt: Text("新文件夹的名字").foregroundStyle(Tone.quiet))
                    .role(.said).autocorrectionDisabled().textInputAutocapitalization(.never).submitLabel(.done).focused($field, equals: .name)
                    .onSubmit(make).accessibilityIdentifier("folderName")
                    .padding(.horizontal, Space.l).frame(minHeight: Size.button).background(Tone.raised, in: Capsule())
                Button("新建", action: make).buttonStyle(.pill(.raised)).fixedSize()
                    .disabled(name.allSatisfy(\.isWhitespace)).accessibilityIdentifier("folderMake")
            }
            if let note = walk.note { Text(note).role(.note).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).padding(.horizontal, Space.xs) }
        }
        .padding(.vertical, Space.xs)
    }

    private func make() {
        guard !name.allSatisfy(\.isWhitespace) else { return }
        Task { if await walk.make(name) { Haptic.success.play() } }
    }

    private func say(_ trouble: FolderWalk.Trouble) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            words(Self.words(trouble))
            HStack(spacing: Space.s) {
                Button("再试一次") { go { await walk.retry() } }.buttonStyle(.pill(.raised)).accessibilityIdentifier("folderRetry")
                // Nothing stands here yet, so there are no crumbs to leave it by.
                if walk.page == nil { Button("看全部位置") { go { await walk.places() } }.buttonStyle(.pill(.raised)).accessibilityIdentifier("folderElsewhere") }
            }
        }
        .padding(.bottom, Space.s)
    }

    static func words(_ trouble: FolderWalk.Trouble) -> String {
        switch trouble {
        case .offline: "没有收到 Mac 的回应"
        case .denied: "Mac 没有允许 Herdr Link 看这个文件夹。在 Mac 的「系统设置 → 隐私与安全性 → 文件与文件夹」里打开。"
        case .waiting: "Mac 还没有打开它。Mac 的屏幕上可能在等人点「允许」。"
        case .gone: "这个文件夹已经不在了"
        case .failed: "Mac 没有读到这个文件夹"
        }
    }

    private func words(_ text: String) -> some View {
        Text(text).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, Space.xs).padding(.vertical, Space.m)
    }
}

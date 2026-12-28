import SwiftUI
import SafariServices

/// The way to the Mac without another app: three steps, one at a time, and afterwards a single sentence.
/// The owner keeps the address of the browser in memory only, and takes the identity that is
/// offered to the Mac from its own node, never from a text field.
struct NodeSignIn: View {
    let store: AppStore
    @State private var candidate: NodeOwner.Confirmation?
    @State private var signingOut = false

    private var node: NodeOwner { store.node }
    private var isOn: Bool { store.phone.connectionWay == .builtIn }

    var body: some View {
        @Bindable var owner = node
        VStack(alignment: .leading, spacing: Space.m) {
            if !node.available {
                // Only after an update to a build without it.
                if isOn {
                    Text("这个版本没有内置连接。").role(.live).foregroundStyle(Tone.dim)
                    Button("改用 Tailscale App") { store.phone.connectionWay = .external }.buttonStyle(.pill(.raised))
                }
            } else if !isOn {
                title("内置连接")
                words("让 Herdr Link 自己连 Mac。不用再开 Tailscale App，也不会和别的 VPN 抢位置。")
                Button("开始设置") { store.phone.connectionWay = .builtIn }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeStart")
            } else if node.state == .ready {
                title("内置连接")
                if store.usingWay == .builtIn {
                    words("正在用它。手机上的 Tailscale App 可以关掉了。").accessibilityIdentifier("activeWay")
                } else {
                    words(store.fallingBack ? "这次没有连上，先走 Tailscale App。" : "已经设好，正在连。").accessibilityIdentifier("activeWay")
                    Button("现在试内置连接") { store.tryNode() }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeRetry")
                }
                ways
            } else {
                title("设置内置连接")
                VStack(alignment: .leading, spacing: Space.l) {
                    step(1, "登录 Tailscale", progress > 1 ? .done : .now) { signIn }
                    step(2, "让 Mac 认识它", progress > 2 ? .done : progress == 2 ? .now : .later) { permission }
                    step(3, "以后自己连上", .later) { EmptyView() }
                }
                if let issue = node.issue { Text(issue).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("nodeIssue") }
                ways
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .motion(.strip, value: node.state).motion(.strip, value: isOn)
        .sheet(item: $owner.browser, onDismiss: { node.dismissBrowser() }) { item in
            LoginBrowser(url: item.url).ignoresSafeArea()
        }
        .confirmationDialog("让这部手机直接连 Mac？", isPresented: Binding(get: { candidate != nil }, set: { if !$0 { candidate = nil } }),
                            titleVisibility: .visible, presenting: candidate) { id in
            Button("允许") { store.confirmNode(id) }
            Button("取消", role: .cancel) {}
        } message: { _ in
            Text("Mac 会多认一个身份，就是这个 App 自己。以前设过的内置连接会被换掉，Tailscale App 那条路照旧能用。")
        }
        .confirmationDialog("退出后，这部手机上的内置身份会删掉。要让 Mac 也不再认它，在 Mac 的手机页里移除。", isPresented: $signingOut, titleVisibility: .visible) {
            Button("退出登录", role: .destructive) { node.stop(signOut: true) }
            Button("取消", role: .cancel) {}
        }
    }

    // MARK: Steps

    private enum Mark { case done, now, later }

    /// 1: sign in. 2: the Mac has to allow it. 3: done.
    private var progress: Int {
        switch node.state {
        case .permission: return 2
        case .ready: return 3
        default: return 1
        }
    }

    private func step<Content: View>(_ number: Int, _ name: String, _ mark: Mark, @ViewBuilder content: () -> Content) -> some View {
        HStack(alignment: .top, spacing: Space.m) {
            Group {
                if mark == .done { Image(systemName: "checkmark").font(.system(size: 12, weight: .bold)).foregroundStyle(Tone.add) }
                else { Text("\(number)").role(.liveStrong).monospacedDigit().foregroundStyle(mark == .now ? Tone.ground : Tone.dim) }
            }
            .frame(width: 26, height: 26)
            .background(mark == .now ? Tone.ink : Tone.raised, in: Circle())
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Space.s) {
                Text(name).role(.nameRead).foregroundStyle(mark == .now ? Tone.ink : Tone.dim).frame(minHeight: 26)
                    .accessibilityLabel(mark == .done ? "\(name)，已完成" : name)
                if mark == .now { content() }
            }
        }
    }

    @ViewBuilder private var signIn: some View {
        switch node.state {
        case .signedOut, .expired:
            words(node.state == .expired ? "登录过期了，再登录一次。" : "只要一次。用和 Mac 一样的账号。")
            Button("登录") { node.signIn() }.buttonStyle(.pill(.ink)).accessibilityIdentifier("nodeLogin")
        case .browser:
            words("在打开的页面里登录，完成后这里会自己往下走。")
            if node.browser == nil { Button("取消") { node.dismissBrowser() }.buttonStyle(.pill(.raised)) }
        case .administrator:
            words("这个 Tailscale 网络要管理员批准新设备。批准后这里会自己往下走。")
        case .failed(let reason):
            Text(reason).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true)
            Button("再试一次") { node.retry() }.buttonStyle(.pill(.ink)).accessibilityIdentifier("nodeAgain")
        default:
            words("正在准备…")
        }
    }

    @ViewBuilder private var permission: some View {
        if node.canAsk {
            if node.pending == nil {
                words("现在这条连接还通着，点一下就行。")
                Button("请 Mac 允许") { candidate = node.candidate }.buttonStyle(.pill(.ink)).accessibilityIdentifier("allowNode")
            } else { words("已经问了 Mac，在等它回答…") }
        } else if store.usingWay == .external {
            words("Mac 上的 Herdr Link 太旧，还不会这个。先在 Mac 上更新。")
        } else {
            words("先打开 Tailscale App 连上 Mac，Mac 才知道是你。只要这一次。")
            Button("Mac 已经允许过") { store.tryNode() }.buttonStyle(.pill(.raised)).disabled(node.pending != nil).accessibilityIdentifier("nodeRetry")
        }
    }

    // MARK: Pieces

    private func title(_ text: String) -> some View {
        Text(text).role(.section).foregroundStyle(Tone.ink).accessibilityAddTraits(.isHeader)
    }

    private func words(_ text: String) -> some View {
        Text(text).role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
    }

    private var ways: some View {
        HStack(spacing: Space.s) {
            Button("用回 Tailscale App") { store.phone.connectionWay = .external }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeStop")
            if node.identity != nil { Button("退出登录") { signingOut = true }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeSignOut") }
        }
    }
}

private struct LoginBrowser: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> SFSafariViewController { SFSafariViewController(url: url) }
    func updateUIViewController(_ controller: SFSafariViewController, context: Context) {}
}

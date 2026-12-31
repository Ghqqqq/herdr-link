import SwiftUI
import SafariServices

/// The way to the Mac without another app: three steps, one at a time, and afterwards a single sentence.
/// The owner keeps the address of the browser in memory only, and takes the identity that is
/// offered to the Mac from its own node, never from a text field.
struct NodeSignIn: View {
    let store: AppStore
    var macs: Macs?
    var adding = false
    @State private var candidate: NodeOwner.Confirmation?
    @State private var signingOut = false
    @State private var switching = false

    private var node: NodeOwner { store.node }
    private var isOn: Bool { store.phone.connectionWay == .builtIn }
    private var name: String { macs?.title(store) ?? store.title }
    private var affected: String { macs?.affected ?? name }

    var body: some View {
        @Bindable var owner = node
        VStack(alignment: .leading, spacing: Space.m) {
            if node.available || isOn {
                if let way = store.usingWay {
                    words("\(name) · \(way.label)").accessibilityIdentifier("activeWay")
                }
                if isOn, node.available {
                    if node.state == .permission {
                        title("让\(name)允许内置连接")
                        permission
                    } else if node.state == .ready, store.usingWay == .external {
                        Button("现在试内置连接") { store.tryNode() }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeRetry")
                    }
                    if let issue = node.issue { Text(issue).role(.live).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("nodeIssue") }
                    words(externalAdvice)
                }
                if !adding { phoneSettings }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .motion(.strip, value: node.state).motion(.strip, value: isOn)
        .onAppear {
            // Another Mac may have signed in while this one slept.
            if node.state == .signedOut || node.state == .expired { node.wake() }
        }
        .sheet(item: $owner.browser, onDismiss: { node.dismissBrowser() }) { item in
            LoginBrowser(url: item.url).ignoresSafeArea()
        }
        .confirmationDialog("让这部手机直接连\(name)？", isPresented: Binding(get: { candidate != nil }, set: { if !$0 { candidate = nil } }),
                            titleVisibility: .visible, presenting: candidate) { id in
            Button("允许") { store.confirmNode(id) }
            Button("取消", role: .cancel) {}
        } message: { _ in
            Text("Mac 会多认一个身份，就是这个 App 自己。以前设过的内置连接会被换掉，Tailscale App 那条路照旧能用。")
        }
        .confirmationDialog("退出会删除这台手机的内置身份，影响\(affected)。要移除 Mac 上的内置连接，在各台 Mac 的「手机」页按 B。", isPresented: $signingOut, titleVisibility: .visible) {
            Button("退出登录", role: .destructive) { node.stop(signOut: true) }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog("切换会影响\(affected)，正在传的文件可能中断。", isPresented: $switching, titleVisibility: .visible) {
            Button(isOn ? "用回 Tailscale App" : "开始设置内置连接") { store.phone.connectionWay = isOn ? .external : .builtIn }
            Button("取消", role: .cancel) {}
        }
    }

    private var externalAdvice: String {
        let names = macs?.needsExternal ?? (store.usingWay == .builtIn ? [] : [name])
        if names.isEmpty { return "已用上内置连接，可以关掉手机上的 Tailscale App。" }
        return "\(names.joined(separator: "、"))的内置连接还没连上，请先开着 Tailscale App。"
    }

    private func switchWay() {
        if macs?.several == true { switching = true }
        else { store.phone.connectionWay = isOn ? .external : .builtIn }
    }

    private var phoneSettings: some View {
        VStack(alignment: .leading, spacing: Space.m) {
            title("这台手机的连接设置")
            if macs?.several == true { words("登录、退出和切换连接方式都会影响\(affected)。") }
            if !node.available {
                words("这个版本没有内置连接。")
                Button("改用 Tailscale App", action: switchWay).buttonStyle(.pill(.raised))
            } else if !isOn {
                words("内置连接不占用 VPN。先用 Tailscale App 连上，再请每台 Mac 分别允许。")
                Button("开始设置", action: switchWay).buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeStart")
            } else {
                if progress < 3 {
                    step(1, "登录 Tailscale", progress > 1 ? .done : .now) { signIn }
                }
                if progress == 1 {
                    step(2, "让每台 Mac 允许内置连接", .later) { EmptyView() }
                    step(3, "以后自己连上", .later) { EmptyView() }
                }
                ways
            }
        }
        .padding(.top, Space.s).accessibilityElement(children: .contain).accessibilityIdentifier("phoneConnectionSettings")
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
        if store.offersApproval {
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
            Button("用回 Tailscale App", action: switchWay).buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeStop")
            if node.identity != nil { Button("退出登录") { signingOut = true }.buttonStyle(.pill(.raised)).accessibilityIdentifier("nodeSignOut") }
        }
    }
}

private struct LoginBrowser: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> SFSafariViewController { SFSafariViewController(url: url) }
    func updateUIViewController(_ controller: SFSafariViewController, context: Context) {}
}

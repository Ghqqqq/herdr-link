import SwiftUI

/// How the phone reaches the Mac, what to do when it does not, and the way out.
struct ConnectionPanel: View {
    let mac: AppStore
    let done: () -> Void
    @Environment(AppModel.self) private var app
    @State private var leaving: Bool
    @State private var copied = false

    /// `leaving`: begins with the question whether to forget this Mac.
    init(mac: AppStore, leaving: Bool = false, done: @escaping () -> Void) {
        self.mac = mac
        _leaving = State(initialValue: leaving)
        self.done = done
    }

    var body: some View {
        // As high as its content. Scrolls only when it does not fit.
        LinkGuide(mac: mac) { story in
            ViewThatFits(in: .vertical) {
                content(story)
                ScrollView { content(story) }.scrollBounceBehavior(.basedOnSize)
            }
            .motion(.expand, value: leaving)
            .motion(.strip, value: story)
        }
    }

    private func content(_ story: LinkStory) -> some View {
        VStack(alignment: .leading, spacing: Space.xl) {
            if leaving {
                farewell
            } else {
                LinkStoryView(story: story)
                if let issue = mac.storageIssue { Text(issue).role(.live).foregroundStyle(Tone.bad) }
                if story.isTrouble, !mac.isDemo {
                    RetryLink(mac: mac)
                }
                facts
                if !mac.isDemo { NodeSignIn(store: mac, macs: app.store) }
                if mac.isDemo { demo } else { real }
                VStack(spacing: Space.xs) {
                    if !mac.isDemo, let build = mac.macBuild {
                        let phone = Int(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "") ?? 0
                        Text("Mac · \(Words.macBuild(build, newest: app.store.newestBuild(phone: phone)))")
                            .fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("macBuild")
                    }
                    Text("本机 · Herdr Link \(Self.version)")
                }
                .role(.note).foregroundStyle(Tone.quiet).frame(maxWidth: .infinity)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// With the build: two builds of one version look alike, and iOS takes them for the same.
    static var version: String {
        let given = ["CFBundleShortVersionString", "CFBundleVersion"].map { Bundle.main.object(forInfoDictionaryKey: $0) as? String ?? "" }
        return "\(given[0])（\(given[1])）"
    }

    private var facts: some View {
        VStack(spacing: 0) {
            if case .online(let route) = mac.link {
                if route.rtt > 0 { FactRow(label: "来回一次", value: LinkStory.seconds(route.rtt)) }
            } else if let date = mac.inboxAt {
                FactRow(label: "内容停在", value: Words.stamp(date.linkMilliseconds))
            }
            if let address = mac.pairedAddress {
                Button {
                    UIPasteboard.general.string = address
                    Haptic.tick.play()
                    copied = true
                    Task { try? await Task.sleep(for: .seconds(1.6)); copied = false }
                } label: { FactRow(label: "Mac 的地址", value: copied ? "已复制" : address) }
                    .buttonStyle(.fade).accessibilityHint("复制地址")
            }
            if case .online(let route) = mac.link, route.kind == .relay, !mac.isDemo {
                Text("想测延迟，在 Mac 的 Herdr Link 里选「在 Herdr 里打开」，进入「手机」按 T。").role(.note).foregroundStyle(Tone.quiet)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.top, Space.s)
            }
        }
    }

    private var demo: some View {
        VStack(spacing: Space.s) {
            Button("模拟断线") { app.store.simulateDemoDisconnect(); done() }.buttonStyle(.pill(.raised)).accessibilityIdentifier("dropDemo")
            Button("结束演示") { done(); app.endDemo() }.buttonStyle(.pill(.raised)).accessibilityIdentifier("endDemo")
        }
    }

    private var real: some View {
        HStack(spacing: Space.s) {
            Button("看演示") { done(); app.startDemo(latency: 300) }.buttonStyle(.pill(.raised))
            Button("忘记这台 Mac") { leaving = true }.buttonStyle(.pill(.raised)).accessibilityIdentifier("forget")
        }
    }

    private var farewell: some View {
        let drafts = mac.drafts.count + mac.leftovers.count + (mac.taskDraft.isEmpty ? 0 : 1) + mac.otherTasks.count
        return VStack(alignment: .leading, spacing: Space.l) {
            VStack(alignment: .leading, spacing: Space.xs) {
                Text(app.store.several ? "忘记 \(app.store.title(mac))？" : "忘记这台 Mac？").role(.section).foregroundStyle(Tone.ink).accessibilityAddTraits(.isHeader)
                Text("手机上保存的对话\(drafts > 0 ? "、\(drafts) 份草稿" : "")和还没送出的消息会删掉，找不回来。Mac 上的会话照常继续\(app.store.several ? "，别的 Mac 不受影响" : "")。")
                    .role(.live).foregroundStyle(Tone.ink).fixedSize(horizontal: false, vertical: true)
                Text("以后再连，要重新填写 \(mac.pairedAddress ?? "地址")。要收回授权，在 Mac 的 Herdr Link 里选「在 Herdr 里打开」，进入「手机」按 V。")
                    .role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: Space.s) {
                Button("返回") { leaving = false }.buttonStyle(.pill(.raised)).accessibilityIdentifier("forgetBack")
                Button(role: .destructive) { done(); app.forget(mac) } label: { Text("忘记并删除").foregroundStyle(Tone.bad) }
                    .buttonStyle(.pill(.raised)).accessibilityIdentifier("forgetConfirm")
            }
        }
    }
}

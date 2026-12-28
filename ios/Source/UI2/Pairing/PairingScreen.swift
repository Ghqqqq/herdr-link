import SwiftUI

/// The first start. One field and a demo for a first look, then the way to the
/// first answer of the Mac, with advice when it does not come.
struct PairingScreen: View {
    @Environment(AppModel.self) private var app
    @Environment(\.colorScheme) private var scheme
    @Environment(\.colorSchemeContrast) private var contrast
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var sky = Sky()
    @State private var address = ""
    @State private var problem: String?
    @State private var phone = PhoneNetwork.now
    /// The system greys its button out when there is nothing to paste. Then it is not shown.
    @State private var canPaste = UIPasteboard.general.hasStrings
    @FocusState private var focused: Bool

    private var input: PairingInput {
        if case .ready(let own) = phone { return PairingInput(address, phone: own) }
        return PairingInput(address)
    }

    var body: some View {
        GeometryReader { proxy in
            let insets = proxy.safeAreaInsets
            let split = proxy.size.width >= 720 && proxy.size.height >= 380
            let width = proxy.size.width + insets.leading + insets.trailing
            // The keyboard takes from the sky first. The picture keeps its size and
            // slides up, so that the animals never leave their hill.
            let full = split ? max(180, proxy.size.height * 0.4) : max(130, proxy.size.height * 0.4)
            let height = focused && !split ? max(130, proxy.size.height * 0.26) : full
            let skyHeight = ((full + insets.top) / 3).rounded(.up) * 3
            ScrollView {
                VStack(spacing: 0) {
                    picture(width: width, height: skyHeight, insets: insets, split: split).frame(height: height, alignment: .bottom)
                    stage.frame(maxWidth: 420).padding(.horizontal, Margin.text).padding(.top, Space.xl).padding(.bottom, Space.xxl)
                        // An unfolded Duo keeps its hinge free.
                        .frame(maxWidth: split ? proxy.size.width / 2 : .infinity)
                        .frame(maxWidth: .infinity, alignment: split ? .leading : .center)
                }
            }
            .scrollBounceBehavior(.basedOnSize)
            .scrollDismissesKeyboard(.interactively)
        }
        .background { Tone.ground.ignoresSafeArea() }
        .foregroundStyle(Tone.ink)
        .motion(.strip, value: app.isFirstContact)
    }

    @ViewBuilder private var stage: some View {
        if app.isFirstContact {
            contact.transition(.opacity)
        } else {
            form.transition(.opacity)
        }
    }

    /// The address is known, the Mac has not answered yet.
    private var contact: some View {
        LinkGuide(isFirst: true) { story in
            VStack(alignment: .leading, spacing: Space.l) {
                LinkStoryView(story: story, isLarge: true)
                VStack(spacing: Space.s) {
                    if story.isTrouble {
                        Button("现在再试一次") { app.reconnect() }.buttonStyle(.pill(.ink)).accessibilityIdentifier("retryLink")
                    }
                    Button("改地址") {
                        address = app.store.pairedAddress ?? address
                        app.forget()
                    }
                    .buttonStyle(.pill(.raised)).accessibilityIdentifier("changeAddress")
                }
                // Somebody new begins with the app that Tailscale itself offers.
                if !app.store.isDemo, app.store.phone.connectionWay == .builtIn { NodeSignIn(store: app.store) }
                Text("地址 \(app.store.pairedAddress ?? "")").role(.note).monospacedDigit().foregroundStyle(Tone.quiet)
                    .frame(maxWidth: .infinity)
            }
            .motion(.strip, value: story)
        }
        .onAppear { app.greets = true }
    }

    private func picture(width: CGFloat, height: CGFloat, insets: EdgeInsets, split: Bool) -> some View {
        // Nobody stands on the hinge.
        let herd = HerdLayout(Self.friends, width: split ? width / 2 : width, leading: 24 + insets.leading, trailing: 24 + (split ? 0 : insets.trailing))
        let aim = Sky.Aim(size: CGSize(width: width, height: height), plain: height * 0.3, sunX: herd.sunX,
                          moon: CGPoint(x: herd.sunX, y: height - 60), light: .sunset, sun: 0.86, fog: false, dark: scheme != .light,
                          ground: Tone.Role.ground.value(dark: scheme != .light, more: contrast == .increased))
        return SkyView(sky: sky, height: height, herd: herd)
            .frame(width: width)
            .padding(.leading, -insets.leading).padding(.trailing, -insets.trailing)
            .padding(.top, -insets.top)
            .onChange(of: aim, initial: true) { _, aim in sky.aim(aim, reduced: reduced) }
    }

    private static let friends: [SceneModel.Animal] = [
        .init(id: "sheep", kind: .codex, pose: .rest, alert: false, star: false, followers: [], beat: 0, rank: 1),
        .init(id: "dog", kind: .claude, pose: .a, alert: false, star: false, followers: [], beat: 0, rank: 1),
        .init(id: "owl", kind: .agy, pose: .rest, alert: false, star: false, followers: [], beat: 0, rank: 1),
        .init(id: "tent", kind: .shell, pose: .look, alert: false, star: false, followers: [], beat: 0, rank: 1)
    ]

    private var form: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            VStack(alignment: .leading, spacing: Space.xs) {
                Text("连接你的 Mac").role(.hero).accessibilityAddTraits(.isHeader)
                Text("在 Mac 的菜单栏打开 Herdr Link，允许这台手机，再把面板上 100 开头的地址填到这里。").role(.live).foregroundStyle(Tone.dim)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(alignment: .leading, spacing: Space.s) {
                HStack(spacing: 0) {
                    TextField("Mac 的地址", text: $address, prompt: Text("100.x.x.x").foregroundStyle(Tone.quiet))
                        .font(.body.monospaced()).keyboardType(.decimalPad).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .focused($focused).submitLabel(.go).onSubmit(connect)
                        .padding(.leading, Space.l).frame(minHeight: Size.bar)
                        .accessibilityIdentifier("address")
                        .onChange(of: address) { _, value in
                            // Nothing is taken away while somebody types, apart from line breaks.
                            let clean = String(PairingInput.plain(value).filter { !$0.isNewline }.prefix(80))
                            if clean != value { address = clean }
                            problem = nil
                        }
                    if address.isEmpty, canPaste {
                        // The Mac copies its address, and both share one clipboard.
                        PasteButton(payloadType: String.self) { texts in
                            guard let text = texts.first else { return }
                            Task { @MainActor in paste(text) }
                        }
                        .labelStyle(.titleOnly).buttonBorderShape(.capsule)
                        // The system writes white on it, in both appearances.
                        .tint(Color(uiColor: UIColor(rgb: Tone.Role.dim.light)))
                        .padding(.trailing, 7).accessibilityIdentifier("pasteAddress")
                    } else if !address.isEmpty {
                        Button { address = ""; focused = true } label: {
                            Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim)
                                .frame(width: Size.touch, height: Size.touch)
                        }
                        .buttonStyle(.fade).accessibilityLabel("清空")
                    }
                }
                .background(Tone.surface, in: Capsule())
                .overlay { Capsule().strokeBorder(focused ? Tone.tint : Tone.line, lineWidth: 1).allowsHitTesting(false) }
                if let problem = problem ?? app.store.storageIssue { Text(problem).role(.note).foregroundStyle(Tone.bad) }
                else if let remark = input.remark(for: address) {
                    Text(remark).role(.note).foregroundStyle(input.address == nil ? Tone.bad : Tone.dim)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier(input.address == nil ? "invalidAddress" : "addressNote")
                }
            }
            if phone == .noTailscale || phone == .offline {
                Label(phone == .offline ? "手机现在没有联网。" : "手机上的 Tailscale 还没有连接，先打开它。", systemImage: "exclamationmark.triangle")
                    .role(.live).foregroundStyle(Tone.dim).fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("phoneNetwork")
            }
            VStack(spacing: Space.s) {
                Button("连接", action: connect).buttonStyle(.pill(.ink)).disabled(input.address == nil).accessibilityIdentifier("connect")
                Button("先看演示") { app.startDemo(latency: 300) }.buttonStyle(.pill(.raised)).accessibilityIdentifier("demo")
            }
            Text("两台设备要登录同一个 Tailscale 账号。允许后，这台手机可以操作 Mac 上的终端，只连接你自己的 Mac。").role(.note).foregroundStyle(Tone.quiet)
                .fixedSize(horizontal: false, vertical: true)
        }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                // Asks only whether there is text, never for the text.
                if canPaste != UIPasteboard.general.hasStrings { canPaste.toggle() }
                let now = PhoneNetwork.now
                if now != phone { phone = now }
            }
        }
    }

    /// Only the address is taken over from what was copied.
    private func paste(_ text: String) {
        address = PairingInput(text).address ?? text.trimmingCharacters(in: .whitespacesAndNewlines)
        Haptic.tick.play()
    }

    private func connect() {
        guard let mac = input.address else { return }
        focused = false
        do { try app.store.pair(mac) } catch { problem = error.localizedDescription }
    }
}

import SwiftUI

extension PairingInput {
    /// With the address of this phone, which many people copy by mistake.
    @MainActor static func now(_ text: String) -> PairingInput {
        if case .ready(let own) = PhoneNetwork.now { return PairingInput(text, phone: own) }
        return PairingInput(text)
    }
}

/// The address of a Mac: typed, or pasted with one tap, and what is wrong with it.
struct MacAddressField: View {
    @Binding var address: String
    var problem: String?
    var focused: FocusState<Bool>.Binding
    let connect: () -> Void
    @Environment(AppModel.self) private var app
    @State private var phone = PhoneNetwork.now
    /// The system greys its button out when there is nothing to paste. Then it is not shown.
    @State private var canPaste = UIPasteboard.general.hasStrings

    private var input: PairingInput {
        if case .ready(let own) = phone { return PairingInput(address, phone: own) }
        return PairingInput(address)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            VStack(alignment: .leading, spacing: Space.s) {
                HStack(spacing: 0) {
                    TextField("Mac 的地址", text: $address, prompt: Text("100.x.x.x").foregroundStyle(Tone.quiet))
                        .font(.body.monospaced()).keyboardType(.decimalPad).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .focused(focused).submitLabel(.go).onSubmit(connect)
                        .padding(.leading, Space.l).frame(minHeight: Size.bar)
                        .accessibilityIdentifier("address")
                        .onChange(of: address) { _, value in
                            // Nothing is taken away while somebody types, apart from line breaks.
                            let clean = String(PairingInput.plain(value).filter { !$0.isNewline }.prefix(80))
                            if clean != value { address = clean }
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
                        Button { address = ""; focused.wrappedValue = true } label: {
                            Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(Tone.dim)
                                .frame(width: Size.touch, height: Size.touch)
                        }
                        .buttonStyle(.fade).accessibilityLabel("清空")
                    }
                }
                .background(Tone.surface, in: Capsule())
                .overlay { Capsule().strokeBorder(focused.wrappedValue ? Tone.tint : Tone.line, lineWidth: 1).allowsHitTesting(false) }
                if let problem { Text(problem).role(.note).foregroundStyle(Tone.bad).fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("addressProblem") }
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
        }
        .task(id: app.isBehind) {
            while !Task.isCancelled, !app.isBehind {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled, !app.isBehind else { return }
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
}

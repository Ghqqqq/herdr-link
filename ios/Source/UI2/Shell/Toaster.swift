import SwiftUI

/// Short messages for things that have no better place. Prefer to show a
/// result where the user tapped.
@MainActor @Observable final class Toaster {
    struct Toast: Equatable, Identifiable {
        let id = UUID()
        var text: String
        var symbol: String?
        var column: Column
    }

    private(set) var toast: Toast?
    @ObservationIgnored private var work: Task<Void, Never>?

    func show(_ text: String, symbol: String? = nil, in column: Column) {
        toast = Toast(text: text, symbol: symbol, column: column)
        UIAccessibility.post(notification: .announcement, argument: text)
        work?.cancel()
        work = Task { [weak self] in
            try? await Task.sleep(for: .seconds(max(2.4, Double(text.count) * 0.16)))
            if !Task.isCancelled { self?.toast = nil }
        }
    }

    func clear() {
        work?.cancel()
        toast = nil
    }
}

struct ToastView: View {
    let toaster: Toaster
    let column: Column
    var body: some View {
        ZStack {
            if let toast = toaster.toast, toast.column == column {
                HStack(spacing: Space.s) {
                    if let symbol = toast.symbol { Image(systemName: symbol) }
                    Text(toast.text)
                }
                .role(.liveStrong).foregroundStyle(Tone.ink)
                .padding(.horizontal, Space.l).padding(.vertical, Space.m)
                .floating(in: Capsule())
                .padding(.horizontal, Margin.bar).padding(.top, 56)
                .transition(.opacity.combined(with: .move(edge: .top)))
                .id(toast.id)
                .accessibilityIdentifier("toast")
            }
        }
        .motion(.strip, value: toaster.toast)
        .allowsHitTesting(false)
    }
}

import SwiftUI
import UIKit

/// The app switcher keeps a picture of the last screen. This window lies above
/// everything of the app, also above alerts and share sheets, as soon as the app
/// is no longer the one in front. Only the keyboard belongs to the system: it
/// stays visible, with the candidates of an unfinished word.
@MainActor final class PrivacyCover {
    static let shared = PrivacyCover()

    private(set) var windows: [UIWindow] = []
    private var tokens: [NSObjectProtocol] = []

    /// The picture is taken after the app has gone to the background, so it can
    /// be uncovered as soon as the system brings the app back.
    func watch() {
        guard tokens.isEmpty else { return }
        for (name, covers) in [(UIApplication.willResignActiveNotification, true), (UIApplication.didEnterBackgroundNotification, true),
                               (UIApplication.willEnterForegroundNotification, false), (UIApplication.didBecomeActiveNotification, false)] {
            // Without a queue the block runs at once, before the notification returns.
            tokens.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: nil) { [weak self] _ in
                MainActor.assumeIsolated { if covers { self?.show() } else { self?.hide() } }
            })
        }
    }

    func show() {
        for case let scene as UIWindowScene in UIApplication.shared.connectedScenes {
            let window = windows.first { $0.windowScene === scene } ?? make(in: scene)
            // Same look as below. The terminal makes the main window dark.
            window.overrideUserInterfaceStyle = scene.windows.first { $0 !== window && !$0.isHidden }?.traitCollection.userInterfaceStyle ?? .unspecified
            window.isHidden = false
            window.layoutIfNeeded()
        }
    }

    func hide() {
        for window in windows { window.isHidden = true }
        windows.removeAll { $0.windowScene == nil }
    }

    private func make(in scene: UIWindowScene) -> UIWindow {
        let window = UIWindow(windowScene: scene)
        // Never the key window: the keyboard stays where it is.
        window.windowLevel = UIWindow.Level(rawValue: .greatestFiniteMagnitude)
        window.isUserInteractionEnabled = false
        window.backgroundColor = Tone.Role.ground.uiColor
        window.rootViewController = UIHostingController(rootView: CoverView())
        windows.append(window)
        return window
    }
}

/// No title, no name, nobody awake.
private struct CoverView: View {
    var body: some View {
        Tone.ground.ignoresSafeArea().overlay { AnimalView(kind: .claude, pose: .rest) }
            .accessibilityElement(children: .ignore).accessibilityIdentifier("privacyCover")
    }
}

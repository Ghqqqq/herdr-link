import SwiftUI

@main
struct HerdrLinkApp: App {
    @UIApplicationDelegateAdaptor(LinkAppDelegate.self) private var delegate

    var body: some Scene {
        WindowGroup { RootView(app: delegate.model) }
    }

    fileprivate static func makeModel() -> AppModel {
        let options = LaunchOptions(ProcessInfo.processInfo.arguments)
        #if DEBUG && targetEnvironment(simulator)
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil {
            return AppModel(store: Rehearsal.unitStore(), options: options)
        }
        // --fixture-port: the real bridge through mac/qa/simhost.zsh.
        if let macs = options.fixtureMacs { return AppModel(store: macs, options: options) }
        #endif
        return AppModel(options: options)
    }
}

@MainActor final class LinkAppDelegate: NSObject, UIApplicationDelegate {
    lazy var model = HerdrLinkApp.makeModel()

    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        model.recoverNoticeWords()
        return true
    }
}

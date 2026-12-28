import SwiftUI

@main
struct HerdrLinkApp: App {
    @State private var app = HerdrLinkApp.makeModel()

    var body: some Scene {
        WindowGroup { RootView(app: app) }
    }

    private static func makeModel() -> AppModel {
        let options = LaunchOptions(ProcessInfo.processInfo.arguments)
        #if DEBUG && targetEnvironment(simulator)
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil {
            return AppModel(store: Rehearsal.unitStore(), options: options)
        }
        // --fixture-port: the real bridge through mac/qa/simhost.zsh.
        if let store = options.fixtureStore { return AppModel(store: store, options: options) }
        #endif
        return AppModel(options: options)
    }
}

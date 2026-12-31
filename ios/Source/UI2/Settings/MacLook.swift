import SwiftUI

extension Macs {
    func newestBuild(phone: Int) -> Int {
        all.reduce(phone) { max($0, $1.macBuild?.number ?? 0) }
    }
}

/// The settings of the home on the Mac, in its own words and order.
struct MacLook: Codable, Equatable {
    struct Choice: Codable, Hashable, Identifiable {
        var id: String
        var label: String
    }

    struct Item: Codable, Equatable, Identifiable {
        var key: String
        var label: String
        var value: String
        var choices: [Choice]
        var id: String { key }
    }

    /// What new sessions of one assistant start with. Missing: it decides itself.
    struct Start: Codable, Equatable {
        var model: String?
        var effort: String?
        var access: LaunchAccess?

        init(model: String? = nil, effort: String? = nil, access: LaunchAccess? = nil) {
            self.model = model
            self.effort = effort
            self.access = access
        }

        /// What this version does not know counts as missing.
        init(from decoder: Decoder) throws {
            let box = try decoder.container(keyedBy: CodingKeys.self)
            func text(_ key: CodingKeys) -> String? { (try? box.decode(String.self, forKey: key)).flatMap { $0.isEmpty ? nil : $0 } }
            self.init(model: text(.model), effort: text(.effort), access: text(.access).flatMap(LaunchAccess.init(rawValue:)))
        }
    }

    var items: [Item]
    var defaults: [String: Start]

    func start(_ kind: AgentKind) -> Start { defaults[kind.rawValue] ?? Start() }

    static func answer(_ data: Data) -> HostMessage? {
        struct Head: Decodable { var type: String, nonce: String? }
        guard let head = try? JSONDecoder().decode(Head.self, from: data), head.type == "look",
              let look = try? JSONDecoder().decode(MacLook.self, from: data) else { return nil }
        return HostMessage(type: head.type, look: look, nonce: head.nonce)
    }
}

/// Changes settings of the Mac from here. The screen shows a tap at once and goes
/// back when the Mac did not take it.
@MainActor @Observable final class MacSettings {
    /// Tapped and not confirmed yet.
    private var wanted: [String: String] = [:]
    private(set) var issue: String?
    /// Saved, but the window on the Mac still looks as before.
    private(set) var needsReload = false
    @ObservationIgnored private let store: AppStore

    init(store: AppStore) { self.store = store }

    var isOffered: Bool { store.abilities.contains("look") && store.accepts && store.look != nil }

    func value(_ item: MacLook.Item) -> String { wanted[item.key] ?? item.value }

    /// The wallpaper of the terminal, as it was last known.
    var paper: String? { store.look?.items.first { $0.key == "wallpaper" }.map(value) }

    func start(_ kind: AgentKind) -> MacLook.Start {
        let saved = store.look?.start(kind) ?? MacLook.Start()
        func text(_ part: String, _ saved: String?) -> String? { (wanted["\(kind.rawValue).\(part)"] ?? saved).flatMap { $0.isEmpty ? nil : $0 } }
        return MacLook.Start(model: text("model", saved.model), effort: text("effort", saved.effort),
                             access: text("access", saved.access?.rawValue).flatMap(LaunchAccess.init(rawValue:)))
    }

    /// The model first: with another one the Mac drops a level that it does not have.
    func set(_ choice: EngineChoice, for kind: AgentKind) {
        let before = start(kind)
        var changes: [(String, String)] = []
        if choice.model != before.model { changes.append(("\(kind.rawValue).model", choice.model ?? "")) }
        if choice.effort != before.effort { changes.append(("\(kind.rawValue).effort", choice.effort ?? "")) }
        set(changes)
    }

    func set(_ access: LaunchAccess, for kind: AgentKind) { set([("\(kind.rawValue).access", access.rawValue)]) }

    func set(_ changes: [(key: String, value: String)]) {
        issue = nil
        for change in changes { wanted[change.key] = change.value }
        Task {
            for (index, change) in changes.enumerated() {
                let answer = await store.setLook(change.key, change.value)
                guard answer?.status == "delivered" else {
                    for left in changes[index...] where wanted[left.key] == left.value { wanted[left.key] = nil }
                    issue = answer == nil || answer?.status == "unknown" ? "没有收到 Mac 的回音，这里是它现在的样子" : answer?.message ?? "Mac 没有改"
                    Haptic.failure.play()
                    return await store.askLook()
                }
                if wanted[change.key] == change.value { wanted[change.key] = nil }
                if ["wallpaper", "strength", "icon"].contains(change.key) { needsReload = answer?.reload == true }
            }
        }
    }

    func forget() {
        wanted = [:]
        issue = nil
        needsReload = false
    }
}

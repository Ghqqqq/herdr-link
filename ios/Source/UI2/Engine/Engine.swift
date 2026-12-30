import Foundation

/// A model that an assistant offers, with its levels of thinking in rising order.
struct EngineModel: Codable, Equatable, Identifiable {
    var model: String
    var label: String
    var note: String?
    var efforts: [String]
    /// Its own default.
    var effort: String?
    var id: String { model }
}

/// Model and effort. What is missing is decided by somebody else.
struct EngineChoice: Codable, Equatable {
    var model: String?
    var label: String?
    var effort: String?

    var isEmpty: Bool { model == nil && effort == nil }

    /// “Opus 5.6 · high”. `follow` stands for a model that nobody has chosen. Pure, tested.
    func words(_ follow: String? = nil) -> String {
        [model == nil ? follow : label ?? model, effort].compactMap { $0 }.joined(separator: " · ")
    }

    /// The Mac would take it. Pure, tested.
    func fits(_ models: [EngineModel]) -> Bool {
        models.contains { (model == nil || $0.model == model) && (effort.map($0.efforts.contains) ?? true) }
    }

    /// Another model. A level that was chosen stays when the model has it. Pure, tested.
    func picking(_ next: EngineModel) -> EngineChoice {
        EngineChoice(model: next.model, label: next.label, effort: effort.flatMap { next.efforts.contains($0) ? $0 : nil } ?? next.effort)
    }

    /// When the assistant decides, only offer levels that fit every model.
    func efforts(_ models: [EngineModel], following saved: String? = nil) -> [String] {
        if let model = model ?? saved { return models.first { $0.model == model }?.efforts ?? [] }
        return models.first?.efforts.filter { level in models.allSatisfy { $0.efforts.contains(level) } } ?? []
    }

    /// With the name that the assistant has for it.
    func named(_ models: [EngineModel]?) -> EngineChoice {
        var named = self
        if let label = models?.first(where: { $0.model == model })?.label { named.label = label }
        return named
    }

    /// What has to be sent to get there from what is in force. Another model takes its level
    /// along, and choosing the present one takes a waiting change back. Pure, tested.
    func change(from now: EngineChoice) -> EngineChoice {
        model == now.model && effort != now.effort ? EngineChoice(effort: effort) : EngineChoice(model: model, effort: effort)
    }

    /// Over what is in force: a waiting change may name only one of the two.
    func over(_ current: EngineChoice) -> EngineChoice {
        EngineChoice(model: model ?? current.model, label: model == nil ? current.label : label,
                     effort: effort ?? (model == nil || model == current.model ? current.effort : nil))
    }
}

/// What a session says about itself. What it does not say is missing.
struct SessionEngine: Codable, Equatable {
    var model: String?
    var label: String?
    var effort: String?
    /// Chosen while it works: in force when the turn has ended.
    var next: EngineChoice?

    var value: EngineChoice { EngineChoice(model: model, label: label, effort: effort) }

    /// The whole of what is to come. Nil also when that is what is there already. Pure, tested.
    var waiting: EngineChoice? {
        guard let then = next?.over(value), then.model != model || then.effort != effort else { return nil }
        return then
    }

    init(model: String? = nil, label: String? = nil, effort: String? = nil, next: EngineChoice? = nil) {
        (self.model, self.label, self.effort, self.next) = (model, label, effort, next)
    }

    /// A strange value here must not cost the whole inbox.
    init(from decoder: Decoder) throws {
        guard let box = try? decoder.container(keyedBy: CodingKeys.self) else { self.init(); return }
        func text(_ key: CodingKeys) -> String? { try? box.decode(String.self, forKey: key) }
        self.init(model: text(.model), label: text(.label), effort: text(.effort), next: try? box.decode(EngineChoice.self, forKey: .next))
    }
}

/// What each assistant offers on this Mac, and what was chosen on this phone for the next start.
@MainActor @Observable final class Engines {
    private(set) var models: [AgentKind: [EngineModel]] = [:]
    private(set) var failed: Set<AgentKind> = []
    private var chosen: [String: EngineChoice]
    @ObservationIgnored private let store: AppStore
    @ObservationIgnored private let defaults: UserDefaults
    nonisolated static let key = "launchEngines"

    /// What was chosen belongs to a Mac: another one may not have that model.
    var key: String { store.scope.isEmpty ? Self.key : Self.key + "." + store.scope }

    init(store: AppStore, defaults: UserDefaults) {
        self.store = store
        self.defaults = defaults
        chosen = defaults.data(forKey: store.scope.isEmpty ? Self.key : Self.key + "." + store.scope).flatMap { try? JSONDecoder().decode([String: EngineChoice].self, from: $0) } ?? [:]
    }

    /// The list is asked for again every time, the last one stands there meanwhile.
    func load(_ kind: AgentKind) async {
        guard kind != .shell, store.abilities.contains("engine"), store.accepts else { return }
        let answer = await store.ask(PhoneMessage(type: "engine.list", kind: kind))
        if let list = answer?.models, !list.isEmpty {
            models[kind] = list
            failed.remove(kind)
        } else { failed.insert(kind) }
    }

    /// Empty: as the Mac has it. Also for one that is not offered any more.
    func choice(for kind: AgentKind) -> EngineChoice { fitting(chosen[kind.rawValue], for: kind) }

    /// The same for one that was chosen for a single text.
    func fitting(_ choice: EngineChoice?, for kind: AgentKind) -> EngineChoice {
        guard store.abilities.contains("engine"), let choice else { return EngineChoice() }
        guard let models = models[kind] else { return choice }
        guard choice.fits(models) else { return EngineChoice() }
        // The Mac's model may have changed since this phone chose only a level. The model stays.
        if choice.model == nil, let effort = choice.effort {
            let fitting = choice.efforts(models, following: store.look?.start(kind).model)
            if !fitting.contains(effort) { return EngineChoice(effort: Self.lower(effort, in: fitting, of: models)) }
        }
        return choice.named(models)
    }

    /// The Mac takes the same one: the next lower level that there is.
    private static func lower(_ effort: String, in fitting: [String], of models: [EngineModel]) -> String? {
        let all = models.map(\.efforts).max { $0.count < $1.count } ?? []
        guard let top = all.firstIndex(of: effort) else { return nil }
        return all[..<top].last(where: fitting.contains)
    }

    func choose(_ choice: EngineChoice, for kind: AgentKind) {
        chosen[kind.rawValue] = choice.isEmpty ? nil : choice
        defaults.set(try? JSONEncoder().encode(chosen), forKey: key)
    }

    /// Another Mac may have other ones.
    func forget() {
        models = [:]
        failed = []
    }
}

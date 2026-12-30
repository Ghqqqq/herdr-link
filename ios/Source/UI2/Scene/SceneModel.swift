import CoreGraphics
import Foundation

/// What the sky shows. A pure function of the inbox that the Mac confirmed and
/// of the link. A tap on “批准” does not change it: the sun waits for the Mac.
struct SceneModel: Equatable {
    /// sunset: something waits for you. blue: work is running. night: all quiet.
    enum Light: String, CaseIterable { case sunset, blue, night }

    /// What decides about the light. The first one is what the sky was made for.
    enum Choice: String, CaseIterable {
        case sessions, mac, time, night, sunset, blue

        var name: String {
            switch self {
            case .sessions: return "跟随会话"
            case .mac: return "跟随 Mac 壁纸"
            case .time: return "跟随时间"
            case .night: return "夜"
            case .sunset: return "黄昏"
            case .blue: return "清晨"
            }
        }
    }

    struct Follower: Equatable, Identifiable {
        var id: String
        var kind: AgentKind
        var pose: SceneData.Pose
    }

    struct Animal: Equatable, Identifiable {
        var id: SessionID
        var kind: AgentKind
        var pose: SceneData.Pose
        /// Exclamation mark. Only for a session that waits for the user, not for a question that can wait.
        var alert: Bool
        /// Star above the head: a result that nobody has read yet.
        var star: Bool
        var followers: [Follower]
        /// Changes when the Mac reports something new. The animal then takes a few steps.
        var beat: Int
        /// Lower values keep their place when the sky is crowded.
        var rank: Int
    }

    static let maxFollowers = 5

    var light: Light
    /// How much of the sun is above the horizon.
    var sun: Double
    var fog: Bool
    var animals: [Animal]

    init(sessions: [SessionCard], link: AppStore.Link, unread: Set<SessionID> = [], choice: Choice = .sessions, hour: Int = 12, paper: String? = nil) {
        let waiting = sessions.filter { $0.state == .needsYou && !$0.hasOptionalQuestion }.count
        let working = sessions.contains { $0.state == .working || $0.worksMeanwhile }
        light = waiting > 0 ? .sunset : (working ? .blue : .night)
        sun = Self.sun(waiting)
        let chosen: Light? = switch choice {
        case .sessions: nil
        case .mac: Self.light(on: paper)
        case .time: Self.light(at: hour)
        case .night, .sunset, .blue: Light(rawValue: choice.rawValue)
        }
        if let chosen {
            light = chosen
            sun = chosen == .sunset ? 0.62 : 0
        }
        switch link {
        case .waiting, .refused: fog = true
        case .none, .connecting, .online: fog = false
        }

        var room = Self.maxFollowers
        var animals: [Animal] = []
        for card in sessions {
            let crew = card.crew
            var followers: [Follower] = []
            // The inbox only knows counts. The crew strip of the session knows who is who.
            for (count, pose) in [(crew?.running ?? 0, SceneData.Pose.a), (crew?.waiting ?? 0, .look), (crew?.done ?? 0, .rest)] {
                for index in 0..<max(0, min(count, room)) {
                    followers.append(Follower(id: "\(pose.rawValue)\(index)", kind: .codex, pose: pose))
                    room -= 1
                }
            }
            let isUnread = unread.contains(card.id)
            let waits = card.state == .needsYou
            var beat = Hasher()
            beat.combine(card.activity)
            beat.combine(card.lastItem)
            beat.combine(card.state.rawValue)
            animals.append(Animal(id: card.id, kind: card.agent, pose: Self.pose(card), alert: waits && !card.hasOptionalQuestion,
                                  star: isUnread && !waits && card.state != .working, followers: followers, beat: beat.finalize(),
                                  rank: waits ? 0 : card.state == .working ? 1 : isUnread ? 2 : card.agent == .shell ? 4 : 3))
        }
        self.animals = animals
    }

    /// The pastures of the Mac are drawn at the same three times. With a picture of the user the sky goes by the sessions.
    static func light(on paper: String?) -> Light? {
        switch paper {
        case "night": return .night
        case "dusk": return .sunset
        case "dawn": return .blue
        default: return nil
        }
    }

    static func light(at hour: Int) -> Light {
        switch hour {
        case 5..<17: return .blue
        case 17..<20: return .sunset
        default: return .night
        }
    }

    static func sun(_ waiting: Int) -> Double {
        switch waiting {
        case ..<1: return 0
        case 1: return 0.62
        case 2: return 0.86
        default: return 1
        }
    }

    static func pose(_ card: SessionCard) -> SceneData.Pose {
        switch card.state {
        // It asks over its shoulder and goes on.
        case .needsYou: return card.worksMeanwhile ? .a : .look
        case .working: return .a
        case .done, .idle, .stopped, .shell: return .rest
        }
    }

    static func kind(_ backend: Worker.Backend) -> AgentKind {
        switch backend {
        case .claude: return .claude
        case .gemini: return .agy
        case .codex, .unknown: return .codex
        }
    }

    /// Workers wait for the main session, never for the user: they look back,
    /// but they never carry an exclamation mark.
    static func pose(_ worker: Worker.State) -> SceneData.Pose {
        switch worker {
        case .running: return .a
        case .waiting: return .look
        case .done, .failed, .stopped, .unknown: return .rest
        }
    }
}

/// Places the animals. Everything is a multiple of the 3 point grid. The order
/// is the order of the inbox message, so an animal stays where it is while its
/// state changes.
struct HerdLayout: Equatable {
    struct Spot: Equatable, Identifiable {
        var animal: SceneModel.Animal
        /// Left edge of the animal in points.
        var x: CGFloat
        /// Left edges of its followers, which walk behind it.
        var followers: [CGFloat]
        var id: SessionID { animal.id }
    }

    static let cell: CGFloat = 3
    static let body: CGFloat = 36
    static let step: CGFloat = 15
    static let gap: CGFloat = 66

    var spots: [Spot]
    /// Centre of the open place in the middle, where the sun and the moon stand.
    var sunX: CGFloat

    init(_ all: [SceneModel.Animal], width: CGFloat, leading: CGFloat = 12, trailing: CGFloat = 12) {
        let room = max(0, width - leading - trailing)
        var animals = all
        func needed(_ spacing: CGFloat) -> CGFloat {
            animals.reduce(Self.gap) { $0 + Self.body + CGFloat($1.followers.count) * Self.step } + spacing * CGFloat(animals.count)
        }
        // Too many: the least important ones leave first, then the flock shrinks.
        while needed(0) > room, let index = Self.dispensable(animals) { animals.remove(at: index) }
        while needed(0) > room, let index = animals.lastIndex(where: { !$0.followers.isEmpty }) { animals[index].followers.removeLast() }
        while needed(0) > room, !animals.isEmpty { animals.removeLast() }

        let spacing = animals.isEmpty ? 0 : min(12, max(0, (room - needed(0)) / CGFloat(animals.count)))
        let split = Int((Double(animals.count) * 0.45).rounded(.up))
        var x = leading + max(0, (room - needed(spacing)) / 2)
        func snap(_ value: CGFloat) -> CGFloat { (value / Self.cell).rounded() * Self.cell }
        var spots: [Spot] = []
        var sun = width * 0.5
        for (index, animal) in animals.enumerated() {
            if index == split { sun = x + Self.gap / 2 - spacing / 2; x += Self.gap }
            let count = animal.followers.count
            // Nearest follower last, so that the row reads from the back to the leader.
            let behind = (0..<count).map { snap(x + CGFloat(count - 1 - $0) * Self.step) }
            x += CGFloat(count) * Self.step
            spots.append(Spot(animal: animal, x: snap(x), followers: behind))
            x += Self.body + spacing
        }
        if animals.count <= split { sun = animals.isEmpty ? width * 0.5 : x + Self.gap / 2 }
        self.spots = spots
        sunX = snap(sun)
    }

    private static func dispensable(_ animals: [SceneModel.Animal]) -> Int? {
        guard let worst = animals.map(\.rank).max(), worst >= 2 else { return nil }
        return animals.lastIndex { $0.rank == worst }
    }
}

import AVFoundation
import UIKit

/// What the system has to grant so that an app goes on behind others. Replaced in tests.
@MainActor protocol Backstage: AnyObject {
    /// About half a minute. `over`: the system takes it back.
    func borrow(over: @escaping @MainActor () -> Void) -> Bool
    func giveBack()
    /// As long as it plays. False: not now. The sound itself comes a moment later, or `failed` says that it did not.
    func play() -> Bool
    func hush()
    var failed: (() -> Void)? { get set }
    /// Somebody else has interrupted it, or that is over.
    var interrupted: ((_ isOver: Bool) -> Void)? { get set }
    /// The battery or the switch for saving power has changed.
    var powerChanged: (() -> Void)? { get set }
    var isSparing: Bool { get }
}

/// Keeps the app running after the user has gone somewhere else, so that everything is there
/// when they come back. iOS stops an app after half a minute, except when it plays something.
/// So it plays silence, but only while there is something to wait for.
@MainActor final class Awake {
    /// How long it goes on when nothing runs any more.
    static let patience: TimeInterval = 10 * 60
    /// The longest time without any news. A session can wait for its user for days, and one can be stuck.
    static let silence: TimeInterval = 2 * 60 * 60
    /// What the system gives without a reason.
    static let moment: TimeInterval = 25

    private let stage: Backstage
    private let clock: LinkClock
    /// The user wants it.
    var isAllowed: () -> Bool = { true }
    /// It is over: what is open has to be closed in the next moment.
    var ended: (() -> Void)?
    /// `lingers` is another one now.
    var changed: (() -> Void)?

    private(set) var isAway = false
    private(set) var isPlaying = false
    /// This time it has let go. Only coming back begins anew.
    private(set) var isOver = false
    private var isWanted = false
    /// Somebody else has the sound now, a call mostly. It comes back.
    private var isInterrupted = false
    /// The half minute of the system still runs.
    private var isLent = false
    private var rest: LinkTimer?
    private var quiet: LinkTimer?

    init(stage: Backstage? = nil, clock: LinkClock? = nil) {
        self.stage = stage ?? SystemStage()
        self.clock = clock ?? SystemLinkClock()
        self.stage.interrupted = { [weak self] in self?.interrupted($0) }
        self.stage.powerChanged = { [weak self] in self?.spare() }
        self.stage.failed = { [weak self] in self?.silent() }
    }

    /// For how long a connection may stay behind other apps. Nil: as long as it likes.
    var lingers: TimeInterval? { isPlaying ? nil : Self.moment }

    /// `isWanted`: something runs, or somebody waits for the user.
    func leave(isWanted: Bool) {
        guard !isAway, isAllowed() else { return }
        isAway = true
        isOver = false
        isInterrupted = false
        self.isWanted = isWanted
        let hasTime = borrow()
        play()
        guard isPlaying || hasTime else { return end() }
        listen()
        if !isWanted { wind() }
    }

    func comeBack() {
        guard isAway else { return }
        isAway = false
        isOver = false
        rest = nil
        quiet = nil
        hush()
        giveBack()
    }

    /// While the app is away. `hasNews`: some session has moved, not only a line.
    func change(isWanted: Bool, hasNews: Bool = true) {
        guard isAway, !isOver else { return }
        if hasNews { listen() }
        guard isWanted != self.isWanted else { return }
        self.isWanted = isWanted
        if isWanted { rest = nil } else { wind() }
    }

    private func borrow() -> Bool {
        isLent = stage.borrow { [weak self] in self?.lapsed() }
        return isLent
    }

    private func giveBack() {
        isLent = false
        stage.giveBack()
    }

    private func play() {
        guard isAway, !isOver, !isPlaying, isAllowed(), !stage.isSparing else { return }
        isPlaying = stage.play()
    }

    /// The sound did not come after all. What is left of the half minute still counts.
    private func silent() {
        guard isAway, !isOver, isPlaying else { return }
        hush()
        guard isLent else { return end() }
        changed?()
    }

    private func hush() {
        guard isPlaying else { return }
        isPlaying = false
        stage.hush()
    }

    /// Nothing runs. Often the next thing begins soon.
    private func wind() {
        rest = clock.after(Self.patience) { [weak self] in
            guard let self else { return }
            self.rest = nil
            if !self.isWanted { self.end() }
        }
    }

    private func listen() {
        quiet = clock.after(Self.silence) { [weak self] in self?.end() }
    }

    private func end() {
        guard isAway, !isOver else { return }
        isOver = true
        rest = nil
        quiet = nil
        hush()
        ended?()
        giveBack()
    }

    /// The half minute is over. That is only the end when nothing plays.
    private func lapsed() {
        guard isAway, !isOver, !isPlaying else { return giveBack() }
        guard isInterrupted else { return end() }
        // The system stops the app now, and wakes it when the call is over.
        ended?()
        giveBack()
    }

    /// The charger is gone, or the user saves power.
    private func spare() {
        if isAway, isPlaying, stage.isSparing { end() }
    }

    private func interrupted(_ isOver: Bool) {
        guard isAway, !self.isOver else { return }
        if isOver {
            isInterrupted = false
            isPlaying = false
            play()
            guard isPlaying else { return end() }
        } else {
            guard isPlaying else { return }
            isPlaying = false
            isInterrupted = true
            guard borrow() else { return lapsed() }
        }
        changed?()
    }
}

@MainActor private final class SystemStage: Backstage {
    var interrupted: ((Bool) -> Void)?
    var powerChanged: (() -> Void)?
    var failed: (() -> Void)?
    private var task: UIBackgroundTaskIdentifier?
    private let sound = Silence()
    /// Which sound was asked for last. An older answer says nothing about it.
    private var turn = 0
    /// Asked for, and not heard of yet.
    private var isDue = false

    init() {
        let center = NotificationCenter.default
        center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let kind = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init)
            MainActor.assumeIsolated { self?.interrupted?(kind == .ended) }
        }
        center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.sound.forget(); self?.interrupted?(true) }
        }
        UIDevice.current.isBatteryMonitoringEnabled = true
        for name in [UIDevice.batteryStateDidChangeNotification, UIDevice.batteryLevelDidChangeNotification, .NSProcessInfoPowerStateDidChange] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in MainActor.assumeIsolated { self?.powerChanged?() } }
        }
    }

    /// Saving power goes first, and so does a phone that is almost empty.
    var isSparing: Bool {
        let device = UIDevice.current
        return ProcessInfo.processInfo.isLowPowerModeEnabled || device.batteryState == .unplugged && (0..<0.15).contains(device.batteryLevel)
    }

    func borrow(over: @escaping @MainActor () -> Void) -> Bool {
        giveBack()
        let new = UIApplication.shared.beginBackgroundTask { [weak self] in
            MainActor.assumeIsolated {
                // Half a minute and not a sound: there will be none.
                if self?.isDue == true { self?.isDue = false; self?.failed?() }
                over()
            }
        }
        guard new != .invalid else { return false }
        task = new
        return true
    }

    func giveBack() {
        guard let old = task else { return }
        task = nil
        UIApplication.shared.endBackgroundTask(old)
    }

    func play() -> Bool {
        turn += 1
        isDue = true
        let mine = turn
        sound.start { [weak self] plays in
            guard let self, self.turn == mine, self.isDue else { return }
            self.isDue = false
            if !plays { self.failed?() }
        }
        return true
    }

    func hush() {
        turn += 1
        isDue = false
        sound.stop()
    }
}

/// The sound of nothing. It has a thread of its own: starting waits for the audio of the phone, which can take
/// seconds beside a call or headphones, and an app that stands still while it goes to the back is ended by the system.
private final class Silence: @unchecked Sendable {
    private let queue = DispatchQueue(label: "herdr.silence", qos: .userInitiated)
    /// Only on the queue.
    private var player: AVAudioPlayer?

    func start(_ done: @escaping @MainActor @Sendable (Bool) -> Void) {
        queue.async { [self] in
            var plays = false
            do {
                // Music of other apps goes on, and nothing shows up on the lock screen.
                let session = AVAudioSession.sharedInstance()
                try session.setCategory(.playback, mode: .default, options: .mixWithOthers)
                try session.setActive(true)
                let player = try player ?? AVAudioPlayer(data: Self.silence)
                player.numberOfLoops = -1
                self.player = player
                plays = player.play()
            } catch {}
            if !plays { end() }
            DispatchQueue.main.async { [plays] in MainActor.assumeIsolated { done(plays) } }
        }
    }

    func stop() { queue.async { [self] in end() } }
    /// The system has started its audio anew, and the player belongs to the old one.
    func forget() { queue.async { [self] in player = nil } }

    private func end() {
        player?.stop()
        player = nil
        try? AVAudioSession.sharedInstance().setActive(false)
    }

    /// Ten seconds of nothing, 8000 samples per second, so that there is hardly anything to do.
    private static let silence: Data = {
        let samples = 80_000
        func bytes<Number: FixedWidthInteger>(_ value: Number) -> Data { withUnsafeBytes(of: value.littleEndian) { Data($0) } }
        var data = Data("RIFF".utf8) + bytes(UInt32(36 + samples * 2)) + Data("WAVEfmt ".utf8) + bytes(UInt32(16)) + bytes(UInt16(1)) + bytes(UInt16(1))
        data += bytes(UInt32(8000)) + bytes(UInt32(16_000)) + bytes(UInt16(2)) + bytes(UInt16(16)) + Data("data".utf8) + bytes(UInt32(samples * 2))
        return data + Data(count: samples * 2)
    }()
}

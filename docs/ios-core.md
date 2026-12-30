# iPhone core contract

Status: frozen for the first implementation round. The interface layer is written against this file.

- Swift 5 mode, iOS 17, no third-party packages, warnings are errors.
- `ios/Source/Core2/` holds models, store, cache, outbox and link. No SwiftUI views there.
- `ios/Source/UI2/` holds the interface. It only talks to `AppStore`.
- The 1.x files stay until the new interface replaces them. Reuse `PrivateMac`, `LocalSite` and the renderer in `Resources/Terminal`.

## Store

```swift
@MainActor @Observable final class AppStore {
    enum Link: Equatable { case none, connecting, online(Route), waiting(since: Date), refused(String) }
    struct Route: Equatable { var kind: Kind; var rtt: Int; enum Kind { case direct, relay, unknown } }

    private(set) var link: Link
    private(set) var pairedAddress: String?
    private(set) var sessions: [SessionCard]          // cached copy first, then live
    private(set) var usage: [Usage]
    private(set) var inboxAt: Date?                   // when `sessions` was last confirmed by the Mac
    var focus: SessionID?                             // restored after launch
    private(set) var isDemo: Bool

    func conversation(_ id: SessionID) -> Conversation        // same instance for the same id
    func terminal(_ id: SessionID) -> TerminalLink            // same instance for the same id

    func pair(_ address: String) throws
    func forget()                                     // removes address, cache, drafts, outbox
    func startDemo(latency: Duration)
    func endDemo()                                    // back to the stored pairing, nothing is erased
    func refresh()
    func launch(_ kind: AgentKind, like: SessionID?, text: String?) -> Pending   // Pending.id is the new session; Pending.notSent: text went to its draft
    func rename(_ id: SessionID, to: String) -> Pending
    func answer(_ prompt: Prompt, in id: SessionID, with: Answer) -> Pending
    func stop(_ id: SessionID) -> Pending
    func markRead(_ id: SessionID)
    func scene(_ phase: ScenePhase)
}

@MainActor @Observable final class Conversation {
    let id: SessionID
    private(set) var items: [FeedItem]                // Mac items, then local items that are not yet echoed
    private(set) var turn: Turn                       // idle, working
    private(set) var live: [String]
    private(set) var isStale: Bool                    // cached content not yet confirmed
    private(set) var hasMore: Bool
    private(set) var unavailable: Unavailable?        // open the terminal instead
    private(set) var crew: CrewState?                 // workers behind this session, cached with the feed
    func workerDetail(_ id: String) async throws -> WorkerDetail
    var draft: String                                 // persisted, survives relaunch
    func open(); func close(); func loadOlder() async -> Bool
    func send(_ mode: SendMode)                       // once selected files are read, clears `draft` and appends a local item
    func cancelQueued(_ nonce: String) -> Bool        // false when it may already have left the phone
    func retry(_ nonce: String)                       // new nonce, only after `failed` or `unknown`
    func detail(_ item: FeedItem) async throws -> ItemDetail
}

@MainActor @Observable final class Pending { enum State { case sending, done, rejected(String), unknown }; private(set) var state: State }
```

`FeedItem.delivery` is `nil` for items from the Mac, else `queued`, `sending`, `delivered`, `failed(String)` or `unknown`.

`TerminalLink` offers `open(cols:rows:)`, `resize`, `key(_:)`, `text(_:)`, `scroll`, `history`, `close`, a frame callback, `predictsEcho` and `lastConfirmed`.

## Behaviour

1. **Cold start** shows the cached inbox and the focused conversation from disk before any network call, then connects on its own when an address is stored.
2. **Background**: keep everything in memory, close the socket after a short grace period, flush drafts and outbox to disk. **Foreground**: connect at once and probe the old socket with a 2.5 second deadline, or 15 seconds if a large transfer is already in progress. Only the matching pong opens the line for writes.
3. **Reconnect**: at once, then after 0.5, 1, 2, 4 and 8 seconds, then every 15 seconds with jitter. Reset on a network path change or on return to the foreground. `link` stays `connecting` for the first 2 seconds and only then becomes `waiting`.
4. **Dead path**: `ping` every 10 seconds while in the foreground, and right after a send. Silence for `max(3 s, 4 × recent RTT)` replaces the socket. Each incoming message restarts the limit. Allow at least 15 seconds during uploads and while waiting for pictures, a feed, an earlier page or details.
5. **Outbox**: one queue per session, in order, one message in flight per session. It is written to disk before the bubble shows `sending`. After a reconnect an unacknowledged send goes out again with the same nonce and payload, even if an outcome query went unanswered. After a `pending` reply, an exact nonce echo or a busy ledger read, only the query is repeated. After 12 hours a queued message becomes `failed` with an explanation.
6. **Echo**: when a `user` item with the same `nonce` arrives, or without a nonce the same text after the send time, the local item is replaced in place without a jump. A message that waits for the end of the turn, or is being taken back, is replaced only by its exact nonce.
   An entry leaves the outbox only through a final result from the Mac, never through a matching echo alone: an echo replaces the visible row, the entry stays until the result confirms it, and a later rejection makes the row visible again. An entry that was sent at least once and never confirmed becomes `unknown`, not `failed`. `pending` results and `busy` errors keep it. A withdrawn message is written to disk as withdrawn before `cancelQueued` returns true. A launch with text is written to disk before it is sent and tracked until its result is final, also over a relaunch. Without a nonce, only the first recorded user item in that conversation can replace a launch row, and only after the Mac confirms submission.
7. **Answers and stop** are never resent. After a reconnect the core sends `outcome` for the ones that are open.
8. **Cache**: inbox plus the latest 80 items of the 12 most recent sessions, at most 20 MB, `completeUntilFirstUserAuthentication` protection, excluded from backup. A `gen` change replaces a conversation in place. Each feed belongs to the agent and key of its card. Older feeds use the card saved with them. A saved feed without a picture-data mark opens with its cached rows and requests a fresh snapshot without `gen` or `cursor`. An accepted older page updates the cursor only when it carries one. A confirmed replacement drops the feed and cursor unless `was` links the provisional key to its permanent one.
9. **Warm sessions**: after an inbox arrives and no higher work is waiting, send one `feed.peek` for up to 8 of the most recent agent sessions whose cached newest item differs from `lastItem`. Store the result like a cached feed, so that the first tap shows content at once. Never for the open session, at most once every 10 seconds, not while bulk data of the open session is loading.
10. **Delivered but never echoed**: compare text after normalizing line endings and trailing whitespace. A `delivered` local item without an echo is removed after 24 hours, or as soon as a newer snapshot contains a later `user` item with the same text.
11. **Unread**: a session in the very first list counts as read. One that appears later counts as read too, unless its last word (`lastAt`) is younger than the list before. After that only a change of `lastItem` marks it unread.
12. **Rejected device**: retry a first HTTP 403 after 1.5 seconds. Two consecutive refusals without an available alternative show `refused`. Keep that message until connected, trying once on return to the foreground, a path change or refresh, and every 60 seconds in the foreground. The open connection guide checks every 4 seconds.

## Demo

`startDemo` runs the whole contract in memory with an adjustable delay. It covers all item kinds, a prompt of every kind, a running turn with a live strip, a rejected answer, a lost connection that returns, and a shell session. The interface tests run on it.

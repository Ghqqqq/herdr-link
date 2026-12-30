import Foundation

/// What stands under a message of the user about its way. Pure, tested.
enum DeliveryWords {
    static let waits = "已排队，等这轮结束"

    /// On its way, or waiting for the end of the turn. The words do not change when the Mac takes it over.
    static func moving(_ item: FeedItem, isOffline: Bool, isLoading: Bool) -> String {
        if let recall = item.recall { return recall.now ? "发送中" : "正在撤回" }
        if item.delivery == .queued {
            if let message = item.deliveryMessage, !item.later || message != Conversation.behind { return message }
            if item.afterStop { return "正在打断，停下就发" }
            if isOffline { return item.later ? "连上后送出，等这轮结束" : "等待发送，连上后自动送出" }
            if isLoading { return "正在上传，传完自动送出" }
            return item.later ? waits : "等待发送"
        }
        if item.later { return waits }
        return item.deliveryCode == "waiting" ? item.deliveryMessage ?? "发送中" : item.isFill ? "正在填入" : "发送中"
    }

    /// Whether “撤回” makes sense. A message for after the turn is on its way in a moment, and Codex may
    /// put it into its own queue: keys that come and go at once help nobody.
    /// `fromQueue`: this Mac can take it out of there again.
    static func canTakeBack(_ item: FeedItem, isOffline: Bool = false, isLoading: Bool = false, fromQueue: Bool) -> Bool {
        guard item.recall == nil else { return false }
        if item.delivery == .delivered { return fromQueue && item.into == .queue && item.isHeld }
        guard item.later else { return item.delivery == .queued }
        return item.isHeld || item.delivery == .queued && (isOffline || isLoading || item.deliveryMessage != nil)
    }

    /// The Mac has it. `isOver`: no record will ever say that it was read, and the turn has ended.
    static func arrived(_ item: FeedItem, isOver: Bool = false) -> String {
        if let recall = item.recall { return recall.now ? "发送中" : "正在撤回" }
        if item.isFill { return "已填入 Mac，未提交" }
        return words(item.into == .queue && isOver ? .terminal : item.into)
    }

    /// The record of the assistant shows it, so it was read. How it got there no longer matters, except that it joined a turn.
    static func read(_ into: Landing?) -> String { words(into == .turn ? .turn : nil) }

    private static func words(_ into: Landing?) -> String {
        switch into {
        case .turn: return "已补充到本轮"
        case .queue: return waits
        case .terminal: return "已交给 Mac"
        case .new, nil: return "已送达"
        }
    }
}

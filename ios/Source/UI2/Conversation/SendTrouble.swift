import Foundation

/// What a message that did not arrive says, and what can be done about it. A
/// message goes only to the program it was written for. Pure, tested.
struct SendTrouble: Equatable {
    enum Step: Equatable {
        /// The same recipient. `twice`: it may be there already, so ask first.
        case again(twice: Bool)
        /// The same assistant in a new conversation.
        case anyway
        /// On from what the Mac has shown.
        case go(SendWay)
        case putBack, discard, terminal
    }

    var reason: String
    var steps: [Step] = []
    /// Nothing is lost and nothing has to be done.
    var isQuiet = false
    /// What the Mac showed instead of an empty editor.
    var screen: [String] = []
    /// What is written in the editor on the Mac.
    var draft: String?

    /// nil: nothing to explain.
    init?(_ item: FeedItem, recovery: Conversation.Recovery?, fallback: SessionCard.Fallback? = nil) {
        let isUnknown: Bool, own: String?
        switch item.delivery {
        case .failed(let reason): isUnknown = false; own = reason
        case .unknown: isUnknown = true; own = nil
        case .queued, .sending, .delivered, nil: return nil
        }
        let told = item.deliveryMessage.flatMap { $0.isEmpty ? nil : $0 } ?? own.flatMap { $0.isEmpty ? nil : $0 }
        reason = told ?? (!isUnknown && item.deliveryCode == "draft" ? "Mac 上的输入框里还有没发出的文字，这一条没有写进去" : "不确定有没有送达，先看一眼终端")
        defer {
            if fallback == .reopen { reason += (reason.hasSuffix("。") ? "" : "。") + SessionCard.Fallback.reopen.words }
        }
        if isUnknown { draft = item.refusal?.draft.flatMap { $0.isEmpty ? nil : $0 } }
        if item.recorded || item.nonceEcho {
            // Both facts, and no way to say it twice.
            reason = "已经在会话里，只是没有等到 Mac 的送达确认"
            isQuiet = true
            return
        }
        if !isUnknown, recovery == .retry, let refusal = item.refusal {
            screen = refusal.preview
            draft = refusal.draft.flatMap { $0.isEmpty ? nil : $0 }
            let ways = refusal.ways(item.deliveryCode)
            if refusal.readOnly == true {
                // Only a count or a placeholder can be read. Taking it out would destroy it.
                reason = (item.isFill ? "没有填进去。" : "没有发出去。") + "Mac 的输入框里有附件或折叠的长文，这里搬不走。先在 Mac 上发掉或删掉，再发这条"
                steps = [.again(twice: item.mayDuplicate), .putBack, .terminal]
                return
            }
            if !ways.isEmpty || !screen.isEmpty {
                reason = (item.isFill ? "没有填进去。" : "没有发出去。") + Self.sentence(ways)
                steps = (ways.isEmpty ? [.again(twice: item.mayDuplicate)] : ways.map(Step.go)) + [.putBack, .terminal]
                return
            }
        }
        switch recovery {
        case .retry:
            steps = [.again(twice: item.mayDuplicate), .putBack]
            if isUnknown || item.mayDuplicate || item.deliveryCode == "draft" { steps.append(.terminal) }
        case .retarget: steps = [.anyway, .putBack, .discard]
        case .draftOnly: steps = isUnknown ? [.putBack, .discard, .terminal] : [.putBack, .discard]
        case nil: steps = [.terminal]
        }
    }

    static func warning(_ title: String, isFill: Bool = false) -> String {
        "Mac 上可能已经有这一条。再\(isFill ? "填" : "发")到「\(title)」可能会重复。"
    }

    private static func sentence(_ ways: [SendWay]) -> String {
        switch ways.first {
        case .sure: return "Mac 上现在不是平常的输入框"
        case .close: return "Mac 上还开着一个页面"
        case .join, .aside: return "Mac 的输入框里还有一段没发的话"
        case nil: return "Mac 上有别的事要先处理"
        }
    }

    /// `isFill`: it was only to be written there, and another try does the same.
    static func title(_ step: Step, code: String?, isFill: Bool = false) -> String {
        if isFill, let word = fill(step) { return word }
        switch step {
        case .go(.sure): return "照样发送"
        case .go(.close): return "关掉它再发"
        case .go(.join): return "一起发送"
        case .go(.aside): return "先放一边，发我的"
        case .again: return code == "draft" ? "再试一次" : "再发一次"
        case .anyway: return "仍然发送"
        case .putBack: return "放回输入框"
        case .discard: return "丢弃"
        case .terminal: return "打开终端"
        }
    }
}

private extension SendTrouble {
    static func fill(_ step: Step) -> String? {
        switch step {
        case .go(.sure), .anyway: return "仍然填入"
        case .go(.close): return "关掉它再填"
        case .go(.join): return "接在后面填入"
        case .go(.aside): return "先放一边，填我的"
        case .again: return "再填一次"
        case .putBack, .discard, .terminal: return nil
        }
    }
}

extension SendTrouble.Step {
    /// The button that goes on, not one that gives up or looks elsewhere.
    var isMain: Bool {
        switch self {
        case .again, .anyway, .go: return true
        case .putBack, .discard, .terminal: return false
        }
    }

    /// For tests.
    var id: String {
        switch self {
        case .again: return "retry"
        case .anyway: return "retryAnyway"
        case .go(let way): return "send-\(way)"
        case .putBack: return "putBack"
        case .discard: return "discard"
        case .terminal: return "retryLook"
        }
    }
}

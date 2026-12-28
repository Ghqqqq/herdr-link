import Foundation

/// Why a page is not on the screen: one sentence, and one button that helps.
/// Pure, tested.
struct PageProblem: Equatable {
    enum Kind: Equatable {
        case demo, offline, unreachable, old, silent(UInt16), taken(UInt16), closedPort
        case file(WebFileProblem), unsupported, crashed, network
    }

    enum Remedy: Equatable { case retry, reconnect, close, copy, safari(URL) }

    var kind: Kind
    var text: String
    var remedy: Remedy

    static let demo = PageProblem(kind: .demo, text: "演示里没有 Mac，所以打不开 Mac 上的网页。", remedy: .close)
    static let offline = PageProblem(kind: .offline, text: "还没连上 Mac，连上后网页会自动打开。", remedy: .reconnect)
    static let unreachable = PageProblem(kind: .unreachable, text: "和 Mac 的连接断了一下，再试一次通常就好。", remedy: .retry)
    static let old = PageProblem(kind: .old, text: "Mac 上的 Herdr Link 版本太旧，更新后才能看 Mac 上的网页。", remedy: .reconnect)
    static let closedPort = PageProblem(kind: .closedPort, text: "手机只能打开 Mac 上 1024 到 65535 的端口。", remedy: .copy)
    static let crashed = PageProblem(kind: .crashed, text: "网页停止了，它可能用了太多内存。", remedy: .retry)

    static func silent(_ port: UInt16) -> PageProblem {
        PageProblem(kind: .silent(port), text: "Mac 的 \(port) 端口上没有网页在运行。", remedy: .retry)
    }

    static func taken(_ port: UInt16) -> PageProblem {
        PageProblem(kind: .taken(port), text: "手机上的另一个 App 正占用 \(port) 端口，关掉它再试。", remedy: .retry)
    }

    static func file(_ problem: WebFileProblem, name: String) -> PageProblem {
        switch problem {
        case .missing: return PageProblem(kind: .file(problem), text: "Mac 上找不到 \(name)，它可能被移走或改名了。", remedy: .retry)
        case .kind: return PageProblem(kind: .file(problem), text: "\(name) 不能在手机上显示，请在 Mac 上打开。", remedy: .copy)
        case .outside: return PageProblem(kind: .file(problem), text: "\(name) 不在这个会话的文件夹里，手机打不开。", remedy: .copy)
        case .access: return PageProblem(kind: .file(problem), text: "Mac 还没允许 Herdr Link 读取这个文件夹。在 Mac 上点“允许”。没有弹窗时，到 Mac 的系统设置 → 隐私与安全性 → 文件和文件夹，打开 Herdr Link，再试一次。", remedy: .retry)
        case .failed: return PageProblem(kind: .file(problem), text: "Mac 没能打开 \(name)。", remedy: .retry)
        case .lost: return offline
        }
    }

    /// `address`: what the user would look for on the Mac or in the network.
    static func unsupported(_ url: URL?) -> PageProblem {
        PageProblem(kind: .unsupported, text: "这个文件不能在手机上显示。", remedy: outside(url).map(Remedy.safari) ?? .copy)
    }

    static func failure(_ error: NSError, at url: URL?) -> PageProblem {
        let name = url.map(PageAddress.label) ?? "这个网页"
        let text: String
        var remedy = Remedy.retry
        switch error.code {
        case NSURLErrorNotConnectedToInternet, NSURLErrorDataNotAllowed, NSURLErrorInternationalRoamingOff: text = "手机现在没有网络。"
        case NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed: text = "找不到 \(name)，请检查网址。"
        case NSURLErrorTimedOut: text = "\(name) 一直没有回应。"
        case NSURLErrorServerCertificateUntrusted, NSURLErrorServerCertificateHasBadDate, NSURLErrorServerCertificateHasUnknownRoot,
             NSURLErrorServerCertificateNotYetValid, NSURLErrorSecureConnectionFailed:
            text = outside(url) == nil ? "\(name) 没有用 https 回应，把地址改成 http 再试。" : "\(name) 的证书有问题，所以没有打开。"
            if let url = outside(url) { remedy = .safari(url) }
        default: text = outside(url) == nil ? "\(name) 没有正常回应。" : "打不开 \(name)。"
        }
        return PageProblem(kind: .network, text: text, remedy: remedy)
    }

    private static func outside(_ url: URL?) -> URL? {
        guard let url, let host = url.host, !PageAddress.isLoopback(host), ["http", "https"].contains(url.scheme?.lowercased() ?? "") else { return nil }
        return url
    }
}

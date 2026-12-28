import SwiftUI

extension View {
    /// Links below this view open in the app. `session` is where paths are read
    /// from, `column` what the page comes over. Mail and the like stay with the system.
    func opensPages(from session: SessionID, over column: Column) -> some View { modifier(PageOpener(session: session, column: column)) }
}

private struct PageOpener: ViewModifier {
    let session: SessionID
    let column: Column
    @Environment(AppModel.self) private var app
    func body(content: Content) -> some View {
        content.environment(\.openURL, OpenURLAction { url in
            app.router.openPage(url, from: session, over: column) ? .handled : .systemAction
        })
    }
}

extension View {
    /// Tells when an answer with a link to the Mac is in sight, so that the way
    /// there is ready before the tap.
    func watchesLinks(_ page: MarkdownPages.Page, row: String, in session: SessionID, _ pages: WebPages) -> some View {
        onGeometryChange(for: Bool.self) { proxy in
            page.linksMac && (proxy.bounds(of: .scrollView).map { $0.intersects(CGRect(origin: .zero, size: proxy.size)) } ?? true)
        } action: { pages.sees(row, in: session, $0) }
            .onDisappear { if page.linksMac { pages.sees(row, in: session, false) } }
    }
}

/// Words that are not Markdown, with their addresses as links: what the user
/// wrote, and what an assistant asks.
enum LinkWords {
    /// `shown` changes the words that are not an address, for example paths.
    static func text(_ source: String, shown: (String) -> String = { $0 }) -> AttributedString {
        let found = Markdown.addresses(in: source)
        guard !found.isEmpty else { return AttributedString(shown(source)) }
        var result = AttributedString()
        var start = source.startIndex
        for (range, url) in found {
            result += AttributedString(shown(String(source[start..<range.lowerBound])))
            var link = AttributedString(String(source[range]))
            link.link = url
            link.underlineStyle = .single
            link.foregroundColor = Tone.tint
            result += link
            start = range.upperBound
        }
        return result + AttributedString(shown(String(source[start...])))
    }
}

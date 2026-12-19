import Foundation
import WebKit

@MainActor
final class MacFoliateReaderController {
    weak var webView: WKWebView?
    var onEvent: (ReaderEvent) -> Void = { _ in }
    var onUserTurn: () -> Void = {}
    var onWebContentTerminated: (() -> Void)?
    var bookDir = "ltr"
    var hasActiveSelection = false
    private(set) var isClosed = false
    let schemeHandler: BookSchemeHandler

    init(store: BookLocalStore = .shared, fontStore: BookCustomFontStore? = nil) {
        schemeHandler = BookSchemeHandler(store: store, fontStore: fontStore)
    }

    @discardableResult
    func call(_ body: String, _ args: [String: Any] = [:]) async throws -> Any? {
        guard let webView else { return nil }
        return try await webView.callAsyncJavaScript(body, arguments: args, in: nil, contentWorld: .page)
    }

    func setInsets(top: CGFloat, bottom: CGFloat, chromeTop: CGFloat? = nil, chromeBottom: CGFloat? = nil) {
        var args: [String: Any] = ["t": Double(top), "b": Double(bottom)]
        if let chromeTop { args["ct"] = Double(chromeTop) }
        if let chromeBottom { args["cb"] = Double(chromeBottom) }
        fire("window.reader?.setInsets?.({ top: t, bottom: b, chromeTop: typeof ct === 'number' ? ct : null, chromeBottom: typeof cb === 'number' ? cb : null })", args)
    }

    func setMaxColumns(_ count: Int) {
        fire("window.reader?.setMaxColumns?.(c)", ["c": count])
    }

    @discardableResult
    func loadChapterSentencesForTTS() async -> Int {
        guard let raw = try? await call("return window.reader?.getChapterSentences?.()") else {
            return 0
        }
        if let list = raw as? [[String: Any]] {
            return list.count
        }
        if let dict = raw as? [String: Any], let list = dict["sentences"] as? [[String: Any]] {
            return list.count
        }
        return 0
    }

    func highlightTtsSentence(_ sentenceId: Int, scroll: Bool = true) {
        fire("return await window.reader?.highlightTtsSentence?.(id, sc)", ["id": sentenceId, "sc": scroll])
    }

    func clearTtsHighlight() {
        fire("window.reader?.clearTtsHighlight?.()")
    }

    func open(
        url: URL,
        cfi: String,
        chapterIndex: Int? = nil,
        fraction: Double = 0,
        prefs: BookPrefs,
        highlights: [BookHighlight],
        bookmarks: [BookBookmark],
        language: String = "",
        bookId: Int = 0
    ) async throws -> [String: Any] {
        var opts: [String: Any] = [
            "url": url.absoluteString, "cfi": cfi, "fraction": fraction, "prefs": prefs.jsonObject,
            "highlights": highlights.map(\.jsonObject),
            "marks": bookmarkOptions(bookmarks),
            "language": language,
            "bookId": bookId,
        ]
        if let chapterIndex { opts["chapterIndex"] = chapterIndex }
        let result = (try await call("return await window.reader.open(opts)", ["opts": opts]) as? [String: Any]) ?? [:]
        bookDir = (result["dir"] as? String) ?? "ltr"
        return result
    }

    /// 键盘、触控板与正文边缘点击共用 books-core.js 的 turnAction 语义：
    /// 竖排/RTL 书在 book 模式下向左才是 next；切到强制横排时一律按 LTR 翻页。
    func turnDirection(towardLeft: Bool, prefs: BookPrefs) -> String {
        let rtl = prefs.turnMode == .book && bookDir == "rtl" && prefs.writingMode != .horizontal
        return towardLeft == rtl ? "next" : "prev"
    }

    func turnKey(left: Bool, prefs: BookPrefs) {
        onUserTurn()
        let direction = turnDirection(towardLeft: left, prefs: prefs)
        Task { _ = await stepPage(direction) }
    }

    func turnSpace(previous: Bool) {
        onUserTurn()
        Task { _ = await stepPage(previous ? "prev" : "next") }
    }

    func triggerEdge(left: Bool, prefs: BookPrefs) {
        onUserTurn()
        let direction = turnDirection(towardLeft: left, prefs: prefs)
        Task { _ = await stepPage(direction) }
    }

    func stepPage(_ direction: String) async -> Bool {
        guard let res = try? await call("return await window.reader.stepPage(d)", ["d": direction]) as? [String: Any] else {
            return false
        }
        return (res["moved"] as? Bool) ?? false
    }

    func goTo(_ target: String, searchHit: Bool = false) {
        fire("return window.reader.goTo(t, hit)", ["t": target, "hit": searchHit])
    }
    func goToFraction(_ f: Double) { fire("return window.reader.goToFraction(f)", ["f": f]) }
    func back() { fire("window.reader.back()") }
    func search(_ query: String, requestID: Int) {
        fire("window.reader.search(query, id)", ["query": query, "id": requestID])
    }
    func clearSearch() { fire("window.reader.clearSearch()") }
    func setBookmarks(_ marks: [BookBookmark]) {
        fire("window.reader.setBookmarks(marks)", ["marks": bookmarkOptions(marks)])
    }
    func setPrefs(_ p: BookPrefs) { fire("return window.reader.setPrefs(p)", ["p": p.jsonObject]) }
    func setEnhancement(_ enh: BookChapterEnhancement) {
        guard let data = try? JSONEncoder().encode(enh),
              let obj = try? JSONSerialization.jsonObject(with: data) else { return }
        fire("window.reader?.setEnhancement?.(e)", ["e": obj])
    }
    func stripFurigana(_ word: String) {
        fire("window.reader?.stripFurigana?.(w)", ["w": word])
    }
    func goToChapterIndex(_ idx: Int) async -> Bool {
        (try? await call("return await window.reader?.goToChapterIndex?.(i)", ["i": idx]) as? Bool) ?? false
    }
    func addHighlight(_ h: BookHighlight) { fire("return window.reader.addHighlight(h)", ["h": h.jsonObject]) }
    func removeHighlight(cfi: String) { fire("return window.reader.removeHighlight(c)", ["c": cfi]) }
    func deselect() {
        hasActiveSelection = false
        fire("window.reader.deselect()")
    }
    func close() {
        isClosed = true
        hasActiveSelection = false
        fire("window.reader.close()")
    }

    private func bookmarkOptions(_ marks: [BookBookmark]) -> [[String: Any]] {
        marks.map { ["id": $0.id, "cfi": $0.cfi] }
    }

    private func fire(_ body: String, _ args: [String: Any] = [:]) {
        Task { _ = try? await call(body, args) }
    }

    func receive(_ body: Any) {
        guard !isClosed, let ev = ReaderEvent.parse(body) else { return }
        switch ev {
        case let .selectionState(active):
            hasActiveSelection = active
        case .selection:
            hasActiveSelection = true
        case .selectionCleared:
            hasActiveSelection = false
        default:
            break
        }
        onEvent(ev)
    }
}

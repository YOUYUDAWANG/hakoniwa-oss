import Foundation
import Observation

struct CinemaDeepLinkAction: Identifiable {
    let id = UUID()
    let label: String
    let url: URL
    let isPlay: Bool

    /// 识别虹夏回复里的 `[▶ 直接播放《...》](hakoniwa://space/cinema?play=...)` 与 `hkcinema://...` 链接胶囊
    static func extract(from text: String) -> [CinemaDeepLinkAction] {
        let pattern = #"\[([^\]]+)\]\(((?:hakoniwa|hkcinema)://[^\s\)]+)\)"#
        guard let re = try? NSRegularExpression(pattern: pattern) else { return [] }
        let ns = text as NSString
        let matches = re.matches(in: text, range: NSRange(location: 0, length: ns.length))
        return matches.compactMap { m in
            guard m.numberOfRanges >= 3 else { return nil }
            let rawLabel = ns.substring(with: m.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            let rawURL = ns.substring(with: m.range(at: 2)).trimmingCharacters(in: .whitespacesAndNewlines)
            guard let url = URL(string: rawURL) else { return nil }
            let cleanLabel = rawLabel.replacingOccurrences(of: "▶", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
            let isPlay = rawURL.contains("play=") || rawURL.contains("://play/")
            return CinemaDeepLinkAction(label: cleanLabel.isEmpty ? "打开影片" : cleanLabel, url: url, isPlay: isPlay)
        }
    }

    static func stripMarkdown(from text: String) -> String {
        let pattern = #"\[([^\]]+)\]\(((?:hakoniwa|hkcinema)://[^\s\)]+)\)"#
        guard let re = try? NSRegularExpression(pattern: pattern) else { return text }
        let ns = text as NSString
        return re.stringByReplacingMatches(in: text, range: NSRange(location: 0, length: ns.length), withTemplate: "").trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

@MainActor
@Observable
final class CinemaNijikaChat {
    private(set) var threadID: Int?
    private(set) var messages: [ChatMessage] = []
    private(set) var loading = false
    private(set) var sending = false
    private(set) var streamingText = ""
    private(set) var streamError: String?
    private(set) var loadedLimit = 20
    var canLoadMoreHistory: Bool { messages.count >= loadedLimit && loadedLimit < 120 }
    var inputText = ""

    private var client: CinemaClient?
    private var valid: () -> Bool = { true }
    @ObservationIgnored private var activeSendTask: Task<Void, Never>?

    var isCurrent: Bool { valid() }
    var handoffURL: URL? {
        guard isCurrent, let threadID else { return nil }
        return URL(string: "hakoniwa://chat?thread=\(threadID)")
    }

    func bind(client: CinemaClient, isCurrent: @escaping () -> Bool) {
        let changed = (self.client !== client) || (self.client?.sessionID != client.sessionID)
        self.client = client
        let sid = client.sessionID
        self.valid = { client.sessionID == sid && isCurrent() }
        if changed {
            threadID = nil
            messages = []
            streamingText = ""
            streamError = nil
        }
    }

    private func resolveMainThread() async -> Int? {
        guard let client, isCurrent else { return nil }
        if let threadID { return threadID }
        let list: ChatThreadsResponse
        do {
            list = try await client.chatRead("api/chat/threads?limit=30&pins=1", as: ChatThreadsResponse.self)
        } catch {
            if isCurrent {
                streamError = "未连上箱庭主对话：\(error.localizedDescription)"
            }
            return nil
        }
        guard isCurrent else { return nil }
        let main = list.pinned.filter { $0.pin == "main" }
        guard main.count == 1, let item = main.first, !item.archived, item.id > 0 else {
            streamError = "未找到箱庭主对话。"
            return nil
        }
        threadID = item.id
        return item.id
    }

    func refresh() async {
        guard !loading, !sending, let client, isCurrent else { return }
        loading = true
        defer { loading = false }
        streamError = nil
        guard let id = await resolveMainThread(), isCurrent else { return }
        do {
            let detail = try await client.chatRead("api/chat/threads/\(id)?limit=\(loadedLimit)", as: ChatThreadDetailResponse.self)
            guard isCurrent, threadID == id else { return }
            messages = detail.messages
        } catch {
            if isCurrent { streamError = "暂时读不到主对话。" }
        }
    }

    func loadMoreHistory() async {
        loadedLimit = min(120, loadedLimit + 30)
        await refresh()
    }

    func stopStreaming() {
        activeSendTask?.cancel()
        activeSendTask = nil
        sending = false
        if !streamingText.isEmpty {
            streamingText = ""
        }
    }

    func send(context: CinemaNijikaContext) {
        let original = inputText
        let text = original.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !sending, let client, isCurrent else { return }
        sending = true
        inputText = ""
        streamingText = ""
        streamError = nil

        var scope: [String: Any] = ["area": "cinema"]
        if !context.itemID.isEmpty { scope["object"] = context.itemID }
        if !context.title.isEmpty { scope["label"] = "《\(context.title)》" }

        let focus: [String: Any] = [
            "kind": "cinema",
            "id": context.itemID,
            "title": context.title,
            "subtitle": context.subtitle,
            "summary": String(context.summary.prefix(400)),
        ]
        let body: [String: Any] = [
            "text": text,
            "scope": scope,
            "focus": focus,
        ]

        activeSendTask?.cancel()
        activeSendTask = Task {
            var accepted = false
            defer {
                sending = false
                activeSendTask = nil
                if isCurrent && !accepted && inputText.isEmpty {
                    inputText = original
                }
            }
            guard let id = await resolveMainThread(), isCurrent else { return }
            do {
                for try await frame in client.streamChat("api/chat/threads/\(id)/messages", json: body) {
                    guard !Task.isCancelled, isCurrent, threadID == id else { return }
                    switch frame {
                    case let .start(_, payload):
                        accepted = true
                        if let u = payload.user { upsert(u) }
                    case let .nijika(_, snap):
                        if snap.messageId > 0 { accepted = true }
                        if !snap.text.isEmpty { streamingText = snap.text }
                    case let .done(_, message):
                        accepted = true
                        streamingText = ""
                        upsert(message)
                        return
                    case let .error(_, message, detail):
                        if let message, message.id > 0 { accepted = true; upsert(message) }
                        streamingText = ""
                        streamError = detail ?? "回复出错，请刷新重试。"
                        return
                    case .ignored:
                        break
                    }
                }
            } catch {
                if Task.isCancelled { return }
            }
            if !Task.isCancelled && isCurrent {
                streamingText = ""
                streamError = accepted ? "消息已发出，回复中断，请刷新查看。" : "发送未确认，请稍后重试。"
            }
        }
    }

    private func upsert(_ msg: ChatMessage) {
        if let idx = messages.firstIndex(where: { $0.id == msg.id }) {
            messages[idx] = msg
        } else {
            messages.append(msg)
        }
    }
}

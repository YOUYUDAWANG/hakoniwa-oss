import Foundation
import Security

struct WatchDirectTalkResponse: Decodable, Sendable {
    let ok: Bool
    let spoken: String?
    let status: String?
    let message_id: Int?
    let reply_id: String?
    let reply: String?
    let error: String?
}

/// Apple Watch 直连箱庭服务器客户端：
/// 手机端首次同步 `server + hk_session` 到手表钥匙串后，手表直接走自己的 Wi-Fi / LTE / 系统蓝牙网络代理访问
/// `POST /api/chat/watch-talk`，**彻底不依赖 iPhone 解锁或打开 App**，回复写进同一条虹夏主对话并直返手表！
@MainActor
final class WatchDirectClient: ObservableObject {
    static let shared = WatchDirectClient()
    private static let service = "org.hakoniwa.hibi.watch"
    private static let serverKey = "directServer"
    private static let sessionKey = "directSession"
    private static let apiKeyAccount = "directAPIKey"

    @Published private(set) var isConfigured: Bool = false
    @Published private(set) var isHealthDirectConfigured: Bool = false

    private let urlSession: URLSession
    private let fastSession: URLSession

    private init() {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 48
        cfg.timeoutIntervalForResource = 55
        cfg.httpShouldSetCookies = false
        cfg.waitsForConnectivity = false
        self.urlSession = URLSession(configuration: cfg)

        let fast = URLSessionConfiguration.ephemeral
        fast.urlCache = nil
        fast.timeoutIntervalForRequest = 14
        fast.timeoutIntervalForResource = 18
        fast.httpShouldSetCookies = false
        fast.waitsForConnectivity = false
        self.fastSession = URLSession(configuration: fast)
        refreshState()
    }

    func saveCredentials(server: String?, sessionToken: String?, apiKey: String? = nil) {
        if let server {
            let trimmed = server.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                Self.keychainSet(trimmed, for: Self.serverKey)
            }
        }
        if let sessionToken {
            let trimmed = sessionToken.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                Self.keychainSet(trimmed, for: Self.sessionKey)
            }
        }
        if let apiKey {
            let trimmed = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                Self.keychainSet(trimmed, for: Self.apiKeyAccount)
            }
        }
        refreshState()
    }

    private func refreshState() {
        let s = Self.keychainGet(Self.serverKey) ?? ""
        let tok = Self.keychainGet(Self.sessionKey) ?? ""
        let key = Self.keychainGet(Self.apiKeyAccount) ?? ""
        isConfigured = !s.isEmpty && !tok.isEmpty
        isHealthDirectConfigured = !s.isEmpty && (!key.isEmpty || !tok.isEmpty)
    }

    /// 手表直连推送健康增量样本到箱庭 `/api/connectors/apple-health`（不依赖 iPhone 解锁，优先长期 API Key）。
    func pushHealthMetrics(_ body: HealthBody) async -> Bool {
        guard isHealthDirectConfigured else { return false }
        guard let encoded = try? JSONEncoder().encode(body) else { return false }
        return await Self.withExpiringActivity(reason: "HakoniwaWatchHealth", maxSeconds: 18) {
            await self.postJSONDirect(path: "api/connectors/apple-health", payloadData: encoded)
        }
    }

    /// 手表直连推送贴身感知实时快照到箱庭 `/api/ingest`（source=watch, kind=watch_sensor）。
    func pushSensorSnapshot(_ snap: WatchSensorSnapshot) async -> Bool {
        guard isHealthDirectConfigured else { return false }
        struct SensorPayload: Encodable {
            let heart_rate: Int?
            let hrv_ms: Int?
            let steps_today: Int?
            let activity_state: String
            let ambient_db: Int?
            let captured_at: Double
        }
        struct SensorEnvelope: Encodable {
            let source: String
            let kind: String
            let urgency: String
            let payload: SensorPayload
        }
        let env = SensorEnvelope(
            source: "watch",
            kind: "watch_sensor",
            urgency: "quiet",
            payload: SensorPayload(
                heart_rate: snap.heartRate,
                hrv_ms: snap.hrvMs,
                steps_today: snap.stepsToday,
                activity_state: snap.activityState,
                ambient_db: snap.ambientDb,
                captured_at: snap.capturedAt
            )
        )
        guard let encoded = try? JSONEncoder().encode(env) else { return false }
        return await Self.withExpiringActivity(reason: "HakoniwaWatchSensor", maxSeconds: 15) {
            await self.postJSONDirect(path: "api/ingest", payloadData: encoded)
        }
    }

    private func postJSONDirect(path: String, payloadData: Data) async -> Bool {
        guard let req = buildRequest(
            path: path,
            queryItems: [],
            method: "POST",
            body: payloadData,
            contentType: "application/json",
            preferAPIKey: true
        ) else {
            return false
        }
        do {
            let (_, resp) = try await fastSession.data(for: req)
            guard let http = resp as? HTTPURLResponse else { return false }
            return (200..<300).contains(http.statusCode)
        } catch {
            return false
        }
    }

    func transcribe(_ audio: Data) async -> String? {
        struct Transcript: Decodable { let text: String }
        guard let req = buildRequest(path: "api/chat/transcribe", queryItems: [], method: "POST",
                                     body: audio, contentType: "audio/mp4"),
              let (data, response) = try? await fastSession.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(Transcript.self, from: data).text
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // 仅由用户显式保存，录音内容作为笔记而不是对话命令。
    func archive(_ entry: WristEntry, text: String) async throws {
        struct Receipt: Decodable { let ok: Bool }
        let body = "手表摘记 · \(entry.date.ISO8601Format())\n\(text)"
        guard !text.isEmpty, let req = buildRequest(path: "api/butler/notes/wrist-\(entry.id)",
            queryItems: [], method: "POST", body: try JSONEncoder().encode(["body": body]),
            contentType: "application/json") else { throw URLError(.userAuthenticationRequired) }
        let (data, response) = try await fastSession.data(for: req)
        guard (response as? HTTPURLResponse)?.statusCode == 200,
              try JSONDecoder().decode(Receipt.self, from: data).ok else { throw URLError(.badServerResponse) }
    }

    // 展开标记时才读取，不缓存全天行程和 OCR。
    func bookmarkClips(on date: Date) async throws -> [String: String] {
        struct Day: Decodable {
            struct Captures: Decodable {
                struct Clip: Decodable { let id: String; let clip: String? }
                let watch_bookmarks: [Clip]
            }
            let captures: Captures
        }
        let calendar = Calendar(identifier: .gregorian)
        let day = String(format: "%04d-%02d-%02d", calendar.component(.year, from: date),
                         calendar.component(.month, from: date), calendar.component(.day, from: date))
        guard var request = buildRequest(path: "api/life/state",
            queryItems: [.init(name: "include", value: "episodes"), .init(name: "day", value: day)],
            method: "GET", body: nil, contentType: nil) else { throw URLError(.userAuthenticationRequired) }
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await fastSession.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        let clips = try JSONDecoder().decode(Day.self, from: data).captures.watch_bookmarks
        return clips.reduce(into: [:]) { result, entry in result[entry.id] = entry.clip ?? "" }
    }

    func sendVoiceTalk(text: String, source: String, sensorSummary: String) async -> WatchDirectTalkResponse? {
        await Self.withExpiringActivity(reason: "HakoniwaWatchTalk") {
            await self.performSendVoiceTalk(text: text, source: source, sensorSummary: sensorSummary)
        }
    }

    private func performSendVoiceTalk(text: String, source: String, sensorSummary: String) async -> WatchDirectTalkResponse? {
        guard let req = buildRequest(
            path: "api/chat/watch-talk",
            queryItems: [
                URLQueryItem(name: "source", value: source),
                URLQueryItem(name: "sensor", value: String(sensorSummary.prefix(140))),
            ],
            method: "POST",
            body: try? JSONEncoder().encode(["text": text]),
            contentType: "application/json"
        ) else {
            return nil
        }
        do {
            let (data, response) = try await urlSession.data(for: req)
            guard let http = response as? HTTPURLResponse else { return nil }
            if http.statusCode == 401 || http.statusCode == 403 {
                return nil
            }
            guard (200..<300).contains(http.statusCode),
                  let parsed = try? JSONDecoder().decode(WatchDirectTalkResponse.self, from: data) else {
                return nil
            }
            if parsed.ok, parsed.status == "running", let mid = parsed.message_id, mid > 0 {
                return await pollForReply(messageID: mid, spoken: parsed.spoken)
            }
            return parsed
        } catch {
            return nil
        }
    }

    /// 借 watchOS 原生 `performExpiringActivity` 保住垂腕暗屏后短时间内的网络往返，确保直连请求在腕上收完答复。
    private static func withExpiringActivity<T: Sendable>(
        reason: String,
        maxSeconds: TimeInterval = 50,
        work: @escaping @Sendable () async -> T
    ) async -> T {
        let done = DispatchSemaphore(value: 0)
        ProcessInfo.processInfo.performExpiringActivity(withReason: reason) { expired in
            if expired {
                done.signal()
            } else {
                _ = done.wait(timeout: .now() + maxSeconds)
            }
        }
        defer { done.signal() }
        return await work()
    }

    private func pollForReply(messageID: Int, spoken: String?) async -> WatchDirectTalkResponse {
        let deadline = ContinuousClock.now + .seconds(21)
        for _ in 0..<6 {
            guard ContinuousClock.now + .seconds(3) < deadline else { break }
            do { try await Task.sleep(for: .seconds(3)) } catch { break }
            guard var req = buildRequest(
                path: "api/chat/watch-reply/\(messageID)",
                queryItems: [],
                method: "GET",
                body: nil,
                contentType: nil
            ) else { break }
            let remaining = ContinuousClock.now.duration(to: deadline).components.seconds
            guard remaining > 0 else { break }
            req.timeoutInterval = min(4, TimeInterval(remaining))
            if let (data, resp) = try? await fastSession.data(for: req),
               let http = resp as? HTTPURLResponse,
               (200..<300).contains(http.statusCode),
               let polled = try? JSONDecoder().decode(WatchDirectTalkResponse.self, from: data),
               polled.status != "streaming" && polled.status != "running" {
                return WatchDirectTalkResponse(
                    ok: polled.ok,
                    spoken: spoken,
                    status: polled.status,
                    message_id: messageID,
                    reply_id: polled.reply_id,
                    reply: polled.reply,
                    error: polled.error
                )
            }
        }
        return WatchDirectTalkResponse(
            ok: true,
            spoken: spoken,
            status: "running",
            message_id: messageID,
            reply_id: "msg-\(messageID)",
            reply: nil,
            error: nil
        )
    }

    private func buildRequest(
        path: String,
        queryItems: [URLQueryItem],
        method: String,
        body: Data?,
        contentType: String?,
        preferAPIKey: Bool = false
    ) -> URLRequest? {
        guard let serverRaw = Self.keychainGet(Self.serverKey),
              !serverRaw.isEmpty,
              let baseURL = URL(string: serverRaw) else {
            return nil
        }
        let apiKey = Self.keychainGet(Self.apiKeyAccount) ?? ""
        let token = Self.keychainGet(Self.sessionKey) ?? ""
        let useBearer = preferAPIKey && !apiKey.isEmpty
        guard useBearer || !token.isEmpty else {
            return nil
        }
        var originParts = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)
        originParts?.path = ""
        originParts?.query = nil
        originParts?.fragment = nil
        let origin = (originParts?.string ?? serverRaw).trimmingCharacters(in: CharacterSet(charactersIn: "/"))

        var comps = URLComponents(url: baseURL.appendingPathComponent(path), resolvingAgainstBaseURL: false)
        if !queryItems.isEmpty {
            comps?.queryItems = queryItems
        }
        guard let url = comps?.url else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.httpBody = body
        req.setValue("HakoniwaWatch/0.3", forHTTPHeaderField: "User-Agent")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if useBearer {
            req.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
        } else {
            req.setValue("hk_session=\(token)", forHTTPHeaderField: "Cookie")
        }
        if let contentType {
            req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    private static func keychainGet(_ account: String) -> String? {
        let q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else {
            return nil
        }
        return String(data: data, encoding: .utf8)
    }

    private static func keychainSet(_ value: String, for account: String) {
        let base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(base as CFDictionary)
        guard !value.isEmpty else { return }
        var add = base
        add[kSecValueData as String] = Data(value.utf8)
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(add as CFDictionary, nil)
    }
}

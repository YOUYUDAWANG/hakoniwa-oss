import Foundation

enum APIError: LocalizedError, Equatable {
    case notConfigured
    case http(Int, String)

    var errorDescription: String? {
        switch self {
        case .notConfigured: return "还没填「箱庭」的地址或 key（设置里填）"
        case let .http(code, body): return "「箱庭」回了 \(code)：\(body.prefix(200))"
        }
    }
}

/// 调「箱庭」感官连接器的接口：Bearer key，支持 JSON 与原音二进制直传。
struct APIClient {
    static let userAgent = "箱庭/0.2 (iPhone)"

    let server: URL
    let key: String
    let session: URLSession

    init(server: String, key: String, session: URLSession = .shared) throws {
        let trimmed = server.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty,
              let url = URL(string: trimmed),
              url.scheme == "https" || url.host == "localhost" || url.host == "127.0.0.1" else {
            throw APIError.notConfigured
        }
        self.server = url
        self.key = key
        self.session = session
    }

    /// 用应用里存着的地址和 key。后台被叫醒时没有界面那一套（AppModel），从这里拿；没配好返回 nil。
    static func saved(session: URLSession = .shared) -> APIClient? {
        let server = UserDefaults.standard.string(forKey: "server")
            ?? (Bundle.main.object(forInfoDictionaryKey: "HibiServer") as? String)
            ?? "https://hakoniwa.example.com"
        let key = Keychain.get("apiKey") ?? (Bundle.main.object(forInfoDictionaryKey: "HibiAPIKey") as? String) ?? ""
        return try? APIClient(server: server, key: key, session: session)
    }

    func get(_ path: String, timeout: TimeInterval = 30) async throws -> Data {
        var req = URLRequest(url: endpointURL(path))
        req.httpMethod = "GET"
        req.timeoutInterval = timeout
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, String(decoding: data, as: UTF8.self)) }
        return data
    }

    @discardableResult
    func post<T: Encodable>(_ path: String, _ body: T) async throws -> Data {
        var req = URLRequest(url: endpointURL(path))
        req.httpMethod = "POST"
        req.timeoutInterval = 60
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        req.httpBody = try JSONEncoder().encode(body)
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, String(decoding: data, as: UTF8.self)) }
        return data
    }

    @discardableResult
    func delete(_ path: String, timeout: TimeInterval = 30) async throws -> Data {
        var req = URLRequest(url: endpointURL(path))
        req.httpMethod = "DELETE"
        req.timeoutInterval = timeout
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, String(decoding: data, as: UTF8.self)) }
        return data
    }

    /// 原音二进制上传：`POST /api/connectors/voice-audio?id=...&device=...&started_at=...&ended_at=...&flagged=...&ext=.m4a`
    @discardableResult
    func uploadAudio(
        segment: Segment,
        fileURL: URL,
        ext: String = ".m4a",
        tz: TimeZone = .current
    ) async throws -> Data {
        let url = try VoiceAudioUploader.makeUploadURL(baseServer: server, segment: segment, ext: ext, tz: tz)
        let audioBytes = try Data(contentsOf: fileURL, options: [.mappedIfSafe])
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 120
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        req.httpBody = audioBytes
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, String(decoding: data, as: UTF8.self)) }
        return data
    }

    private func endpointURL(_ path: String) -> URL {
        let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
        if let qIdx = clean.firstIndex(of: "?") {
            let p = String(clean[..<qIdx])
            let q = String(clean[clean.index(after: qIdx)...])
            var comps = URLComponents(url: server.appendingPathComponent(p), resolvingAgainstBaseURL: false)
            comps?.percentEncodedQuery = q
            if let built = comps?.url { return built }
        }
        return server.appendingPathComponent(clean)
    }
}

import Foundation
import AVFoundation

enum MusicHTTPError: Error, CustomNSError, Equatable {
    case status(Int)
    case invalidResponse
    case invalidRedirect
    case noSession

    static let errorDomain = "Yinqi.MusicHTTP"

    var errorCode: Int {
        switch self {
        case .status(let status): status
        case .invalidResponse: -1
        case .invalidRedirect: -2
        case .noSession: -3
        }
    }
}

struct StreamTarget: Sendable {
    let url: URL
    let source: StreamSource
    let variant: StreamVariant
    let profile: StreamProfile
    let resolutionMS: Int
    let isMP4Indexed: Bool
    let mimeType: String?
    let cookie: HTTPCookie?

    init(url: URL, source: StreamSource, variant: StreamVariant, profile: StreamProfile,
         resolutionMS: Int, cookie: HTTPCookie? = nil, isMP4Indexed: Bool = false, mimeType: String? = nil) {
        self.url = url
        self.source = source
        self.variant = variant
        self.profile = profile
        self.resolutionMS = resolutionMS
        self.cookie = cookie
        self.isMP4Indexed = isMP4Indexed
        self.mimeType = mimeType
    }

    func assetOptions(for song: Song) -> [String: Any] {
        let normalizedMime = mimeType?.split(separator: ";").first
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        let isFlacAudio = song.format == "flac" || normalizedMime == "audio/flac" || normalizedMime == "audio/x-flac"
        let needsPreciseFlacTiming = isFlacAudio && variant == .original && !isMP4Indexed
            && url.pathExtension.lowercased() != "m4a" && url.pathExtension.lowercased() != "mp4"
        if source == .local {
            var options: [String: Any] = [:]
            if needsPreciseFlacTiming {
                options[AVURLAssetPreferPreciseDurationAndTimingKey] = true
            }
            return options
        }
        var options: [String: Any] = [AVURLAssetHTTPUserAgentKey: MusicHTTP.userAgent]
        if source == .hakoniwa, let cookie {
            options[AVURLAssetHTTPCookiesKey] = [cookie]
        }
        if needsPreciseFlacTiming {
            options[AVURLAssetPreferPreciseDurationAndTimingKey] = true
        }
        return options
    }
}

final class MusicHTTP {
    static let server = URL(string: "https://hakoniwa.example.com")!
    #if os(macOS)
    static let userAgent = "Yinqi/1.0 (Macintosh; macOS)"
    #else
    static let userAgent = "Yinqi/1.0 (iPhone; iOS)"
    #endif
    static let sessionCookieName = "hk_session"
    static var activeSessionCookieName: String {
        HakoniwaSharedSessionStore.shared.load()?.cookieName ?? sessionCookieName
    }

    let server: URL
    let session: URLSession
    let downloadSession: URLSession

    init(server: URL = MusicHTTP.server, configuration: URLSessionConfiguration = .ephemeral) {
        self.server = server
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.timeoutIntervalForRequest = 30
        configuration.timeoutIntervalForResource = 60
        self.session = URLSession(configuration: configuration, delegate: SameOriginRedirects(), delegateQueue: nil)

        let dlConfig = (configuration.copy() as? URLSessionConfiguration) ?? .ephemeral
        dlConfig.httpCookieStorage = nil
        dlConfig.httpShouldSetCookies = false
        dlConfig.urlCache = nil
        dlConfig.requestCachePolicy = .reloadIgnoringLocalCacheData
        dlConfig.timeoutIntervalForRequest = 30
        dlConfig.timeoutIntervalForResource = 300
        self.downloadSession = URLSession(configuration: dlConfig)
    }

    deinit {
        session.invalidateAndCancel()
        downloadSession.invalidateAndCancel()
    }

    func songs(offset: Int, size: Int = 100, seed: Int, token: String) async throws -> SongPage {
        let url = endpoint("songs", query: [
            "offset": String(offset), "size": String(size), "sort": "random", "seed": String(seed)
        ])
        let (data, _) = try await send(request(url, token: token))
        return try JSONDecoder().decode(SongPage.self, from: data)
    }

    func cover(_ id: String, size: Int, token: String) async throws -> Data {
        let url = endpoint("cover", id: id, query: ["size": String(size)])
        return try await send(request(url, token: token)).0
    }

    func resolve(_ id: String, profile: StreamProfile, token: String) async throws -> StreamTarget {
        let start = DispatchTime.now()
        let url = endpoint("stream", id: id, query: ["profile": profile.rawValue])
        var probe = request(url, token: token)
        probe.setValue("bytes=0-1", forHTTPHeaderField: "Range")
        let response = try await headers(for: probe)
        let elapsed = Int((DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds) / 1_000_000)
        let variant = response.value(forHTTPHeaderField: "X-Music-Variant")
            .flatMap(StreamVariant.init(rawValue:)) ?? .original
        let rawContentType = response.value(forHTTPHeaderField: "Content-Type")?
            .split(separator: ";").first.map { String($0).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        let suffixHeader = response.value(forHTTPHeaderField: "X-Music-Suffix")?
            .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let contentType: String? = {
            if let rawContentType, rawContentType.hasPrefix("audio/") {
                return rawContentType
            }
            switch suffixHeader {
            case "flac": return "audio/flac"
            case "mp3": return "audio/mpeg"
            case "m4a", "aac", "alac", "mp4": return "audio/mp4"
            case "wav": return "audio/wav"
            case "ogg", "opus": return "audio/ogg"
            case "aiff", "aif": return "audio/aiff"
            case "webm": return "audio/webm"
            default: return rawContentType
            }
        }()
        let isDirectBody = response.statusCode == 200 || response.statusCode == 206
        let isMP4Indexed = response.value(forHTTPHeaderField: "X-Music-Indexed") == "1"
            || (isDirectBody && contentType == "audio/mp4")

        switch response.statusCode {
        case 301, 302, 303, 307, 308:
            guard let location = response.value(forHTTPHeaderField: "Location"), !location.isEmpty,
                  let target = URL(string: location, relativeTo: url)?.absoluteURL,
                  target.scheme?.lowercased() == "https", let host = target.host, !host.isEmpty,
                  target.user == nil, target.password == nil else {
                throw MusicHTTPError.invalidRedirect
            }
            return StreamTarget(url: target, source: .direct, variant: variant, profile: profile,
                                resolutionMS: elapsed, isMP4Indexed: isMP4Indexed, mimeType: contentType)
        case 200, 206:
            // A host-only, secure cookie with scope limited to the stream route.
            let cookie = HTTPCookie(properties: [
                .originURL: server, .domain: server.host!, .path: "/api/music/stream/",
                .name: Self.activeSessionCookieName, .value: token, .secure: "TRUE"
            ])
            guard let cookie else { throw MusicHTTPError.noSession }
            return StreamTarget(url: url, source: .hakoniwa, variant: variant, profile: profile,
                                resolutionMS: elapsed, cookie: cookie, isMP4Indexed: isMP4Indexed, mimeType: contentType)
        default:
            throw MusicHTTPError.status(response.statusCode)
        }
    }

    struct LoginOptions: Decodable {
        struct Options: Decodable { let challenge: String }
        let challenge_id: String
        let options: Options
    }

    func loginOptions() async throws -> LoginOptions {
        let (data, _) = try await send(authRequest("options", body: Data("{}".utf8)))
        return try JSONDecoder().decode(LoginOptions.self, from: data)
    }

    func verify(challengeID: String, credential: [String: Any]) async throws -> String {
        let body = try JSONSerialization.data(withJSONObject: ["challenge_id": challengeID, "credential": credential])
        let (_, response) = try await send(authRequest("verify", body: body))
        let fields = Dictionary(response.allHeaderFields.map { ("\($0.key)", "\($0.value)") },
                                uniquingKeysWith: { _, last in last })
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: fields, for: server)
        guard let token = cookies.first(where: { $0.name == Self.sessionCookieName })?.value, !token.isEmpty else {
            throw MusicHTTPError.noSession
        }
        return token
    }

    private func authRequest(_ action: String, body: Data) -> URLRequest {
        var value = request(server.appending(path: "/api/auth/login/\(action)"))
        value.httpMethod = "POST"
        value.httpBody = body
        value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return value
    }

    func endpoint(_ name: String, id: String? = nil, query: [String: String] = [:]) -> URL {
        var url = server.appending(path: "/api/music/\(name)")
        if let id { url.append(component: id) }
        guard !query.isEmpty else { return url }
        return url.appending(queryItems: query.sorted(by: { $0.key < $1.key }).map {
            URLQueryItem(name: $0.key, value: $0.value)
        })
    }

    func request(_ url: URL, token: String? = nil, method: String = "GET", jsonBody: Data? = nil) -> URLRequest {
        var value = URLRequest(url: url)
        value.httpMethod = method
        value.httpShouldHandleCookies = false
        value.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        value.setValue(server.absoluteString, forHTTPHeaderField: "Origin")
        if let token { value.setValue("\(Self.activeSessionCookieName)=\(token)", forHTTPHeaderField: "Cookie") }
        if let jsonBody {
            value.httpBody = jsonBody
            value.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return value
    }

    /// 区分真实通行密钥会话失效（401 且无 Bearer challenge）与未上线接口落入服务端 MCP 兜底中间件返回的 401 Bearer。
    /// 音栖仅使用 hk_session Cookie 鉴权，携带 `WWW-Authenticate: Bearer` 的 401 等价于该接口在当前后端尚未上线（映射为 404），绝不能触发清除本机登录态。
    static func mappedStatusCode(for response: HTTPURLResponse) -> Int {
        guard response.statusCode == 401 else { return response.statusCode }
        let authHeader = response.value(forHTTPHeaderField: "WWW-Authenticate")?.lowercased() ?? ""
        if authHeader.contains("bearer") {
            return 404
        }
        return 401
    }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw MusicHTTPError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            throw MusicHTTPError.status(Self.mappedStatusCode(for: http))
        }
        return (data, http)
    }

    func get<T: Decodable>(
        _ path: String,
        id: String? = nil,
        query: [String: String] = [:],
        token: String,
        timeout: TimeInterval? = nil
    ) async throws -> T {
        var req = request(endpoint(path, id: id, query: query), token: token)
        if let timeout { req.timeoutInterval = timeout }
        let (data, _) = try await send(req)
        return try JSONDecoder().decode(T.self, from: data)
    }

    func post<T: Decodable>(
        _ path: String,
        id: String? = nil,
        query: [String: String] = [:],
        json: [String: Any] = [:],
        token: String,
        timeout: TimeInterval? = nil
    ) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: json)
        var req = request(endpoint(path, id: id, query: query), token: token, method: "POST", jsonBody: body)
        if let timeout { req.timeoutInterval = timeout }
        let (data, _) = try await send(req)
        return try JSONDecoder().decode(T.self, from: data)
    }

    func postVoid(
        _ path: String,
        id: String? = nil,
        json: [String: Any] = [:],
        token: String,
        timeout: TimeInterval? = nil
    ) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        var req = request(endpoint(path, id: id), token: token, method: "POST", jsonBody: body)
        if let timeout { req.timeoutInterval = timeout }
        _ = try await send(req)
    }

    /// Best-effort server session revocation on explicit user sign-out.
    func logout(token: String) async {
        guard !token.isEmpty else { return }
        let url = server.appending(path: "api/auth/logout")
        let req = request(url, token: token, method: "POST")
        _ = try? await session.data(for: req)
    }

    private func headers(for request: URLRequest) async throws -> HTTPURLResponse {
        let (responses, continuation) = AsyncThrowingStream<HTTPURLResponse, Error>.makeStream(bufferingPolicy: .bufferingNewest(1))
        let task = session.dataTask(with: request)
        // A task delegate cancels at headers even when the server ignores Range.
        task.delegate = HeaderProbe(continuation: continuation)
        return try await withTaskCancellationHandler {
            defer { task.cancel() }
            task.resume()
            var iterator = responses.makeAsyncIterator()
            guard let response = try await iterator.next() else { throw CancellationError() }
            try Task.checkCancellation()
            return response
        } onCancel: {
            task.cancel()
        }
    }
}

private final class SameOriginRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        guard let original = task.originalRequest?.url, let destination = request.url,
              destination.scheme == original.scheme, destination.host == original.host,
              destination.port == original.port else {
            task.cancel()
            completionHandler(nil)
            return
        }
        var redirected = request
        redirected.setValue(task.originalRequest?.value(forHTTPHeaderField: "Cookie"), forHTTPHeaderField: "Cookie")
        completionHandler(redirected)
    }
}

private final class HeaderProbe: NSObject, URLSessionDataDelegate {
    private let continuation: AsyncThrowingStream<HTTPURLResponse, Error>.Continuation

    init(continuation: AsyncThrowingStream<HTTPURLResponse, Error>.Continuation) {
        self.continuation = continuation
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
        continuation.yield(response)
        continuation.finish()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        completionHandler(.cancel)
        if let http = response as? HTTPURLResponse {
            continuation.yield(http)
            continuation.finish()
        } else {
            continuation.finish(throwing: MusicHTTPError.invalidResponse)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        continuation.finish(throwing: error ?? MusicHTTPError.invalidResponse)
    }
}

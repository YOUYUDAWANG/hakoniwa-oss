import Foundation
import Observation

@Observable
final class LifeClient {
    let server: URL
    let key: String
    private(set) var sessionID = UUID()
    @ObservationIgnored var sessionToken: String? {
        didSet { if oldValue != sessionToken { sessionID = UUID() } }
    }
    let session: URLSession

    var origin: String {
        var parts = URLComponents(url: server, resolvingAgainstBaseURL: false)
        parts?.path = ""
        parts?.query = nil
        parts?.fragment = nil
        return (parts?.string ?? server.absoluteString).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    var relyingParty: String { server.host ?? "" }

    init(server: String, key: String, sessionToken: String?, session: URLSession? = nil) throws {
        let trimmed = server.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              url.scheme == "https" || url.host == "localhost" || url.host == "127.0.0.1" else {
            throw LifeFailure.notConfigured
        }
        self.server = url
        self.key = key
        self.sessionToken = sessionToken.flatMap { $0.isEmpty ? nil : $0 }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 300
        config.httpShouldSetCookies = false
        self.session = session ?? URLSession(configuration: config)
    }

    #if os(macOS)
    static let userAgent = "Shuxi/1.0 (Macintosh; AppleWebKit/605.1.15)"
    #else
    static let userAgent = "Shuxi/1.0 (iPhone; AppleWebKit/605.1.15)"
    #endif

    func getData(_ path: String, owner: Bool) async throws -> Data {
        try await send(path, method: "GET", body: nil, owner: owner, accept: "*/*").0
    }

    func getMedia(_ path: String, owner: Bool, revalidate: Bool = false) async throws -> (data: Data, mime: String) {
        let (data, http) = try await send(path, method: "GET", body: nil, owner: owner, accept: "*/*", revalidate: revalidate)
        let rawMime = (http.value(forHTTPHeaderField: "Content-Type") ?? "")
            .split(separator: ";").first.map { $0.trimmingCharacters(in: .whitespaces).lowercased() } ?? ""
        return (data, rawMime)
    }

    func data(_ path: String, owner: Bool) async throws -> Data {
        try await getData(path, owner: owner)
    }

    func get<T: Decodable>(_ path: String, as type: T.Type, owner: Bool) async throws -> T {
        try await getWithRaw(path, as: type, owner: owner).value
    }

    func getWithRaw<T: Decodable>(_ path: String, as type: T.Type, owner: Bool, revalidate: Bool = false, timeout: TimeInterval? = nil) async throws -> (value: T, raw: Data) {
        let data = try await send(path, method: "GET", body: nil, owner: owner, revalidate: revalidate, timeout: timeout).0
        do { return (try LifeJSON.decode(type, from: data), data) } catch { throw LifeFailure.decode }
    }

    func post<T: Decodable>(_ path: String, json: Any, as type: T.Type, owner: Bool) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: json)
        let data = try await send(path, method: "POST", body: body, owner: owner).0
        do { return try LifeJSON.decode(type, from: data) } catch { throw LifeFailure.decode }
    }

    func postVoid(_ path: String, json: Any, owner: Bool) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        _ = try await send(path, method: "POST", body: body, owner: owner)
    }

    func patch<T: Decodable>(_ path: String, json: Any, as type: T.Type, owner: Bool) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: json)
        let data = try await send(path, method: "PATCH", body: body, owner: owner).0
        do { return try LifeJSON.decode(type, from: data) } catch { throw LifeFailure.decode }
    }

    func patchVoid(_ path: String, json: Any, owner: Bool) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        _ = try await send(path, method: "PATCH", body: body, owner: owner)
    }

    func put<T: Decodable>(_ path: String, json: Any, as type: T.Type, owner: Bool) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: json)
        let data = try await send(path, method: "PUT", body: body, owner: owner).0
        do { return try LifeJSON.decode(type, from: data) } catch { throw LifeFailure.decode }
    }

    func putVoid(_ path: String, json: Any, owner: Bool) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        _ = try await send(path, method: "PUT", body: body, owner: owner)
    }

    func putBinary<T: Decodable>(_ path: String, data: Data, mime: String = "application/octet-stream", as type: T.Type, owner: Bool = true) async throws -> T {
        let resp = try await send(path, method: "PUT", body: data, owner: owner, contentType: mime).0
        do { return try LifeJSON.decode(type, from: resp) } catch { throw LifeFailure.decode }
    }

    func postData(_ path: String, json: Any, owner: Bool = true, accept: String = "*/*") async throws -> (data: Data, mime: String) {
        let out = try await postDataWithHeaders(path, json: json, owner: owner, accept: accept)
        return (out.data, out.mime)
    }

    func postDataWithHeaders(_ path: String, json: Any, owner: Bool = true, accept: String = "*/*") async throws -> (data: Data, mime: String, headers: [String: String]) {
        let body = try JSONSerialization.data(withJSONObject: json)
        let (data, http) = try await send(path, method: "POST", body: body, owner: owner, accept: accept)
        let rawMime = (http.value(forHTTPHeaderField: "Content-Type") ?? "")
            .split(separator: ";").first.map { $0.trimmingCharacters(in: .whitespaces).lowercased() } ?? ""
        var headers: [String: String] = [:]
        for (k, v) in http.allHeaderFields {
            headers[String(describing: k).lowercased()] = String(describing: v)
        }
        return (data, rawMime, headers)
    }

    func deleteVoid(_ path: String, owner: Bool) async throws {
        _ = try await send(path, method: "DELETE", body: nil, owner: owner)
    }

    func delete<T: Decodable>(_ path: String, as type: T.Type, owner: Bool) async throws -> T {
        let (data, _) = try await send(path, method: "DELETE", body: nil, owner: owner)
        do { return try LifeJSON.decode(type, from: data) } catch { throw LifeFailure.decode }
    }

    func postMultipartFile<T: Decodable>(_ path: String, bodyFile: URL, boundary: String, as type: T.Type) async throws -> T {
        var request = try buildRequest(path, method: "POST", body: nil, owner: true)
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        let (data, response) = try await session.upload(for: request, fromFile: bodyFile)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else { throw LifeDetail.failure(code: status, body: data) }
        do { return try LifeJSON.decode(type, from: data) } catch { throw LifeFailure.decode }
    }

    func send(_ path: String, method: String, body: Data?, owner: Bool, anonymous: Bool = false, accept: String = "application/json", contentType: String = "application/json", revalidate: Bool = false, timeout: TimeInterval? = nil) async throws -> (Data, HTTPURLResponse) {
        var req = try buildRequest(path, method: method, body: body, owner: owner, anonymous: anonymous, accept: accept, contentType: body == nil ? nil : contentType)
        if let timeout {
            req.timeoutInterval = timeout
        }
        if revalidate {
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        }
        return try await deliver(req)
    }

    // 共读先在校验登录的同一执行段固定请求，不让异步任务用到切换后的会话。
    @MainActor
    func chatRead<T: Decodable>(_ path: String, as type: T.Type) async throws -> T {
        let request = try buildRequest(path, method: "GET", body: nil, owner: true)
        let (data, _) = try await deliver(request)
        return try LifeJSON.decode(type, from: data)
    }

    private func deliver(_ req: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else { throw LifeFailure.http(0, "") }
        guard (200..<300).contains(http.statusCode) else {
            throw LifeDetail.failure(code: http.statusCode, body: data)
        }
        return (data, http)
    }

    func buildRequest(_ path: String, method: String, body: Data?, owner: Bool, anonymous: Bool = false, accept: String = "application/json", contentType: String? = "application/json") throws -> URLRequest {
        let root = server.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let tail = path.hasPrefix("/") ? String(path.dropFirst()) : path
        guard let url = URL(string: root + "/" + tail) else { throw LifeFailure.notConfigured }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.httpBody = body
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue(accept, forHTTPHeaderField: "Accept")
        if body != nil, let contentType { req.setValue(contentType, forHTTPHeaderField: "Content-Type") }
        if anonymous { return req }
        let isLoopback = (url.host == "127.0.0.1" || url.host == "localhost")
        let cookieName = Keychain.sessionCookieName()
        if owner, let sessionToken {
            req.setValue("\(cookieName)=\(sessionToken)", forHTTPHeaderField: "Cookie")
        } else if !key.isEmpty {
            req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        } else if let sessionToken {
            req.setValue("\(cookieName)=\(sessionToken)", forHTTPHeaderField: "Cookie")
        } else if isLoopback {
            // 回环本地调试且未配置任何凭证时免额外凭证
        } else {
            throw LifeFailure.notConfigured
        }
        return req
    }
}

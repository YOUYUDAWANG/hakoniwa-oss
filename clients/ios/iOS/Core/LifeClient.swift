import Foundation

/// 箱庭的读写。本人会话优先；没有会话就用 key。录音和健康仍走原来的 APIClient，不跟着会话走。
final class LifeClient {
    let server: URL
    let key: String
    // 同一客户端也可重新登录。异步选图只需比较代号，不保留会话凭据。
    private(set) var sessionID = UUID()
    var sessionToken: String? {
        didSet { if sessionToken != oldValue { sessionID = UUID() } }
    }
    private let session: URLSession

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
        guard let url = URL(string: trimmed), url.scheme == "https" || url.host == "localhost" || url.host == "127.0.0.1" else {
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

    static let userAgent = "Hakoniwa/0.3 (iPhone; AppleWebKit/605.1.15)"

    func getData(_ path: String, owner: Bool) async throws -> Data {
        try await send(path, method: "GET", body: nil, owner: owner, accept: "*/*").0
    }

    /// 拉取带 MIME 类型响应头的二进制媒体（供无后缀 `/api/chat/files/<id>` 自动判别图片/动图/音频/视频/文档）。
    func getMedia(_ path: String, owner: Bool, revalidate: Bool = false) async throws -> (data: Data, mime: String) {
        let (data, http) = try await send(path, method: "GET", body: nil, owner: owner, accept: "*/*", revalidate: revalidate)
        let rawMime = (http.value(forHTTPHeaderField: "Content-Type") ?? "")
            .split(separator: ";").first.map { $0.trimmingCharacters(in: .whitespaces).lowercased() } ?? ""
        return (data, rawMime)
    }

    /// 构造带鉴权头的原生 AVURLAsset 流式播放目标（配合后端 HEAD + 206 Range 即点即播音视频）。
    func authenticatedMediaTarget(_ path: String, owner: Bool) throws -> (url: URL, headers: [String: String]) {
        let req = try buildRequest(path, method: "GET", body: nil, owner: owner, anonymous: false, accept: "*/*")
        guard let url = req.url else { throw LifeFailure.notConfigured }
        var headers: [String: String] = ["User-Agent": Self.userAgent]
        if let auth = req.value(forHTTPHeaderField: "Authorization") { headers["Authorization"] = auth }
        if let cookie = req.value(forHTTPHeaderField: "Cookie") { headers["Cookie"] = cookie }
        if let originVal = req.value(forHTTPHeaderField: "Origin") { headers["Origin"] = originVal }
        return (url, headers)
    }

    func data(_ path: String, owner: Bool) async throws -> Data {
        try await getData(path, owner: owner)
    }

    /// 播放地址。115 直链和这次请求的 User-Agent 绑在一起，所以跳转之后仍带同一个标识，但不把登录头交给别人的服务器。
    /// 在线曲目后端直接 200 流式转发（无 302），直接拼装认证请求交给 AVPlayer，避免探测时白拉一遍流。
    func streamTarget(_ path: String, owner: Bool) async throws -> MusicStreamTarget {
        let req = try buildRequest(path, method: "GET", body: nil, owner: owner, anonymous: false, accept: "*/*")
        let headers = ["User-Agent": Self.userAgent]
        if path.contains("online:") || path.contains("online%3A") || path.contains("online%3a") {
            var own = headers
            if let auth = req.value(forHTTPHeaderField: "Authorization") { own["Authorization"] = auth }
            if let cookie = req.value(forHTTPHeaderField: "Cookie") { own["Cookie"] = cookie }
            return MusicStreamTarget(url: req.url!, headers: own)
        }
        let stopper = RedirectStopper()
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.httpShouldSetCookies = false
        let probe = URLSession(configuration: config, delegate: stopper, delegateQueue: nil)
        defer { probe.invalidateAndCancel() }
        let (bytes, response) = try await probe.bytes(for: req)
        bytes.task.cancel()
        guard let http = response as? HTTPURLResponse else { throw LifeFailure.http(0, "") }
        guard let target = MusicStreamTarget.resolve(status: http.statusCode, location: http.value(forHTTPHeaderField: "Location"), original: req.url!, headers: headers, auth: req.value(forHTTPHeaderField: "Authorization"), cookie: req.value(forHTTPHeaderField: "Cookie")) else {
            throw LifeFailure.http(http.statusCode, "这首放不了")
        }
        return target
    }

    func get<T: Decodable>(_ path: String, as type: T.Type, owner: Bool) async throws -> T {
        try await getWithRaw(path, as: type, owner: owner).value
    }

    func getWithRaw<T: Decodable>(_ path: String, as type: T.Type, owner: Bool, revalidate: Bool = false) async throws -> (value: T, raw: Data) {
        let data = try await send(path, method: "GET", body: nil, owner: owner, revalidate: revalidate).0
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

    func postDataWithHeaders(
        _ path: String,
        json: Any,
        owner: Bool = true,
        accept: String = "*/*"
    ) async throws -> (data: Data, mime: String, headers: [String: String]) {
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

    /// 原始二进制上传（供发照片/文件给虹夏 POST /api/chat/files?name=...）。
    @MainActor
    func uploadBinary(_ path: String, data: Data, mime: String = "application/octet-stream", owner: Bool = true) async throws -> ChatUploadedFile {
        // 和附件归属校验在同一主执行器封好请求，不能换到后台后再读取新登录态。
        let request = try buildRequest(path, method: "POST", body: data, owner: owner, contentType: mime)
        let resp = try await deliver(request, path: path).0
        do {
            return try LifeJSON.decode(ChatFileUploadEnvelope.self, from: resp).file
        } catch {
            throw LifeFailure.decode
        }
    }

    /// 通用二进制 POST 并解码 JSON 响应（供手表短语音云端兜底转写 POST /api/chat/transcribe）。
    func postBinary<T: Decodable>(_ path: String, data: Data, mime: String = "application/octet-stream", as type: T.Type, owner: Bool = true) async throws -> T {
        let resp = try await send(path, method: "POST", body: data, owner: owner, contentType: mime).0
        do {
            return try LifeJSON.decode(type, from: resp)
        } catch {
            throw LifeFailure.decode
        }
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

    /// 登录不带 key，也不带旧会话。成功后把 hk_session 留下来。
    func login(challengeID: String, credential: [String: Any]) async throws {
        let body = try JSONSerialization.data(withJSONObject: ["challenge_id": challengeID, "credential": credential])
        let (_, response) = try await send("api/auth/login/verify", method: "POST", body: body, owner: false, anonymous: true)
        let fields = Dictionary(response.allHeaderFields.map { ("\($0.key)", "\($0.value)") }, uniquingKeysWith: { _, last in last })
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: fields, for: server)
        guard let token = cookies.first(where: { $0.name == "hk_session" })?.value, !token.isEmpty else {
            throw LifeFailure.noSession
        }
        await MainActor.run { self.sessionToken = token }
    }

    func loginOptions() async throws -> (id: String, challenge: Data) {
        let (data, _) = try await send("api/auth/login/options", method: "POST", body: Data("{}".utf8), owner: false, anonymous: true)
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = obj["challenge_id"] as? String,
              let options = obj["options"] as? [String: Any],
              let challengeText = options["challenge"] as? String,
              let challenge = Base64URL.decode(challengeText) else {
            throw LifeFailure.decode
        }
        return (id, challenge)
    }

    /// 新版 /api/chat/* SSE 事件流（保留空行切帧，解析 start / nijika / done / error / title，忽略 : keepalive）。
    func streamChat(_ path: String, method: String = "POST", json: Any? = nil, owner: Bool = true) -> AsyncThrowingStream<ChatSSEFrame, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let body = try json.map { try JSONSerialization.data(withJSONObject: $0) }
                    let req = try self.buildRequest(
                        path,
                        method: method,
                        body: body,
                        owner: owner,
                        anonymous: false,
                        accept: "text/event-stream",
                        contentType: body == nil ? nil : "application/json"
                    )
                    let (bytes, response) = try await self.session.bytes(for: req)
                    let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                    guard (200..<300).contains(code) else {
                        var errBytes = Data()
                        for try await b in bytes.prefix(2048) { errBytes.append(b) }
                        throw LifeFailure.http(code, LifeDetail.message(code: code, body: errBytes))
                    }
                    var parser = SSEParser()
                    var lineBuffer = Data()
                    for try await byte in bytes {
                        if byte == 0x0A {
                            let line = String(decoding: lineBuffer, as: UTF8.self)
                            lineBuffer.removeAll(keepingCapacity: true)
                            if let ev = parser.consume(line), let frame = try ChatSSEDecoder.decode(ev) {
                                continuation.yield(frame)
                            }
                        } else if byte != 0x0D {
                            lineBuffer.append(byte)
                        }
                    }
                    if !lineBuffer.isEmpty {
                        let tail = String(decoding: lineBuffer, as: UTF8.self)
                        _ = parser.consume(tail)
                    }
                    if let ev = parser.consume(""), let frame = try ChatSSEDecoder.decode(ev) {
                        continuation.yield(frame)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// 通用 Owner SSE 流（供 /api/t3/threads/{id}/stream 等实时状态订阅复用）。
    func streamSSE(_ path: String, owner: Bool = true) -> AsyncThrowingStream<SSEEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try self.buildRequest(
                        path,
                        method: "GET",
                        body: nil,
                        owner: owner,
                        anonymous: false,
                        accept: "text/event-stream",
                        contentType: nil
                    )
                    let (bytes, response) = try await self.session.bytes(for: req)
                    let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                    guard (200..<300).contains(code) else {
                        var errBytes = Data()
                        for try await b in bytes.prefix(2048) { errBytes.append(b) }
                        throw LifeFailure.http(code, LifeDetail.message(code: code, body: errBytes))
                    }
                    var parser = SSEParser()
                    var lineBuffer = Data()
                    for try await byte in bytes {
                        if byte == 0x0A {
                            let line = String(decoding: lineBuffer, as: UTF8.self)
                            lineBuffer.removeAll(keepingCapacity: true)
                            if let ev = parser.consume(line) {
                                continuation.yield(ev)
                            }
                        } else if byte != 0x0D {
                            lineBuffer.append(byte)
                        }
                    }
                    if !lineBuffer.isEmpty {
                        let tail = String(decoding: lineBuffer, as: UTF8.self)
                        _ = parser.consume(tail)
                    }
                    if let ev = parser.consume("") {
                        continuation.yield(ev)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func send(_ path: String, method: String, body: Data?, owner: Bool, anonymous: Bool = false, accept: String = "application/json", contentType: String = "application/json", revalidate: Bool = false) async throws -> (Data, HTTPURLResponse) {
        var req = try buildRequest(path, method: method, body: body, owner: owner, anonymous: anonymous, accept: accept, contentType: body == nil ? nil : contentType)
        if revalidate {
            // ephemeral 仍有内存缓存。旧版 immutable 响应不能替代本次鉴权。
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        }
        return try await deliver(req, path: path)
    }

    private func deliver(_ req: URLRequest, path: String) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else { throw LifeFailure.http(0, "") }
        guard (200..<300).contains(http.statusCode) else {
            throw LifeDetail.failure(code: http.statusCode, body: data, isT3Start: path == "api/t3/threads/start")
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
        if body != nil, let contentType {
            req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        }
        if anonymous { return req }
        let isLoopback = (url.host == "127.0.0.1" || url.host == "localhost")
        let cookieName = Keychain.sessionCookieName()
        if owner, let sessionToken {
            req.setValue("\(cookieName)=\(sessionToken)", forHTTPHeaderField: "Cookie")
        } else if isLoopback, sessionToken == nil {
            // 本机回环 dev_owner 预览时不附带线上设备 Bearer key，避免遮蔽本机本人身份
        } else if !key.isEmpty {
            req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        } else if let sessionToken {
            req.setValue("\(cookieName)=\(sessionToken)", forHTTPHeaderField: "Cookie")
        } else {
            throw LifeFailure.notConfigured
        }
        return req
    }
}

struct MusicStreamTarget: Equatable {
    var url: URL
    var headers: [String: String]

    static func resolve(status: Int, location: String?, original: URL, headers: [String: String], auth: String?, cookie: String?) -> MusicStreamTarget? {
        if (300..<400).contains(status), let location, let url = URL(string: location, relativeTo: original)?.absoluteURL,
           url.scheme == "https" || url.host == "127.0.0.1" || url.host == "localhost" {
            return MusicStreamTarget(url: url, headers: headers)
        }
        if (200..<300).contains(status) {
            var own = headers
            if let auth { own["Authorization"] = auth }
            if let cookie { own["Cookie"] = cookie }
            return MusicStreamTarget(url: original, headers: own)
        }
        return nil
    }
}

private final class RedirectStopper: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest) async -> URLRequest? {
        nil
    }
}

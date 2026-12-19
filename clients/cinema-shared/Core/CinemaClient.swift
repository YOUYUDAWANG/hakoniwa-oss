import Foundation
import Observation
import SDWebImage

/// 影厅 macOS 独立客户端网络层：直连箱庭 `/api/cinema/*` 与 `/api/chat/*`，并同步凭据给 SDWebImage 缓存加载剧照/海报。
@Observable
final class CinemaClient {
    let server: URL
    let key: String
    private(set) var sessionID = UUID()
    @ObservationIgnored var sessionToken: String? {
        didSet {
            if oldValue != sessionToken {
                sessionID = UUID()
                syncImageAuth()
            }
        }
    }
    let session: URLSession

    #if os(iOS)
    static let userAgent = "HakoniwaCinema/1.1 (iPhone; iOS)"
    #else
    static let userAgent = "HakoniwaCinema/1.1 (Macintosh; macOS)"
    #endif
    private static var cacheConfigured = false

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
            throw CinemaFailure.notConfigured
        }
        self.server = url
        self.key = key.trimmingCharacters(in: .whitespacesAndNewlines)
        self.sessionToken = sessionToken.flatMap { $0.isEmpty ? nil : $0 }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.httpShouldSetCookies = false
        self.session = session ?? URLSession(configuration: config)
        syncImageAuth()
    }

    /// 解析后端返回的相对路径（如 `/api/cinema/img/...`）或外部绝对 URL（如 Bangumi 封面）。
    func resolveURL(_ raw: String?) -> URL? {
        guard let raw else { return nil }
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return nil }
        if s.hasPrefix("https://") || s.hasPrefix("http://") {
            return URL(string: s)
        }
        let root = server.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let tail = s.hasPrefix("/") ? s : "/" + s
        return URL(string: root + tail)
    }

    /// 为同源 `/api/cinema/stream/*` 代理播放构造 mpv `http-header-fields` 鉴权头（仅匹配当前箱庭域，绝不向第三方 CDN 泄密）。
    func mpvAuthHeaderFields(for rawURL: String) -> String? {
        guard let url = URL(string: rawURL),
              url.host?.lowercased() == server.host?.lowercased() else { return nil }
        var fields: [String] = ["Origin: \(origin)", "User-Agent: \(Self.userAgent)"]
        if let token = sessionToken, !token.isEmpty {
            fields.append("Cookie: \(CinemaKeychain.sessionCookieName())=\(token)")
        } else if !key.isEmpty {
            fields.append("Authorization: Bearer \(key)")
        }
        return fields.joined(separator: ",")
    }

    /// 让 SDWebImage 请求 `/api/cinema/img/*` 时自动带上认证头/Cookie（仅对当前箱庭域生效），并配置合理内存与磁盘缓存上限。
    func syncImageAuth() {
        Self.configureImageCacheIfNeeded()
        let targetHost = server.host?.lowercased()
        let token = sessionToken
        let apiKey = key
        let orig = origin
        SDWebImageDownloader.shared.requestModifier = SDWebImageDownloaderRequestModifier { request in
            guard let url = request.url, url.host?.lowercased() == targetHost else { return request }
            var req = request
            req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
            req.setValue(orig, forHTTPHeaderField: "Origin")
            if let token, !token.isEmpty {
                req.setValue("\(CinemaKeychain.sessionCookieName())=\(token)", forHTTPHeaderField: "Cookie")
            } else if !apiKey.isEmpty {
                req.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
            }
            return req
        }
        CinemaImageBridge.shared.resolver = { [weak self] path in
            self?.resolveURL(path)
        }
    }

    /// 退出登录时立即吊销 SDWebImage 下载器凭据、URL 解析器并清空图片缓存，防止跨账号/跨服串图或凭据残留。
    static func clearImageAuth() {
        SDWebImageDownloader.shared.requestModifier = nil
        CinemaImageBridge.shared.resolver = nil
        SDImageCache.shared.clearMemory()
        SDImageCache.shared.clearDisk(onCompletion: nil)
        #if os(macOS)
        CinemaImageLoader.clearFastCache()
        #elseif os(iOS)
        CinemaIOSImageLoader.clearFastCache()
        #endif
    }

    private static func configureImageCacheIfNeeded() {
        guard !cacheConfigured else { return }
        cacheConfigured = true
        let cfg = SDImageCache.shared.config
        #if os(iOS)
        cfg.maxMemoryCost = 48 * 1024 * 1024     // 48 MiB 移动端内存上限（给 libmpv + MoltenVK 留足安全余量）
        cfg.maxMemoryCount = 80
        cfg.maxDiskSize = 256 * 1024 * 1024      // 256 MiB 磁盘缓存
        #else
        cfg.maxMemoryCost = 96 * 1024 * 1024     // 96 MiB 内存上限（搭配 CinemaImageLoader 金属纹理池，控总占用不虚高）
        cfg.maxMemoryCount = 140
        cfg.maxDiskSize = 512 * 1024 * 1024      // 512 MiB 磁盘缓存
        #endif
        cfg.maxDiskAge = 14 * 24 * 3600
        // 对照 tsukimi 图片调度不变量：限制并发 + LIFO 后进先出，甩屏停下时当前视口海报优先出图
        SDWebImageDownloader.shared.config.maxConcurrentDownloads = 8
        SDWebImageDownloader.shared.config.executionOrder = .lifoExecutionOrder
        // 缓存键保留完整 host + port + path + query，避免多服务器或多端口同路径串图
        SDWebImageManager.shared.cacheKeyFilter = SDWebImageCacheKeyFilter { url in
            guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
                return url.absoluteString
            }
            let hostPort = [comps.host?.lowercased(), comps.port.map(String.init)].compactMap { $0 }.joined(separator: ":")
            let q = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
            return "cinema-img:\(hostPort)\(comps.path)\(q)"
        }
    }

    func get<T: Decodable>(_ path: String, as type: T.Type, owner: Bool = false, extraHeaders: [String: String] = [:]) async throws -> T {
        let (data, _) = try await send(path, method: "GET", body: nil, owner: owner, extraHeaders: extraHeaders)
        do {
            return try CinemaJSON.decode(type, from: data)
        } catch {
            throw CinemaFailure.decode(error.localizedDescription)
        }
    }

    func getText(_ path: String, owner: Bool = false) async throws -> String {
        let (data, _) = try await send(path, method: "GET", body: nil, owner: owner, accept: "*/*")
        return String(decoding: data, as: UTF8.self)
    }

    func post<T: Decodable>(_ path: String, json: Any, as type: T.Type, owner: Bool = true) async throws -> T {
        let body = try JSONSerialization.data(withJSONObject: json)
        let (data, _) = try await send(path, method: "POST", body: body, owner: owner)
        do {
            return try CinemaJSON.decode(type, from: data)
        } catch {
            throw CinemaFailure.decode(error.localizedDescription)
        }
    }

    func postVoid(_ path: String, json: Any, owner: Bool = true) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        _ = try await send(path, method: "POST", body: body, owner: owner)
    }

    func send(
        _ path: String,
        method: String,
        body: Data?,
        owner: Bool,
        anonymous: Bool = false,
        accept: String = "application/json",
        contentType: String = "application/json",
        extraHeaders: [String: String] = [:]
    ) async throws -> (Data, HTTPURLResponse) {
        var req = try buildRequest(
            path,
            method: method,
            body: body,
            owner: owner,
            anonymous: anonymous,
            accept: accept,
            contentType: body == nil ? nil : contentType
        )
        for (k, v) in extraHeaders {
            req.setValue(v, forHTTPHeaderField: k)
        }
        return try await deliver(req)
    }

    @MainActor
    func chatRead<T: Decodable>(_ path: String, as type: T.Type) async throws -> T {
        let request = try buildRequest(path, method: "GET", body: nil, owner: true)
        let (data, _) = try await deliver(request)
        return try CinemaJSON.decode(type, from: data)
    }

    /// 仅对非鉴权业务接口被 MCP 兜底拦截（带 `WWW-Authenticate: Bearer realm="mcp"`）映射为 404；
    /// `api/me`、`api/auth/*` 或普通会话失效的 401 一律原样保留 401，绝不遮蔽登录过期。
    static func mappedStatusCode(for http: HTTPURLResponse, requestPath: String = "") -> Int {
        let normalized = requestPath.trimmingCharacters(in: CharacterSet(charactersIn: "/")).lowercased()
        let isAuthEndpoint = normalized == "api/me" || normalized.hasPrefix("api/auth/")
        if !isAuthEndpoint,
           http.statusCode == 401,
           let www = http.value(forHTTPHeaderField: "WWW-Authenticate"),
           www.localizedCaseInsensitiveContains("Bearer"),
           www.localizedCaseInsensitiveContains("mcp") {
            return 404
        }
        return http.statusCode
    }

    private func deliver(_ req: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else { throw CinemaFailure.http(0, "") }
        let path = req.url?.path ?? ""
        let code = Self.mappedStatusCode(for: http, requestPath: path)
        guard (200..<300).contains(code) else {
            throw CinemaErrorDetail.failure(code: code, body: data)
        }
        return (data, http)
    }

    func buildRequest(
        _ path: String,
        method: String,
        body: Data?,
        owner: Bool,
        anonymous: Bool = false,
        accept: String = "application/json",
        contentType: String? = "application/json"
    ) throws -> URLRequest {
        let root = server.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let tail = path.hasPrefix("/") ? String(path.dropFirst()) : path
        guard let url = URL(string: root + "/" + tail) else { throw CinemaFailure.notConfigured }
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
        if let sessionToken, !sessionToken.isEmpty {
            req.setValue("\(CinemaKeychain.sessionCookieName())=\(sessionToken)", forHTTPHeaderField: "Cookie")
        } else if isLoopback, key.isEmpty {
            // 回环本地调试免额外凭证
        } else if !key.isEmpty {
            req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        } else {
            throw CinemaFailure.notConfigured
        }
        return req
    }
}

/// 供现成的 AppKit 播放器组件（CinemaPlayerView / CinemaPlayerComponents）解析剧照 URL，零反向依赖。
final class CinemaImageBridge {
    static let shared = CinemaImageBridge()
    var resolver: ((String) -> URL?)?

    func url(_ raw: String) -> URL? {
        if let u = resolver?(raw) { return u }
        return URL(string: raw)
    }
}

/// 首页片库本地快照缓存：冷启动秒开上次继续观看与片库分类，后台再静默联网对账。
enum CinemaHomeSnapshotCache {
    private static func fileURL(for server: String) -> URL? {
        guard let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else {
            return nil
        }
        let dir = base.appendingPathComponent("HakoniwaCinema", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let host = URL(string: server)?.host ?? "default"
        let safe = host.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return dir.appendingPathComponent("home-snapshot-\(safe).json")
    }

    private static let ioQueue = DispatchQueue(label: "org.hakoniwa.cinema.home-snapshot", qos: .utility)

    static func load(server: String) -> CinemaHomeResponse? {
        ioQueue.sync {
            guard let url = fileURL(for: server),
                  let data = try? Data(contentsOf: url) else { return nil }
            return try? CinemaJSON.decode(CinemaHomeResponse.self, from: data)
        }
    }

    static func save(_ home: CinemaHomeResponse, server: String) {
        ioQueue.async {
            guard var url = fileURL(for: server) else { return }
            let enc = JSONEncoder()
            enc.keyEncodingStrategy = .convertToSnakeCase
            guard let data = try? enc.encode(home) else { return }
            try? data.write(to: url, options: .atomic)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try? url.setResourceValues(values)
        }
    }

    private static func meFileURL(for server: String) -> URL? {
        guard let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else {
            return nil
        }
        let dir = base.appendingPathComponent("HakoniwaCinema", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let host = URL(string: server)?.host ?? "default"
        let safe = host.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return dir.appendingPathComponent("me-snapshot-\(safe).json")
    }

    static func loadMe(server: String) -> CinemaMe? {
        ioQueue.sync {
            guard let url = meFileURL(for: server),
                  let data = try? Data(contentsOf: url) else { return nil }
            return try? CinemaJSON.decode(CinemaMe.self, from: data)
        }
    }

    static func saveMe(_ me: CinemaMe, server: String) {
        ioQueue.async {
            guard var url = meFileURL(for: server) else { return }
            let enc = JSONEncoder()
            enc.keyEncodingStrategy = .convertToSnakeCase
            guard let data = try? enc.encode(me) else { return }
            try? data.write(to: url, options: .atomic)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try? url.setResourceValues(values)
        }
    }

    static func clear(server: String) {
        ioQueue.sync {
            if let url = fileURL(for: server) {
                try? FileManager.default.removeItem(at: url)
            }
            if let meURL = meFileURL(for: server) {
                try? FileManager.default.removeItem(at: meURL)
            }
        }
    }
}

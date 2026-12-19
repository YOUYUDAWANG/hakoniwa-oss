import Foundation
import WebKit

/// 箱庭 Mac 2.0 统一认证网络协调器（供刘海幕布、实时通话、ADHD 专注胶囊与封面加载共享）：
/// 1. 严格精确同源校验（仅 HTTPS 可信源或本机调试 loopback），绝不把会话 Cookie 带给第三方域或子域；
/// 2. 所有写请求（POST/PUT/PATCH/DELETE）统一附带精确同源 `Origin` 与 `Referer`，满足后端 `http_core.same_origin` 守卫；
/// 3. 自定义重定向拦截器，禁止跨域跳转携带 Cookie/Authorization；
/// 4. 独立 `anonymousSession` 专供跨源专辑封面等公开资源下载，杜绝 Cookie 外泄。
final class HakoniwaAPIClient: NSObject {
    static let shared = HakoniwaAPIClient()

    let serverBase: URL
    let originHeaderValue: String
    let session: URLSession
    let anonymousSession: URLSession
    private let streamSession: URLSession
    private let streamDelegate: StreamingDataDelegate

    private let cookieLock = NSLock()
    private var syncedCookies: [HTTPCookie] = []
    private var _suppressSharedSSOFallback = false
    private let redirectDelegate: OriginGuardRedirectDelegate

    var suppressSharedSSOFallback: Bool {
        get { cookieLock.withLock { _suppressSharedSSOFallback } }
        set { cookieLock.withLock { _suppressSharedSSOFallback = newValue } }
    }

    private override init() {
        let raw = ProcessInfo.processInfo.environment["HAKONIWA_SERVER"] ?? HakoniwaSharedSession.defaultServerURL
        let base = URL(string: HakoniwaSharedSession.normalizeServer(raw))
            ?? URL(string: HakoniwaSharedSession.defaultServerURL)!
        self.serverBase = base

        var origin = "\(base.scheme ?? "https")://\(base.host ?? "hakoniwa.example.com")"
        if let port = base.port {
            origin += ":\(port)"
        }
        self.originHeaderValue = origin

        let guardDel = OriginGuardRedirectDelegate(trustedBase: base)
        self.redirectDelegate = guardDel

        let authCfg = URLSessionConfiguration.ephemeral
        authCfg.httpShouldSetCookies = false
        authCfg.httpCookieAcceptPolicy = .never
        authCfg.httpCookieStorage = nil
        authCfg.urlCache = nil
        authCfg.timeoutIntervalForRequest = 30
        authCfg.timeoutIntervalForResource = 300
        self.session = URLSession(configuration: authCfg, delegate: guardDel, delegateQueue: nil)

        let streamDel = StreamingDataDelegate(trustedBase: base)
        self.streamDelegate = streamDel
        self.streamSession = URLSession(configuration: authCfg, delegate: streamDel, delegateQueue: nil)

        let anonCfg = URLSessionConfiguration.ephemeral
        anonCfg.httpShouldSetCookies = false
        anonCfg.httpCookieAcceptPolicy = .never
        anonCfg.httpCookieStorage = nil
        anonCfg.timeoutIntervalForRequest = 15
        self.anonymousSession = URLSession(configuration: anonCfg)

        super.init()
    }

    // MARK: - 精确来源校验

    func isTrustedOrigin(_ url: URL?) -> Bool {
        Self.matchesExactOrigin(url, trustedBase: serverBase)
    }

    static func matchesExactOrigin(_ url: URL?, trustedBase: URL) -> Bool {
        guard let url,
              let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased(),
              let baseScheme = trustedBase.scheme?.lowercased(),
              let baseHost = trustedBase.host?.lowercased() else {
            return false
        }
        let isLocalLoopback = (host == "127.0.0.1" || host == "localhost")
        guard scheme == "https" || (scheme == "http" && isLocalLoopback) else {
            return false
        }
        guard scheme == baseScheme, host == baseHost else {
            return false
        }
        let p1 = url.port ?? (scheme == "https" ? 443 : 80)
        let p2 = trustedBase.port ?? (baseScheme == "https" ? 443 : 80)
        return p1 == p2
    }

    private func cookieMatchesTrustedHost(_ cookie: HTTPCookie) -> Bool {
        guard let baseHost = serverBase.host?.lowercased() else { return false }
        let d = cookie.domain.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
        return d == baseHost
    }

    // MARK: - 会话 Cookie 同步（从 WKWebView 与共享 SSO）

    @MainActor
    func syncCookies(from webView: WKWebView) async {
        let all = await webView.configuration.websiteDataStore.httpCookieStore.allCookies()
        let trusted = all.filter { cookieMatchesTrustedHost($0) }
        cookieLock.withLock {
            self.syncedCookies = trusted
            let sessionNames: Set<String> = [HakoniwaSharedSession.defaultCookieName, HakoniwaSharedSession.oidcCookieName]
            if trusted.contains(where: { sessionNames.contains($0.name) && !$0.value.isEmpty }) {
                self._suppressSharedSSOFallback = false
            }
        }
    }

    func updateSyncedSessionCookie(name: String, value: String) {
        guard let host = serverBase.host else { return }
        var props: [HTTPCookiePropertyKey: Any] = [
            .domain: host,
            .path: "/",
            .name: name,
            .value: value,
            .version: 0,
            HTTPCookiePropertyKey("HttpOnly"): true,
        ]
        if serverBase.scheme?.lowercased() == "https" {
            props[.secure] = "TRUE"
        }
        guard let cookie = HTTPCookie(properties: props) else { return }
        cookieLock.withLock {
            self.syncedCookies.removeAll { $0.name == name }
            self.syncedCookies.append(cookie)
            self._suppressSharedSSOFallback = false
        }
    }

    func clearSyncedCookies(suppressFallback: Bool = false) {
        cookieLock.withLock {
            self.syncedCookies.removeAll()
            if suppressFallback {
                self._suppressSharedSSOFallback = true
            }
        }
    }

    private func resolvedCookieHeader() -> String? {
        let (current, suppressed) = cookieLock.withLock { (self.syncedCookies, self._suppressSharedSSOFallback) }
        let sessionNames: Set<String> = [HakoniwaSharedSession.defaultCookieName, HakoniwaSharedSession.oidcCookieName]
        if current.contains(where: { sessionNames.contains($0.name) && !$0.value.isEmpty }) {
            return HTTPCookie.requestHeaderFields(with: current)["Cookie"]
        }
        guard !suppressed else { return nil }
        if case let .found(shared) = HakoniwaSharedSessionStore.shared.loadWithStatus(matchingServer: serverBase.absoluteString) {
            return shared.cookieHeaderValue
        }
        return HTTPCookie.requestHeaderFields(with: current)["Cookie"]
    }

    private var envAPIKey: String? {
        if let env = ProcessInfo.processInfo.environment["HAKONIWA_API_KEY"], !env.isEmpty {
            return env
        }
        let saved = UserDefaults.standard.string(forKey: "hakoniwa.apiKey")
        return (saved?.isEmpty == false) ? saved : nil
    }

    // MARK: - 构造可信请求

    func resolvedURL(path: String) -> URL? {
        let cleaned = path.hasPrefix("/") ? String(path.dropFirst()) : path
        guard let url = URL(string: cleaned, relativeTo: serverBase)?.absoluteURL,
              isTrustedOrigin(url) else {
            return nil
        }
        return url
    }

    func makeRequest(
        path: String,
        method: String = "GET",
        jsonBody: [String: Any]? = nil,
        rawBody: Data? = nil,
        contentType: String? = nil,
        accept: String? = nil,
        timeout: TimeInterval = 25
    ) -> URLRequest? {
        guard let url = resolvedURL(path: path) else { return nil }
        return makeRequest(
            url: url,
            method: method,
            jsonBody: jsonBody,
            rawBody: rawBody,
            contentType: contentType,
            accept: accept,
            timeout: timeout
        )
    }

    func makeRequest(
        url: URL,
        method: String = "GET",
        jsonBody: [String: Any]? = nil,
        rawBody: Data? = nil,
        contentType: String? = nil,
        accept: String? = nil,
        timeout: TimeInterval = 25
    ) -> URLRequest? {
        guard isTrustedOrigin(url) else { return nil }
        let upper = method.uppercased()
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        req.httpMethod = upper
        req.setValue("HakoniwaMac/2.0", forHTTPHeaderField: "User-Agent")
        if let accept {
            req.setValue(accept, forHTTPHeaderField: "Accept")
        }
        // 满足后端 http_core.same_origin 强制同源校验（防原生写请求 403）
        if ["POST", "PUT", "PATCH", "DELETE"].contains(upper) {
            req.setValue(originHeaderValue, forHTTPHeaderField: "Origin")
            req.setValue(originHeaderValue + "/", forHTTPHeaderField: "Referer")
        }
        if let cookieHeader = resolvedCookieHeader(), !cookieHeader.isEmpty {
            req.setValue(cookieHeader, forHTTPHeaderField: "Cookie")
        }
        // 本人会话接口严格仅用 Cookie 鉴权，严禁自动附带历史 Authorization Bearer API Key（否则后端优先判为 kind=key 导致 owner_only 接口全线 403）
        if let jsonBody {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: jsonBody)
        } else if let rawBody {
            if let contentType {
                req.setValue(contentType, forHTTPHeaderField: "Content-Type")
            }
            req.httpBody = rawBody
        }
        return req
    }

    func data(for request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        guard isTrustedOrigin(request.url) else {
            throw URLError(.appTransportSecurityRequiresSecureConnection)
        }
        let (data, resp) = try await session.data(for: request)
        guard let http = resp as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        return (data, http)
    }

    func bytes(for request: URLRequest) async throws -> (URLSession.AsyncBytes, HTTPURLResponse) {
        guard isTrustedOrigin(request.url) else {
            throw URLError(.appTransportSecurityRequiresSecureConnection)
        }
        let (bytes, resp) = try await session.bytes(for: request)
        guard let http = resp as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        return (bytes, http)
    }

    /// 块级流式下载（基于后台 URLSessionDataDelegate，绝不逐字节切回 @MainActor），专供 48kHz 实时音频流使用。
    func streamChunks(for request: URLRequest) async throws -> (AsyncThrowingStream<Data, Error>, HTTPURLResponse) {
        guard isTrustedOrigin(request.url) else {
            throw URLError(.appTransportSecurityRequiresSecureConnection)
        }
        let task = streamSession.dataTask(with: request)
        let (stream, streamCont) = AsyncThrowingStream<Data, Error>.makeStream(bufferingPolicy: .unbounded)
        let entry = StreamingDataDelegate.Entry(streamContinuation: streamCont)
        streamDelegate.register(entry, for: task.taskIdentifier)
        streamCont.onTermination = { [weak task] _ in
            task?.cancel()
        }

        let http: HTTPURLResponse = try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { respCont in
                if Task.isCancelled {
                    self.streamDelegate.remove(taskIdentifier: task.taskIdentifier)
                    streamCont.finish()
                    respCont.resume(throwing: CancellationError())
                    return
                }
                entry.setResponseContinuation(respCont)
                task.resume()
            }
        } onCancel: {
            task.cancel()
        }

        if Task.isCancelled {
            task.cancel()
            throw CancellationError()
        }
        return (stream, http)
    }
}

private class OriginGuardRedirectDelegate: NSObject, URLSessionTaskDelegate {
    let trustedBase: URL

    init(trustedBase: URL) {
        self.trustedBase = trustedBase
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        // 严格阻断离开可信源的跳转，绝不向外部域转发 Cookie/Authorization
        if HakoniwaAPIClient.matchesExactOrigin(request.url, trustedBase: trustedBase) {
            completionHandler(request)
        } else {
            completionHandler(nil)
        }
    }
}

private final class StreamingDataDelegate: OriginGuardRedirectDelegate, URLSessionDataDelegate {
    final class Entry: @unchecked Sendable {
        private let lock = NSLock()
        private var responseContinuation: CheckedContinuation<HTTPURLResponse, Error>?
        private var earlyResult: Result<HTTPURLResponse, Error>?
        let streamContinuation: AsyncThrowingStream<Data, Error>.Continuation

        init(streamContinuation: AsyncThrowingStream<Data, Error>.Continuation) {
            self.streamContinuation = streamContinuation
        }

        func setResponseContinuation(_ cont: CheckedContinuation<HTTPURLResponse, Error>) {
            let immediate: Result<HTTPURLResponse, Error>? = lock.withLock {
                if let res = earlyResult {
                    earlyResult = nil
                    return res
                }
                responseContinuation = cont
                return nil
            }
            if let immediate {
                cont.resume(with: immediate)
            }
        }

        func resolveResponse(_ result: Result<HTTPURLResponse, Error>) {
            let cont: CheckedContinuation<HTTPURLResponse, Error>? = lock.withLock {
                if let c = responseContinuation {
                    responseContinuation = nil
                    return c
                }
                if earlyResult == nil {
                    earlyResult = result
                }
                return nil
            }
            cont?.resume(with: result)
        }
    }

    private let mapLock = NSLock()
    private var entries: [Int: Entry] = [:]

    func register(_ entry: Entry, for taskIdentifier: Int) {
        mapLock.withLock { entries[taskIdentifier] = entry }
    }

    @discardableResult
    func remove(taskIdentifier: Int) -> Entry? {
        mapLock.withLock { entries.removeValue(forKey: taskIdentifier) }
    }

    private func entry(for taskIdentifier: Int) -> Entry? {
        mapLock.withLock { entries[taskIdentifier] }
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let entry = entry(for: dataTask.taskIdentifier) else {
            completionHandler(.cancel)
            return
        }
        if let http = response as? HTTPURLResponse {
            entry.resolveResponse(.success(http))
            completionHandler(.allow)
        } else {
            entry.resolveResponse(.failure(URLError(.badServerResponse)))
            completionHandler(.cancel)
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard !data.isEmpty, let entry = entry(for: dataTask.taskIdentifier) else { return }
        entry.streamContinuation.yield(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let entry = remove(taskIdentifier: task.taskIdentifier) else { return }
        if let error {
            entry.resolveResponse(.failure(error))
            entry.streamContinuation.finish(throwing: error)
        } else {
            entry.resolveResponse(.failure(URLError(.badServerResponse)))
            entry.streamContinuation.finish()
        }
    }
}

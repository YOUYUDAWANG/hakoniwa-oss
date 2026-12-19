import AppKit
import AuthenticationServices
import Foundation

/// Base64URL 编解码（与服务端 WebAuthn / `hakoniwa/passkeys.py` 保持一致）。
enum GalleryBase64URL {
    static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func decode(_ text: String) -> Data? {
        var s = text
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let pad = (4 - s.count % 4) % 4
        if pad > 0 { s += String(repeating: "=", count: pad) }
        return Data(base64Encoded: s)
    }
}

/// 将 macOS `ASAuthorizationPlatformPublicKeyCredentialAssertion` 转为服务端 `/api/auth/login/verify` 接受的 WebAuthn JSON。
enum GalleryWebAuthnJSON {
    static func assertion(
        credentialID: Data,
        clientDataJSON: Data,
        authenticatorData: Data,
        signature: Data,
        userHandle: Data?
    ) -> [String: Any] {
        let id = GalleryBase64URL.encode(credentialID)
        var response: [String: Any] = [
            "clientDataJSON": GalleryBase64URL.encode(clientDataJSON),
            "authenticatorData": GalleryBase64URL.encode(authenticatorData),
            "signature": GalleryBase64URL.encode(signature),
        ]
        if let userHandle, !userHandle.isEmpty {
            response["userHandle"] = GalleryBase64URL.encode(userHandle)
        }
        return [
            "id": id,
            "rawId": id,
            "type": "public-key",
            "response": response,
            "clientExtensionResults": [String: Any](),
        ]
    }
}

/// 服务端 `/api/auth/state` 返回结构。
struct GalleryServerAuthState: Equatable, Sendable {
    let loggedIn: Bool
    let device: String?
    let hasPasskeys: Bool
    let oidcEnabled: Bool

    init(loggedIn: Bool, device: String?, hasPasskeys: Bool, oidcEnabled: Bool) {
        self.loggedIn = loggedIn
        self.device = device
        self.hasPasskeys = hasPasskeys
        self.oidcEnabled = oidcEnabled
    }

    init(dict: [String: Any]) {
        loggedIn = dict["logged_in"] as? Bool ?? false
        let rawDevice = (dict["device"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        device = (rawDevice?.isEmpty == false) ? rawDevice : nil
        hasPasskeys = dict["has_passkeys"] as? Bool ?? false
        oidcEnabled = dict["oidc_enabled"] as? Bool ?? false
    }
}

/// 原生 OIDC 回调 URL 解析器（与服务端 `/api/auth/oidc/login?native_scheme=hkgallery` 对齐）。
enum GalleryOIDCCallbackParser {
    static let defaultScheme = "hkgallery"

    static func loginURL(baseURL: URL, scheme: String = defaultScheme) -> URL? {
        guard let raw = URL(string: "/api/auth/oidc/login", relativeTo: baseURL)?.absoluteURL,
              var comps = URLComponents(url: raw, resolvingAgainstBaseURL: false) else {
            return nil
        }
        comps.queryItems = [URLQueryItem(name: "native_scheme", value: scheme)]
        return comps.url
    }

    static func parseCallbackURL(_ url: URL, expectedScheme: String = defaultScheme) throws -> String {
        guard (url.scheme ?? "").lowercased() == expectedScheme.lowercased() else {
            throw GalleryError(message: "登录回调协议不匹配", status: 401)
        }
        let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        if let err = items.first(where: { $0.name == "oidc_error" })?.value?
            .trimmingCharacters(in: .whitespacesAndNewlines), !err.isEmpty {
            throw GalleryError(message: "Pocket ID 登录失败：\(err)", status: 401)
        }
        guard let code = items.first(where: { $0.name == "code" })?.value?
            .trimmingCharacters(in: .whitespacesAndNewlines), !code.isEmpty else {
            throw GalleryError(message: "未收到 Pocket ID 登录凭证码", status: 401)
        }
        return code
    }
}

/// 可替换的 Passkey 断言器（生产走 `AuthenticationServices`，单测可注入桩实现）。
protocol GalleryPasskeyAuthorizer: Sendable {
    func assert(relyingParty: String, challenge: Data, anchor: NSWindow?) async throws -> [String: Any]
}

/// 可替换的 OIDC 交互授权器（生产走系统 `ASWebAuthenticationSession`，零 WebKit，单测可注入桩实现）。
protocol GalleryOIDCAuthorizer: Sendable {
    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL
}

// MARK: - 原生 macOS Passkey 断言器

final class NativeMacPasskeyAuthorizer: GalleryPasskeyAuthorizer, @unchecked Sendable {
    @MainActor
    func assert(relyingParty: String, challenge: Data, anchor: NSWindow?) async throws -> [String: Any] {
        let signer = MacPasskeySigner(anchor: anchor)
        let assertion = try await signer.assert(relyingParty: relyingParty, challenge: challenge)
        return GalleryWebAuthnJSON.assertion(
            credentialID: assertion.credentialID,
            clientDataJSON: assertion.rawClientDataJSON,
            authenticatorData: assertion.rawAuthenticatorData,
            signature: assertion.signature,
            userHandle: assertion.userID
        )
    }
}

@MainActor
private final class MacPasskeySigner: NSObject, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding {
    private weak var anchor: NSWindow?
    private var continuation: CheckedContinuation<ASAuthorizationPlatformPublicKeyCredentialAssertion, Error>?
    private var controller: ASAuthorizationController?

    init(anchor: NSWindow?) {
        self.anchor = anchor
        super.init()
    }

    func assert(relyingParty: String, challenge: Data) async throws -> ASAuthorizationPlatformPublicKeyCredentialAssertion {
        try await withCheckedThrowingContinuation { cont in
            self.continuation = cont
            let provider = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: relyingParty)
            let request = provider.createCredentialAssertionRequest(challenge: challenge)
            request.userVerificationPreference = .required
            let controller = ASAuthorizationController(authorizationRequests: [request])
            controller.delegate = self
            controller.presentationContextProvider = self
            self.controller = controller
            controller.performRequests()
        }
    }

    private func finish(_ result: Result<ASAuthorizationPlatformPublicKeyCredentialAssertion, Error>) {
        guard let cont = continuation else { return }
        continuation = nil
        controller = nil
        cont.resume(with: result)
    }

    nonisolated func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        Task { @MainActor in
            guard let assertion = authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else {
                self.finish(.failure(GalleryError(message: "未收到有效的通行密钥凭据", status: 0)))
                return
            }
            self.finish(.success(assertion))
        }
    }

    nonisolated func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        Task { @MainActor in
            let nsErr = error as NSError
            if nsErr.domain == ASAuthorizationError.errorDomain,
               nsErr.code == ASAuthorizationError.canceled.rawValue {
                self.finish(.failure(GalleryError(message: "已取消通行密钥登录", status: 0)))
                return
            }
            let detail = nsErr.localizedDescription
            self.finish(.failure(GalleryError(
                message: "通行密钥登录未完成：\(detail)，可改用 Pocket ID 登录",
                status: 0
            )))
        }
    }

    nonisolated func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            self.anchor ?? NSApp.keyWindow ?? NSApp.mainWindow ?? ASPresentationAnchor()
        }
    }
}

// MARK: - 原生 macOS OIDC 登录器（系统 ASWebAuthenticationSession，零 WebKit）

final class NativeMacOIDCAuthorizer: GalleryOIDCAuthorizer, @unchecked Sendable {
    @MainActor
    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL {
        let runner = MacASWebAuthRunner(anchor: anchor)
        return try await runner.run(loginURL: loginURL, callbackScheme: callbackScheme)
    }
}

@MainActor
private final class MacASWebAuthRunner: NSObject, ASWebAuthenticationPresentationContextProviding {
    private weak var anchor: NSWindow?
    private var session: ASWebAuthenticationSession?
    private var continuation: CheckedContinuation<URL, Error>?
    private var selfRetain: MacASWebAuthRunner?

    init(anchor: NSWindow?) {
        self.anchor = anchor
        super.init()
    }

    func run(loginURL: URL, callbackScheme: String) async throws -> URL {
        try await withCheckedThrowingContinuation { cont in
            self.continuation = cont
            self.selfRetain = self
            let authSession = ASWebAuthenticationSession(
                url: loginURL,
                callbackURLScheme: callbackScheme
            ) { [weak self] callbackURL, error in
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    if let error {
                        let nsErr = error as NSError
                        if nsErr.domain == ASWebAuthenticationSessionErrorDomain,
                           nsErr.code == ASWebAuthenticationSessionError.canceledLogin.rawValue {
                            self.finish(.failure(GalleryError(message: "已取消 Pocket ID 登录", status: 0)))
                        } else {
                            self.finish(.failure(GalleryError(message: "无法完成 Pocket ID 登录：\(error.localizedDescription)", status: 0)))
                        }
                        return
                    }
                    guard let callbackURL else {
                        self.finish(.failure(GalleryError(message: "未收到 Pocket ID 登录回调", status: 401)))
                        return
                    }
                    self.finish(.success(callbackURL))
                }
            }
            authSession.presentationContextProvider = self
            authSession.prefersEphemeralWebBrowserSession = false
            self.session = authSession
            if !authSession.start() {
                self.finish(.failure(GalleryError(message: "无法启动系统认证窗口", status: 0)))
            }
        }
    }

    private func finish(_ result: Result<URL, Error>) {
        guard let cont = continuation else { return }
        continuation = nil
        session = nil
        selfRetain = nil
        cont.resume(with: result)
    }

    nonisolated func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            self.anchor ?? NSApp.keyWindow ?? NSApp.mainWindow ?? ASPresentationAnchor()
        }
    }
}

// MARK: - 看图认证管理器（M2 正式实现，替换 GalleryAuthStub）

final class GalleryAuthManager: GalleryAuthSessionProvider, @unchecked Sendable {
    let baseURL: URL
    private let store: any GalleryCredentialStore
    private let passkeyAuthorizer: any GalleryPasskeyAuthorizer
    private let oidcAuthorizer: any GalleryOIDCAuthorizer
    private let urlSession: URLSession
    private let anchorProvider: (@MainActor () -> NSWindow?)?
    private let onStatusChange: (@MainActor (GalleryAuthStatus) -> Void)?

    private let lock = NSLock()
    private var _status: GalleryAuthStatus = .unknown
    private var _sessionToken: String?
    private var _sessionCookieName: String = "hk_session"
    private var _accountDisplayName: String?
    private var _lastServerState: GalleryServerAuthState?

    var status: GalleryAuthStatus { lock.withLock { _status } }
    var sessionToken: String? { lock.withLock { _sessionToken } }
    var sessionCookieName: String { lock.withLock { _sessionCookieName } }
    var accountDisplayName: String? { lock.withLock { _accountDisplayName } }
    var lastServerState: GalleryServerAuthState? { lock.withLock { _lastServerState } }

    init(
        baseURL: URL = galleryBase,
        store: any GalleryCredentialStore = GalleryKeychainStore(),
        passkeyAuthorizer: any GalleryPasskeyAuthorizer = NativeMacPasskeyAuthorizer(),
        oidcAuthorizer: any GalleryOIDCAuthorizer = NativeMacOIDCAuthorizer(),
        urlSession: URLSession? = nil,
        anchorProvider: (@MainActor () -> NSWindow?)? = nil,
        onStatusChange: (@MainActor (GalleryAuthStatus) -> Void)? = nil
    ) {
        self.baseURL = baseURL
        self.store = store
        self.passkeyAuthorizer = passkeyAuthorizer
        self.oidcAuthorizer = oidcAuthorizer
        if let urlSession {
            self.urlSession = urlSession
        } else {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.httpShouldSetCookies = false
            cfg.httpCookieAcceptPolicy = .never
            cfg.timeoutIntervalForRequest = 30
            self.urlSession = URLSession(configuration: cfg)
        }
        self.anchorProvider = anchorProvider
        self.onStatusChange = onStatusChange

        if let saved = store.loadSession() {
            lock.withLock {
                _sessionToken = saved.token
                _sessionCookieName = saved.method.cookieName
                _accountDisplayName = saved.deviceName
                _status = .authenticated(method: saved.method)
            }
        } else {
            lock.withLock {
                _status = .unauthenticated
            }
        }
    }

    private var originString: String {
        var comps = URLComponents(url: baseURL, resolvingAgainstBaseURL: false)
        comps?.path = ""
        comps?.query = nil
        comps?.fragment = nil
        return (comps?.string ?? baseURL.absoluteString).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    private func buildRequest(
        _ path: String,
        method: String = "GET",
        body: Data? = nil,
        cookie: (name: String, value: String)? = nil
    ) throws -> URLRequest {
        guard let url = URL(string: path, relativeTo: baseURL)?.absoluteURL else {
            throw GalleryError(message: "地址无效", status: 0)
        }
        let scheme = url.scheme?.lowercased() ?? ""
        let host = url.host?.lowercased() ?? ""
        let isLoopback = (host == "localhost" || host == "127.0.0.1")
        guard scheme == "https" || isLoopback else {
            throw GalleryError(message: "仅允许在 HTTPS 下执行箱庭认证", status: 0)
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("HakoniwaGallery/1.0 (Macintosh; macOS)", forHTTPHeaderField: "User-Agent")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if method != "GET" {
            req.setValue(originString, forHTTPHeaderField: "Origin")
            req.setValue(originString + "/", forHTTPHeaderField: "Referer")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = body
        }
        if let cookie, !cookie.value.isEmpty {
            req.setValue("\(cookie.name)=\(cookie.value)", forHTTPHeaderField: "Cookie")
        }
        return req
    }

    private func sendJSON(
        _ path: String,
        method: String = "GET",
        jsonBody: [String: Any]? = nil,
        cookie: (name: String, value: String)? = nil
    ) async throws -> ([String: Any], HTTPURLResponse) {
        let body = try jsonBody.map { try JSONSerialization.data(withJSONObject: $0) }
        let req = try buildRequest(path, method: method, body: body, cookie: cookie)
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await urlSession.data(for: req)
        } catch {
            if (error as? URLError)?.code == .cancelled || error is CancellationError { throw error }
            throw GalleryError(message: "连不上箱庭，请检查网络后再试", status: 0)
        }
        guard let http = response as? HTTPURLResponse else {
            throw GalleryError(message: "箱庭响应格式异常", status: 0)
        }
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        guard (200..<300).contains(http.statusCode) else {
            let detail = obj["detail"] as? String ?? obj["error"] as? String ?? "箱庭返回 \(http.statusCode)"
            throw GalleryError(message: detail, status: http.statusCode)
        }
        return (obj, http)
    }

    private func currentCookieTuple() -> (name: String, value: String)? {
        lock.withLock {
            guard let token = _sessionToken, !token.isEmpty else { return nil }
            return (_sessionCookieName, token)
        }
    }

    private func notifyStatusChanged(_ newStatus: GalleryAuthStatus) {
        GalleryAPI.shared.syncImageAuth()
        if let cb = onStatusChange {
            Task { @MainActor in cb(newStatus) }
        }
    }

    /// 读取服务端 `/api/auth/state`（可传入指定待校验 Cookie）。
    func fetchServerAuthState(using cookie: (name: String, value: String)? = nil) async throws -> GalleryServerAuthState {
        let effectiveCookie = cookie ?? currentCookieTuple()
        let (obj, _) = try await sendJSON("/api/auth/state", method: "GET", cookie: effectiveCookie)
        let parsed = GalleryServerAuthState(dict: obj)
        lock.withLock { _lastServerState = parsed }
        return parsed
    }

    /// 启动时从 Keychain 恢复会话并向 `/api/auth/state` 核对有效性：
    /// - 服务端明确 `logged_in == false`：自动清理过期凭据并切到 `.unauthenticated`；
    /// - 网络暂时不可达：保守保留本地凭据（不误删），允许离线读本地磁盘缓存。
    func restoreSession() async -> GalleryAuthStatus {
        guard let saved = store.loadSession() else {
            lock.withLock {
                _sessionToken = nil
                _sessionCookieName = "hk_session"
                _accountDisplayName = nil
                _status = .unauthenticated
            }
            notifyStatusChanged(.unauthenticated)
            return .unauthenticated
        }

        lock.withLock {
            _sessionToken = saved.token
            _sessionCookieName = saved.method.cookieName
            _accountDisplayName = saved.deviceName
            _status = .authenticated(method: saved.method)
        }

        do {
            let remote = try await fetchServerAuthState(using: (saved.method.cookieName, saved.token))
            if remote.loggedIn {
                let updatedDevice = remote.device ?? saved.deviceName
                lock.withLock {
                    _accountDisplayName = updatedDevice
                    _status = .authenticated(method: saved.method)
                }
                if updatedDevice != saved.deviceName {
                    try? store.saveSession(GalleryStoredSession(token: saved.token, method: saved.method, deviceName: updatedDevice))
                }
                notifyStatusChanged(.authenticated(method: saved.method))
                return .authenticated(method: saved.method)
            } else {
                clearLocalSessionState()
                notifyStatusChanged(.unauthenticated)
                return .unauthenticated
            }
        } catch let err as GalleryError where err.status == 401 || err.status == 403 {
            clearLocalSessionState()
            notifyStatusChanged(.unauthenticated)
            return .unauthenticated
        } catch {
            // 网络离线或临时不可达：保留 Keychain 中凭据，不误清登录态
            notifyStatusChanged(.authenticated(method: saved.method))
            return .authenticated(method: saved.method)
        }
    }

    /// Passkey 登录：复用 `/api/auth/login/options` + `ASAuthorization` + `/api/auth/login/verify`，提取 `hk_session` 存 Keychain。
    func signInWithPasskey() async throws {
        let (optObj, _) = try await sendJSON("/api/auth/login/options", method: "POST", jsonBody: [:])
        guard let challengeID = optObj["challenge_id"] as? String, !challengeID.isEmpty,
              let options = optObj["options"] as? [String: Any],
              let challengeB64 = options["challenge"] as? String,
              let challenge = GalleryBase64URL.decode(challengeB64) else {
            throw GalleryError(message: "无法解析通行密钥登录挑战", status: 0)
        }
        let rp = (options["rpId"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? relyingParty
        let anchor: NSWindow? = if let provider = anchorProvider {
            await provider()
        } else {
            nil
        }

        let credential = try await passkeyAuthorizer.assert(relyingParty: rp, challenge: challenge, anchor: anchor)
        let (_, httpResp) = try await sendJSON(
            "/api/auth/login/verify",
            method: "POST",
            jsonBody: ["challenge_id": challengeID, "credential": credential]
        )

        guard let token = Self.extractCookieValue(named: "hk_session", from: httpResp, for: baseURL), !token.isEmpty else {
            throw GalleryError(message: "箱庭已校验通行密钥，但未返回会话凭据", status: 0)
        }

        let remote = try? await fetchServerAuthState(using: ("hk_session", token))
        let deviceName = remote?.device
        try store.saveSession(GalleryStoredSession(token: token, method: .passkey, deviceName: deviceName))
        lock.withLock {
            _sessionToken = token
            _sessionCookieName = GalleryAuthMethod.passkey.cookieName
            _accountDisplayName = deviceName
            _status = .authenticated(method: .passkey)
        }
        notifyStatusChanged(.authenticated(method: .passkey))
    }

    /// OIDC 登录（Pocket ID）：通过 `ASWebAuthenticationSession` 走 `/api/auth/oidc/login?native_scheme=hkgallery`
    /// → `hkgallery://auth/oidc?code=...` → `POST /api/auth/oidc/native-exchange`，提取 `hk_oidc_session` 存 Keychain。
    func signInWithOIDC() async throws {
        if let state = try? await fetchServerAuthState(using: nil), !state.oidcEnabled {
            throw GalleryError(message: "箱庭服务端暂未开启 Pocket ID 登录", status: 404)
        }
        let scheme = GalleryOIDCCallbackParser.defaultScheme
        guard let loginURL = GalleryOIDCCallbackParser.loginURL(baseURL: baseURL, scheme: scheme) else {
            throw GalleryError(message: "登录地址无效", status: 0)
        }
        let anchor: NSWindow? = if let provider = anchorProvider {
            await provider()
        } else {
            nil
        }

        let callbackURL = try await oidcAuthorizer.authorize(loginURL: loginURL, callbackScheme: scheme, anchor: anchor)
        let handoffCode = try GalleryOIDCCallbackParser.parseCallbackURL(callbackURL, expectedScheme: scheme)
        let (exchangeObj, httpResp) = try await sendJSON(
            "/api/auth/oidc/native-exchange",
            method: "POST",
            jsonBody: ["code": handoffCode, "scheme": scheme]
        )
        let cookieName = (exchangeObj["cookie_name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? GalleryAuthMethod.oidc.cookieName
        guard let token = Self.extractCookieValue(named: cookieName, from: httpResp, for: baseURL), !token.isEmpty else {
            throw GalleryError(message: "未获取到有效的登录会话凭据", status: 401)
        }

        let verified = try await fetchServerAuthState(using: (cookieName, token))
        guard verified.loggedIn else {
            throw GalleryError(message: "会话校验未通过，请重试登录", status: 401)
        }

        let method: GalleryAuthMethod = (cookieName == "hk_oidc_session") ? .oidc : .passkey
        try store.saveSession(GalleryStoredSession(token: token, method: method, deviceName: verified.device))
        lock.withLock {
            _sessionToken = token
            _sessionCookieName = cookieName
            _accountDisplayName = verified.device
            _status = .authenticated(method: method)
        }
        notifyStatusChanged(.authenticated(method: method))
    }

    /// 退出登录：尽力通知服务端 `/api/auth/logout` 撤销会话，并彻底清空 Keychain 与本地 Cookie。
    func signOut() async {
        if let cookie = currentCookieTuple() {
            _ = try? await sendJSON("/api/auth/logout", method: "POST", jsonBody: [:], cookie: cookie)
        }
        clearLocalSessionState()
        notifyStatusChanged(.unauthenticated)
    }

    /// 从 HTTP 响应头的 `Set-Cookie` 提取指定 Cookie 值。
    static func extractCookieValue(named name: String, from response: HTTPURLResponse, for url: URL) -> String? {
        var headerFields: [String: String] = [:]
        for (k, v) in response.allHeaderFields {
            headerFields[String(describing: k)] = String(describing: v)
        }
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: headerFields, for: url)
        return cookies.first(where: { $0.name == name })?.value
    }

    private func clearLocalSessionState() {
        store.clearSession()
        lock.withLock {
            _sessionToken = nil
            _sessionCookieName = "hk_session"
            _accountDisplayName = nil
            _status = .unauthenticated
        }
        clearSharedSessionCookies()
    }

    private func clearSharedSessionCookies() {
        guard let host = baseURL.host?.lowercased(),
              let cookies = HTTPCookieStorage.shared.cookies else { return }
        for cookie in cookies where cookie.name == "hk_session" || cookie.name == "hk_oidc_session" {
            let domain = cookie.domain.lowercased()
            if domain == host || domain == ".\(host)" || (domain.hasPrefix(".") && host.hasSuffix(domain)) {
                HTTPCookieStorage.shared.deleteCookie(cookie)
            }
        }
    }
}

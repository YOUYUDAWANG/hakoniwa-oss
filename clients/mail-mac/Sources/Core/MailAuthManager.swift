import AppKit
import AuthenticationServices
import Foundation

enum MailAuthConfig {
    static let defaultServerURLString = "https://hakoniwa.example.com"
    static let defaultRelyingParty = "hakoniwa.example.com"
    static let oidcCallbackScheme = "hkmail"
    private static let serverURLDefaultsKey = "hk.mail.serverURL"

    static func savedServerURL() -> URL {
        if let raw = UserDefaults.standard.string(forKey: serverURLDefaultsKey),
           let url = normalizedServerURL(from: raw) {
            return url
        }
        return URL(string: defaultServerURLString)!
    }

    static func saveServerURL(_ url: URL) {
        UserDefaults.standard.set(url.absoluteString, forKey: serverURLDefaultsKey)
    }

    static func normalizedServerURL(from raw: String) -> URL? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return nil }
        if !text.contains("://") { text = "https://\(text)" }
        while text.hasSuffix("/") { text.removeLast() }
        guard let url = URL(string: text),
              let scheme = url.scheme?.lowercased(),
              (scheme == "https" || scheme == "http"),
              let host = url.host, !host.isEmpty else {
            return nil
        }
        return url
    }
}

enum MailBase64URL {
    static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func decode(_ text: String) -> Data? {
        var padded = text
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let rem = padded.count % 4
        if rem != 0 {
            padded += String(repeating: "=", count: 4 - rem)
        }
        return Data(base64Encoded: padded)
    }
}

enum MailOIDCCallbackParser {
    static func loginURL(baseURL: URL, scheme: String = MailAuthConfig.oidcCallbackScheme) -> URL? {
        guard var comps = URLComponents(url: baseURL.appendingPathComponent("api/auth/oidc/login"), resolvingAgainstBaseURL: false) else {
            return nil
        }
        comps.queryItems = [URLQueryItem(name: "native_scheme", value: scheme)]
        return comps.url
    }

    static func parseCallbackURL(_ url: URL, expectedScheme: String = MailAuthConfig.oidcCallbackScheme) throws -> String {
        guard url.scheme?.lowercased() == expectedScheme.lowercased() else {
            throw MailClientError(status: 0, message: "登录回调链接无效")
        }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let items = comps?.queryItems ?? []
        if let err = items.first(where: { $0.name == "oidc_error" })?.value, !err.isEmpty {
            throw MailClientError(status: 401, message: err)
        }
        guard let code = items.first(where: { $0.name == "code" })?.value, !code.isEmpty else {
            throw MailClientError(status: 401, message: "未收到 Pocket ID 授权码")
        }
        return code
    }
}

struct MailServerAuthState: Sendable {
    let loggedIn: Bool
    let device: String?
    let oidcEnabled: Bool
    let passkeyEnabled: Bool
}

protocol MailPasskeyAuthorizing: Sendable {
    @MainActor
    func assert(relyingParty: String, challenge: Data, anchor: NSWindow?) async throws -> [String: Any]
}

protocol MailOIDCAuthorizing: Sendable {
    @MainActor
    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL
}

struct SystemPasskeyAuthorizer: MailPasskeyAuthorizing {
    @MainActor
    func assert(relyingParty: String, challenge: Data, anchor: NSWindow?) async throws -> [String: Any] {
        let runner = PasskeyAssertionRunner(anchor: anchor)
        let assertion = try await runner.assert(relyingParty: relyingParty, challenge: challenge)
        var response: [String: Any] = [
            "clientDataJSON": MailBase64URL.encode(assertion.rawClientDataJSON),
            "authenticatorData": MailBase64URL.encode(assertion.rawAuthenticatorData),
            "signature": MailBase64URL.encode(assertion.signature),
        ]
        if let userID = assertion.userID, !userID.isEmpty {
            response["userHandle"] = MailBase64URL.encode(userID)
        }
        let credID = MailBase64URL.encode(assertion.credentialID)
        return [
            "id": credID,
            "rawId": credID,
            "type": "public-key",
            "response": response,
        ]
    }
}

@MainActor
private final class PasskeyAssertionRunner: NSObject, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding {
    private let anchor: NSWindow?
    private var continuation: CheckedContinuation<ASAuthorizationPlatformPublicKeyCredentialAssertion, Error>?
    private var controller: ASAuthorizationController?

    init(anchor: NSWindow?) {
        self.anchor = anchor
    }

    func assert(relyingParty: String, challenge: Data) async throws -> ASAuthorizationPlatformPublicKeyCredentialAssertion {
        try await withCheckedThrowingContinuation { cont in
            self.continuation = cont
            let provider = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: relyingParty)
            let req = provider.createCredentialAssertionRequest(challenge: challenge)
            req.userVerificationPreference = .required
            let controller = ASAuthorizationController(authorizationRequests: [req])
            controller.delegate = self
            controller.presentationContextProvider = self
            self.controller = controller
            controller.performRequests()
        }
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        self.controller = nil
        guard let assertion = authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else {
            continuation?.resume(throwing: MailClientError(status: 0, message: "未能读取通行密钥凭据"))
            continuation = nil
            return
        }
        continuation?.resume(returning: assertion)
        continuation = nil
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        self.controller = nil
        continuation?.resume(throwing: error)
        continuation = nil
    }

    func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        anchor ?? NSApp.keyWindow ?? NSApp.mainWindow ?? NSApp.windows.first ?? NSWindow()
    }
}

struct SystemOIDCAuthorizer: MailOIDCAuthorizing {
    @MainActor
    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL {
        let runner = OIDCAuthSessionRunner(anchor: anchor)
        return try await runner.start(url: loginURL, callbackScheme: callbackScheme)
    }
}

@MainActor
private final class OIDCAuthSessionRunner: NSObject, ASWebAuthenticationPresentationContextProviding {
    private let anchor: NSWindow?
    private var session: ASWebAuthenticationSession?

    init(anchor: NSWindow?) {
        self.anchor = anchor
    }

    func start(url: URL, callbackScheme: String) async throws -> URL {
        try await withCheckedThrowingContinuation { cont in
            let s = ASWebAuthenticationSession(url: url, callbackURLScheme: callbackScheme) { callbackURL, error in
                self.session = nil
                if let error {
                    cont.resume(throwing: error)
                } else if let callbackURL {
                    cont.resume(returning: callbackURL)
                } else {
                    cont.resume(throwing: MailClientError(status: 401, message: "Pocket ID 登录已取消"))
                }
            }
            s.presentationContextProvider = self
            s.prefersEphemeralWebBrowserSession = false
            self.session = s
            if !s.start() {
                self.session = nil
                cont.resume(throwing: MailClientError(status: 0, message: "无法启动系统认证窗口"))
            }
        }
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        anchor ?? NSApp.keyWindow ?? NSApp.mainWindow ?? NSApp.windows.first ?? NSWindow()
    }
}

enum MailAuthStatus: Equatable, Sendable {
    case checking
    case unauthenticated
    case authenticated(method: MailAuthMethod, offline: Bool)

    var isSignedIn: Bool {
        if case .authenticated = self { return true }
        return false
    }
}

final class MailAuthManager: @unchecked Sendable {
    private let store: MailSessionStoring
    private let urlSession: URLSession
    private let passkeyAuthorizer: MailPasskeyAuthorizing
    private let oidcAuthorizer: MailOIDCAuthorizing
    private let lock = NSLock()

    private var _baseURL: URL
    private var _session: MailStoredSession?
    private var _status: MailAuthStatus = .unauthenticated

    var anchorProvider: (@MainActor () -> NSWindow?)?

    init(
        baseURL: URL = MailAuthConfig.savedServerURL(),
        store: MailSessionStoring = MailKeychainStore(),
        urlSession: URLSession? = nil,
        passkeyAuthorizer: MailPasskeyAuthorizing = SystemPasskeyAuthorizer(),
        oidcAuthorizer: MailOIDCAuthorizing = SystemOIDCAuthorizer()
    ) {
        self._baseURL = baseURL
        self.store = store
        if let urlSession {
            self.urlSession = urlSession
        } else {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.httpCookieAcceptPolicy = .never
            cfg.httpShouldSetCookies = false
            cfg.timeoutIntervalForRequest = 25
            self.urlSession = URLSession(configuration: cfg)
        }
        self.passkeyAuthorizer = passkeyAuthorizer
        self.oidcAuthorizer = oidcAuthorizer
    }

    var baseURL: URL {
        lock.withLock { _baseURL }
    }

    func setBaseURL(_ url: URL) {
        lock.withLock { _baseURL = url }
        MailAuthConfig.saveServerURL(url)
    }

    var currentSession: MailStoredSession? {
        lock.withLock { _session }
    }

    var status: MailAuthStatus {
        lock.withLock { _status }
    }

    func cookieHeader(for url: URL) -> String? {
        let (base, session) = lock.withLock { (_baseURL, _session) }
        guard let session, !session.token.isEmpty else { return nil }
        guard url.scheme?.lowercased() == base.scheme?.lowercased(),
              url.host?.lowercased() == base.host?.lowercased(),
              url.port == base.port else {
            return nil
        }
        return "\(session.method.cookieName)=\(session.token)"
    }

    /// 启动静默恢复会话：从 Data Protection Keychain 读取，不弹任何密码框。
    /// 若网络不可达保留离线可用状态；若服务端明确返回未登录则要求重新认证。
    func restoreSession() async -> MailAuthStatus {
        guard let stored = store.loadSession(), !stored.token.isEmpty else {
            lock.withLock {
                _session = nil
                _status = .unauthenticated
            }
            return .unauthenticated
        }
        if let savedURL = MailAuthConfig.normalizedServerURL(from: stored.serverURL) {
            lock.withLock { _baseURL = savedURL }
        }
        lock.withLock {
            _session = stored
            _status = .checking
        }

        do {
            let remote = try await fetchServerAuthState(cookie: (stored.method.cookieName, stored.token))
            if remote.loggedIn {
                if let dev = remote.device, dev != stored.deviceName {
                    let updated = MailStoredSession(token: stored.token, method: stored.method, deviceName: dev, serverURL: baseURL.absoluteString)
                    try? store.saveSession(updated)
                    lock.withLock { _session = updated }
                }
                lock.withLock { _status = .authenticated(method: stored.method, offline: false) }
                return .authenticated(method: stored.method, offline: false)
            }
            // 会话已被服务端撤销
            store.clearSession()
            lock.withLock {
                _session = nil
                _status = .unauthenticated
            }
            return .unauthenticated
        } catch {
            // 离线或临时网络故障：保留会话以供浏览本地离线缓存
            lock.withLock { _status = .authenticated(method: stored.method, offline: true) }
            return .authenticated(method: stored.method, offline: true)
        }
    }

    func probeServerAuthState() async -> MailServerAuthState? {
        try? await fetchServerAuthState(cookie: nil)
    }

    func signInWithPasskey() async throws {
        let (optObj, _) = try await sendJSON("/api/auth/login/options", method: "POST", jsonBody: [:])
        guard let challengeID = optObj["challenge_id"] as? String,
              let options = optObj["options"] as? [String: Any],
              let challengeB64 = options["challenge"] as? String,
              let challenge = MailBase64URL.decode(challengeB64) else {
            throw MailClientError(status: 0, message: "无法解析通行密钥登录挑战")
        }
        let rp = (options["rpId"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? baseURL.host
            ?? MailAuthConfig.defaultRelyingParty
        let anchor: NSWindow? = if let provider = anchorProvider { await provider() } else { nil }
        let credential = try await passkeyAuthorizer.assert(relyingParty: rp, challenge: challenge, anchor: anchor)
        let (_, resp) = try await sendJSON(
            "/api/auth/login/verify",
            method: "POST",
            jsonBody: ["challenge_id": challengeID, "credential": credential]
        )
        guard let token = Self.extractCookie(named: MailAuthMethod.passkey.cookieName, from: resp, for: baseURL), !token.isEmpty else {
            throw MailClientError(status: 401, message: "箱庭已校验通行密钥，但未返回会话凭据")
        }
        let remote = try? await fetchServerAuthState(cookie: (MailAuthMethod.passkey.cookieName, token))
        let session = MailStoredSession(token: token, method: .passkey, deviceName: remote?.device, serverURL: baseURL.absoluteString)
        try store.saveSession(session)
        lock.withLock {
            _session = session
            _status = .authenticated(method: .passkey, offline: false)
        }
    }

    func signInWithOIDC() async throws {
        if let st = try? await fetchServerAuthState(cookie: nil), !st.oidcEnabled {
            throw MailClientError(status: 404, message: "箱庭服务端未开启 Pocket ID 登录")
        }
        let scheme = MailAuthConfig.oidcCallbackScheme
        guard let loginURL = MailOIDCCallbackParser.loginURL(baseURL: baseURL, scheme: scheme) else {
            throw MailClientError(status: 0, message: "Pocket ID 登录地址无效")
        }
        let anchor: NSWindow? = if let provider = anchorProvider { await provider() } else { nil }
        let callbackURL = try await oidcAuthorizer.authorize(loginURL: loginURL, callbackScheme: scheme, anchor: anchor)
        let code = try MailOIDCCallbackParser.parseCallbackURL(callbackURL, expectedScheme: scheme)
        let (exchangeObj, resp) = try await sendJSON(
            "/api/auth/oidc/native-exchange",
            method: "POST",
            jsonBody: ["code": code, "scheme": scheme]
        )
        let cookieName = (exchangeObj["cookie_name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? MailAuthMethod.oidc.cookieName
        guard let token = Self.extractCookie(named: cookieName, from: resp, for: baseURL), !token.isEmpty else {
            throw MailClientError(status: 401, message: "未获取到有效的 Pocket ID 会话凭据")
        }
        let verified = try await fetchServerAuthState(cookie: (cookieName, token))
        guard verified.loggedIn else {
            throw MailClientError(status: 401, message: "Pocket ID 会话校验未通过，请重试")
        }
        let method: MailAuthMethod = cookieName == "hk_oidc_session" ? .oidc : .passkey
        let session = MailStoredSession(token: token, method: method, deviceName: verified.device, serverURL: baseURL.absoluteString)
        try store.saveSession(session)
        lock.withLock {
            _session = session
            _status = .authenticated(method: method, offline: false)
        }
    }

    func signOut() async {
        if let cur = currentSession {
            _ = try? await sendJSON("/api/auth/logout", method: "POST", jsonBody: [:], cookie: (cur.method.cookieName, cur.token))
        }
        store.clearSession()
        lock.withLock {
            _session = nil
            _status = .unauthenticated
        }
    }

    func handleUnauthorized() {
        store.clearSession()
        lock.withLock {
            _session = nil
            _status = .unauthenticated
        }
    }

    // MARK: - Private HTTP Helpers

    private func fetchServerAuthState(cookie: (String, String)?) async throws -> MailServerAuthState {
        let (obj, _) = try await sendJSON("/api/auth/state", method: "GET", jsonBody: nil, cookie: cookie)
        let loggedIn = (obj["logged_in"] as? Bool) ?? (obj["authenticated"] as? Bool) ?? false
        let device = (obj["device"] as? String) ?? (obj["name"] as? String)
        let oidcEnabled = (obj["oidc_enabled"] as? Bool) ?? false
        let passkeyEnabled = (obj["has_passkeys"] as? Bool) ?? true
        return MailServerAuthState(loggedIn: loggedIn, device: device, oidcEnabled: oidcEnabled, passkeyEnabled: passkeyEnabled)
    }

    private func sendJSON(
        _ path: String,
        method: String,
        jsonBody: [String: Any]?,
        cookie: (String, String)? = nil
    ) async throws -> ([String: Any], HTTPURLResponse) {
        let cleanPath = path.hasPrefix("/") ? String(path.dropFirst()) : path
        let url = baseURL.appendingPathComponent(cleanPath)
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue(baseURL.absoluteString, forHTTPHeaderField: "Origin")
        if let cookie {
            req.setValue("\(cookie.0)=\(cookie.1)", forHTTPHeaderField: "Cookie")
        }
        if let jsonBody {
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await urlSession.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw MailClientError(status: 0, message: "服务器返回了无效响应")
        }
        let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
        guard (200..<300).contains(http.statusCode) else {
            let detail = (obj["detail"] as? String) ?? (obj["error"] as? String) ?? "请求失败（HTTP \(http.statusCode)）"
            throw MailClientError(status: http.statusCode, message: detail)
        }
        return (obj, http)
    }

    static func extractCookie(named name: String, from response: HTTPURLResponse, for url: URL) -> String? {
        var headers: [String: String] = [:]
        for (k, v) in response.allHeaderFields {
            headers[String(describing: k)] = String(describing: v)
        }
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: headers, for: url)
        return cookies.first(where: { $0.name == name })?.value
    }
}

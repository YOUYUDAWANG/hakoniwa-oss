import AuthenticationServices
import CryptoKit
import Foundation
import ImageIO
import Security
import UIKit

enum GalleryIOSAuthMethod: String, Codable, Equatable, Sendable {
    case passkey
    case oidc

    var cookieName: String {
        switch self {
        case .passkey: return "hk_session"
        case .oidc: return "hk_oidc_session"
        }
    }

    var displayLabel: String {
        switch self {
        case .passkey: return "通行密钥"
        case .oidc: return "Pocket ID"
        }
    }
}

enum GalleryIOSAuthStatus: Equatable, Sendable {
    case unauthenticated
    case authenticating
    case authenticated(method: GalleryIOSAuthMethod)

    var isAuthenticated: Bool {
        if case .authenticated = self { return true }
        return false
    }

    var method: GalleryIOSAuthMethod? {
        if case .authenticated(let m) = self { return m }
        return nil
    }
}

struct GalleryIOSStoredSession: Codable, Equatable, Sendable {
    let token: String
    let method: GalleryIOSAuthMethod
    let deviceName: String?
}

struct GalleryIOSError: LocalizedError, Equatable, Sendable {
    let message: String
    let status: Int
    var errorDescription: String? { message }
}

enum GalleryIOSBase64URL {
    static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func decode(_ value: String) -> Data? {
        var b64 = value
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let rem = b64.count % 4
        if rem != 0 { b64 += String(repeating: "=", count: 4 - rem) }
        return Data(base64Encoded: b64)
    }
}

enum GalleryIOSOIDCParser {
    static func parseCallbackURL(_ url: URL, expectedScheme: String = "hkgallery") throws -> String {
        guard url.scheme?.lowercased() == expectedScheme.lowercased() else {
            throw GalleryIOSError(message: "登录回调地址无效", status: 0)
        }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let items = comps?.queryItems ?? []
        if let err = items.first(where: { $0.name == "oidc_error" })?.value, !err.isEmpty {
            throw GalleryIOSError(message: "登录未完成：\(err)", status: 401)
        }
        guard let code = items.first(where: { $0.name == "code" })?.value, !code.isEmpty else {
            throw GalleryIOSError(message: "缺少登录凭证码", status: 401)
        }
        return code
    }
}

protocol GalleryIOSCredentialStore: Sendable {
    func loadSession() -> GalleryIOSStoredSession?
    func saveSession(_ session: GalleryIOSStoredSession) throws
    func clearSession()
}

final class KeychainGalleryIOSStore: GalleryIOSCredentialStore, @unchecked Sendable {
    private let service = "org.hakoniwa.gallery.ios.session"
    private let account = "primary"
    private let sharedSSO: HakoniwaSharedSessionStore?

    init(sharedSSO: HakoniwaSharedSessionStore? = .shared) {
        self.sharedSSO = sharedSSO
    }

    func loadSession() -> GalleryIOSStoredSession? {
        if let shared = sharedSSO?.load(), !shared.token.isEmpty {
            return GalleryIOSStoredSession(
                token: shared.token,
                method: shared.isOIDC ? .oidc : .passkey,
                deviceName: shared.deviceName
            )
        }
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecReturnData: true,
            kSecMatchLimit: kSecMatchLimitOne,
        ]
        var ref: CFTypeRef?
        let st = SecItemCopyMatching(query as CFDictionary, &ref)
        guard st == errSecSuccess, let data = ref as? Data,
              let local = try? JSONDecoder().decode(GalleryIOSStoredSession.self, from: data),
              !local.token.isEmpty else { return nil }
        _ = sharedSSO?.saveToken(
            local.token,
            cookieName: local.method.cookieName,
            deviceName: local.deviceName
        )
        return local
    }

    func saveSession(_ session: GalleryIOSStoredSession) throws {
        let data = try JSONEncoder().encode(session)
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
        ]
        SecItemDelete(query as CFDictionary)
        var add = query
        add[kSecValueData] = data
        add[kSecAttrAccessible] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let st = SecItemAdd(add as CFDictionary, nil)
        _ = sharedSSO?.saveToken(
            session.token,
            cookieName: session.method.cookieName,
            deviceName: session.deviceName
        )
        guard st == errSecSuccess else {
            throw GalleryIOSError(message: "无法保存登录会话（\(st)）", status: 0)
        }
    }

    func clearSession() {
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecReturnData: true,
            kSecMatchLimit: kSecMatchLimitOne,
        ]
        var ref: CFTypeRef?
        var localToken: String?
        if SecItemCopyMatching(query as CFDictionary, &ref) == errSecSuccess,
           let data = ref as? Data,
           let local = try? JSONDecoder().decode(GalleryIOSStoredSession.self, from: data) {
            localToken = local.token
        }
        let delQuery: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
        ]
        SecItemDelete(delQuery as CFDictionary)
        sharedSSO?.clear(matchingToken: localToken)
    }
}

final class InMemoryGalleryIOSCredentialStore: GalleryIOSCredentialStore, @unchecked Sendable {
    private let lock = NSLock()
    private var stored: GalleryIOSStoredSession?

    init(initial: GalleryIOSStoredSession? = nil) {
        self.stored = initial
    }

    func loadSession() -> GalleryIOSStoredSession? {
        lock.withLock { stored }
    }

    func saveSession(_ session: GalleryIOSStoredSession) throws {
        lock.withLock { stored = session }
    }

    func clearSession() {
        lock.withLock { stored = nil }
    }
}

@MainActor
private final class PresentationAnchorProvider: NSObject, ASAuthorizationControllerPresentationContextProviding, ASWebAuthenticationPresentationContextProviding {
    static let shared = PresentationAnchorProvider()

    func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor {
        Self.keyWindow()
    }

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        Self.keyWindow()
    }

    private static func keyWindow() -> ASPresentationAnchor {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        for scene in scenes {
            if let key = scene.windows.first(where: \.isKeyWindow) {
                return key
            }
        }
        return scenes.first?.windows.first ?? UIWindow()
    }
}

@MainActor
private final class PasskeyDelegateBridge: NSObject, ASAuthorizationControllerDelegate {
    private var cont: CheckedContinuation<[String: Any], Error>?

    func run(relyingParty: String, challenge: Data) async throws -> [String: Any] {
        try await withCheckedThrowingContinuation { continuation in
            self.cont = continuation
            let provider = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: relyingParty)
            let req = provider.createCredentialAssertionRequest(challenge: challenge)
            let ctrl = ASAuthorizationController(authorizationRequests: [req])
            ctrl.delegate = self
            ctrl.presentationContextProvider = PresentationAnchorProvider.shared
            ctrl.performRequests()
        }
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        guard let cred = authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else {
            cont?.resume(throwing: GalleryIOSError(message: "未收到通行密钥凭据", status: 401))
            cont = nil
            return
        }
        var resp: [String: Any] = [
            "clientDataJSON": GalleryIOSBase64URL.encode(cred.rawClientDataJSON),
            "authenticatorData": GalleryIOSBase64URL.encode(cred.rawAuthenticatorData),
            "signature": GalleryIOSBase64URL.encode(cred.signature),
        ]
        if let uh = cred.userID {
            resp["userHandle"] = GalleryIOSBase64URL.encode(uh)
        }
        let idStr = GalleryIOSBase64URL.encode(cred.credentialID)
        let payload: [String: Any] = [
            "id": idStr,
            "rawId": idStr,
            "type": "public-key",
            "response": resp,
        ]
        cont?.resume(returning: payload)
        cont = nil
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        cont?.resume(throwing: GalleryIOSError(message: error.localizedDescription, status: 401))
        cont = nil
    }
}

/// 独立「看图」iOS/iPadOS 认证与同源网络客户端。
@Observable
@MainActor
final class GalleryIOSClient {
    static let defaultBaseURL = URL(string: "https://hakoniwa.example.com")!
    static let userAgent = "HakoniwaGallery/1.0 (iPhone; iOS)"

    let baseURL: URL
    private let credentialStore: any GalleryIOSCredentialStore
    let session: URLSession
    private var passkeyBridge: PasskeyDelegateBridge?
    private var webAuthSession: ASWebAuthenticationSession?

    private(set) var authStatus: GalleryIOSAuthStatus = .unauthenticated
    private(set) var sessionToken: String?
    private(set) var accountDisplayName: String = ""
    private(set) var oidcEnabled: Bool = true

    init(
        baseURL: URL = GalleryIOSClient.defaultBaseURL,
        credentialStore: any GalleryIOSCredentialStore = KeychainGalleryIOSStore(),
        session: URLSession? = nil
    ) {
        self.baseURL = baseURL
        self.credentialStore = credentialStore
        if let session {
            self.session = session
        } else {
            let cfg = URLSessionConfiguration.default
            cfg.httpShouldSetCookies = false
            cfg.httpCookieAcceptPolicy = .never
            cfg.timeoutIntervalForRequest = 20
            cfg.timeoutIntervalForResource = 45
            cfg.urlCache = URLCache(memoryCapacity: 16 * 1024 * 1024, diskCapacity: 256 * 1024 * 1024, diskPath: "GalleryIOSImageCache")
            self.session = URLSession(configuration: cfg)
        }
        if let stored = credentialStore.loadSession(), !stored.token.isEmpty {
            self.sessionToken = stored.token
            self.authStatus = .authenticated(method: stored.method)
            self.accountDisplayName = stored.deviceName ?? ""
        }
    }

    var relyingParty: String {
        baseURL.host ?? "hakoniwa.example.com"
    }

    var originHeader: String {
        let scheme = baseURL.scheme ?? "https"
        let host = baseURL.host ?? "hakoniwa.example.com"
        if let port = baseURL.port {
            return "\(scheme)://\(host):\(port)"
        }
        return "\(scheme)://\(host)"
    }

    func url(for rawPath: String) -> URL? {
        guard !rawPath.isEmpty else { return nil }
        if rawPath.hasPrefix("https://") || rawPath.hasPrefix("http://") || rawPath.hasPrefix("file://") {
            return URL(string: rawPath)
        }
        return URL(string: rawPath, relativeTo: baseURL)?.absoluteURL
    }

    func isSameOrigin(_ url: URL) -> Bool {
        let targetScheme = url.scheme?.lowercased()
        let baseScheme = baseURL.scheme?.lowercased()
        let targetHost = url.host?.lowercased()
        let baseHost = baseURL.host?.lowercased()
        guard targetScheme == baseScheme, targetHost == baseHost else { return false }
        let defaultPort = (baseScheme == "https") ? 443 : 80
        let targetPort = url.port ?? defaultPort
        let basePort = baseURL.port ?? defaultPort
        return targetPort == basePort
    }

    func decorateRequest(_ req: inout URLRequest) {
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        guard let u = req.url, isSameOrigin(u) else { return }
        if let token = sessionToken, !token.isEmpty, let method = authStatus.method {
            req.setValue("\(method.cookieName)=\(token)", forHTTPHeaderField: "Cookie")
        }
        if let httpMethod = req.httpMethod?.uppercased(), httpMethod != "GET" && httpMethod != "HEAD" {
            req.setValue(originHeader, forHTTPHeaderField: "Origin")
        }
    }

    /// Pinterest 静态图（i.pinimg.com）直连失败时走箱庭 /api/gallery/px?u= 代理回退。
    func proxyFallbackURL(for rawURL: URL) -> URL? {
        guard rawURL.scheme?.lowercased() == "https",
              rawURL.host?.lowercased() == "i.pinimg.com" else { return nil }
        let encoded = Self.encodeQueryComponent(rawURL.absoluteString)
        return url(for: "/api/gallery/px?u=\(encoded)")
    }

    nonisolated static func encodeQueryComponent(_ raw: String) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&+=?#/")
        return raw.addingPercentEncoding(withAllowedCharacters: allowed) ?? raw
    }

    nonisolated static func queryString(_ pairs: [(String, String)]) -> String {
        pairs
            .filter { !$0.1.isEmpty }
            .map { "\(encodeQueryComponent($0.0))=\(encodeQueryComponent($0.1))" }
            .joined(separator: "&")
    }

    func markSessionExpired() {
        credentialStore.clearSession()
        sessionToken = nil
        accountDisplayName = ""
        authStatus = .unauthenticated
    }

    func json(_ path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> [String: Any] {
        guard let targetURL = url(for: path) else {
            throw GalleryIOSError(message: "请求地址无效", status: 0)
        }
        var req = URLRequest(url: targetURL)
        req.httpMethod = method
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        decorateRequest(&req)
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let parsed = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        guard (200..<300).contains(code) else {
            if code == 401, isSameOrigin(targetURL), authStatus.isAuthenticated {
                markSessionExpired()
            }
            let detail = (parsed?["detail"] as? String) ?? (parsed?["error"] as? String) ?? (code == 401 ? "请先登录箱庭" : "请求失败（\(code)）")
            throw GalleryIOSError(message: detail, status: code)
        }
        return parsed ?? [:]
    }

    @discardableResult
    func restoreSession() async -> GalleryIOSAuthStatus {
        guard let stored = credentialStore.loadSession(), !stored.token.isEmpty else {
            authStatus = .unauthenticated
            sessionToken = nil
            accountDisplayName = ""
            return .unauthenticated
        }
        sessionToken = stored.token
        authStatus = .authenticated(method: stored.method)
        accountDisplayName = stored.deviceName ?? ""
        do {
            let state = try await json("/api/auth/state")
            oidcEnabled = (state["oidc_enabled"] as? Bool) ?? true
            if (state["logged_in"] as? Bool) == true {
                let device = (state["device"] as? String) ?? stored.deviceName ?? ""
                accountDisplayName = device
                try? credentialStore.saveSession(GalleryIOSStoredSession(token: stored.token, method: stored.method, deviceName: device.isEmpty ? nil : device))
                return authStatus
            }
            markSessionExpired()
            return .unauthenticated
        } catch {
            // 离线或网络波动时保守保留本地会话，不误清空
            return authStatus
        }
    }

    func signInWithPasskey() async throws {
        authStatus = .authenticating
        do {
            let opts = try await json("/api/auth/login/options", method: "POST", body: [:])
            guard let challengeID = opts["challenge_id"] as? String,
                  let options = opts["options"] as? [String: Any],
                  let challengeB64 = options["challenge"] as? String,
                  let challengeData = GalleryIOSBase64URL.decode(challengeB64) else {
                throw GalleryIOSError(message: "无法获取通行密钥挑战", status: 500)
            }
            let rp = (options["rpId"] as? String) ?? relyingParty
            let bridge = PasskeyDelegateBridge()
            self.passkeyBridge = bridge
            defer { self.passkeyBridge = nil }
            let credential = try await bridge.run(relyingParty: rp, challenge: challengeData)

            guard let verifyURL = url(for: "/api/auth/login/verify") else {
                throw GalleryIOSError(message: "地址无效", status: 0)
            }
            var req = URLRequest(url: verifyURL)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue(originHeader, forHTTPHeaderField: "Origin")
            req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
            req.httpBody = try JSONSerialization.data(withJSONObject: [
                "challenge_id": challengeID,
                "credential": credential,
            ])
            let (data, resp) = try await session.data(for: req)
            let http = resp as? HTTPURLResponse
            let code = http?.statusCode ?? 0
            guard (200..<300).contains(code) else {
                let parsed = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                let detail = (parsed?["detail"] as? String) ?? "通行密钥校验失败（\(code)）"
                throw GalleryIOSError(message: detail, status: code)
            }
            guard let token = Self.extractCookie(named: "hk_session", from: http, for: baseURL) else {
                throw GalleryIOSError(message: "未收到登录会话凭证", status: 500)
            }
            sessionToken = token
            authStatus = .authenticated(method: .passkey)
            let state = try? await json("/api/auth/state")
            let device = (state?["device"] as? String) ?? UIDevice.current.name
            accountDisplayName = device
            try credentialStore.saveSession(GalleryIOSStoredSession(token: token, method: .passkey, deviceName: device))
        } catch {
            authStatus = sessionToken != nil ? authStatus : .unauthenticated
            throw error
        }
    }

    func signInWithOIDC() async throws {
        authStatus = .authenticating
        do {
            let state = try await json("/api/auth/state")
            if (state["oidc_enabled"] as? Bool) == false {
                throw GalleryIOSError(message: "服务端暂未开启 Pocket ID 登录", status: 404)
            }
            guard let loginURL = url(for: "/api/auth/oidc/login?native_scheme=hkgallery") else {
                throw GalleryIOSError(message: "登录地址无效", status: 0)
            }
            let callbackURL: URL = try await withCheckedThrowingContinuation { cont in
                let webAuth = ASWebAuthenticationSession(url: loginURL, callbackURLScheme: "hkgallery") { url, err in
                    if let err {
                        cont.resume(throwing: GalleryIOSError(message: err.localizedDescription, status: 401))
                    } else if let url {
                        cont.resume(returning: url)
                    } else {
                        cont.resume(throwing: GalleryIOSError(message: "登录已取消", status: 401))
                    }
                }
                webAuth.presentationContextProvider = PresentationAnchorProvider.shared
                webAuth.prefersEphemeralWebBrowserSession = false
                self.webAuthSession = webAuth
                webAuth.start()
            }
            self.webAuthSession = nil
            let code = try GalleryIOSOIDCParser.parseCallbackURL(callbackURL)

            guard let exchangeURL = url(for: "/api/auth/oidc/native-exchange") else {
                throw GalleryIOSError(message: "地址无效", status: 0)
            }
            var req = URLRequest(url: exchangeURL)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue(originHeader, forHTTPHeaderField: "Origin")
            req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
            req.httpBody = try JSONSerialization.data(withJSONObject: ["code": code, "scheme": "hkgallery"])
            let (data, resp) = try await session.data(for: req)
            let http = resp as? HTTPURLResponse
            let statusCode = http?.statusCode ?? 0
            guard (200..<300).contains(statusCode) else {
                let parsed = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                throw GalleryIOSError(message: (parsed?["detail"] as? String) ?? "登录交换失败（\(statusCode)）", status: statusCode)
            }
            let parsed = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            let cookieName = (parsed?["cookie_name"] as? String) ?? "hk_oidc_session"
            let method: GalleryIOSAuthMethod = (cookieName == "hk_session") ? .passkey : .oidc
            guard let token = Self.extractCookie(named: cookieName, from: http, for: baseURL)
                ?? Self.extractCookie(named: "hk_oidc_session", from: http, for: baseURL)
                ?? Self.extractCookie(named: "hk_session", from: http, for: baseURL) else {
                throw GalleryIOSError(message: "未收到登录凭证", status: 500)
            }
            let device = (parsed?["device"] as? String) ?? "Pocket ID"
            sessionToken = token
            accountDisplayName = device
            authStatus = .authenticated(method: method)
            try credentialStore.saveSession(GalleryIOSStoredSession(token: token, method: method, deviceName: device))
        } catch {
            self.webAuthSession = nil
            authStatus = sessionToken != nil ? authStatus : .unauthenticated
            throw error
        }
    }

    func signOut() async {
        if sessionToken != nil {
            _ = try? await json("/api/auth/logout", method: "POST", body: [:])
        }
        markSessionExpired()
    }

    /// 使用系统标准 HTTPCookie.cookies(withResponseHeaderFields:for:) 解析 Set-Cookie，兼容包含逗号的 Expires 属性。
    static func extractCookie(named name: String, from response: HTTPURLResponse?, for url: URL? = nil) -> String? {
        guard let response else { return nil }
        var fields: [String: String] = [:]
        for (k, v) in response.allHeaderFields {
            fields[String(describing: k)] = String(describing: v)
        }
        let targetURL = url ?? response.url ?? defaultBaseURL
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: fields, for: targetURL)
        return cookies.first(where: { $0.name == name })?.value
    }
}

/// 基于稳定资源 ID（如 `wall:<id>:t`、`atelier:<id>:r`）的本地磁盘缓存，
/// 彻底避免 Google Photos 60 分钟直链轮换造成的缓存雪崩，并保证离线重开可命中已缓存壁纸。
final class GalleryIOSStableDiskCache: @unchecked Sendable {
    private let rootURL: URL
    private let maxBytes: Int
    private let ioQueue = DispatchQueue(label: "org.hakoniwa.gallery.ios.stablecache", qos: .utility)

    init(directoryName: String = "GalleryIOSStableCache", maxBytes: Int = 512 * 1024 * 1024, rootOverride: URL? = nil) {
        if let rootOverride {
            self.rootURL = rootOverride
        } else {
            let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            self.rootURL = caches.appendingPathComponent(directoryName, isDirectory: true)
        }
        self.maxBytes = maxBytes
        try? FileManager.default.createDirectory(at: self.rootURL, withIntermediateDirectories: true)
    }

    static func fileName(for cacheID: String) -> String {
        let digest = SHA256.hash(data: Data(cacheID.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    private func fileURL(for cacheID: String) -> URL {
        rootURL.appendingPathComponent(Self.fileName(for: cacheID))
    }

    func read(cacheID: String) -> Data? {
        guard !cacheID.isEmpty else { return nil }
        let url = fileURL(for: cacheID)
        guard let data = try? Data(contentsOf: url), !data.isEmpty else { return nil }
        ioQueue.async {
            try? FileManager.default.setAttributes([.modificationDate: Date()], ofItemAtPath: url.path)
        }
        return data
    }

    func write(_ data: Data, cacheID: String) {
        guard !cacheID.isEmpty, !data.isEmpty else { return }
        let url = fileURL(for: cacheID)
        ioQueue.async { [weak self] in
            guard let self else { return }
            try? FileManager.default.createDirectory(at: self.rootURL, withIntermediateDirectories: true)
            try? data.write(to: url, options: .atomic)
            self.trimIfNeededSync()
        }
    }

    func totalBytes() -> Int {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: rootURL,
            includingPropertiesForKeys: [.fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else { return 0 }
        return files.reduce(0) { sum, url in
            let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            return sum + size
        }
    }

    func clear() {
        ioQueue.sync {
            try? FileManager.default.removeItem(at: rootURL)
            try? FileManager.default.createDirectory(at: rootURL, withIntermediateDirectories: true)
        }
    }

    private func trimIfNeededSync() {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: rootURL,
            includingPropertiesForKeys: [.fileSizeKey, .contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else { return }
        var entries: [(url: URL, size: Int, mtime: Date)] = []
        var total = 0
        for u in files {
            let rv = try? u.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
            let sz = rv?.fileSize ?? 0
            let dt = rv?.contentModificationDate ?? .distantPast
            entries.append((u, sz, dt))
            total += sz
        }
        guard total > maxBytes else { return }
        let target = Int(Double(maxBytes) * 0.82)
        for entry in entries.sorted(by: { $0.mtime < $1.mtime }) {
            guard total > target else { break }
            try? fm.removeItem(at: entry.url)
            total -= entry.size
        }
    }
}

/// 轻量级原生图片加载与降采样缓存（48 MiB 内存上限 + 稳定键离线磁盘缓存 + 结构化可取消 + 自动回退 Pinterest 代理）。
@MainActor
final class GalleryIOSImageLoader {
    private let client: GalleryIOSClient
    let stableDiskCache: GalleryIOSStableDiskCache
    private let cache = NSCache<NSString, UIImage>()
    private let bestKeyForLogical = NSCache<NSString, NSString>()
    private let decodeQueue = DispatchQueue(label: "org.hakoniwa.gallery.ios.decode", qos: .userInitiated, attributes: .concurrent)

    init(client: GalleryIOSClient, stableDiskCache: GalleryIOSStableDiskCache = GalleryIOSStableDiskCache()) {
        self.client = client
        self.stableDiskCache = stableDiskCache
        cache.totalCostLimit = 48 * 1024 * 1024
        cache.countLimit = 220
        bestKeyForLogical.countLimit = 600
    }

    nonisolated static func memoryKey(rawPath: String, cacheID: String, maxPixel: Int) -> String {
        let logical = cacheID.isEmpty ? rawPath : cacheID
        return "\(logical)#\(maxPixel)"
    }

    func cachedImage(rawPath: String, cacheID: String = "", maxPixel: Int) -> UIImage? {
        let key = Self.memoryKey(rawPath: rawPath, cacheID: cacheID, maxPixel: maxPixel)
        return cache.object(forKey: key as NSString)
    }

    func anyCachedImage(for item: GalleryIOSItem, page: Int = 0) -> UIImage? {
        let candidates: [String] = [
            item.cacheID("r", page: page),
            item.cacheID("t", page: page),
            item.regularURL(page: page),
            item.thumbURL(page: page),
            page == 0 ? item.thumb : "",
        ].filter { !$0.isEmpty }
        for logical in candidates {
            if let fullKey = bestKeyForLogical.object(forKey: logical as NSString),
               let img = cache.object(forKey: fullKey) {
                return img
            }
        }
        return nil
    }

    func loadImage(rawPath: String, fallbackPath: String = "", cacheID: String = "", maxPixel: Int = 900) async -> UIImage? {
        guard !rawPath.isEmpty, !Task.isCancelled else { return nil }
        let logical = cacheID.isEmpty ? rawPath : cacheID
        let cacheKey = Self.memoryKey(rawPath: rawPath, cacheID: cacheID, maxPixel: maxPixel)
        if let hit = cache.object(forKey: cacheKey as NSString) {
            return hit
        }
        guard let data = await fetchRawData(rawPath: rawPath, fallbackPath: fallbackPath, cacheID: cacheID),
              !Task.isCancelled else {
            return nil
        }
        let decoded = await decodeCancellable(data: data, maxPixel: maxPixel)
        guard let decoded, !Task.isCancelled else { return nil }
        let cost = Int(decoded.size.width * decoded.size.height * decoded.scale * decoded.scale * 4)
        cache.setObject(decoded, forKey: cacheKey as NSString, cost: max(1, cost))
        bestKeyForLogical.setObject(cacheKey as NSString, forKey: logical as NSString)
        return decoded
    }

    private func decodeCancellable(data: Data, maxPixel: Int) async -> UIImage? {
        guard !Task.isCancelled else { return nil }
        final class Flag: @unchecked Sendable {
            private let lock = NSLock()
            private var _cancelled = false
            var isCancelled: Bool { lock.withLock { _cancelled } }
            func cancel() { lock.withLock { _cancelled = true } }
        }
        let flag = Flag()
        return await withTaskCancellationHandler {
            await withCheckedContinuation { cont in
                decodeQueue.async {
                    if flag.isCancelled {
                        cont.resume(returning: nil)
                        return
                    }
                    let img = Self.downsample(data: data, maxPixel: maxPixel)
                    cont.resume(returning: flag.isCancelled ? nil : img)
                }
            }
        } onCancel: {
            flag.cancel()
        }
    }

    func fetchRawData(rawPath: String, fallbackPath: String = "", cacheID: String = "") async -> Data? {
        guard !Task.isCancelled else { return nil }
        if !cacheID.isEmpty, let diskHit = stableDiskCache.read(cacheID: cacheID) {
            return diskHit
        }
        var candidates: [URL] = []
        if let u = client.url(for: rawPath) {
            candidates.append(u)
            if let proxy = client.proxyFallbackURL(for: u) {
                candidates.append(proxy)
            }
        }
        if !fallbackPath.isEmpty, let fb = client.url(for: fallbackPath), !candidates.contains(fb) {
            candidates.append(fb)
            if let proxy = client.proxyFallbackURL(for: fb), !candidates.contains(proxy) {
                candidates.append(proxy)
            }
        }
        for target in candidates {
            if Task.isCancelled { return nil }
            var req = URLRequest(url: target)
            req.cachePolicy = .returnCacheDataElseLoad
            client.decorateRequest(&req)
            do {
                let (data, resp) = try await client.session.data(for: req)
                if Task.isCancelled { return nil }
                if let http = resp as? HTTPURLResponse,
                   (200..<300).contains(http.statusCode),
                   !data.isEmpty {
                    if !cacheID.isEmpty {
                        stableDiskCache.write(data, cacheID: cacheID)
                    }
                    return data
                }
            } catch {
                if Task.isCancelled || (error as? URLError)?.code == .cancelled { return nil }
                continue
            }
        }
        return nil
    }

    var diskCacheUsageBytes: Int {
        (client.session.configuration.urlCache?.currentDiskUsage ?? 0) + stableDiskCache.totalBytes()
    }

    func clearCaches() {
        cache.removeAllObjects()
        bestKeyForLogical.removeAllObjects()
        client.session.configuration.urlCache?.removeAllCachedResponses()
        stableDiskCache.clear()
    }

    nonisolated static func downsample(data: Data, maxPixel: Int) -> UIImage? {
        guard let src = CGImageSourceCreateWithData(data as CFData, nil) else {
            return UIImage(data: data)
        }
        if maxPixel <= 0 {
            if let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) {
                return UIImage(cgImage: cg)
            }
            return UIImage(data: data)
        }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel,
        ]
        if let cg = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) {
            return UIImage(cgImage: cg)
        }
        return UIImage(data: data)
    }
}

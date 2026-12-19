import Foundation

/// 独立「看图」客户端与箱庭后端之间的认证方式（对齐服务端 Passkey `hk_session` 与 OIDC `hk_oidc_session`）。
enum GalleryAuthMethod: String, Codable, Equatable, Sendable {
    case passkey
    case oidc
    case shellCookie

    var cookieName: String {
        switch self {
        case .oidc: return "hk_oidc_session"
        case .passkey, .shellCookie: return "hk_session"
        }
    }
}

/// 看图会话状态。
enum GalleryAuthStatus: Equatable, Sendable {
    case unknown
    case unauthenticated
    case authenticated(method: GalleryAuthMethod)

    var isAuthenticated: Bool {
        if case .authenticated = self { return true }
        return false
    }

    var method: GalleryAuthMethod? {
        if case .authenticated(let method) = self { return method }
        return nil
    }

    var shortLabel: String {
        switch self {
        case .unknown: return "检查中"
        case .unauthenticated: return "未登录"
        case .authenticated(let method):
            switch method {
            case .passkey: return "通行密钥"
            case .oidc: return "已登录"
            case .shellCookie: return "已连接"
            }
        }
    }

    var detailMessage: String {
        switch self {
        case .unknown:
            return "正在确认箱庭会话状态…"
        case .unauthenticated:
            return "尚未登录箱庭，请使用通行密钥或 Pocket ID 登录"
        case .authenticated(let method):
            switch method {
            case .passkey: return "已通过通行密钥连接箱庭"
            case .oidc: return "已通过 Pocket ID 连接箱庭"
            case .shellCookie: return "已连接箱庭"
            }
        }
    }
}

/// 会话与凭据注入契约：
/// - 旧壳（clients/mac）继续走 WKWebView cookie 同步，不依赖此协议；
/// - 独立端（clients/gallery-mac）注入 `GalleryAuthManager`，支持 Passkey（`webcredentials:hakoniwa.example.com`）与 OIDC（Pocket ID）并将令牌持久化到 Keychain。
protocol GalleryAuthSessionProvider: AnyObject, Sendable {
    var baseURL: URL { get }
    var relyingParty: String { get }
    var status: GalleryAuthStatus { get }
    var sessionToken: String? { get }
    var sessionCookieName: String { get }
    var accountDisplayName: String? { get }

    func decorateRequest(_ request: inout URLRequest)
    func restoreSession() async -> GalleryAuthStatus
    func signInWithPasskey() async throws
    func signInWithOIDC() async throws
    func signOut() async
}

extension GalleryAuthSessionProvider {
    var relyingParty: String { baseURL.host ?? "hakoniwa.example.com" }
    var sessionCookieName: String { status.method?.cookieName ?? "hk_session" }
    var accountDisplayName: String? { nil }

    func decorateRequest(_ request: inout URLRequest) {
        guard let url = request.url,
              let reqScheme = url.scheme?.lowercased(),
              let targetScheme = baseURL.scheme?.lowercased(),
              let reqHost = url.host?.lowercased(),
              let targetHost = baseURL.host?.lowercased(),
              reqScheme == targetScheme,
              reqHost == targetHost,
              url.port == baseURL.port else { return }
        // 严禁在明文 http 下发送会话 Cookie（仅本地环回测试例外）
        let isLoopback = (reqHost == "localhost" || reqHost == "127.0.0.1")
        guard reqScheme == "https" || isLoopback else { return }
        request.setValue("HakoniwaGallery/1.0 (Macintosh; macOS)", forHTTPHeaderField: "User-Agent")
        if let token = sessionToken, !token.isEmpty {
            request.setValue("\(sessionCookieName)=\(token)", forHTTPHeaderField: "Cookie")
        }
    }
}

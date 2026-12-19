import Foundation

enum MailAuthMethod: String, Codable, Sendable {
    case passkey
    case oidc

    var cookieName: String {
        switch self {
        case .passkey: return "hk_session"
        case .oidc: return "hk_oidc_session"
        }
    }

    var displayName: String {
        switch self {
        case .passkey: return "通行密钥"
        case .oidc: return "Pocket ID"
        }
    }
}

struct MailStoredSession: Codable, Equatable, Sendable {
    let token: String
    let method: MailAuthMethod
    let deviceName: String?
    let serverURL: String

    init(token: String, method: MailAuthMethod, deviceName: String? = nil, serverURL: String = MailAuthConfig.defaultServerURLString) {
        self.token = token
        self.method = method
        self.deviceName = deviceName
        self.serverURL = serverURL
    }
}

protocol MailSessionStoring: Sendable {
    func loadSession() -> MailStoredSession?
    func saveSession(_ session: MailStoredSession) throws
    func clearSession()
}

enum MailKeychainError: LocalizedError {
    case encodeFailed
    case saveFailed(OSStatus)

    var errorDescription: String? {
        switch self {
        case .encodeFailed: return "无法编码登录会话"
        case .saveFailed(let st): return "无法保存登录会话到系统钥匙串（状态 \(st)）"
        }
    }
}

/// 严格复用 clients/mac-shared/MacSessionKeychain.swift（数据保护钥匙串），绝不反复请求钥匙串密码。
final class MailKeychainStore: MailSessionStoring, @unchecked Sendable {
    static let defaultService = "org.hakoniwa.mail"
    static let defaultAccount = "session"

    private let keychain: MacSessionKeychain
    private let sharedSSO: HakoniwaSharedSessionStore?

    init(
        service: String = defaultService,
        account: String = defaultAccount,
        sharedSSO: HakoniwaSharedSessionStore? = .shared
    ) {
        self.keychain = MacSessionKeychain(service: service, account: account)
        self.sharedSSO = sharedSSO
    }

    func loadSession() -> MailStoredSession? {
        if let shared = sharedSSO?.load(), !shared.token.isEmpty {
            let method: MailAuthMethod = shared.isOIDC ? .oidc : .passkey
            return MailStoredSession(
                token: shared.token,
                method: method,
                deviceName: shared.deviceName,
                serverURL: shared.serverURL
            )
        }
        guard let data = keychain.load(), !data.isEmpty,
              let local = try? JSONDecoder().decode(MailStoredSession.self, from: data),
              !local.token.isEmpty else { return nil }
        // 无感迁移：把本 App 已有会话同步提升至跨 App 共享单点登录组
        _ = sharedSSO?.saveToken(
            local.token,
            cookieName: local.method.cookieName,
            serverURL: local.serverURL,
            deviceName: local.deviceName
        )
        return local
    }

    func saveSession(_ session: MailStoredSession) throws {
        guard let data = try? JSONEncoder().encode(session), !data.isEmpty else {
            throw MailKeychainError.encodeFailed
        }
        let status = keychain.save(data)
        _ = sharedSSO?.saveToken(
            session.token,
            cookieName: session.method.cookieName,
            serverURL: session.serverURL,
            deviceName: session.deviceName
        )
        guard status == errSecSuccess else {
            throw MailKeychainError.saveFailed(status)
        }
    }

    func clearSession() {
        let localToken: String? = keychain.load()
            .flatMap { try? JSONDecoder().decode(MailStoredSession.self, from: $0) }?.token
        keychain.clear()
        sharedSSO?.clear(matchingToken: localToken)
    }
}

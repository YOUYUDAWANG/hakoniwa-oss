import Foundation
#if os(macOS)
import LocalAuthentication
#endif
import Security

/// 全箱庭原生客户端（信箱 / 书箱 / 影厅 / 看图 / 音栖 / 箱庭）共享单点登录（SSO）会话模型。
/// 通过同一 Apple Developer Team（）的共享 Keychain Access Group 共享 `hk_session` / `hk_oidc_session`。
struct HakoniwaSharedSession: Codable, Equatable, Sendable {
    static let defaultServerURL = "https://hakoniwa.example.com"
    static let defaultCookieName = "hk_session"
    static let oidcCookieName = "hk_oidc_session"

    let token: String
    let cookieName: String
    let serverURL: String
    let deviceName: String?
    let updatedAt: TimeInterval

    init(
        token: String,
        cookieName: String = HakoniwaSharedSession.defaultCookieName,
        serverURL: String = HakoniwaSharedSession.defaultServerURL,
        deviceName: String? = nil,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanedCookie = cookieName.trimmingCharacters(in: .whitespacesAndNewlines)
        self.cookieName = cleanedCookie.isEmpty ? Self.defaultCookieName : cleanedCookie
        self.serverURL = Self.normalizeServer(serverURL)
        self.deviceName = deviceName
        self.updatedAt = updatedAt
    }

    var isOIDC: Bool { cookieName == Self.oidcCookieName }
    var cookieHeaderValue: String { "\(cookieName)=\(token)" }

    static func normalizeServer(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return defaultServerURL }
        return trimmed.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    func matchesServer(_ rawServer: String?) -> Bool {
        guard let rawServer, !rawServer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return true
        }
        let targetHost = URL(string: Self.normalizeServer(rawServer))?.host?.lowercased()
        let myHost = URL(string: serverURL)?.host?.lowercased()
        if let targetHost, let myHost {
            return targetHost == myHost
        }
        return Self.normalizeServer(rawServer).lowercased() == serverURL.lowercased()
    }
}

/// 跨 App 共享单点登录钥匙串存储。
/// - macOS：强制使用 Data Protection Keychain + `LAContext.interactionNotAllowed = true`，绝不弹钥匙串密码窗。
/// - iOS：使用 `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` + 共享 Access Group。
/// - 单元测试环境：自动隔离到进程内存存储，避免测试误清或污染本机真实登录态。
final class HakoniwaSharedSessionStore: @unchecked Sendable {
    static let sharedAccessGroup = ".org.hakoniwa.shared-session"
    static let defaultService = "org.hakoniwa.hakoniwa.sso"
    static let defaultAccount = "primary_v1"

    static let shared = HakoniwaSharedSessionStore()

    private static var isRunningTests: Bool {
        NSClassFromString("XCTestCase") != nil
            || ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil
    }

    private let accessGroup: String?
    private let service: String
    private let account: String
    private let useInMemory: Bool
    private let lock = NSLock()
    private var memorySession: HakoniwaSharedSession?

    init(
        accessGroup: String? = HakoniwaSharedSessionStore.sharedAccessGroup,
        service: String = HakoniwaSharedSessionStore.defaultService,
        account: String = HakoniwaSharedSessionStore.defaultAccount,
        inMemory: Bool = HakoniwaSharedSessionStore.isRunningTests
    ) {
        self.accessGroup = accessGroup
        self.service = service
        self.account = account
        self.useInMemory = inMemory
    }

    private func baseQuery() -> [String: Any] {
        var q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        if let accessGroup, !accessGroup.isEmpty {
            q[kSecAttrAccessGroup as String] = accessGroup
        }
        #if os(macOS)
        let context = LAContext()
        context.interactionNotAllowed = true
        q[kSecUseAuthenticationContext as String] = context
        q[kSecUseDataProtectionKeychain as String] = true
        #endif
        return q
    }

    enum LoadResult: Equatable {
        case found(HakoniwaSharedSession)
        case notFound
        case mismatchedServer
        case error(OSStatus)
    }

    func loadWithStatus(matchingServer serverURL: String? = nil) -> LoadResult {
        lock.withLock {
            let decoded: HakoniwaSharedSession
            if useInMemory {
                guard let mem = memorySession, !mem.token.isEmpty else { return .notFound }
                decoded = mem
            } else {
                var q = baseQuery()
                q[kSecReturnData as String] = true
                q[kSecMatchLimit as String] = kSecMatchLimitOne
                var result: CFTypeRef?
                let status = SecItemCopyMatching(q as CFDictionary, &result)
                if status == errSecItemNotFound {
                    return .notFound
                }
                guard status == errSecSuccess else {
                    return .error(status)
                }
                guard let data = result as? Data,
                      let session = try? JSONDecoder().decode(HakoniwaSharedSession.self, from: data),
                      !session.token.isEmpty else {
                    return .error(errSecDecode)
                }
                decoded = session
            }
            guard decoded.matchesServer(serverURL) else { return .mismatchedServer }
            return .found(decoded)
        }
    }

    func load(matchingServer serverURL: String? = nil) -> HakoniwaSharedSession? {
        if case let .found(session) = loadWithStatus(matchingServer: serverURL) {
            return session
        }
        return nil
    }

    @discardableResult
    func save(_ session: HakoniwaSharedSession) -> OSStatus {
        lock.withLock {
            guard !session.token.isEmpty else { return errSecParam }
            if useInMemory {
                memorySession = session
                return errSecSuccess
            }
            guard let data = try? JSONEncoder().encode(session), !data.isEmpty else {
                return errSecParam
            }
            let q = baseQuery()
            let changes: [String: Any] = [kSecValueData as String: data]
            var status = SecItemUpdate(q as CFDictionary, changes as CFDictionary)
            if status == errSecItemNotFound {
                var item = q
                item[kSecValueData as String] = data
                item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
                status = SecItemAdd(item as CFDictionary, nil)
            }
            return status
        }
    }

    /// 便捷保存：把当前 App 登录拿到的 token / cookieName 广播进共享 SSO 组。
    @discardableResult
    func saveToken(
        _ token: String,
        cookieName: String = HakoniwaSharedSession.defaultCookieName,
        serverURL: String = HakoniwaSharedSession.defaultServerURL,
        deviceName: String? = nil
    ) -> OSStatus {
        let cleaned = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return errSecParam }
        return save(HakoniwaSharedSession(
            token: cleaned,
            cookieName: cookieName,
            serverURL: serverURL,
            deviceName: deviceName
        ))
    }

    /// 主动登出时清空共享 SSO 组；若传入 `expectedToken`，仅当共享组里正是该 token 时才清，防误杀其他 App 刚刷新好的新会话。
    func clear(matchingToken expectedToken: String? = nil) {
        lock.withLock {
            if let expected = expectedToken?.trimmingCharacters(in: .whitespacesAndNewlines), !expected.isEmpty {
                if useInMemory {
                    if memorySession?.token == expected { memorySession = nil }
                    return
                }
                var q = baseQuery()
                q[kSecReturnData as String] = true
                q[kSecMatchLimit as String] = kSecMatchLimitOne
                var result: CFTypeRef?
                if SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess,
                   let data = result as? Data,
                   let existing = try? JSONDecoder().decode(HakoniwaSharedSession.self, from: data),
                   existing.token != expected {
                    return
                }
            }
            if useInMemory {
                memorySession = nil
                return
            }
            SecItemDelete(baseQuery() as CFDictionary)
        }
    }

    /// 被动遇到 401 时调用：若共享组已被其他 App 更新为不同的新 token，返回新会话供无感热切换；否则精准清理失效 token 并返回 nil。
    func adoptFresherOrClear(expiredToken: String, matchingServer serverURL: String? = nil) -> HakoniwaSharedSession? {
        let cleaned = expiredToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if let current = load(matchingServer: serverURL), !current.token.isEmpty, current.token != cleaned {
            return current
        }
        clear(matchingToken: cleaned)
        return nil
    }
}

import Foundation
import Security

/// 「箱庭」的 API key 与会话凭据存在钥匙串里，不放 UserDefaults；`hk_session` 接入全家族共享单点登录组。
enum Keychain {
    private static let service = "org.hakoniwa.hibi"
    private static let sharedSessionAccount = "hk_session"

    static func sessionCookieName() -> String {
        HakoniwaSharedSessionStore.shared.load()?.cookieName ?? HakoniwaSharedSession.defaultCookieName
    }

    static func get(_ account: String) -> String? {
        if account == sharedSessionAccount,
           let shared = HakoniwaSharedSessionStore.shared.load(),
           !shared.token.isEmpty {
            return shared.token
        }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account, kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
        let local = String(data: data, encoding: .utf8)
        if account == sharedSessionAccount, let local, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    static func set(_ value: String, for account: String) {
        let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                   kSecAttrAccount as String: account]
        var oldLocal: String?
        if value.isEmpty && account == sharedSessionAccount {
            var readQ = base
            readQ[kSecReturnData as String] = true
            readQ[kSecMatchLimit as String] = kSecMatchLimitOne
            var out: AnyObject?
            if SecItemCopyMatching(readQ as CFDictionary, &out) == errSecSuccess, let data = out as? Data {
                oldLocal = String(data: data, encoding: .utf8)
            }
        }
        SecItemDelete(base as CFDictionary)
        guard !value.isEmpty else {
            if account == sharedSessionAccount {
                HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
            }
            return
        }
        var add = base
        add[kSecValueData as String] = Data(value.utf8)
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(add as CFDictionary, nil)
        if account == sharedSessionAccount {
            _ = HakoniwaSharedSessionStore.shared.saveToken(value)
        }
    }
}

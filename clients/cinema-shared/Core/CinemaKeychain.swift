import Foundation
import Security

enum CinemaKeychain {
    private static let service = "org.hakoniwa.cinema.auth"
    private static let sharedSessionAccount = "hk_session"

    static func sessionCookieName() -> String {
        HakoniwaSharedSessionStore.shared.load()?.cookieName ?? HakoniwaSharedSession.defaultCookieName
    }

    #if os(macOS)
    private static func storage(_ account: String) -> MacSessionKeychain {
        .init(service: service, account: account)
    }

    static func save(_ value: String, account: String) throws {
        guard !value.isEmpty else { return clear(account: account) }
        let status = storage(account).save(Data(value.utf8))
        if account == sharedSessionAccount {
            _ = HakoniwaSharedSessionStore.shared.saveToken(value)
        }
        guard status == errSecSuccess else { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }

    static func load(account: String) -> String? {
        if account == sharedSessionAccount,
           let shared = HakoniwaSharedSessionStore.shared.load(),
           !shared.token.isEmpty {
            return shared.token
        }
        guard let data = storage(account).load(), !data.isEmpty,
              let local = String(data: data, encoding: .utf8) else { return nil }
        if account == sharedSessionAccount, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    static func clear(account: String) {
        let oldLocal = account == sharedSessionAccount
            ? storage(account).load().flatMap { String(data: $0, encoding: .utf8) }
            : nil
        storage(account).clear()
        if account == sharedSessionAccount {
            HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
        }
    }
    #else
    static func save(_ value: String, account: String) throws {
        guard !value.isEmpty else { clear(account: account); return }
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let attrs: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        var status = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if status == errSecItemNotFound {
            var add = query
            add[kSecValueData as String] = data
            add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(add as CFDictionary, nil)
        }
        if account == sharedSessionAccount {
            _ = HakoniwaSharedSessionStore.shared.saveToken(value)
        }
        guard status == errSecSuccess else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(status))
        }
    }

    static func load(account: String) -> String? {
        if account == sharedSessionAccount,
           let shared = HakoniwaSharedSessionStore.shared.load(),
           !shared.token.isEmpty {
            return shared.token
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var ref: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &ref)
        guard status == errSecSuccess, let data = ref as? Data, !data.isEmpty,
              let local = String(data: data, encoding: .utf8) else { return nil }
        if account == sharedSessionAccount, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    static func clear(account: String) {
        var oldLocal: String?
        if account == sharedSessionAccount {
            let readQ: [String: Any] = [
                kSecClass as String: kSecClassGenericPassword,
                kSecAttrService as String: service,
                kSecAttrAccount as String: account,
                kSecReturnData as String: true,
                kSecMatchLimit as String: kSecMatchLimitOne,
            ]
            var ref: CFTypeRef?
            if SecItemCopyMatching(readQ as CFDictionary, &ref) == errSecSuccess,
               let data = ref as? Data {
                oldLocal = String(data: data, encoding: .utf8)
            }
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
        if account == sharedSessionAccount {
            HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
        }
    }
    #endif
}

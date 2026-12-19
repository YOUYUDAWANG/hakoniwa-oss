import Foundation
import LocalAuthentication
import Security

/// App-private Data Protection keychain. Only old login-keychain records need migration.
struct MacSessionKeychain {
    let service: String
    let account: String
    private static let lock = NSLock()

    private var base: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service, kSecAttrAccount as String: account]
    }

    private var query: [String: Any] {
        var q = base
        let context = LAContext()
        context.interactionNotAllowed = true
        q[kSecUseAuthenticationContext as String] = context
        q[kSecUseDataProtectionKeychain as String] = true
        return q
    }

    // Never resurrect a legacy session after logout, even if deletion was denied.
    private var marker: String { "mac.session.v1.\(service).\(account)" }

    private func read(_ attributes: [String: Any]) -> (OSStatus, Data?) {
        var q = attributes
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &result)
        return (status, result as? Data)
    }

    // LAContext alone does not suppress prompts from the legacy file keychain.
    // Serialize the short synchronous section and restore the previous policy.
    private func legacy<T>(_ body: ([String: Any]) -> T) -> T? {
        var allowed = DarwinBoolean(false)
        guard SecKeychainGetUserInteractionAllowed(&allowed) == errSecSuccess,
              SecKeychainSetUserInteractionAllowed(false) == errSecSuccess else { return nil }
        defer { SecKeychainSetUserInteractionAllowed(allowed.boolValue) }
        var q = base
        q[kSecUseDataProtectionKeychain as String] = false
        return body(q)
    }

    func load() -> Data? {
        Self.lock.withLock {
            let state = UserDefaults.standard.string(forKey: marker)
            guard state != "cleared" else { return nil }
            let (status, data) = read(query)
            if status == errSecSuccess { return data }
            guard status == errSecItemNotFound, state == nil,
                  let (oldStatus, old) = legacy(read), oldStatus == errSecSuccess,
                  let old, !old.isEmpty else { return nil }
            // A failed copy must leave the original available to the next launch.
            _ = write(old)
            return old
        }
    }

    private func write(_ data: Data) -> OSStatus {
        let q = query
        let changes = [kSecValueData as String: data]
        var status = SecItemUpdate(q as CFDictionary, changes as CFDictionary)
        if status == errSecItemNotFound {
            var item = q
            item[kSecValueData as String] = data
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(item as CFDictionary, nil)
        }
        if status == errSecSuccess { UserDefaults.standard.set("stored", forKey: marker) }
        return status
    }

    @discardableResult
    func save(_ data: Data) -> OSStatus {
        Self.lock.withLock {
            guard !data.isEmpty else { return errSecParam }
            return write(data)
        }
    }

    func clear() {
        Self.lock.withLock {
            UserDefaults.standard.set("cleared", forKey: marker)
            SecItemDelete(query as CFDictionary)
            _ = legacy { SecItemDelete($0 as CFDictionary) }
        }
    }
}

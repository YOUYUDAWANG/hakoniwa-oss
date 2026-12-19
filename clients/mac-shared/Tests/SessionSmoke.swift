import Foundation
import Security

// Signed, two-process smoke test. Only touches a fresh random test service.
@main
struct SessionSmoke {
    static func main() throws {
        guard SecKeychainSetUserInteractionAllowed(false) == errSecSuccess else { exit(3) }
        let args = CommandLine.arguments
        guard args.count == 3, let id = UUID(uuidString: args[2]) else { exit(2) }
        let service = "test.mac.session." + id.uuidString
        let store = MacSessionKeychain(service: service, account: "fixture")
        let other = MacSessionKeychain(service: service, account: "other")
        let old = Data("fixture-one".utf8)
        let next = Data("fixture-two".utf8)
        let legacy: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: "fixture",
            kSecUseDataProtectionKeychain as String: false,
            kSecValueData as String: old
        ]
        func check(_ ok: Bool, _ step: String) {
            if !ok { print("FAIL", step); exit(1) }
        }
        switch args[1] {
        case "seed":
            check(store.load() == nil, "absent")
            let result = SecItemAdd(legacy as CFDictionary, nil)
            check(result == errSecSuccess, "legacy fixture \(result)")
            check(store.load() == old, "migration")
            var protected = legacy
            protected.removeValue(forKey: kSecValueData as String)
            protected[kSecUseDataProtectionKeychain as String] = true
            protected[kSecReturnData as String] = true
            var resultData: CFTypeRef?
            check(SecItemCopyMatching(protected as CFDictionary, &resultData) == errSecSuccess
                  && resultData as? Data == old, "protected copy")
            var allowed = DarwinBoolean(true)
            check(SecKeychainGetUserInteractionAllowed(&allowed) == errSecSuccess
                  && !allowed.boolValue, "restore prior interaction policy")
            let status = store.save(next)
            check(status == errSecSuccess, "protected write \(status)")
            check(store.save(Data()) == errSecParam, "reject empty")
            check(other.load() == nil, "isolation")
        case "verify":
            check(store.load() == next, "relaunch")
            store.clear()
            check(store.load() == nil, "logout")
            check(store.save(next) == errSecSuccess && store.load() == next, "sign in again")
            store.clear()
            // Simulate a legacy record that survived logout.
            check(SecItemAdd(legacy as CFDictionary, nil) == errSecSuccess, "legacy fixture after logout")
            check(store.load() == nil, "no resurrection")
            store.clear()
            UserDefaults.standard.removeObject(forKey: "mac.session.v1.\(service).fixture")
        case "clean": store.clear()
        default: exit(2)
        }
        print("PASS", args[1])
    }
}

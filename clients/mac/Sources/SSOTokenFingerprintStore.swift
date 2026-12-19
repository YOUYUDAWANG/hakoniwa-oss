import CryptoKit
import Foundation

/// Mac 壳层最近注入/同步过的 SSO Token 指纹持久化：
/// 严禁把明文会话 token 写入 UserDefaults，仅存 SHA256 十六进制指纹，并在读取时自动迁移并删除历史明文键。
enum HKSSOTokenFingerprintStore {
    static let legacyPlaintextTokenKey = "hk.sso.lastInjectedToken"
    static let tokenHashKey = "hk.sso.lastInjectedTokenHash"
    static let updatedAtKey = "hk.sso.lastInjectedUpdatedAt"

    static func sha256Hex(_ token: String) -> String {
        let digest = SHA256.hash(data: Data(token.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    static func load(defaults: UserDefaults = .standard) -> (tokenHash: String, updatedAt: TimeInterval)? {
        let existingHash = (defaults.string(forKey: tokenHashKey) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if let legacyPlain = defaults.string(forKey: legacyPlaintextTokenKey) {
            defaults.removeObject(forKey: legacyPlaintextTokenKey)
            let cleaned = legacyPlain.trimmingCharacters(in: .whitespacesAndNewlines)
            if existingHash.isEmpty, !cleaned.isEmpty {
                let hash = sha256Hex(cleaned)
                let ts = defaults.double(forKey: updatedAtKey)
                defaults.set(hash, forKey: tokenHashKey)
                return (hash, ts)
            }
        }
        guard !existingHash.isEmpty else { return nil }
        let ts = defaults.double(forKey: updatedAtKey)
        return (existingHash, ts)
    }

    static func save(token: String, updatedAt: TimeInterval, defaults: UserDefaults = .standard) {
        defaults.removeObject(forKey: legacyPlaintextTokenKey)
        let cleaned = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else {
            clear(defaults: defaults)
            return
        }
        defaults.set(sha256Hex(cleaned), forKey: tokenHashKey)
        defaults.set(updatedAt, forKey: updatedAtKey)
    }

    static func clear(defaults: UserDefaults = .standard) {
        defaults.removeObject(forKey: legacyPlaintextTokenKey)
        defaults.removeObject(forKey: tokenHashKey)
        defaults.removeObject(forKey: updatedAtKey)
    }

    static func matches(token: String, storedHash: String) -> Bool {
        guard !token.isEmpty, !storedHash.isEmpty else { return false }
        return sha256Hex(token) == storedHash
    }
}

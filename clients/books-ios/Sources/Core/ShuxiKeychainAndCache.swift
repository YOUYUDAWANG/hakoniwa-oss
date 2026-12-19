import Foundation
import OSLog
import Security

private let shuxiStorageLogger = Logger(subsystem: "org.hakoniwa.shuxi", category: "Storage")

enum Keychain {
    private static let primaryService = "org.hakoniwa.shuxi"
    private static let sharedSessionAccount = "hk_session"

    static func sessionCookieName() -> String {
        HakoniwaSharedSessionStore.shared.load()?.cookieName ?? HakoniwaSharedSession.defaultCookieName
    }

    #if os(macOS)
    private static func storage(_ account: String) -> MacSessionKeychain {
        .init(service: primaryService, account: account)
    }

    static func get(_ account: String) -> String? {
        if account == sharedSessionAccount,
           let shared = HakoniwaSharedSessionStore.shared.load(),
           !shared.token.isEmpty {
            return shared.token
        }
        let local = storage(account).load().flatMap { String(data: $0, encoding: .utf8) }
        if account == sharedSessionAccount, let local, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    @discardableResult
    static func set(_ value: String, for account: String) -> Bool {
        if value.isEmpty {
            let oldLocal = account == sharedSessionAccount
                ? storage(account).load().flatMap { String(data: $0, encoding: .utf8) }
                : nil
            storage(account).clear()
            if account == sharedSessionAccount {
                HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
            }
            return true
        }
        let status = storage(account).save(Data(value.utf8))
        if account == sharedSessionAccount {
            _ = HakoniwaSharedSessionStore.shared.saveToken(value)
        }
        if status != errSecSuccess {
            shuxiStorageLogger.error("macOS keychain save failed for account \(account, privacy: .private): OSStatus \(status)")
            return false
        }
        return true
    }
    #else
    static func get(_ account: String) -> String? {
        if account == sharedSessionAccount,
           let shared = HakoniwaSharedSessionStore.shared.load(),
           !shared.token.isEmpty {
            return shared.token
        }
        let q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: primaryService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let data = out as? Data else { return nil }
        let local = String(data: data, encoding: .utf8)
        if account == sharedSessionAccount, let local, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    @discardableResult
    static func set(_ value: String, for account: String) -> Bool {
        let base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: primaryService,
            kSecAttrAccount as String: account,
        ]
        var oldLocal: String?
        if value.isEmpty && account == sharedSessionAccount {
            var readQ = base
            readQ[kSecReturnData as String] = true
            readQ[kSecMatchLimit as String] = kSecMatchLimitOne
            var out: AnyObject?
            if SecItemCopyMatching(readQ as CFDictionary, &out) == errSecSuccess,
               let data = out as? Data {
                oldLocal = String(data: data, encoding: .utf8)
            }
        }
        SecItemDelete(base as CFDictionary)
        guard !value.isEmpty else {
            if account == sharedSessionAccount {
                HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
            }
            return true
        }
        var add = base
        add[kSecValueData as String] = Data(value.utf8)
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let status = SecItemAdd(add as CFDictionary, nil)
        if account == sharedSessionAccount {
            _ = HakoniwaSharedSessionStore.shared.saveToken(value)
        }
        if status != errSecSuccess {
            shuxiStorageLogger.error("iOS keychain save failed for account \(account, privacy: .private): OSStatus \(status)")
            return false
        }
        return true
    }
    #endif
}

enum ShuxiSecureWriteOptions {
    static var value: Data.WritingOptions {
        #if os(iOS)
        [.atomic, .completeFileProtectionUntilFirstUserAuthentication]
        #else
        [.atomic]
        #endif
    }
}

final class LocalSnapshotCache {
    static let shared = LocalSnapshotCache()

    private let directory: URL
    private let fm: FileManager
    private let lock = NSLock()
    private var _lastError: String?

    var lastError: String? {
        lock.lock()
        defer { lock.unlock() }
        return _lastError
    }

    init(directory: URL? = nil, fileManager: FileManager = .default) {
        self.fm = fileManager
        if let directory {
            self.directory = directory
        } else {
            let base = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? fileManager.temporaryDirectory
            self.directory = base.appendingPathComponent("ShuxiSnapshotCache", isDirectory: true)
        }
        ensureDirectory()
    }

    private func recordError(_ message: String?) {
        lock.lock()
        _lastError = message
        lock.unlock()
    }

    @discardableResult
    private func ensureDirectory() -> Bool {
        var dir = directory
        if !fm.fileExists(atPath: dir.path) {
            do {
                try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            } catch {
                let msg = "Failed to create snapshot directory \(dir.path): \(error.localizedDescription)"
                recordError(msg)
                shuxiStorageLogger.error("\(msg, privacy: .public)")
                return false
            }
        }
        var rv = URLResourceValues()
        rv.isExcludedFromBackup = true
        do {
            try dir.setResourceValues(rv)
        } catch {
            shuxiStorageLogger.warning("Failed to exclude snapshot directory from backup: \(error.localizedDescription, privacy: .public)")
        }
        return true
    }

    private func fileURL(for key: String) -> URL {
        let safe = key.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return directory.appendingPathComponent("\(safe).bin")
    }

    @discardableResult
    func save(_ data: Data, for key: String) -> Bool {
        guard ensureDirectory() else { return false }
        let target = fileURL(for: key)
        do {
            try data.write(to: target, options: ShuxiSecureWriteOptions.value)
            recordError(nil)
            return true
        } catch {
            let msg = "Snapshot write failed for key '\(key)': \(error.localizedDescription)"
            recordError(msg)
            shuxiStorageLogger.error("\(msg, privacy: .public)")
            return false
        }
    }

    func loadData(for key: String) -> Data? {
        let target = fileURL(for: key)
        guard fm.fileExists(atPath: target.path) else { return nil }
        do {
            return try Data(contentsOf: target)
        } catch {
            shuxiStorageLogger.warning("Snapshot read failed for key '\(key)': \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    func load<T: Decodable>(_ type: T.Type, for key: String) -> T? {
        guard let data = loadData(for: key) else { return nil }
        do {
            return try LifeJSON.decode(type, from: data)
        } catch {
            shuxiStorageLogger.warning("Snapshot decode failed for key '\(key)' as \(String(describing: type), privacy: .public): \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    func remove(for key: String) {
        let target = fileURL(for: key)
        guard fm.fileExists(atPath: target.path) else { return }
        do {
            try fm.removeItem(at: target)
        } catch {
            let msg = "Snapshot remove failed for key '\(key)': \(error.localizedDescription)"
            recordError(msg)
            shuxiStorageLogger.warning("\(msg, privacy: .public)")
        }
    }

    func clearAll() {
        guard fm.fileExists(atPath: directory.path) else { return }
        do {
            let items = try fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
            for item in items {
                do {
                    try fm.removeItem(at: item)
                } catch {
                    shuxiStorageLogger.warning("Snapshot clear failed for \(item.lastPathComponent, privacy: .public): \(error.localizedDescription, privacy: .public)")
                }
            }
        } catch {
            let msg = "Snapshot clearAll listing failed: \(error.localizedDescription)"
            recordError(msg)
            shuxiStorageLogger.error("\(msg, privacy: .public)")
        }
    }
}

import CryptoKit
import Foundation

/// Mac 桌面端按「服务器 + 服务端身份」隔离本机书、快照、待同步队列和钥匙串条目。
/// iOS 现有数据继续走原路径；只有 macOS 在运行时按账号切换这些作用域。
enum ShuxiAccountStorage {
    private static let lastScopeDefaultsKey = "example.com.lastAccountScope"
    private static let lastNameDefaultsKey = "example.com.lastAccountName"

    static func scope(server: String, accountName: String) -> String {
        let normalizedServer = server
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .lowercased()
        let digest = SHA256.hash(data: Data((normalizedServer + "\n" + accountName).utf8))
            .map { String(format: "%02x", $0) }
            .joined()
        return "acct_" + String(digest.prefix(24))
    }

    static func keychainAccount(_ base: String, scope: String) -> String {
        scope.isEmpty ? base : "\(base).\(scope)"
    }

    static var savedScope: String {
        UserDefaults.standard.string(forKey: lastScopeDefaultsKey) ?? ""
    }

    static var savedAccountName: String {
        UserDefaults.standard.string(forKey: lastNameDefaultsKey) ?? ""
    }

    static func save(scope: String, accountName: String) {
        UserDefaults.standard.set(scope, forKey: lastScopeDefaultsKey)
        UserDefaults.standard.set(accountName, forKey: lastNameDefaultsKey)
    }

    static func clearSavedSessionPointer() {
        UserDefaults.standard.removeObject(forKey: lastScopeDefaultsKey)
        UserDefaults.standard.removeObject(forKey: lastNameDefaultsKey)
    }

    static func baseDirectory(scope: String, fileManager: FileManager = .default) -> URL {
        let support = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? fileManager.temporaryDirectory
        return support
            .appendingPathComponent("ShuxiAccounts", isDirectory: true)
            .appendingPathComponent(scope.isEmpty ? "signed-out" : scope, isDirectory: true)
    }

    static func makeLocalStore(scope: String, fileManager: FileManager = .default) -> BookLocalStore {
        let base = baseDirectory(scope: scope, fileManager: fileManager)
        return BookLocalStore(
            root: base.appendingPathComponent("Books", isDirectory: true),
            coversDir: base.appendingPathComponent("CoverCache", isDirectory: true),
            pendingURL: base.appendingPathComponent("PendingProgress.json"),
            fileManager: fileManager
        )
    }

    static func makeOutboxStore(scope: String, fileManager: FileManager = .default) -> BookOutboxStore {
        BookOutboxStore(
            url: baseDirectory(scope: scope, fileManager: fileManager).appendingPathComponent("Outbox.json"),
            fileManager: fileManager
        )
    }

    static func makeSnapshotCache(scope: String, fileManager: FileManager = .default) -> LocalSnapshotCache {
        LocalSnapshotCache(
            directory: baseDirectory(scope: scope, fileManager: fileManager).appendingPathComponent("Snapshots", isDirectory: true),
            fileManager: fileManager
        )
    }

    @MainActor
    static func makeMangaStore(scope: String, fileManager: FileManager = .default) -> MangaNativeStore {
        MangaNativeStore(
            root: baseDirectory(scope: scope, fileManager: fileManager).appendingPathComponent("NativeManga", isDirectory: true)
        )
    }

    static func makeCustomFontStore(scope: String, fileManager: FileManager = .default) -> BookCustomFontStore {
        BookCustomFontStore(
            root: baseDirectory(scope: scope, fileManager: fileManager),
            fileManager: fileManager
        )
    }

    static func makeOfflineDictionary(scope: String, fileManager: FileManager = .default) -> BookOfflineDictionary {
        BookOfflineDictionary(
            dbURL: baseDirectory(scope: scope, fileManager: fileManager)
                .appendingPathComponent("Books", isDirectory: true)
                .appendingPathComponent("reading_dicts.db")
        )
    }
}

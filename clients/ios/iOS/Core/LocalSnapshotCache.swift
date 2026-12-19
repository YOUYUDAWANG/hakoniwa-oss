import Foundation

/// 轻量本地快照缓存：冷启动先秒出上次画面，后台无感刷新替换；退出登录时彻底清空。
final class LocalSnapshotCache {
    static let shared = LocalSnapshotCache()

    private let directory: URL
    private let fm: FileManager

    init(directory: URL? = nil, fileManager: FileManager = .default) {
        self.fm = fileManager
        if let directory {
            self.directory = directory
        } else {
            let base = fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? fileManager.temporaryDirectory
            self.directory = base.appendingPathComponent("HibiSnapshotCache", isDirectory: true)
        }
        ensureDirectory()
    }

    private func ensureDirectory() {
        var dir = directory
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        var rv = URLResourceValues()
        rv.isExcludedFromBackup = true
        try? dir.setResourceValues(rv)
    }

    private func fileURL(for key: String) -> URL {
        let safe = key.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return directory.appendingPathComponent("\(safe).bin")
    }

    @discardableResult
    func save(_ data: Data, for key: String) -> Bool {
        ensureDirectory()
        let url = fileURL(for: key)
        return (try? data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])) != nil
    }

    func loadData(for key: String) -> Data? {
        try? Data(contentsOf: fileURL(for: key))
    }

    func load<T: Decodable>(_ type: T.Type, for key: String) -> T? {
        guard let data = loadData(for: key) else { return nil }
        return try? LifeJSON.decode(type, from: data)
    }

    func remove(for key: String) {
        try? fm.removeItem(at: fileURL(for: key))
    }

    func clearAll() {
        guard let items = try? fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) else { return }
        for item in items {
            try? fm.removeItem(at: item)
        }
    }
}

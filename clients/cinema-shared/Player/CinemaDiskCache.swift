import CryptoKit
import Foundation

/// Only immutable pickcode sources are eligible. Keep neither the URL nor a
/// viewing-history database. The filenames reconstruct the index after a restart.
final class CinemaDiskCache: @unchecked Sendable {
    #if os(iOS)
    static let defaultLimit: Int64 = 2 * 1024 * 1024 * 1024
    #else
    static let defaultLimit: Int64 = 10 * 1024 * 1024 * 1024
    #endif

    static let shared = CinemaDiskCache(
        root: URL.cachesDirectory.appending(path: "org.hakoniwa.cinema/video-v1"),
        limit: defaultLimit
    )

    func clearAll() {
        io.sync {
            clearLocked()
        }
    }

    func clearAsync() async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            io.async { [self] in
                clearLocked()
                continuation.resume()
            }
        }
    }

    func currentBytes() -> Int64 {
        io.sync {
            do { try loadIndex() } catch { return totalBytes }
            return totalBytes
        }
    }

    func currentBytesAsync() async -> Int64 {
        await withCheckedContinuation { (continuation: CheckedContinuation<Int64, Never>) in
            io.async { [self] in
                do { try loadIndex() } catch {}
                continuation.resume(returning: totalBytes)
            }
        }
    }

    private func clearLocked() {
        entries.removeAll()
        totalBytes = 0
        indexed = false
        try? fm.removeItem(at: root)
    }

    private struct Entry {
        let file: URL
        let key: String
        let start: Int64
        let total: Int64
        let count: Int64
        let checksum: String
        var used: Date
    }

    private let io = DispatchQueue(label: "cinema.media-cache", qos: .userInitiated)
    private let root: URL
    private let limit: Int64
    private let fm = FileManager.default
    private var entries: [URL: Entry] = [:]
    private var totalBytes: Int64 = 0
    private var indexed = false

    init(root: URL, limit: Int64) {
        self.root = root
        self.limit = limit
    }

    static func key(for url: URL) -> String? {
        guard url.scheme == "https",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              items.contains(where: { $0.name.lowercased() == "pickcode" && $0.value?.isEmpty == false })
        else { return nil }
        return digest(Data(url.absoluteString.utf8))
    }

    private static func digest(_ bytes: Data) -> String {
        SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    private func loadIndex() throws {
        guard !indexed else { return }
        try fm.createDirectory(at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let keys: Set<URLResourceKey> = [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]
        entries.removeAll()
        totalBytes = 0
        for file in try fm.contentsOfDirectory(at: root, includingPropertiesForKeys: Array(keys)) {
            guard let v = try? file.resourceValues(forKeys: keys), v.isRegularFile == true else { continue }
            let parts = file.lastPathComponent.split(separator: "-")
            guard parts.count == 5, let total = Int64(parts[1]), let start = Int64(parts[2]),
                  let count = Int64(parts[3]), count > 0, count <= total, start >= 0,
                  start <= total - count, v.fileSize == Int(count) else {
                try? fm.removeItem(at: file)
                continue
            }
            let entry = Entry(file: file, key: String(parts[0]), start: start, total: total, count: count,
                              checksum: String(parts[4]), used: v.contentModificationDate ?? .distantPast)
            entries[file] = entry
            totalBytes += count
        }
        indexed = true
    }

    func missingHeader(_ key: String) async -> Bool {
        await withCheckedContinuation { continuation in
            io.async { [self] in
                do { try loadIndex() } catch { continuation.resume(returning: false); return }
                continuation.resume(returning: !entries.values.contains { $0.key == key && $0.start == 0 })
            }
        }
    }

    /// A prediction must not fetch an already cached seek point or affect LRU.
    func ifMissing(_ key: String, position: Int64, total: Int64, perform: @escaping @Sendable () -> Void) {
        io.async { [self] in
            do { try loadIndex() } catch { return }
            guard !entries.values.contains(where: {
                $0.key == key && $0.total == total && $0.start <= position && position < $0.start + $0.count
            }) else { return }
            perform()
        }
    }

    func read(_ key: String, start: Int64, end: Int64, total: Int64?,
              completion: @escaping @Sendable (Data?, Int64?) -> Void) {
        io.async { [self] in
            do {
                try loadIndex()
                guard var e = entries.values.filter({
                    $0.key == key && (total == nil || total == $0.total) &&
                    $0.start <= start && start < $0.start + $0.count
                }).max(by: { $0.start + $0.count < $1.start + $1.count }) else {
                    completion(nil, nil)
                    return
                }
                guard let data = try? Data(contentsOf: e.file), data.count == e.count,
                      Self.digest(data) == e.checksum else {
                    try remove(e)
                    completion(nil, nil)
                    return
                }
                e.used = Date()
                entries[e.file] = e
                try? fm.setAttributes([.modificationDate: e.used], ofItemAtPath: e.file.path)
                let first = Int(start - e.start)
                let last = Int(min(e.count, end - e.start))
                completion(first == 0 && last == data.count ? data : data.subdata(in: first..<last), e.total)
            } catch { completion(nil, nil) }
        }
    }

    private func remove(_ e: Entry) throws {
        if fm.fileExists(atPath: e.file.path) { try fm.removeItem(at: e.file) }
        if let removed = entries.removeValue(forKey: e.file) {
            totalBytes = max(0, totalBytes - removed.count)
        }
    }

    func store(_ data: Data, key: String, start: Int64, total: Int64) {
        let count = Int64(data.count)
        guard count > 0, count <= limit, total >= count, start >= 0, start <= total - count else { return }
        io.async { [self] in
            do {
                try loadIndex()
                for e in entries.values where e.key == key &&
                    (e.total != total || (start <= e.start && e.start + e.count <= start + count)) {
                    try remove(e)
                }
                if totalBytes > limit - count {
                    for e in entries.values.sorted(by: { $0.used < $1.used }) {
                        try remove(e)
                        if totalBytes <= limit - count { break }
                    }
                }
                let checksum = Self.digest(data)
                let file = root.appendingPathComponent("\(key)-\(total)-\(start)-\(count)-\(checksum)")
                let replacedCount = entries[file]?.count ?? 0
                try data.write(to: file, options: .atomic)
                entries[file] = Entry(file: file, key: key, start: start, total: total, count: count,
                                      checksum: checksum, used: Date())
                totalBytes = max(0, totalBytes - replacedCount) + count
            } catch { /* A full or purged cache must never interrupt playback. */ }
        }
    }
}

import Foundation
#if canImport(ActivityKit) && os(iOS)
import ActivityKit
#endif
#if canImport(WidgetKit) && os(iOS)
import WidgetKit
#endif

enum ShuxiAppGroup {
    static let id = "group.org.hakoniwa.shuxi"
    static let urlScheme = "shuxi"
    static let readingSnapshotKey = "shuxi.widget.readingSnapshot.v1"
}

struct SharedReadingWidgetSnapshot: Codable, Equatable {
    var bookId: Int
    var title: String
    var authors: String
    var chapterTitle: String
    var fraction: Double
    var coverFileName: String?
    var updatedAt: Date

    var percentText: String { "\(Int((min(max(fraction, 0), 1) * 100).rounded()))%" }

    func hasSameContent(as other: SharedReadingWidgetSnapshot) -> Bool {
        bookId == other.bookId
            && title == other.title
            && authors == other.authors
            && chapterTitle == other.chapterTitle
            && abs(fraction - other.fraction) < 0.002
            && coverFileName == other.coverFileName
    }
}

#if canImport(ActivityKit) && os(iOS)
struct ShuxiListeningAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var chapterTitle: String
        var speaker: String
        var linePreview: String
        var isPlaying: Bool
        var progress: Double
    }

    var bookId: Int
    var bookTitle: String
}
#endif

final class ShuxiSharedBridge {
    static let shared = ShuxiSharedBridge()

    let containerURL: URL
    let defaults: UserDefaults

    init(containerURL: URL? = nil, defaults: UserDefaults? = nil) {
        if let containerURL {
            self.containerURL = containerURL
        } else if let groupURL = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: ShuxiAppGroup.id) {
            self.containerURL = groupURL
        } else {
            self.containerURL = (FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory).appendingPathComponent("ShuxiSharedFallback")
        }
        try? FileManager.default.createDirectory(at: self.containerURL, withIntermediateDirectories: true)
        self.defaults = defaults ?? UserDefaults(suiteName: ShuxiAppGroup.id) ?? .standard
    }

    func readingCoverURL(fileName: String) -> URL {
        let dir = containerURL.appendingPathComponent("ReadingCovers", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent(fileName)
    }

    @discardableResult
    func saveReadingSnapshot(_ snapshot: SharedReadingWidgetSnapshot?, coverJPEG: Data? = nil, reloadWidgets: Bool = true) -> Bool {
        let previous = loadReadingSnapshot()
        guard let snapshot else {
            if previous == nil { return false }
            defaults.removeObject(forKey: ShuxiAppGroup.readingSnapshotKey)
            if reloadWidgets {
                #if canImport(WidgetKit) && os(iOS)
                WidgetCenter.shared.reloadAllTimelines()
                #endif
            }
            return true
        }
        if let coverJPEG, let fn = snapshot.coverFileName, !fn.isEmpty {
            let url = readingCoverURL(fileName: fn)
            #if os(iOS)
            try? coverJPEG.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            #else
            try? coverJPEG.write(to: url, options: [.atomic])
            #endif
        }
        let changed = previous.map { !$0.hasSameContent(as: snapshot) } ?? true
        guard let data = try? JSONEncoder().encode(snapshot) else { return false }
        defaults.set(data, forKey: ShuxiAppGroup.readingSnapshotKey)
        if changed && reloadWidgets {
            #if canImport(WidgetKit) && os(iOS)
            WidgetCenter.shared.reloadAllTimelines()
            #endif
        }
        return changed
    }

    func loadReadingSnapshot() -> SharedReadingWidgetSnapshot? {
        guard let data = defaults.data(forKey: ShuxiAppGroup.readingSnapshotKey) else { return nil }
        return try? JSONDecoder().decode(SharedReadingWidgetSnapshot.self, from: data)
    }
}

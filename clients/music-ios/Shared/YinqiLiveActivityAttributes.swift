import ActivityKit
import Foundation
import SwiftUI

#if canImport(UIKit)
import UIKit
#endif

enum YinqiLiveActivityConstants {
    static let appGroupID = "group.org.hakoniwa.yinqi"
    static let coverFilenamePrefix = "live_activity_cover_v"
    static let legacyCoverFilename = "live_activity_cover.jpg"
    static let deepLinkURL = URL(string: "yinqi://nowplaying?mode=lyrics")!

    static var sharedContainerURL: URL? {
        FileManager.default
            .containerURL(forSecurityApplicationGroupIdentifier: appGroupID)
    }

    /// Versioned cover URL so main app writes and WidgetKit reads never race on the same file
    /// and a newly switched song never flashes the previous track's cover.
    static func sharedCoverURL(version: Int) -> URL? {
        guard version > 0 else { return nil }
        return sharedContainerURL?.appending(path: "\(coverFilenamePrefix)\(version).jpg")
    }

    static var sharedCoverURL: URL? {
        sharedContainerURL?.appending(path: legacyCoverFilename)
    }
}

/// Compact RGB triplet kept strictly under a few dozen bytes for ActivityKit's 4 KB payload limit.
struct LiveRGB: Codable, Hashable, Sendable {
    let r: Double
    let g: Double
    let b: Double

    static let fallbackPrimary = LiveRGB(r: 0.16, g: 0.21, b: 0.30)
    static let fallbackSecondary = LiveRGB(r: 0.26, g: 0.19, b: 0.22)
    static let fallbackAccent = LiveRGB(r: 0.91, g: 0.66, b: 0.29)

    var color: Color {
        Color(red: r, green: g, blue: b)
    }
}

struct YinqiLiveActivityAttributes: ActivityAttributes {
    public struct ContentState: Codable, Hashable, Sendable {
        var songID: String
        var songTitle: String
        var artist: String
        var lyricText: String
        var lyricSub: String?
        var nextLyricText: String?
        var isPlaying: Bool
        var isFavorite: Bool
        var durationSeconds: Double
        var positionSeconds: Double
        var updatedAt: Date
        var coverVersion: Int
        var primaryColor: LiveRGB
        var secondaryColor: LiveRGB
        var accentColor: LiveRGB

        /// Single-line text displayed in compact Dynamic Island trailing region.
        var compactLyricDisplay: String {
            let trimmed = lyricText.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
            return songTitle.isEmpty ? "Tone" : songTitle
        }

        /// Hero lyric line displayed on Lock Screen & Expanded Dynamic Island.
        var heroLyricDisplay: String {
            let trimmed = lyricText.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
            return songTitle.isEmpty ? "正在播放" : songTitle
        }

        /// Native timer range enabling zero-IPC 60fps progress bar advancement while playing.
        var liveTimerRange: ClosedRange<Date>? {
            guard isPlaying, durationSeconds.isFinite, positionSeconds.isFinite, durationSeconds > 1.0 else { return nil }
            let clampedPos = min(max(0, positionSeconds), durationSeconds)
            let start = updatedAt.addingTimeInterval(-clampedPos)
            let end = start.addingTimeInterval(durationSeconds)
            guard end > start else { return nil }
            return start...end
        }

        /// Static progress fraction when paused.
        var staticProgress: Double {
            guard durationSeconds.isFinite, positionSeconds.isFinite, durationSeconds > 0.5 else { return 0 }
            return min(max(positionSeconds / durationSeconds, 0), 1)
        }
    }

    let sessionID: String
}

#if canImport(UIKit)
extension YinqiLiveActivityConstants {
    private static let coverCacheLock = NSLock()
    private static var cachedCoverVersion: Int = -1
    private static var cachedCoverImage: UIImage?

    static func loadSharedCoverImage(version: Int) -> UIImage? {
        guard version > 0 else { return nil }
        coverCacheLock.lock()
        if cachedCoverVersion == version {
            let hit = cachedCoverImage
            coverCacheLock.unlock()
            return hit
        }
        coverCacheLock.unlock()

        let loaded: UIImage? = {
            guard let url = sharedCoverURL(version: version),
                  let data = try? Data(contentsOf: url),
                  let image = UIImage(data: data) else {
                return nil
            }
            return image
        }()

        coverCacheLock.lock()
        cachedCoverVersion = version
        cachedCoverImage = loaded
        coverCacheLock.unlock()
        return loaded
    }

    static func loadSharedCoverImage() -> UIImage? {
        guard let url = sharedCoverURL,
              let data = try? Data(contentsOf: url),
              let image = UIImage(data: data) else {
            return nil
        }
        return image
    }
}
#endif

import Foundation
import SwiftUI
#if os(iOS)
import ActivityKit
import UIKit
#endif

/// Pure value helper for selecting current & next lyric lines for Live Activity display.
enum LiveActivityLyricSnapshot {
    struct Resolved: Equatable, Sendable {
        let lyricText: String
        let lyricSub: String?
        let nextLyricText: String?
    }

    static func resolve(
        items: [LyricDisplayItem],
        atSeconds position: Double,
        offsetSeconds: Double,
        showTranslation: Bool
    ) -> Resolved {
        guard !items.isEmpty else {
            return Resolved(lyricText: "", lyricSub: nil, nextLyricText: nil)
        }
        guard let activeIdx = LyricModel.activeIndex(in: items, atSeconds: position, offsetSeconds: offsetSeconds),
              items.indices.contains(activeIdx) else {
            // Before first line: show first playable line as gentle preview if within 20s
            if let first = items.first(where: \.isPlayableLine),
               case .line(let text, _, _, _, _) = first.kind,
               let startMS = first.startMS,
               startMS / 1000.0 - position <= 20.0 {
                return Resolved(lyricText: "", lyricSub: nil, nextLyricText: text)
            }
            return Resolved(lyricText: "", lyricSub: nil, nextLyricText: nil)
        }

        let currentItem = items[activeIdx]
        let nextPlayableText: String? = items[(activeIdx + 1)...]
            .first(where: \.isPlayableLine)?
            .lineText

        switch currentItem.kind {
        case .line(let text, let sub, _, _, _):
            let cleanSub = showTranslation ? sub?.trimmingCharacters(in: .whitespacesAndNewlines) : nil
            return Resolved(
                lyricText: text,
                lyricSub: (cleanSub?.isEmpty == false) ? cleanSub : nil,
                nextLyricText: nextPlayableText
            )
        case .interlude:
            return Resolved(
                lyricText: "♪ 间奏",
                lyricSub: nil,
                nextLyricText: nextPlayableText
            )
        }
    }
}

#if os(iOS)
private actor LiveCoverFileWriter {
    func write(_ jpegData: Data, version: Int) -> Bool {
        guard let url = YinqiLiveActivityConstants.sharedCoverURL(version: version) else { return false }
        do {
            try jpegData.write(to: url, options: .atomic)
            cleanupOldCovers(keepingVersion: version)
            return true
        } catch {
            return false
        }
    }

    func removeAllCovers() {
        cleanupOldCovers(keepingVersion: nil)
    }

    private func cleanupOldCovers(keepingVersion keep: Int?) {
        guard let container = YinqiLiveActivityConstants.sharedContainerURL,
              let files = try? FileManager.default.contentsOfDirectory(at: container, includingPropertiesForKeys: nil) else {
            return
        }
        let keepName = keep.map { "\(YinqiLiveActivityConstants.coverFilenamePrefix)\($0).jpg" }
        for file in files {
            let name = file.lastPathComponent
            if name == YinqiLiveActivityConstants.legacyCoverFilename
                || (name.hasPrefix(YinqiLiveActivityConstants.coverFilenamePrefix) && name.hasSuffix(".jpg") && name != keepName) {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }
}

/// Manages a single persistent Dynamic Island & Lock Screen Live Activity across track changes.
/// Reuses one `Activity` instance while audio plays so background track transitions work seamlessly.
@MainActor
final class LiveActivityController {
    private struct Digest: Equatable {
        let songID: String
        let songTitle: String
        let artist: String
        let lyricText: String
        let lyricSub: String?
        let nextLyricText: String?
        let isPlaying: Bool
        let isFavorite: Bool
        let coverVersion: Int
        let durationSeconds: Int
        let primaryColor: LiveRGB
        let secondaryColor: LiveRGB
    }

    private let coverWriter = LiveCoverFileWriter()
    private var activity: Activity<YinqiLiveActivityAttributes>?
    private var lastDigest: Digest?
    private var lastPositionSent: Double = 0
    private var lastSentAt: Date = .distantPast
    private var lastArtworkObjectID: ObjectIdentifier?
    private var activeCoverSongID: String?
    private var cachedPaletteKey: ArtworkPalette?
    private var cachedPaletteColors: (primary: LiveRGB, secondary: LiveRGB) = (.fallbackPrimary, .fallbackSecondary)
    private var lastLyricLineUpdateAt: Date = .distantPast
    private var coverVersion: Int = 0
    private var nextCoverVersionSeed: Int = Int(Date().timeIntervalSince1970) & 0x0FFF_FFFF
    private var coverGeneration: Int = 0
    private var pauseDismissTask: Task<Void, Never>?
    private var coverWriteTask: Task<Void, Never>?
    private var pendingActivityContent: ActivityContent<YinqiLiveActivityAttributes.ContentState>?
    private var updatePumpTask: Task<Void, Never>?
    private var pumpGeneration: Int = 0

    init() {
        // Reattach to any existing activity left alive across quick relaunch, or clean duplicates
        let existing = Activity<YinqiLiveActivityAttributes>.activities
        if let first = existing.first {
            activity = first
            for extra in existing.dropFirst() {
                Task { await extra.end(nil, dismissalPolicy: .immediate) }
            }
        }
    }

    func updateArtworkIfNeeded(_ image: UIImage?, forSongID songID: String? = nil, onWritten: @escaping @MainActor () -> Void) {
        let objID = image.map(ObjectIdentifier.init)
        if objID == lastArtworkObjectID {
            if objID != nil, let songID, activeCoverSongID != songID, coverVersion > 0 {
                // Same album cover image object reused across adjacent tracks: associate immediately without re-encoding.
                activeCoverSongID = songID
            }
            return
        }
        lastArtworkObjectID = objID
        if activeCoverSongID != songID {
            activeCoverSongID = nil
        }
        coverGeneration &+= 1
        let generation = coverGeneration
        let writer = coverWriter
        coverWriteTask?.cancel()

        guard let image else {
            activeCoverSongID = nil
            coverVersion = 0
            coverWriteTask = Task { @MainActor [weak self] in
                await writer.removeAllCovers()
                guard !Task.isCancelled, let self, self.coverGeneration == generation else { return }
                onWritten()
            }
            return
        }

        nextCoverVersionSeed = max(1, nextCoverVersionSeed &+ 1)
        let targetVersion = nextCoverVersionSeed
        coverWriteTask = Task { @MainActor [weak self] in
            let jpeg: Data? = await Task.detached(priority: .utility) {
                let target = CGSize(width: 144, height: 144)
                let renderer = UIGraphicsImageRenderer(size: target)
                let scaled = renderer.image { _ in
                    image.draw(in: CGRect(origin: .zero, size: target))
                }
                return scaled.jpegData(compressionQuality: 0.82)
            }.value
            guard !Task.isCancelled, let self, self.coverGeneration == generation else { return }
            if let jpeg, await writer.write(jpeg, version: targetVersion) {
                guard !Task.isCancelled, self.coverGeneration == generation else { return }
                self.coverVersion = targetVersion
                self.activeCoverSongID = songID
                onWritten()
            }
        }
    }

    func sync(
        enabled: Bool,
        song: Song?,
        isPlaying: Bool,
        isFavorite: Bool,
        position: Double,
        duration: Double,
        palette: ArtworkPalette,
        lyricItems: [LyricDisplayItem],
        lyricOffset: Double,
        showTranslation: Bool,
        allowStartWhenPaused: Bool = false
    ) {
        guard enabled, let song else {
            endImmediately()
            return
        }
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }

        // If user swiped away / system terminated the Live Activity, clear stale reference
        if let currentActivity = activity,
           currentActivity.activityState == .ended || currentActivity.activityState == .dismissed {
            activity = nil
            lastDigest = nil
        }

        // Only spin up a brand new activity when playing (or explicit demo showcase)
        if activity == nil && !isPlaying && !allowStartWhenPaused {
            return
        }

        let lyrics = LiveActivityLyricSnapshot.resolve(
            items: lyricItems,
            atSeconds: position,
            offsetSeconds: lyricOffset,
            showTranslation: showTranslation
        )

        let primaryColor: LiveRGB
        let secondaryColor: LiveRGB
        if cachedPaletteKey == palette {
            primaryColor = cachedPaletteColors.primary
            secondaryColor = cachedPaletteColors.secondary
        } else {
            let p = Self.rgb(from: palette.topLeading, fallback: .fallbackPrimary)
            let s = Self.rgb(from: palette.topTrailing, fallback: .fallbackSecondary)
            cachedPaletteKey = palette
            cachedPaletteColors = (p, s)
            primaryColor = p
            secondaryColor = s
        }

        let effectiveCoverVersion = (activeCoverSongID == song.id) ? coverVersion : 0

        let digest = Digest(
            songID: song.id,
            songTitle: song.title,
            artist: song.artist,
            lyricText: lyrics.lyricText,
            lyricSub: lyrics.lyricSub,
            nextLyricText: lyrics.nextLyricText,
            isPlaying: isPlaying,
            isFavorite: isFavorite,
            coverVersion: effectiveCoverVersion,
            durationSeconds: Int(max(0, duration).rounded()),
            primaryColor: primaryColor,
            secondaryColor: secondaryColor
        )

        let now = Date()
        let expectedPos = isPlaying
            ? lastPositionSent + now.timeIntervalSince(lastSentAt)
            : lastPositionSent
        let didScrubSignificantly = abs(position - expectedPos) > 1.0

        if activity != nil && digest == lastDigest && !didScrubSignificantly {
            return
        }

        let isLyricOnlyChange: Bool = {
            guard let prev = lastDigest, !didScrubSignificantly else { return false }
            return prev.songID == digest.songID
                && prev.isPlaying == digest.isPlaying
                && prev.isFavorite == digest.isFavorite
                && prev.coverVersion == digest.coverVersion
                && prev.durationSeconds == digest.durationSeconds
                && prev.primaryColor == digest.primaryColor
                && prev.secondaryColor == digest.secondaryColor
        }()
        if activity != nil && isLyricOnlyChange && now.timeIntervalSince(lastLyricLineUpdateAt) < 0.85 {
            return
        }

        let state = YinqiLiveActivityAttributes.ContentState(
            songID: song.id,
            songTitle: song.title,
            artist: song.artist,
            lyricText: lyrics.lyricText,
            lyricSub: lyrics.lyricSub,
            nextLyricText: lyrics.nextLyricText,
            isPlaying: isPlaying,
            isFavorite: isFavorite,
            durationSeconds: max(0, duration),
            positionSeconds: max(0, position),
            updatedAt: now,
            coverVersion: effectiveCoverVersion,
            primaryColor: primaryColor,
            secondaryColor: secondaryColor,
            accentColor: LiveRGB(r: 0.91, g: 0.66, b: 0.29)
        )

        lastDigest = digest
        lastPositionSent = position
        lastSentAt = now
        if isLyricOnlyChange {
            lastLyricLineUpdateAt = now
        }

        if activity != nil {
            let content = ActivityContent(state: state, staleDate: now.addingTimeInterval(isPlaying ? 300 : 600))
            enqueueSerializedUpdate(content)
        } else {
            let attributes = YinqiLiveActivityAttributes(sessionID: UUID().uuidString)
            let content = ActivityContent(state: state, staleDate: now.addingTimeInterval(300))
            do {
                activity = try Activity.request(attributes: attributes, content: content, pushType: nil)
            } catch {
                // Requesting a new Live Activity while backgrounded is disallowed by iOS; will retry on foreground.
                lastDigest = nil
            }
        }

        schedulePauseCleanupIfNeeded(isPlaying: isPlaying, allowStartWhenPaused: allowStartWhenPaused)
    }

    private func enqueueSerializedUpdate(_ content: ActivityContent<YinqiLiveActivityAttributes.ContentState>) {
        pendingActivityContent = content
        guard updatePumpTask == nil else { return }
        pumpGeneration &+= 1
        let gen = pumpGeneration
        updatePumpTask = Task { @MainActor [weak self] in
            defer {
                if let self, self.pumpGeneration == gen {
                    self.updatePumpTask = nil
                }
            }
            while !Task.isCancelled, let self, self.pumpGeneration == gen,
                  let next = self.pendingActivityContent, let active = self.activity {
                self.pendingActivityContent = nil
                await active.update(next)
            }
        }
    }

    func endImmediately() {
        pauseDismissTask?.cancel()
        pauseDismissTask = nil
        pumpGeneration &+= 1
        updatePumpTask?.cancel()
        updatePumpTask = nil
        pendingActivityContent = nil
        lastDigest = nil
        guard let active = activity else { return }
        activity = nil
        Task { await active.end(nil, dismissalPolicy: .immediate) }
    }

    private func schedulePauseCleanupIfNeeded(isPlaying: Bool, allowStartWhenPaused: Bool) {
        pauseDismissTask?.cancel()
        pauseDismissTask = nil
        guard !isPlaying, !allowStartWhenPaused, activity != nil else { return }
        pauseDismissTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(600))
            guard !Task.isCancelled else { return }
            self?.endImmediately()
        }
    }

    private static func rgb(from color: Color, fallback: LiveRGB) -> LiveRGB {
        let ui = UIColor(color)
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        guard ui.getRed(&r, green: &g, blue: &b, alpha: &a) else { return fallback }
        return LiveRGB(r: Double(r), g: Double(g), b: Double(b))
    }
}
#else
@MainActor
final class YinqiLiveActivityActionBridge {
    static let shared = YinqiLiveActivityActionBridge()
    var onTogglePlay: (() -> Void)?
    var onNext: (() -> Void)?
    var onPrevious: (() -> Void)?
    var onToggleFavorite: (() -> Void)?
}

@MainActor
final class LiveActivityController {
    init() {}
    func updateArtworkIfNeeded(_ image: PlatformImage?, forSongID songID: String? = nil, onWritten: @escaping @MainActor () -> Void) {}
    func sync(
        enabled: Bool,
        song: Song?,
        isPlaying: Bool,
        isFavorite: Bool,
        position: Double,
        duration: Double,
        palette: ArtworkPalette,
        lyricItems: [LyricDisplayItem],
        lyricOffset: Double,
        showTranslation: Bool,
        allowStartWhenPaused: Bool = false
    ) {}
    func endImmediately() {}
}
#endif

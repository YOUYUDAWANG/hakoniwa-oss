import AVFoundation
import MediaPlayer
import Observation
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
import CoreAudio
#endif

@MainActor
@Observable
final class MusicPlayer {
    struct SeekResult {
        let position: Double
        let milliseconds: Int
    }

    struct Finish {
        let songID: String
        let nextID: String?
        let position: Double
        let seek: SeekResult?
    }

    private(set) var queue: QueueSnapshot {
        didSet { notifyProtectedSongsChanged() }
    }
    private(set) var position: Double {
        didSet {
            let past = position > 0.5
            if canRestartCurrentTrack != past {
                canRestartCurrentTrack = past
            }
        }
    }
    /// Discrete mirror of `position > 0.5` so controls (e.g. dock previous button) don't re-evaluate at 10Hz.
    private(set) var canRestartCurrentTrack = false
    private(set) var playerDuration: Double?
    private(set) var target: StreamTarget?
    private(set) var artwork: PlatformImage?
    /// Retained artwork for ambient backdrop crossfade so track switches never flash gray while fetching.
    private(set) var backdropArtwork: PlatformImage?
    private(set) var artworkPalette: ArtworkPalette = .fallback
    private(set) var network = NetworkKind.unknown
    private(set) var visibility = AppVisibility.foreground
    private(set) var wantsPlayback = false
    private(set) var isPlaying = false
    private(set) var isLoading = false
    private(set) var isBuffering = false
    private(set) var hasStarted = false
    private(set) var startedMS: Int?
    private(set) var failure: ProbeError?
    private(set) var lastFinish: Finish?
    private(set) var lastSeek: SeekResult?
    private var seekingTo: Double?
    var repeatMode: RepeatMode = .off {
        didSet {
            if repeatMode != oldValue {
                clearPrefetch()
            }
        }
    }
    var shuffleEnabled: Bool = false {
        didSet {
            if shuffleEnabled != oldValue {
                clearPrefetch()
            }
        }
    }
    var autoMixEnabled: Bool = true {
        didSet {
            if autoMixEnabled != oldValue {
                clearPrefetch()
            }
        }
    }
    var analyzedOutroStart: Double?
    var replayGainEnabled: Bool = true {
        didSet {
            if replayGainEnabled != oldValue {
                clearPrefetch()
            }
            applyReplayGainIfNeeded()
        }
    }
    /// User-controlled output volume (0...1). AutoMix crossfade and transport resets always scale by this
    /// value instead of snapping back to 1.0.
    private(set) var userVolume: Float = 1.0
    private static let userVolumeDefaultsKey = "yinqi.player.userVolume.v1"
    private(set) var sleepUntil: Date?
    private(set) var sleepAfterCurrentTrack = false
    /// 电台替换前自动保留的一份队列快照；只由用户主动恢复，主动回到非电台播放即失效。
    private(set) var preservedQueueSnapshot: (snapshot: QueueSnapshot, wasPlaying: Bool)?
    private(set) var activeRadioStationID: String?
    private(set) var activeRadioTitle: String?

    var current: Song? { queue.current }
    var preparedNextSongID: String? { preparedNext?.song.id }
    /// All song IDs currently held open by AVPlayer / standby pre-buffer so auto-cache eviction never deletes them.
    var protectedSongIDs: Set<String> {
        var ids: Set<String> = []
        if let cur = current?.id { ids.insert(cur) }
        if let next = preparedNext?.song.id { ids.insert(next) }
        if let cf = activeCrossfade?.nextSnapshot.current?.id { ids.insert(cf) }
        return ids
    }
    var duration: Double { playerDuration ?? current?.knownDuration ?? 0 }
    var isSeeking: Bool { seekingTo != nil }
    var snapshot: QueueSnapshot {
        QueueSnapshot(
            songs: queue.songs,
            index: queue.index,
            position: position,
            repeatMode: repeatMode == .off ? nil : repeatMode,
            shuffleEnabled: shuffleEnabled ? true : nil,
            unshuffledSongs: shuffleEnabled ? unshuffledSongs : nil,
            radioStationID: activeRadioStationID,
            radioTitle: activeRadioTitle
        )
    }

    /// Smooth 60/120fps audio-clock playback position for lyric rendering (reads CoreAudio host-clock via
    /// `AVPlayerItem.currentTime()` directly instead of the 10Hz periodic observer's `position`).
    func interpolatedPosition(at date: Date = Date()) -> Double {
        guard isPlaying, !isBuffering, !isLoading, seekingTo == nil else { return position }
        if let item = avPlayer.currentItem, item.status == .readyToPlay {
            let live = item.currentTime().seconds
            if live.isFinite, live >= 0 {
                return duration > 0 ? min(duration, live) : live
            }
        }
        guard clockAnchorDate != .distantPast else { return position }
        let dt = max(0, min(0.35, date.timeIntervalSince(clockAnchorDate)))
        let est = clockAnchorPos + dt
        return duration > 0 ? min(duration, est) : est
    }

    @ObservationIgnored private(set) var avPlayer = AVQueuePlayer()
    @ObservationIgnored private var standbyPlayer = AVQueuePlayer()
    @ObservationIgnored private var activeItem: AVPlayerItem?
    @ObservationIgnored private var handledFailedItemID: ObjectIdentifier?
    @ObservationIgnored private(set) var activeAssetURL: URL?
    #if os(macOS)
    @ObservationIgnored private(set) var preferredAudioOutputDeviceUID: String?
    #endif
    @ObservationIgnored var hydrateSong: ((Song) -> Song)?
    @ObservationIgnored var streamProxy: ((Song, StreamTarget) -> StreamTarget?)?
    @ObservationIgnored var needsProxyRebind: ((URL) -> Bool)?
    @ObservationIgnored var prepareProxyBeforeResume: (() async -> Void)?
    @ObservationIgnored private var proxyRecoveryTask: Task<Void, Never>?
    #if os(iOS)
    private let audio = AVAudioSession.sharedInstance()
    #endif
    private let storage: PlaybackStorage
    private let log: ProbeLog
    private let resolve: (Song, StreamProfile) async throws -> StreamTarget
    private let cover: (String) async throws -> PlatformImage?
    private let onUnauthorized: () -> Void
    private let integrateWithSystem: Bool
    @ObservationIgnored var localResolve: ((Song, NetworkKind) -> StreamTarget?)?
    @ObservationIgnored var hasLocalTarget: ((Song, NetworkKind) -> Bool)?
    @ObservationIgnored var fallbackLocalResolve: ((Song) -> StreamTarget?)?
    @ObservationIgnored var cachedCoverSync: ((String) -> PlatformImage?)?
    @ObservationIgnored var onLocalCacheFailed: ((Song) -> Void)?
    @ObservationIgnored var onTrackSelected: ((Song) -> Void)?
    @ObservationIgnored var onPlaybackStarted: ((Song, [Song]) -> Void)?
    @ObservationIgnored var onTrackSessionEnded: ((ScrobbleOutboxItem) -> Void)?
    @ObservationIgnored var onNeedRadioMore: ((String) -> Void)?
    @ObservationIgnored var onQueueReplaced: (() -> Void)?
    @ObservationIgnored var onHandoffChanged: (() -> Void)?
    @ObservationIgnored var onLiveActivityTick: (() -> Void)?
    @ObservationIgnored var isCurrentFavorite: (() -> Bool)?
    @ObservationIgnored var onToggleFavoriteCommand: (() -> Void)?
    @ObservationIgnored var onPlayNeedsReauth: (() -> Void)?
    @ObservationIgnored var onTrackSkippedOnFailure: ((Song) -> Void)?
    @ObservationIgnored var onProtectedSongsChanged: ((Set<String>) -> Void)?
    @ObservationIgnored private var lastNotifiedProtectedSongIDs: Set<String> = []

    private static let maxConsecutiveAutoSkips = 3
    @ObservationIgnored private var consecutiveAutoSkipCount = 0

    @ObservationIgnored private(set) var loadTask: Task<Void, Never>?
    @ObservationIgnored private var coverTask: Task<Void, Never>?
    @ObservationIgnored private var artworkCoverID: String?
    @ObservationIgnored private var artworkIsHighRes = false
    @ObservationIgnored private var cachedNowPlayingArtwork: (objectID: ObjectIdentifier, artwork: MPMediaItemArtwork)?
    @ObservationIgnored private var prefetchTask: Task<Void, Never>?
    @ObservationIgnored private var resolveGeneration = 0
    @ObservationIgnored private var prefetchGeneration = 0
    @ObservationIgnored private var seekGeneration = 0
    private struct PreparedNextItem {
        let song: Song
        let target: StreamTarget
        let item: AVPlayerItem
        let queuedInPrimaryGapless: Bool
        let resolvedAt: ContinuousClock.Instant
    }

    private struct ActiveCrossfade {
        let nextSnapshot: QueueSnapshot
        let target: StreamTarget
        let item: AVPlayerItem
        let fadeWindow: Double
    }

    @ObservationIgnored private var prefetched: (id: String, target: StreamTarget, time: ContinuousClock.Instant)?
    @ObservationIgnored private var preparedNext: PreparedNextItem? {
        didSet { notifyProtectedSongsChanged() }
    }
    @ObservationIgnored private var activeCrossfade: ActiveCrossfade? {
        didSet { notifyProtectedSongsChanged() }
    }

    private func notifyProtectedSongsChanged() {
        let ids = protectedSongIDs
        guard ids != lastNotifiedProtectedSongIDs else { return }
        lastNotifiedProtectedSongIDs = ids
        onProtectedSongsChanged?(ids)
    }
    @ObservationIgnored private var attemptedPrefetch = false
    @ObservationIgnored private var unshuffledSongs: [Song]?
    @ObservationIgnored private var sessionPlayID: String?
    @ObservationIgnored private var sessionSong: Song?
    @ObservationIgnored private var sessionStartedAt: Date?
    @ObservationIgnored private var sessionListened: Double = 0
    @ObservationIgnored private var sessionResumed = false
    @ObservationIgnored private var sessionStartedBy = "user"
    @ObservationIgnored private var lastTickAt: ContinuousClock.Instant?
    @ObservationIgnored private var lastPublishedPastThreeSeconds = false
    @ObservationIgnored private var itemObservation: NSKeyValueObservation?
    @ObservationIgnored private var playerObservation: NSKeyValueObservation?
    @ObservationIgnored private var itemNotifications: [NSObjectProtocol] = []
    @ObservationIgnored private var systemNotifications: [NSObjectProtocol] = []
    #if os(macOS)
    @ObservationIgnored private var workspaceNotifications: [NSObjectProtocol] = []
    #endif
    @ObservationIgnored private var remoteTargets: [(MPRemoteCommand, Any)] = []
    @ObservationIgnored private var timeObserver: Any?
    @ObservationIgnored private var timer: Timer?
    @ObservationIgnored private var lastHeartbeat = ContinuousClock.now
    @ObservationIgnored private var lastSave = ContinuousClock.now
    @ObservationIgnored private var clockAnchorPos: Double = 0
    @ObservationIgnored private var clockAnchorDate: Date = .distantPast
    @ObservationIgnored private var onset: (time: ContinuousClock.Instant, position: Double)?
    @ObservationIgnored private var initialSeek: Double?
    @ObservationIgnored private var usesPreciseTiming = false
    @ObservationIgnored private var didRetry = false
    @ObservationIgnored private var didAttemptMediaResetRecovery = false
    @ObservationIgnored private var awaitingMediaResetNotification = false
    @ObservationIgnored private var profileOverride: StreamProfile?
    @ObservationIgnored private var resumeAfterInterruption = false
    @ObservationIgnored private var isInAudioInterruption = false
    @ObservationIgnored private var interruptionRetryTask: Task<Void, Never>?
    @ObservationIgnored private var analyzedLoudnessGain: (songID: String, linear: Float)?
    @ObservationIgnored private var temporaryQueue = false
    @ObservationIgnored private var sessionAvailable: Bool
    #if os(iOS)
    @ObservationIgnored private var backgroundTask = UIBackgroundTaskIdentifier.invalid
    #endif

    init(storage: PlaybackStorage = PlaybackStorage(), log: ProbeLog = ProbeLog(),
         integrateWithSystem: Bool = true,
         initialSignedIn: Bool? = nil,
         resolve: @escaping (Song, StreamProfile) async throws -> StreamTarget,
         cover: @escaping (String) async throws -> PlatformImage?,
         onUnauthorized: @escaping () -> Void) {
        self.storage = storage
        self.log = log
        self.integrateWithSystem = integrateWithSystem
        sessionAvailable = initialSignedIn ?? !integrateWithSystem
        self.resolve = resolve
        self.cover = cover
        self.onUnauthorized = onUnauthorized
        let saved = storage.load()
        queue = saved
        position = saved.position
        canRestartCurrentTrack = saved.position > 0.5
        repeatMode = saved.repeatMode ?? .off
        shuffleEnabled = saved.shuffleEnabled ?? false
        unshuffledSongs = saved.unshuffledSongs
        activeRadioStationID = saved.radioStationID
        activeRadioTitle = saved.radioTitle
        clockAnchorPos = saved.position
        lastPublishedPastThreeSeconds = saved.position > 3.0
        if integrateWithSystem, let storedVol = UserDefaults.standard.object(forKey: Self.userVolumeDefaultsKey) as? Double, storedVol.isFinite {
            userVolume = Float(min(1.0, max(0.0, storedVol)))
        } else {
            userVolume = 1.0
        }
        avPlayer.volume = userVolume
        standbyPlayer.volume = userVolume
        observePlayer()
        if integrateWithSystem {
            #if os(iOS)
            visibility = UIApplication.shared.applicationState == .background ? .background : .foreground
            #else
            visibility = .foreground
            #endif
            observeSystem()
            installRemoteCommands()
            let timer = Timer(timeInterval: 1, repeats: true) { [weak self] _ in
                Task { @MainActor in self?.heartbeatIfDue() }
            }
            RunLoop.main.add(timer, forMode: .common)
            self.timer = timer
        }
    }

    deinit {
        loadTask?.cancel()
        coverTask?.cancel()
        prefetchTask?.cancel()
        interruptionRetryTask?.cancel()
        proxyRecoveryTask?.cancel()
        timer?.invalidate()
        if let timeObserver { avPlayer.removeTimeObserver(timeObserver) }
        (itemNotifications + systemNotifications).forEach { NotificationCenter.default.removeObserver($0) }
        #if os(macOS)
        workspaceNotifications.forEach { NSWorkspace.shared.notificationCenter.removeObserver($0) }
        #endif
        remoteTargets.forEach { $0.0.removeTarget($0.1) }
    }

    func prepareRestoredQueue(signedIn: Bool = true) {
        sessionAvailable = signedIn
        if artwork == nil { loadArtwork() }
        publishNowPlaying()
    }

    func replaceQueue(_ songs: [Song], at index: Int, profile: StreamProfile? = nil, radioStationID: String? = nil, radioTitle: String? = nil, shuffled: Bool = false, playSource: String? = nil, queuedBy: String? = nil) {
        onQueueReplaced?()
        lastFinish = nil
        emitTrackSession(reason: "changed")
        let tagged = (playSource != nil || queuedBy != nil)
            ? songs.map { $0.withPlaySource(playSource, queuedBy: queuedBy) }
            : songs
        if tagged.isEmpty {
            activeRadioStationID = nil
            activeRadioTitle = nil
            unshuffledSongs = nil
            shuffleEnabled = false
            select(.empty, play: false, profile: profile)
            return
        }
        if radioStationID != nil {
            // 从普通播放进入电台：保留当前队列（含位置与模式）供用户主动恢复。
            // 已经在电台之间切换时不覆盖最初那份快照。
            if activeRadioStationID == nil, !queue.songs.isEmpty {
                preservedQueueSnapshot = (snapshot, wantsPlayback)
            }
        } else {
            // 用户主动回到非电台播放：之前保留的快照已经过期，不能留下来误导恢复。
            preservedQueueSnapshot = nil
        }
        activeRadioStationID = radioStationID
        activeRadioTitle = radioTitle
        if shuffled && tagged.count > 1 {
            unshuffledSongs = tagged
            shuffleEnabled = true
            let ordered = tagged.shuffled()
            select(QueueSnapshot(songs: ordered, index: 0), play: true, profile: profile)
        } else {
            unshuffledSongs = nil
            shuffleEnabled = false
            select(QueueSnapshot(songs: tagged, index: index), play: true, profile: profile)
        }
    }

    func appendRadioSongs(_ incoming: [Song], playSource: String? = nil, queuedBy: String? = nil) {
        guard !incoming.isEmpty else { return }
        let tagged = (playSource != nil || queuedBy != nil)
            ? incoming.map { $0.withPlaySource(playSource, queuedBy: queuedBy) }
            : incoming
        let existing = Set(queue.songs.map(\.id))
        let fresh = tagged.filter { !existing.contains($0.id) }
        guard !fresh.isEmpty else { return }
        if var orig = unshuffledSongs {
            let origIDs = Set(orig.map(\.id))
            orig.append(contentsOf: fresh.filter { !origIDs.contains($0.id) })
            unshuffledSongs = orig
        }
        queue = QueueSnapshot(songs: queue.songs + fresh, index: queue.index, position: position)
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func replaceUpcomingRadioSongs(_ incoming: [Song], playSource: String? = nil, queuedBy: String? = nil) {
        guard let currentSong = current else { return }
        let tagged = (playSource != nil || queuedBy != nil)
            ? incoming.map { $0.withPlaySource(playSource, queuedBy: queuedBy) }
            : incoming
        let kept = Array(queue.songs.prefix(queue.index + 1))
        let existing = Set(kept.map(\.id))
        let fresh = tagged.filter { $0.id != currentSong.id && !existing.contains($0.id) }
        if var orig = unshuffledSongs {
            orig = Self.filterPreservingMultiset(orig, keeping: kept) + fresh
            if orig.count > 1 {
                unshuffledSongs = orig
            } else {
                unshuffledSongs = nil
                shuffleEnabled = false
            }
        }
        queue = QueueSnapshot(songs: kept + fresh, index: queue.index, position: position)
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func playNext(_ song: Song, playSource: String? = nil, queuedBy: String? = nil) {
        let tagged = (playSource != nil || queuedBy != nil)
            ? song.withPlaySource(playSource, queuedBy: queuedBy)
            : song
        if queue.songs.isEmpty {
            replaceQueue([tagged], at: 0)
            return
        }
        var list = queue.songs
        let insertIndex = min(queue.index + 1, list.count)
        list.insert(tagged, at: insertIndex)
        if var orig = unshuffledSongs {
            if let curID = current?.id, let curIdx = orig.firstIndex(where: { $0.id == curID }) {
                orig.insert(tagged, at: min(curIdx + 1, orig.count))
            } else {
                orig.append(tagged)
            }
            unshuffledSongs = orig
        }
        queue = QueueSnapshot(songs: list, index: queue.index, position: position)
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func appendToQueue(_ song: Song, playSource: String? = nil, queuedBy: String? = nil) {
        let tagged = (playSource != nil || queuedBy != nil)
            ? song.withPlaySource(playSource, queuedBy: queuedBy)
            : song
        if queue.songs.isEmpty {
            replaceQueue([tagged], at: 0)
            return
        }
        if var orig = unshuffledSongs {
            orig.append(tagged)
            unshuffledSongs = orig
        }
        queue = QueueSnapshot(songs: queue.songs + [tagged], index: queue.index, position: position)
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func moveQueueItem(from source: IndexSet, to destination: Int) {
        guard !queue.songs.isEmpty, !source.isEmpty,
              source.allSatisfy({ queue.songs.indices.contains($0) }) else { return }
        var tagged = queue.songs.enumerated().map { (isCurrent: $0.offset == queue.index, song: $0.element) }
        let items = source.sorted().map { tagged[$0] }
        for idx in source.sorted(by: >) { tagged.remove(at: idx) }
        let adjustedDest = destination - source.filter { $0 < destination }.count
        tagged.insert(contentsOf: items, at: max(0, min(adjustedDest, tagged.count)))
        let newIndex = tagged.firstIndex(where: \.isCurrent) ?? queue.index
        queue = QueueSnapshot(songs: tagged.map(\.song), index: newIndex, position: position)
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func removeQueueItem(at index: Int) {
        guard queue.songs.indices.contains(index) else { return }
        let removedSong = queue.songs[index]
        var list = queue.songs
        list.remove(at: index)
        if var orig = unshuffledSongs, let origIdx = orig.firstIndex(where: { $0.id == removedSong.id }) {
            orig.remove(at: origIdx)
            unshuffledSongs = orig.isEmpty ? nil : orig
        }
        if list.isEmpty {
            emitTrackSession(reason: "changed")
            cancelLoad()
            queue = .empty
            position = 0
            lastPublishedPastThreeSeconds = false
            activeRadioStationID = nil
            activeRadioTitle = nil
            playerDuration = nil
            target = nil
            artwork = nil
            artworkCoverID = nil
            artworkPalette = .fallback
            unshuffledSongs = nil
            shuffleEnabled = false
            setPlaybackIntent(false)
            deactivateAudio()
            persist()
            onLiveActivityTick?()
            return
        }
        if list.count <= 1 {
            unshuffledSongs = nil
            shuffleEnabled = false
        }
        if index == queue.index {
            emitTrackSession(reason: "changed")
            let nextIdx = min(index, list.count - 1)
            select(QueueSnapshot(songs: list, index: nextIdx), play: wantsPlayback, profile: nil)
        } else {
            let adjusted = index < queue.index ? queue.index - 1 : queue.index
            queue = QueueSnapshot(songs: list, index: adjusted, position: position)
            clearPrefetch()
            persist()
            publishNowPlaying()
            onLiveActivityTick?()
        }
    }

    func jumpToQueueIndex(_ index: Int) {
        guard let next = queue.moving(to: index) else { return }
        emitTrackSession(reason: "changed")
        select(next, play: true, profile: nil)
    }

    func toggleShuffle() {
        guard queue.songs.count > 1 else { return }
        if !shuffleEnabled {
            unshuffledSongs = queue.songs
            guard let cur = current else { return }
            var others = queue.songs
            others.remove(at: queue.index)
            others.shuffle()
            queue = QueueSnapshot(songs: [cur] + others, index: 0, position: position)
            shuffleEnabled = true
        } else {
            let curID = current?.id
            if let original = unshuffledSongs, let idx = original.firstIndex(where: { $0.id == curID }) {
                queue = QueueSnapshot(songs: original, index: idx, position: position)
            }
            unshuffledSongs = nil
            shuffleEnabled = false
        }
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func cycleRepeatMode() {
        repeatMode = repeatMode.next
        persist()
        publishNowPlaying()
        onHandoffChanged?()
    }

    func clearUpcomingQueue() {
        guard queue.index + 1 < queue.songs.count else { return }
        let kept = Array(queue.songs.prefix(queue.index + 1))
        if kept.count <= 1 {
            unshuffledSongs = nil
            shuffleEnabled = false
        } else if let orig = unshuffledSongs {
            let filtered = Self.filterPreservingMultiset(orig, keeping: kept)
            unshuffledSongs = filtered.count > 1 ? filtered : nil
            if unshuffledSongs == nil { shuffleEnabled = false }
        }
        queue = QueueSnapshot(songs: kept, index: queue.index, position: position)
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func keepOnlyCurrentSong() {
        guard let currentSong = current, queue.songs.count > 1 else { return }
        queue = QueueSnapshot(songs: [currentSong], index: 0, position: position)
        unshuffledSongs = nil
        shuffleEnabled = false
        clearPrefetch()
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    private static func filterPreservingMultiset(_ orig: [Song], keeping kept: [Song]) -> [Song] {
        var remaining: [String: Int] = [:]
        remaining.reserveCapacity(kept.count)
        for s in kept { remaining[s.id, default: 0] += 1 }
        var result: [Song] = []
        result.reserveCapacity(kept.count)
        for s in orig {
            if let c = remaining[s.id], c > 0 {
                result.append(s)
                remaining[s.id] = c - 1
            }
        }
        return result
    }

    func restoreRadioMetadata(stationID: String?, title: String?) {
        activeRadioStationID = stationID
        activeRadioTitle = title
    }

    /// Applies on-device iOS 27 `MusicUnderstanding` LUFS normalization when a track lacks embedded ReplayGain tags.
    func applyAnalyzedLoudnessGainIfMissingReplayGain(_ linearGain: Float, for songID: String) {
        let clamped = min(1.0, max(LoudnessNormalizer.minLinearGain, linearGain))
        analyzedLoudnessGain = (songID: songID, linear: clamped)
        guard replayGainEnabled, current?.id == songID,
              current?.trackGain == nil, current?.albumGain == nil else { return }
        applyReplayGainIfNeeded()
    }

    #if os(macOS)
    /// Routes Yinqi's audio players to a specific CoreAudio device UID (`nil` follows system default)
    /// without mutating macOS system-wide default output for alerts or calls.
    func setAudioOutputDeviceUID(_ uid: String?) {
        preferredAudioOutputDeviceUID = uid
        avPlayer.audioOutputDeviceUniqueID = uid
        standbyPlayer.audioOutputDeviceUniqueID = uid
    }
    #endif

    func setSleepTimer(minutes: Int?) {
        sleepAfterCurrentTrack = false
        if let minutes, minutes > 0 {
            sleepUntil = Date().addingTimeInterval(Double(minutes) * 60)
        } else {
            sleepUntil = nil
        }
    }

    static func isSequentialAlbumPair(current: Song, next: Song, shuffleEnabled: Bool) -> Bool {
        guard !shuffleEnabled,
              let curAlbum = current.albumId, !curAlbum.isEmpty,
              let nextAlbum = next.albumId, curAlbum == nextAlbum else {
            return false
        }
        if let t1 = current.track, let t2 = next.track, t1 > 0, t2 > 0 {
            return t2 == t1 + 1
        }
        return true
    }

    /// Equal-power crossfade curves (cos² + sin² == 1) so perceived loudness never dips mid-transition.
    static func equalPowerGains(progress: Double) -> (outgoing: Float, incoming: Float) {
        let p = min(1.0, max(0.0, progress))
        let angle = p * (.pi * 0.5)
        return (outgoing: Float(cos(angle)), incoming: Float(sin(angle)))
    }

    func setSleepAfterCurrentTrack() {
        sleepUntil = nil
        sleepAfterCurrentTrack = true
        clearPrefetch()
    }

    func clearSleepTimer() {
        sleepUntil = nil
        sleepAfterCurrentTrack = false
    }

    #if DEBUG
    func setDemoArtwork(_ image: PlatformImage) {
        artwork = image
        backdropArtwork = image
        artworkCoverID = current?.resolvedCoverID
        artworkPalette = ArtworkPalette.extract(from: image)
    }
    #endif

    func restoreFromHandoff(_ handoff: HandoffPayload, play: Bool) {
        var list = handoff.queue.isEmpty ? (handoff.song.map { [$0] } ?? []) : handoff.queue
        guard !list.isEmpty else { return }
        emitTrackSession(reason: "changed")
        activeRadioStationID = nil
        activeRadioTitle = nil
        shuffleEnabled = false
        unshuffledSongs = nil
        if let rep = RepeatMode(rawValue: handoff.repeat) { repeatMode = rep }
        var resolvedIndex = min(max(handoff.queueIndex, 0), list.count - 1)
        if let expected = handoff.song, list[resolvedIndex].id != expected.id {
            if let hit = list.firstIndex(where: { $0.id == expected.id }) {
                resolvedIndex = hit
            } else {
                list.append(expected)
                resolvedIndex = list.count - 1
            }
        }
        let snap = QueueSnapshot(songs: list, index: resolvedIndex, position: handoff.position, repeatMode: repeatMode)
        select(snap, play: play, profile: nil)
    }

    func beginTemporaryQueue() { temporaryQueue = true }

    func restoreQueue(_ saved: QueueSnapshot, play: Bool) {
        temporaryQueue = false
        lastFinish = nil
        select(saved, play: play, profile: nil)
    }

    /// 用户主动恢复电台替换前的那份队列。恢复后快照即消费掉，不会重复抢播。
    func restorePreservedQueue() {
        guard let preserved = preservedQueueSnapshot else { return }
        preservedQueueSnapshot = nil
        restoreQueue(preserved.snapshot, play: preserved.wasPlaying)
    }

    func clearPreservedQueue() {
        preservedQueueSnapshot = nil
    }

    func previous() {
        if position > 3.0 {
            seek(to: 0)
            return
        }
        if let previous = queue.moving(to: queue.index - 1) {
            emitTrackSession(reason: "changed")
            select(previous, play: true, profile: nil)
        } else if repeatMode == .all, let last = queue.moving(to: queue.songs.count - 1) {
            emitTrackSession(reason: "changed")
            select(last, play: true, profile: nil)
        } else if position > 0.2 {
            seek(to: 0)
        }
    }

    func next() {
        if let next = queue.moving(to: queue.index + 1) {
            emitTrackSession(reason: "changed")
            select(next, play: true, profile: nil)
        } else if repeatMode == .all, let first = queue.moving(to: 0) {
            emitTrackSession(reason: "changed")
            select(first, play: true, profile: nil)
        }
    }

    func toggle() { wantsPlayback ? pause() : play() }

    func play() {
        playbackRevision &+= 1
        guard let current, !wantsPlayback else { return }
        if !sessionAvailable {
            let canPlayLocal = target?.source == .local
                || hasLocalTarget?(current, network) == true
                || localResolve?(current, network) != nil
                || fallbackLocalResolve?(current) != nil
            guard canPlayLocal else {
                onPlayNeedsReauth?()
                return
            }
        }
        if avPlayer.currentItem == nil && !isLoading {
            let atEnd = duration > 0 && position >= duration - 0.05
            select(QueueSnapshot(songs: queue.songs, index: queue.index, position: atEnd ? 0 : position),
                   play: true, profile: profileOverride)
            return
        }
        if let activeURL = activeAssetURL, needsProxyRebind?(activeURL) == true {
            setPlaybackIntent(true)
            recoverProxyItemIfNeeded(resumePlay: true)
            publishNowPlaying()
            onHandoffChanged?()
            return
        }
        setPlaybackIntent(true)
        if !isLoading && seekingTo == nil { startTransport() }
        publishNowPlaying()
        onHandoffChanged?()
    }

    /// Detects if the active `AVPlayerItem` is pointing to a dead/reclaimed loopback proxy port
    /// (common after iOS background suspension), restarts the proxy, and seamlessly rebinds playback
    /// from the exact saved position without losing cached `.part` bytes.
    func recoverProxyItemIfNeeded(resumePlay: Bool = false) {
        if let prepared = preparedNext,
           let prepURL = (prepared.item.asset as? AVURLAsset)?.url,
           needsProxyRebind?(prepURL) == true {
            clearPrefetch()
        }
        guard let activeURL = activeAssetURL, needsProxyRebind?(activeURL) == true else { return }
        guard let song = current else { return }
        let savedTarget = target
        let shouldPlay = resumePlay || wantsPlayback
        let mediaTime = avPlayer.currentItem?.currentTime().seconds
        let resumePos = (mediaTime?.isFinite == true && (mediaTime ?? 0) > 0) ? max(0, mediaTime!) : position

        proxyRecoveryTask?.cancel()
        isLoading = true
        let generation = resolveGeneration
        proxyRecoveryTask = Task { [weak self] in
            guard let self else { return }
            await self.prepareProxyBeforeResume?()
            guard !Task.isCancelled, self.resolveGeneration == generation, self.current?.id == song.id else { return }
            self.position = resumePos
            self.clockAnchorPos = resumePos
            self.clockAnchorDate = Date()
            if let savedTarget {
                self.install(savedTarget, for: song)
            } else {
                self.load()
            }
            if shouldPlay {
                self.setPlaybackIntent(true)
            }
        }
    }

    @ObservationIgnored private(set) var playbackRevision: UInt64 = 0

    func setUserVolume(_ value: Float) {
        guard value.isFinite else { return }
        let clamped = min(1.0, max(0.0, value))
        userVolume = clamped
        if integrateWithSystem {
            UserDefaults.standard.set(Double(clamped), forKey: Self.userVolumeDefaultsKey)
        }
        if activeCrossfade == nil {
            avPlayer.volume = clamped
            standbyPlayer.volume = clamped
        }
    }

    private func restorePlayerVolume(_ player: AVPlayer) {
        if abs(player.volume - userVolume) > 0.005 {
            player.volume = userVolume
        }
    }

    func pause() {
        playbackRevision &+= 1
        resumeAfterInterruption = false
        cancelActiveCrossfade()
        restorePlayerVolume(avPlayer)
        setPlaybackIntent(false)
        persist()
        onHandoffChanged?()
    }

    func suspendForLogin() {
        record(.error, error: MusicHTTPError.status(401))
        sessionAvailable = false
        // Never interrupt local/offline or already-signed direct CDN streams on a background 401.
        if target?.source == .local || target?.source == .direct { return }
        select(snapshot, play: false, profile: nil)
        deactivateAudio()
    }

    /// Full playback reset on explicit user sign-out (clears queue, persisted position, and stops audio).
    func stopAndResetForSignOut() {
        playbackRevision &+= 1
        sessionAvailable = false
        resumeAfterInterruption = false
        cancelActiveCrossfade()
        cancelLoad()
        clearPrefetch()
        clearPreservedQueue()
        setPlaybackIntent(false)
        avPlayer.removeAllItems()
        standbyPlayer.removeAllItems()
        queue = QueueSnapshot(songs: [], index: 0, position: 0)
        position = 0
        playerDuration = nil
        target = nil
        artwork = nil
        backdropArtwork = nil
        artworkPalette = .fallback
        activeRadioStationID = nil
        activeRadioTitle = nil
        unshuffledSongs = nil
        shuffleEnabled = false
        repeatMode = .off
        storage.save(QueueSnapshot(songs: [], index: 0, position: 0))
        deactivateAudio()
    }

    func seek(to seconds: Double) {
        guard current != nil, seconds.isFinite else { return }
        cancelActiveCrossfade()
        restorePlayerVolume(avPlayer)
        let time = duration > 0 ? min(max(0, seconds), duration) : max(0, seconds)
        position = time
        clockAnchorPos = time
        clockAnchorDate = Date()
        lastSeek = nil
        record(.seek)
        if let item = avPlayer.currentItem, initialSeek == nil, item.status == .readyToPlay {
            seek(item, to: time)
        } else if avPlayer.currentItem != nil {
            initialSeek = time
        }
        persistPositionOnly()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    func updateNetwork(_ kind: NetworkKind) {
        guard kind != network else { return }
        let wasOffline = !network.isOnline
        let previousProfile = network.profile
        network = kind
        if previousProfile != kind.profile { clearPrefetch() }
        record(.networkChange)
        prefetchIfNearEnd()
        // Auto-recover if we came back online after a transient network drop while playing or failed.
        if wasOffline && kind.isOnline && current != nil {
            if failure != nil && (sessionAvailable || target?.source == .local) {
                let resumePos = position
                cancelLoad()
                position = resumePos
                failure = nil
                didRetry = false
                setPlaybackIntent(true)
                load()
            } else if wantsPlayback && isBuffering && target?.source != .local {
                let resumePos = position
                cancelLoad()
                position = resumePos
                didRetry = false
                load()
            }
        }
    }

    private func hydrated(_ song: Song) -> Song {
        hydrateSong?(song) ?? song
    }

    private func select(_ selection: QueueSnapshot, play: Bool, profile: StreamProfile?, startedBy: String = "user") {
        playbackRevision &+= 1
        let desiredProfile = profile ?? network.profile
        let hydratedCurrent = selection.current.map { hydrated($0) }
        let localHit = hydratedCurrent.flatMap { localResolve?($0, network) }
        // Fast path: 0ms instant takeover if the requested track is already pre-buffered in standby/primary queue.
        if play,
           selection.position <= 0.05,
           let nextSong = selection.current,
           let ready = preparedNext,
           ready.song.id == nextSong.id,
           ready.target.profile == desiredProfile,
           ready.resolvedAt.duration(to: .now) < .seconds(90),
           ready.item.status == .readyToPlay {
            takeoverPreparedNext(selection, prepared: ready, startedBy: startedBy)
            return
        }
        let prepared = localHit ?? prefetched.flatMap { entry in
            entry.id == selection.current?.id && entry.target.profile == desiredProfile
                && entry.time.duration(to: .now) < .seconds(30) ? entry.target : nil
        }
        if startedBy != "auto_skip" {
            consecutiveAutoSkipCount = 0
        }
        cancelLoad()
        clearPrefetch()
        interruptionRetryTask?.cancel()
        interruptionRetryTask = nil
        resumeAfterInterruption = false
        analyzedOutroStart = nil
        analyzedLoudnessGain = nil
        queue = selection
        position = selection.position
        lastPublishedPastThreeSeconds = selection.position > 3.0
        playerDuration = nil
        target = nil
        failure = nil
        hasStarted = false
        startedMS = nil
        lastSeek = nil
        didRetry = false
        didAttemptMediaResetRecovery = false
        profileOverride = profile
        let nextCoverID = selection.current?.resolvedCoverID
        if nextCoverID != artworkCoverID {
            coverTask?.cancel()
            if let nextCoverID, let cached = cachedCoverSync?(nextCoverID) {
                artwork = cached
                backdropArtwork = cached
                artworkCoverID = nextCoverID
                artworkIsHighRes = CoverCacheBridge.isHighResolution(cached)
                coverTask = Task { [weak self] in
                    let extracted = await Task.detached(priority: .utility) {
                        ArtworkPalette.extract(from: cached)
                    }.value
                    guard !Task.isCancelled, let self, self.artworkCoverID == nextCoverID else { return }
                    self.artworkPalette = extracted
                    self.publishNowPlaying()
                    self.onLiveActivityTick?()
                }
            } else if nextCoverID == nil {
                artwork = nil
                backdropArtwork = nil
                artworkCoverID = nil
                artworkIsHighRes = false
                artworkPalette = .fallback
            } else {
                // Keep `backdropArtwork` & `artworkPalette` warm during fetch so full-screen backdrop never flashes gray.
                artwork = nil
                artworkCoverID = nil
                artworkIsHighRes = false
            }
        }
        beginTrackSession(for: selection.current, resumed: selection.position > 5.0, startedBy: startedBy)
        let canPlay = (sessionAvailable || localHit != nil || hydratedCurrent.flatMap { fallbackLocalResolve?($0) } != nil)
        setPlaybackIntent(canPlay && play && selection.current != nil)
        persist()
        if artwork == nil || !artworkIsHighRes {
            loadArtwork()
        }
        if wantsPlayback {
            load(prepared: prepared)
        }
        publishNowPlaying()
        if let song = selection.current {
            onTrackSelected?(song)
        }
        checkRadioSupply()
    }

    private func load(prepared: StreamTarget? = nil, skipLocal: Bool = false) {
        guard let rawSong = current else { return }
        let song = hydrated(rawSong)
        let generation = resolveGeneration
        let profile = profileOverride ?? network.profile
        let start = ContinuousClock.now
        isLoading = true
        extendBackgroundTimeIfNeeded()
        if wantsPlayback, onset == nil { onset = (start, position) }
        loadTask = Task { [weak self] in
            guard let self else { return }
            do {
                let target: StreamTarget
                if let prepared, (!skipLocal || prepared.source != .local) {
                    target = prepared
                } else if !skipLocal, let local = localResolve?(song, network) {
                    target = local
                } else if !network.isOnline || !sessionAvailable {
                    if !skipLocal, let fallback = fallbackLocalResolve?(song) {
                        target = fallback
                    } else {
                        throw PlaybackError.offlineUnavailable
                    }
                } else {
                    do {
                        target = try await resolve(song, profile)
                    } catch {
                        if !skipLocal, let fallback = fallbackLocalResolve?(song) {
                            target = fallback
                        } else {
                            throw error
                        }
                    }
                }
                guard resolveGeneration == generation, !Task.isCancelled else { return }
                self.target = target
                if prepared == nil { record(.resolve) }
                install(target, for: song)
            } catch {
                guard resolveGeneration == generation, !Task.isCancelled else { return }
                stop(error, resolveMS: Self.milliseconds(since: start), profile: profile)
            }
        }
    }

    private func cancelLoad(replacingPlayer: Bool = false) {
        resolveGeneration += 1
        loadTask?.cancel()
        loadTask = nil
        proxyRecoveryTask?.cancel()
        proxyRecoveryTask = nil
        detachItem(replacingPlayer: replacingPlayer)
        isLoading = false
        onset = nil
    }

    private func detachItem(replacingPlayer: Bool) {
        cancelActiveCrossfade()
        seekGeneration += 1
        seekingTo = nil
        initialSeek = nil
        activeItem = nil
        handledFailedItemID = nil
        activeAssetURL = nil
        itemObservation?.invalidate()
        itemObservation = nil
        itemNotifications.forEach { NotificationCenter.default.removeObserver($0) }
        itemNotifications.removeAll()
        if replacingPlayer || usesPreciseTiming {
            replacePlayer()
        } else {
            avPlayer.removeAllItems()
        }
        usesPreciseTiming = false
        isPlaying = false
        updateBuffering(false)
    }

    private func replacePlayer() {
        playerObservation?.invalidate()
        if let timeObserver { avPlayer.removeTimeObserver(timeObserver) }
        avPlayer.removeAllItems()
        avPlayer = AVQueuePlayer()
        avPlayer.volume = userVolume
        #if os(macOS)
        avPlayer.audioOutputDeviceUniqueID = preferredAudioOutputDeviceUID
        #endif
        observePlayer()
    }

    private func install(_ target: StreamTarget, for song: Song) {
        itemObservation?.invalidate()
        itemObservation = nil
        itemNotifications.forEach { NotificationCenter.default.removeObserver($0) }
        itemNotifications.removeAll()
        let effectiveSong = hydrated(song)
        let effectiveTarget = streamProxy?(effectiveSong, target) ?? target
        let options = effectiveTarget.assetOptions(for: effectiveSong)
        usesPreciseTiming = options[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool == true
        let asset = AVURLAsset(url: effectiveTarget.url, options: options)
        let item = AVPlayerItem(asset: asset)
        activeItem = item
        handledFailedItemID = nil
        activeAssetURL = effectiveTarget.url
        initialSeek = position
        avPlayer.removeAllItems()
        avPlayer.insert(item, after: nil)
        attachItemObservers(to: item)
    }

    private func attachItemObservers(to item: AVPlayerItem) {
        itemObservation?.invalidate()
        itemObservation = nil
        itemNotifications.forEach { NotificationCenter.default.removeObserver($0) }
        itemNotifications.removeAll()

        itemObservation = item.observe(\.status, options: [.initial, .new]) { [weak self] item, _ in
            Task { @MainActor in self?.itemChanged(item) }
        }

        let center = NotificationCenter.default
        itemNotifications = [
            center.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main) { [weak self, weak item] _ in
                Task { @MainActor in if let item { self?.finish(item) } }
            },
            center.addObserver(forName: .AVPlayerItemFailedToPlayToEndTime, object: item, queue: .main) { [weak self, weak item] note in
                let error = note.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error
                Task { @MainActor in if let item { self?.itemFailed(item, error: error) } }
            },
            center.addObserver(forName: .AVPlayerItemPlaybackStalled, object: item, queue: .main) { [weak self, weak item] _ in
                Task { @MainActor in
                    guard let self, let item, self.avPlayer.currentItem === item, self.wantsPlayback,
                          self.avPlayer.timeControlStatus != .playing else { return }
                    self.updateBuffering(true)
                }
            }
        ]
    }

    private func itemChanged(_ item: AVPlayerItem) {
        guard activeItem === item || avPlayer.currentItem === item else { return }
        switch item.status {
        case .unknown: break
        case .readyToPlay:
            refreshDuration(item)
            guard let initialSeek else {
                applyReplayGainIfNeeded()
                return
            }
            self.initialSeek = nil
            if initialSeek > 0.05 {
                applyReplayGainIfNeeded()
                seek(item, to: initialSeek)
            } else {
                let generation = resolveGeneration
                Task { [weak self, weak item] in
                    guard let self, let item else { return }
                    await self.applyReplayGainBeforePlay(to: item, generation: generation)
                    guard (self.activeItem === item || self.avPlayer.currentItem === item),
                          self.resolveGeneration == generation else { return }
                    if item.status == .failed {
                        self.itemFailed(item, error: item.error)
                        return
                    }
                    guard self.avPlayer.currentItem === item else { return }
                    self.isLoading = false
                    if self.wantsPlayback { self.startTransport() }
                }
            }
        case .failed:
            itemFailed(item, error: item.error)
        @unknown default: break
        }
    }

    private func seek(_ item: AVPlayerItem, to seconds: Double) {
        seekGeneration += 1
        let generation = seekGeneration
        seekingTo = seconds
        let start = ContinuousClock.now
        let time = CMTime(seconds: seconds, preferredTimescale: 600)
        let tolerance: CMTime = (target?.source == .local)
            ? .zero
            : CMTime(seconds: 0.25, preferredTimescale: 600)
        avPlayer.seek(to: time, toleranceBefore: tolerance, toleranceAfter: tolerance) { [weak self, weak item] succeeded in
            Task { @MainActor in
                guard let item else { return }
                self?.seekFinished(item, generation: generation, requested: seconds, startedAt: start, succeeded: succeeded)
            }
        }
    }

    private func seekFinished(_ item: AVPlayerItem, generation: Int, requested: Double,
                              startedAt: ContinuousClock.Instant, succeeded: Bool) {
        guard (activeItem === item || avPlayer.currentItem === item), seekGeneration == generation else { return }
        seekingTo = nil
        isLoading = false
        let actual = item.currentTime().seconds
        if succeeded, actual.isFinite {
            position = actual
            clockAnchorPos = actual
            clockAnchorDate = Date()
            let elapsed = Self.milliseconds(since: startedAt)
            lastSeek = SeekResult(position: position, milliseconds: elapsed)
            record(.seekDone, seekMS: elapsed)
            if onset != nil { onset?.position = position }
            if wantsPlayback { startTransport() }
        } else if item.status == .failed {
            itemFailed(item, error: item.error ?? PlaybackError.seekFailed, resumeAt: requested)
        } else {
            if actual.isFinite {
                position = actual
                clockAnchorPos = actual
                clockAnchorDate = Date()
            }
            if wantsPlayback { startTransport() }
        }
        persist()
        publishNowPlaying()
        onLiveActivityTick?()
    }

    private func startTransport() {
        #if os(iOS)
        if integrateWithSystem {
            do {
                try configureAudioSession()
                try audio.setActive(true)
            } catch {
                stop(error)
                return
            }
        }
        #endif
        if onset == nil, !hasStarted { onset = (.now, position) }
        restorePlayerVolume(avPlayer)
        avPlayer.play()
    }

    #if os(iOS)
    private func configureAudioSession() throws {
        try audio.setCategory(.playback, mode: .default, policy: .longFormAudio, options: [])
    }
    #endif

    private func setPlaybackIntent(_ play: Bool) {
        if play && !wantsPlayback { lastHeartbeat = .now }
        wantsPlayback = play
        if !play {
            avPlayer.pause()
            endBackgroundTime()
            onset = nil
            isPlaying = false
            updateBuffering(false)
        }
        publishNowPlaying()
    }

    private func itemFailed(_ item: AVPlayerItem, error: Error?, resumeAt: Double? = nil) {
        guard activeItem === item || avPlayer.currentItem === item else { return }
        let itemID = ObjectIdentifier(item)
        guard handledFailedItemID != itemID else { return }
        handledFailedItemID = itemID
        let error = error ?? PlaybackError.itemFailed
        #if os(iOS)
        var cause: NSError? = error as NSError
        while let current = cause {
            if current.domain == AVFoundationErrorDomain, current.code == AVError.Code.mediaServicesWereReset.rawValue {
                if didAttemptMediaResetRecovery {
                    stop(error)
                } else {
                    awaitingMediaResetNotification = true
                    recoverMediaReset(error: error)
                }
                return
            }
            cause = current.userInfo[NSUnderlyingErrorKey] as? NSError
        }
        #endif
        if target?.source == .hakoniwa, wasUnauthorized(item, error: error) {
            onUnauthorized()
            return
        }

        record(.error, error: error)
        if let failedURL = (item.asset as? AVURLAsset)?.url, needsProxyRebind?(failedURL) == true, !didRetry {
            didRetry = true
            recoverProxyItemIfNeeded(resumePlay: wantsPlayback)
            return
        }
        let failedLocal = (target?.source == .local)
        if failedLocal, let failedSong = current {
            // Broken/corrupt local cache file: purge immediately and stream cleanly from server.
            onLocalCacheFailed?(failedSong)
        }
        if didRetry || didAttemptMediaResetRecovery {
            stop(error, alreadyRecorded: true)
            return
        }
        didRetry = true
        let mediaTime = item.currentTime().seconds
        let elapsed = resumeAt ?? seekingTo ?? initialSeek ?? (mediaTime.isFinite ? max(0, mediaTime) : position)
        // Keep the original onset clock across address refresh.
        let originalOnset = onset
        // Online stream failed while a playable local copy (even saver tier) exists -> fall back to local immediately instead of failing out.
        let localFallback: StreamTarget? = (!failedLocal) ? current.flatMap { fallbackLocalResolve?($0) } : nil
        cancelLoad()
        onset = originalOnset
        position = elapsed
        clockAnchorPos = elapsed
        clockAnchorDate = Date()
        playerDuration = nil
        target = nil
        hasStarted = false
        load(prepared: localFallback, skipLocal: failedLocal)
    }

    private func recoverMediaReset(error: Error? = nil) {
        // The item error can arrive before the audio-session notification for the same reset.
        if error == nil, awaitingMediaResetNotification {
            awaitingMediaResetNotification = false
            return
        }
        guard !didAttemptMediaResetRecovery else { return }
        let canLocal = target?.source == .local
            || (current.map { hasLocalTarget?($0, network) == true || fallbackLocalResolve?($0) != nil } ?? false)
        let shouldReload = (sessionAvailable || canLocal) && (wantsPlayback || isLoading || avPlayer.currentItem != nil)
        didAttemptMediaResetRecovery = shouldReload
        record(.mediaReset, error: error)
        cancelLoad(replacingPlayer: true)
        #if os(iOS)
        if integrateWithSystem {
            do {
                try configureAudioSession()
            } catch {
                stop(error)
                return
            }
        }
        #endif
        if shouldReload {
            playerDuration = nil
            target = nil
            hasStarted = false
            startedMS = nil
            load()
        }
        publishNowPlaying()
    }

    private func wasUnauthorized(_ item: AVPlayerItem, error: Error) -> Bool {
        var cause: NSError? = error as NSError
        while let current = cause {
            if current.code == 401 { return true }
            cause = current.userInfo[NSUnderlyingErrorKey] as? NSError
        }
        return item.errorLog()?.events.contains(where: { $0.errorStatusCode == 401 }) ?? false
    }

    private func isMediaResetError(_ error: Error) -> Bool {
        #if os(iOS)
        var cause: NSError? = error as NSError
        while let current = cause {
            if current.domain == AVFoundationErrorDomain,
               current.code == AVError.Code.mediaServicesWereReset.rawValue {
                return true
            }
            cause = current.userInfo[NSUnderlyingErrorKey] as? NSError
        }
        #endif
        return false
    }

    private func isAutoSkippableFailure(_ error: Error) -> Bool {
        if let pb = error as? PlaybackError, pb == .offlineUnavailable { return false }
        if let http = error as? MusicHTTPError {
            if case .noSession = http { return false }
            if case .status(401) = http { return false }
        }
        if isMediaResetError(error) { return false }
        return true
    }

    private func nextQueueSnapshotForAutoSkip(from failedSong: Song) -> QueueSnapshot? {
        guard repeatMode != .one else { return nil }
        let candidate = queue.moving(to: queue.index + 1)
            ?? (repeatMode == .all && queue.songs.count > 1 ? queue.moving(to: 0) : nil)
        guard let candidate, candidate.current?.id != failedSong.id else { return nil }
        return candidate
    }

    private func stop(_ error: Error, alreadyRecorded: Bool = false, resolveMS: Int? = nil, profile: StreamProfile? = nil) {
        if !alreadyRecorded { record(.error, profile: profile, resolveMS: resolveMS, error: error) }
        if wantsPlayback,
           !temporaryQueue,
           sessionAvailable,
           network.isOnline,
           consecutiveAutoSkipCount < Self.maxConsecutiveAutoSkips,
           isAutoSkippableFailure(error),
           let failedSong = current,
           let nextSnap = nextQueueSnapshotForAutoSkip(from: failedSong) {
            consecutiveAutoSkipCount += 1
            onTrackSkippedOnFailure?(failedSong)
            select(nextSnap, play: true, profile: nil, startedBy: "auto_skip")
            return
        }
        cancelLoad(replacingPlayer: didAttemptMediaResetRecovery)
        setPlaybackIntent(false)
        failure = ProbeError(error)
        deactivateAudio()
        persist()
    }

    private func finish(_ item: AVPlayerItem) {
        guard (activeItem === item || avPlayer.currentItem === item), let current else { return }
        if let activeCrossfade {
            completeCrossfade(activeCrossfade)
            return
        }
        refreshDuration(item)
        let end = item.currentTime().seconds
        if end.isFinite { position = end }
        emitTrackSession(reason: "ended")
        let next = repeatMode == .one
            ? QueueSnapshot(songs: queue.songs, index: queue.index, position: 0)
            : (queue.moving(to: queue.index + 1) ?? (repeatMode == .all ? queue.moving(to: 0) : nil))
        lastFinish = Finish(songID: current.id, nextID: next?.current?.id, position: position, seek: lastSeek)
        record(.finish)
        if sleepAfterCurrentTrack {
            sleepAfterCurrentTrack = false
            cancelLoad()
            clearPrefetch()
            restorePlayerVolume(avPlayer)
            setPlaybackIntent(false)
            deactivateAudio()
            persist()
            return
        }
        if let next, wantsPlayback {
            // True sample-accurate gapless handoff when AVQueuePlayer has already advanced to the pre-queued item.
            if repeatMode != .one,
               let ready = preparedNext,
               ready.queuedInPrimaryGapless,
               ready.song.id == next.current?.id,
               avPlayer.currentItem === ready.item {
                adoptGaplessTransition(next, prepared: ready)
                record(.autoAdvance)
                return
            }
            select(next, play: true, profile: nil, startedBy: "auto")
            record(.autoAdvance)
        } else {
            cancelLoad()
            clearPrefetch()
            restorePlayerVolume(avPlayer)
            setPlaybackIntent(false)
            deactivateAudio()
            persist()
        }
    }

    private func observePlayer() {
        let player = avPlayer
        playerObservation = player.observe(\.timeControlStatus, options: [.new]) { [weak self] player, _ in
            Task { @MainActor [weak player] in
                guard let self, let player, self.avPlayer === player else { return }
                self.updateTransportStatus()
            }
        }
        timeObserver = player.addPeriodicTimeObserver(forInterval: CMTime(value: 1, timescale: 10), queue: .main) { [weak self, weak player] _ in
            Task { @MainActor in
                guard let self, let player, self.avPlayer === player else { return }
                self.tick()
            }
        }
    }

    private func tick() {
        guard let item = avPlayer.currentItem, !isLoading, seekingTo == nil else { return }
        let wasPastThreeSeconds = lastPublishedPastThreeSeconds
        refreshDuration(item)
        let seconds = item.currentTime().seconds
        if seconds.isFinite {
            let clamped = max(0, seconds)
            clockAnchorPos = clamped
            clockAnchorDate = Date()
            // 歌词 60fps 走 @ObservationIgnored 的 clockAnchorPos；进度条按 4Hz 同步即可，减少 60% SwiftUI 属性图无效刷新。
            if abs(clamped - position) >= 0.25 || clamped < position || onset != nil || activeCrossfade != nil {
                position = clamped
            }
        }
        let nowPastThreeSeconds = position > 3.0
        if nowPastThreeSeconds != wasPastThreeSeconds {
            lastPublishedPastThreeSeconds = nowPastThreeSeconds
            publishNowPlaying()
        }
        if avPlayer.timeControlStatus == .playing {
            let nowTick = ContinuousClock.now
            if let last = lastTickAt {
                let comp = last.duration(to: nowTick).components
                let delta = Double(comp.seconds) + Double(comp.attoseconds) / 1e18
                if delta > 0 && delta < 2.0 { sessionListened += delta }
            }
            lastTickAt = nowTick
        } else {
            lastTickAt = nil
        }
        if let onset, avPlayer.timeControlStatus == .playing, position > onset.position + 0.02 {
            let latency = Self.milliseconds(since: onset.time)
            self.onset = nil
            startedMS = latency
            hasStarted = true
            consecutiveAutoSkipCount = 0
            didRetry = false
            didAttemptMediaResetRecovery = false
            record(.start, startMS: latency)
            // Audio is now audible: load artwork & notify observers (lyrics + 1.5s delayed caching).
            loadArtwork()
            if let song = current {
                let upcoming = Array(queue.songs.dropFirst(queue.index + 1).prefix(2))
                onPlaybackStarted?(song, upcoming)
            }
            onHandoffChanged?()
        }
        if ContinuousClock.now - lastSave >= .seconds(5) { persistPositionOnly() }
        prefetchIfNearEnd()
        handleAutoMixOutroIfNeeded(item)
        onLiveActivityTick?()
    }

    private func handleAutoMixOutroIfNeeded(_ item: AVPlayerItem) {
        guard autoMixEnabled,
              avPlayer.timeControlStatus == .playing,
              repeatMode != .one,
              !sleepAfterCurrentTrack,
              let curSong = current,
              let nextSnap = queue.moving(to: queue.index + 1) ?? (repeatMode == .all && queue.songs.count > 1 ? queue.moving(to: 0) : nil),
              let nextSong = nextSnap.current,
              !Self.isSequentialAlbumPair(current: curSong, next: nextSong, shuffleEnabled: shuffleEnabled),
              let actualDuration = playerDuration, actualDuration > 20 else {
            if activeCrossfade == nil { restorePlayerVolume(avPlayer) }
            return
        }
        let remaining = actualDuration - position
        let fadeWindow: Double = {
            if let outro = analyzedOutroStart, outro > max(10.0, actualDuration - 35.0), outro < actualDuration - 2.0 {
                return min(6.0, max(2.2, actualDuration - outro))
            }
            return 2.8
        }()

        // True dual-deck equal-power crossfade when the pre-buffered standby track is ready.
        if let cf = activeCrossfade {
            let progress = min(1.0, max(0.0, (cf.fadeWindow - remaining) / max(0.25, cf.fadeWindow)))
            let gains = Self.equalPowerGains(progress: progress)
            avPlayer.volume = gains.outgoing * userVolume
            standbyPlayer.volume = gains.incoming * userVolume
            if progress >= 0.96 || remaining <= 0.12 {
                completeCrossfade(cf)
            }
            return
        }

        guard remaining <= fadeWindow && remaining > 0.25 else {
            restorePlayerVolume(avPlayer)
            return
        }

        if let ready = preparedNext,
           !ready.queuedInPrimaryGapless,
           ready.song.id == nextSong.id,
           ready.item.status == .readyToPlay,
           standbyPlayer.currentItem === ready.item {
            let cf = ActiveCrossfade(nextSnapshot: nextSnap, target: ready.target, item: ready.item, fadeWindow: max(0.8, remaining))
            activeCrossfade = cf
            standbyPlayer.volume = userVolume > 0 ? max(0.001, 0.001 * userVolume) : 0
            standbyPlayer.automaticallyWaitsToMinimizeStalling = false
            standbyPlayer.play()
        }
    }

    private func cancelActiveCrossfade() {
        guard activeCrossfade != nil else { return }
        activeCrossfade = nil
        standbyPlayer.pause()
        standbyPlayer.removeAllItems()
        standbyPlayer.automaticallyWaitsToMinimizeStalling = true
        standbyPlayer.volume = userVolume
        avPlayer.volume = userVolume
    }

    private func swapDecksAndObserve() {
        playerObservation?.invalidate()
        if let timeObserver { avPlayer.removeTimeObserver(timeObserver) }
        timeObserver = nil
        let outgoing = avPlayer
        avPlayer = standbyPlayer
        standbyPlayer = outgoing
        standbyPlayer.pause()
        standbyPlayer.removeAllItems()
        standbyPlayer.automaticallyWaitsToMinimizeStalling = true
        avPlayer.automaticallyWaitsToMinimizeStalling = true
        standbyPlayer.volume = userVolume
        avPlayer.volume = userVolume
        #if os(macOS)
        avPlayer.audioOutputDeviceUniqueID = preferredAudioOutputDeviceUID
        standbyPlayer.audioOutputDeviceUniqueID = preferredAudioOutputDeviceUID
        #endif
        observePlayer()
    }

    private func completeCrossfade(_ cf: ActiveCrossfade) {
        guard let currentSong = current else { cancelActiveCrossfade(); return }
        activeCrossfade = nil
        preparedNext = nil
        emitTrackSession(reason: "ended")
        lastFinish = Finish(songID: currentSong.id, nextID: cf.nextSnapshot.current?.id, position: position, seek: lastSeek)
        record(.finish)
        swapDecksAndObserve()
        commitInstantTransition(cf.nextSnapshot, target: cf.target, item: cf.item, startedBy: "auto", alreadyPlaying: true)
        record(.autoAdvance)
    }

    private func adoptGaplessTransition(_ selection: QueueSnapshot, prepared: PreparedNextItem) {
        preparedNext = nil
        commitInstantTransition(selection, target: prepared.target, item: prepared.item, startedBy: "auto", alreadyPlaying: true)
    }

    private func takeoverPreparedNext(_ selection: QueueSnapshot, prepared: PreparedNextItem, startedBy: String) {
        preparedNext = nil
        cancelActiveCrossfade()
        if prepared.queuedInPrimaryGapless, avPlayer.items().contains(where: { $0 === prepared.item }) {
            while avPlayer.currentItem !== prepared.item && avPlayer.currentItem != nil {
                avPlayer.advanceToNextItem()
            }
            avPlayer.volume = userVolume
            commitInstantTransition(selection, target: prepared.target, item: prepared.item, startedBy: startedBy, alreadyPlaying: false)
            if wantsPlayback { startTransport() }
        } else if standbyPlayer.currentItem === prepared.item {
            swapDecksAndObserve()
            commitInstantTransition(selection, target: prepared.target, item: prepared.item, startedBy: startedBy, alreadyPlaying: false)
            if wantsPlayback { startTransport() }
        } else {
            // Fallback to normal path if item detached unexpectedly.
            select(selection, play: true, profile: nil, startedBy: startedBy)
        }
    }

    private func commitInstantTransition(
        _ selection: QueueSnapshot,
        target newTarget: StreamTarget,
        item: AVPlayerItem,
        startedBy: String,
        alreadyPlaying: Bool
    ) {
        resolveGeneration += 1
        loadTask?.cancel()
        loadTask = nil
        clearPrefetch()
        interruptionRetryTask?.cancel()
        interruptionRetryTask = nil
        resumeAfterInterruption = false
        analyzedOutroStart = nil
        analyzedLoudnessGain = nil
        if startedBy != "auto_skip" { consecutiveAutoSkipCount = 0 }

        queue = selection
        let livePos = max(0, item.currentTime().seconds.isFinite ? item.currentTime().seconds : 0)
        position = livePos
        clockAnchorPos = livePos
        clockAnchorDate = Date()
        lastPublishedPastThreeSeconds = livePos > 3.0
        playerDuration = item.duration.seconds.isFinite && item.duration.seconds > 0 ? item.duration.seconds : nil
        target = newTarget
        failure = nil
        isLoading = false
        hasStarted = alreadyPlaying
        startedMS = 0
        onset = alreadyPlaying ? nil : (ContinuousClock.now, livePos)
        lastSeek = nil
        didRetry = false
        didAttemptMediaResetRecovery = false
        profileOverride = nil
        activeItem = item
        handledFailedItemID = nil
        activeAssetURL = (item.asset as? AVURLAsset)?.url
        let hydratedSelection = selection.current.map { hydrated($0) }
        usesPreciseTiming = newTarget.assetOptions(for: hydratedSelection ?? Song(id: "", title: "", artist: "", album: ""))[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool == true

        let nextCoverID = selection.current?.resolvedCoverID
        if nextCoverID != artworkCoverID {
            coverTask?.cancel()
            if let nextCoverID, let cached = cachedCoverSync?(nextCoverID) {
                artwork = cached
                backdropArtwork = cached
                artworkCoverID = nextCoverID
                artworkIsHighRes = CoverCacheBridge.isHighResolution(cached)
                coverTask = Task { [weak self] in
                    let extracted = await Task.detached(priority: .utility) {
                        ArtworkPalette.extract(from: cached)
                    }.value
                    guard !Task.isCancelled, let self, self.artworkCoverID == nextCoverID else { return }
                    self.artworkPalette = extracted
                    self.publishNowPlaying()
                    self.onLiveActivityTick?()
                }
            } else if nextCoverID == nil {
                artwork = nil
                backdropArtwork = nil
                artworkCoverID = nil
                artworkIsHighRes = false
                artworkPalette = .fallback
            } else {
                artwork = nil
                artworkCoverID = nil
                artworkIsHighRes = false
            }
        }

        beginTrackSession(for: selection.current, resumed: false, startedBy: startedBy)
        setPlaybackIntent(true)
        attachItemObservers(to: item)
        applyReplayGainIfNeeded()
        persist()
        if artwork == nil || !artworkIsHighRes { loadArtwork() }
        publishNowPlaying()
        if let song = selection.current {
            onTrackSelected?(song)
            if alreadyPlaying {
                record(.start, startMS: 0)
                let upcoming = Array(queue.songs.dropFirst(queue.index + 1).prefix(2))
                onPlaybackStarted?(song, upcoming)
                onHandoffChanged?()
            }
        }
        checkRadioSupply()
    }

    private func refreshDuration(_ item: AVPlayerItem) {
        let seconds = item.duration.seconds
        guard seconds.isFinite && seconds > 0 else { return }
        let previous = playerDuration
        if previous == nil || abs((previous ?? 0) - seconds) > 0.05 {
            playerDuration = seconds
        }
        if previous == nil || abs((previous ?? 0) - seconds) > 0.5 {
            publishNowPlaying()
        }
    }

    private func heartbeatIfDue() {
        if let sleepUntil, Date() >= sleepUntil {
            self.sleepUntil = nil
            pause()
            return
        }
        guard wantsPlayback, ContinuousClock.now - lastHeartbeat >= .seconds(30) else { return }
        lastHeartbeat = .now
        record(.heartbeat)
        persist()
    }

    private func beginTrackSession(for song: Song?, resumed: Bool, startedBy: String = "user") {
        sessionPlayID = song == nil ? nil : UUID().uuidString.lowercased()
        sessionSong = song
        sessionStartedAt = song == nil ? nil : Date()
        sessionListened = 0
        sessionResumed = resumed
        sessionStartedBy = startedBy
        lastTickAt = nil
    }

    private func emitTrackSession(reason: String) {
        guard !temporaryQueue, let playID = sessionPlayID, let song = sessionSong, let startedAt = sessionStartedAt,
              sessionListened >= 1.5 else { return }
        let dur = duration > 0 ? duration : song.knownDuration
        let threshold: Double = {
            guard dur > 0 else { return 30.0 }
            if dur < 30.0 { return max(5.0, dur / 2.0) }
            return min(dur / 2.0, 240.0)
        }()
        let shouldScrobble = sessionListened >= threshold
        let effectiveSource = song.effectivePlaySource
        let clippedBatch = song.recBatch?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .prefix(64)
        let item = ScrobbleOutboxItem(
            id: playID, song: song, duration: dur, listened: sessionListened,
            position: position, reason: reason, resumed: sessionResumed,
            startedMS: startedAt.timeIntervalSince1970 * 1000.0,
            endedMS: Date().timeIntervalSince1970 * 1000.0,
            shouldScrobbleLibrary: shouldScrobble,
            queuedBy: song.effectiveQueuedBy,
            startedBy: sessionStartedBy,
            playSource: effectiveSource.isEmpty ? nil : String(effectiveSource.prefix(64)),
            recBatch: clippedBatch.flatMap { $0.isEmpty ? nil : String($0) }
        )
        sessionPlayID = nil
        sessionSong = nil
        sessionListened = 0
        onTrackSessionEnded?(item)
    }

    private func isSequentialAlbumContext() -> Bool {
        guard !shuffleEnabled, let cur = current, let aid = cur.albumId, !aid.isEmpty else { return false }
        if let prev = queue.previous, prev.albumId == aid { return true }
        if let next = queue.next, next.albumId == aid { return true }
        return false
    }

    private func resolvedReplayGainLinear(for song: Song? = nil, preferAlbumGain: Bool? = nil) -> Float? {
        guard replayGainEnabled, let rawSong = song ?? current else { return nil }
        let targetSong = hydrated(rawSong)
        let useAlbum = preferAlbumGain ?? isSequentialAlbumContext()
        let fallback = (analyzedLoudnessGain?.songID == targetSong.id) ? analyzedLoudnessGain?.linear : nil
        return LoudnessNormalizer.linearGain(
            song: targetSong,
            preferAlbumGain: useAlbum,
            analyzedFallbackLinear: fallback
        )
    }

    private func applyReplayGainBeforePlay(to item: AVPlayerItem, generation: Int) async {
        guard let clamped = resolvedReplayGainLinear() else {
            item.audioMix = nil
            return
        }
        guard let tracks = try? await item.asset.loadTracks(withMediaType: .audio),
              let track = tracks.first,
              avPlayer.currentItem === item,
              resolveGeneration == generation,
              replayGainEnabled else { return }
        let params = AVMutableAudioMixInputParameters(track: track)
        params.setVolume(clamped, at: .zero)
        let mix = AVMutableAudioMix()
        mix.inputParameters = [params]
        item.audioMix = mix
    }

    private func applyReplayGainIfNeeded() {
        guard let item = avPlayer.currentItem else { return }
        guard resolvedReplayGainLinear() != nil else {
            item.audioMix = nil
            return
        }
        let generation = resolveGeneration
        Task { [weak self, weak item] in
            guard let self, let item else { return }
            await self.applyReplayGainBeforePlay(to: item, generation: generation)
        }
    }

    private func checkRadioSupply() {
        guard let stationID = activeRadioStationID, !temporaryQueue else { return }
        let remaining = max(0, queue.songs.count - 1 - queue.index)
        if remaining <= 3 {
            onNeedRadioMore?(stationID)
        }
    }

    private func updateTransportStatus() {
        isPlaying = wantsPlayback && avPlayer.timeControlStatus == .playing
        clockAnchorPos = position
        clockAnchorDate = Date()
        if isPlaying { endBackgroundTime() }
        updateBuffering(wantsPlayback && !isLoading && avPlayer.timeControlStatus == .waitingToPlayAtSpecifiedRate)
        publishNowPlaying()
        onLiveActivityTick?()
    }

    private func updateBuffering(_ buffering: Bool) {
        guard buffering != isBuffering else { return }
        isBuffering = buffering
        if buffering {
            extendBackgroundTimeIfNeeded()
        }
        record(buffering ? .stallStart : .stallEnd)
    }

    private func prefetchIfNearEnd() {
        guard wantsPlayback, hasStarted, !attemptedPrefetch, !sleepAfterCurrentTrack, repeatMode != .one,
              let curSong = current else { return }
        let upcoming = queue.next ?? (repeatMode == .all && queue.songs.count > 1 ? queue.songs.first : nil)
        guard let rawNext = upcoming else { return }
        let next = hydrated(rawNext)

        let localHit = localResolve?(next, network) ?? fallbackLocalResolve?(next)
        let shouldPrewarmNow: Bool = {
            if localHit != nil { return true } // Local files pre-buffer with zero network cost right after start.
            if duration > 0 && duration - position <= 25 { return true }
            if network.isUnmetered && position >= 6.0 { return true }
            return false
        }()
        guard shouldPrewarmNow else { return }
        guard localHit != nil || (sessionAvailable && network.isOnline) else { return }

        attemptedPrefetch = true
        let generation = prefetchGeneration
        let profile = network.profile
        let start = ContinuousClock.now
        let wantGapless = Self.isSequentialAlbumPair(current: curSong, next: next, shuffleEnabled: shuffleEnabled) || !autoMixEnabled
        let preferAlbumGainForNext = !shuffleEnabled && curSong.albumId != nil && curSong.albumId == next.albumId

        prefetchTask = Task { [weak self] in
            guard let self else { return }
            do {
                let resolvedTarget: StreamTarget
                if let localHit {
                    resolvedTarget = localHit
                } else {
                    resolvedTarget = try await resolve(next, profile)
                    guard prefetchGeneration == generation, !Task.isCancelled else { return }
                    #if DEBUG
                    log.append(makeRecord(.resolve, song: next, target: resolvedTarget, duration: nil, position: 0))
                    #endif
                }
                guard prefetchGeneration == generation, !Task.isCancelled else { return }
                prefetched = (next.id, resolvedTarget, .now)

                let effectiveTarget = streamProxy?(next, resolvedTarget) ?? resolvedTarget
                let options = effectiveTarget.assetOptions(for: next)
                let nextUsesPrecise = options[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool == true
                // Don't insert a raw-FLAC precise-timing item into an active AVQueuePlayer; stage it on standby instead.
                let canInsertGapless = wantGapless && !nextUsesPrecise && !usesPreciseTiming
                    && avPlayer.currentItem != nil && avPlayer.items().count == 1
                let asset = AVURLAsset(url: effectiveTarget.url, options: options)
                let nextItem = AVPlayerItem(asset: asset)
                nextItem.preferredForwardBufferDuration = 12.0

                // Pre-apply ReplayGain to the upcoming item so the very first millisecond matches target loudness.
                if let linear = resolvedReplayGainLinear(for: next, preferAlbumGain: preferAlbumGainForNext),
                   let tracks = try? await asset.loadTracks(withMediaType: .audio),
                   let track = tracks.first {
                    guard prefetchGeneration == generation, !Task.isCancelled else { return }
                    let params = AVMutableAudioMixInputParameters(track: track)
                    params.setVolume(linear, at: .zero)
                    let mix = AVMutableAudioMix()
                    mix.inputParameters = [params]
                    nextItem.audioMix = mix
                }
                guard prefetchGeneration == generation, !Task.isCancelled else { return }

                if canInsertGapless, let curItem = avPlayer.currentItem, avPlayer.items().count == 1 {
                    avPlayer.insert(nextItem, after: curItem)
                    preparedNext = PreparedNextItem(
                        song: next, target: resolvedTarget, item: nextItem,
                        queuedInPrimaryGapless: true, resolvedAt: .now
                    )
                } else {
                    standbyPlayer.pause()
                    standbyPlayer.removeAllItems()
                    standbyPlayer.volume = 0
                    standbyPlayer.insert(nextItem, after: nil)
                    preparedNext = PreparedNextItem(
                        song: next, target: resolvedTarget, item: nextItem,
                        queuedInPrimaryGapless: false, resolvedAt: .now
                    )
                }
            } catch {
                guard prefetchGeneration == generation, !Task.isCancelled else { return }
                #if DEBUG
                log.append(makeRecord(.error, song: next, target: nil, duration: nil, position: 0,
                                      profile: profile, resolveMS: Self.milliseconds(since: start), error: error))
                #endif
            }
        }
    }

    private func clearPrefetch() {
        prefetchGeneration += 1
        prefetchTask?.cancel()
        prefetchTask = nil
        attemptedPrefetch = false
        prefetched = nil
        if let queued = preparedNext {
            preparedNext = nil
            if queued.queuedInPrimaryGapless {
                avPlayer.remove(queued.item)
            } else if activeCrossfade == nil {
                standbyPlayer.pause()
                standbyPlayer.removeAllItems()
                standbyPlayer.volume = userVolume
            }
        }
    }

    private func loadArtwork() {
        guard let id = current?.resolvedCoverID else {
            coverTask?.cancel()
            artwork = nil
            backdropArtwork = nil
            artworkCoverID = nil
            artworkIsHighRes = false
            artworkPalette = .fallback
            return
        }
        if artwork != nil && artworkCoverID == id && artworkIsHighRes { return }
        let upgradingExistingThumbnail = (artwork != nil && artworkCoverID == id && !artworkIsHighRes)
        coverTask?.cancel()
        let task = Task { [weak self] in
            guard let self else { return }
            let image = try? await cover(id)
            guard !Task.isCancelled, self.current?.resolvedCoverID == id else { return }
            if let image {
                artwork = image
                backdropArtwork = image
                artworkCoverID = id
                artworkIsHighRes = true
                let extracted = await Task.detached(priority: .utility) {
                    ArtworkPalette.extract(from: image)
                }.value
                if !Task.isCancelled, self.artworkCoverID == id {
                    artworkPalette = extracted
                }
            } else if !upgradingExistingThumbnail {
                artwork = nil
                backdropArtwork = nil
                artworkCoverID = nil
                artworkIsHighRes = false
                artworkPalette = .fallback
            }
            publishNowPlaying()
            onLiveActivityTick?()
        }
        coverTask = task
    }

    private func observeSystem() {
        #if os(iOS)
        let center = NotificationCenter.default
        systemNotifications = [
            center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.recoverMediaReset() }
            },
            center.addObserver(forName: AVAudioSession.interruptionNotification, object: audio, queue: .main) { [weak self] note in
                let type = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
                let options = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
                Task { @MainActor in self?.interruption(type: type, options: options) }
            },
            center.addObserver(forName: AVAudioSession.routeChangeNotification, object: audio, queue: .main) { [weak self] note in
                let reason = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
                Task { @MainActor in
                    guard let self else { return }
                    self.record(.routeChange)
                    if reason == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue {
                        // Preserve resumeAfterInterruption during active phone/HFP interruptions so playback resumes after hang-up.
                        if self.isInAudioInterruption {
                            self.setPlaybackIntent(false)
                        } else {
                            self.pause()
                        }
                    }
                }
            },
            center.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.setVisibility(.background) }
            },
            center.addObserver(forName: UIApplication.willEnterForegroundNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.setVisibility(.foreground) }
            }
        ]
        #elseif os(macOS)
        let center = NotificationCenter.default
        let wsCenter = NSWorkspace.shared.notificationCenter
        systemNotifications = [
            center.addObserver(forName: NSApplication.didResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.setVisibility(.background) }
            },
            center.addObserver(forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.setVisibility(.foreground) }
            }
        ]
        workspaceNotifications = [
            wsCenter.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in
                    guard let self, self.wantsPlayback else { return }
                    self.pause()
                }
            },
            wsCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.publishNowPlaying() }
            }
        ]
        #endif
    }

    private func setVisibility(_ value: AppVisibility) {
        visibility = value
        if value == .background { extendBackgroundTimeIfNeeded() } else { endBackgroundTime() }
        persist()
        record(value == .background ? .background : .foreground)
    }

    private func extendBackgroundTimeIfNeeded() {
        #if os(iOS)
        guard integrateWithSystem, visibility == .background, wantsPlayback, !isPlaying,
              backgroundTask == .invalid else { return }
        backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "继续播放") { [weak self] in
            MainActor.assumeIsolated { self?.endBackgroundTime() }
        }
        #endif
    }

    private func endBackgroundTime() {
        #if os(iOS)
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
        #endif
    }

    #if os(iOS)
    private func interruption(type: UInt?, options: UInt) {
        if type == AVAudioSession.InterruptionType.began.rawValue {
            isInAudioInterruption = true
            interruptionRetryTask?.cancel()
            interruptionRetryTask = nil
            resumeAfterInterruption = resumeAfterInterruption || wantsPlayback
            setPlaybackIntent(false)
            persist()
            record(.interruptionStart)
        } else if type == AVAudioSession.InterruptionType.ended.rawValue {
            isInAudioInterruption = false
            let resume = resumeAfterInterruption && AVAudioSession.InterruptionOptions(rawValue: options).contains(.shouldResume)
            resumeAfterInterruption = false
            record(.interruptionEnd)
            if resume {
                resumeAfterAudioInterruption()
            }
        }
    }

    private func resumeAfterAudioInterruption() {
        interruptionRetryTask?.cancel()
        interruptionRetryTask = Task { [weak self] in
            guard let self else { return }
            let delaysMS: [UInt64] = [0, 250, 600, 1200, 2000]
            for delay in delaysMS {
                if delay > 0 {
                    try? await Task.sleep(for: .milliseconds(delay))
                }
                guard !Task.isCancelled, !self.isInAudioInterruption else { return }
                do {
                    if self.integrateWithSystem {
                        try self.configureAudioSession()
                        try self.audio.setActive(true)
                    }
                    self.play()
                    return
                } catch {
                    continue
                }
            }
        }
    }
    #endif

    private func installRemoteCommands() {
        let center = MPRemoteCommandCenter.shared()
        addCommand(center.playCommand) { player, _ in player.play() }
        addCommand(center.pauseCommand) { player, _ in player.pause() }
        addCommand(center.togglePlayPauseCommand) { player, _ in player.toggle() }
        addCommand(center.nextTrackCommand) { player, _ in player.next() }
        addCommand(center.previousTrackCommand) { player, _ in player.previous() }
        addCommand(center.likeCommand) { player, _ in player.onToggleFavoriteCommand?() }
        addCommand(center.changePlaybackPositionCommand) { player, event in
            if let event = event as? MPChangePlaybackPositionCommandEvent { player.seek(to: event.positionTime) }
        }
        publishNowPlaying()
    }

    private func addCommand(_ command: MPRemoteCommand, action: @escaping @MainActor (MusicPlayer, MPRemoteCommandEvent) -> Void) {
        let token = command.addTarget { [weak self] event in
            Task { @MainActor in if let self { action(self, event) } }
            return .success
        }
        remoteTargets.append((command, token))
    }

    func refreshNowPlayingMetadata() {
        publishNowPlaying()
    }

    private func publishNowPlaying() {
        guard integrateWithSystem else { return }
        let center = MPRemoteCommandCenter.shared()
        let available: Bool = {
            if sessionAvailable || target?.source == .local { return true }
            guard let current else { return false }
            return hasLocalTarget?(current, network) == true || fallbackLocalResolve?(current) != nil
        }()
        let hasNext = queue.next != nil || (repeatMode == .all && queue.songs.count > 1)
        let hasPrev = queue.previous != nil || position > 0.5 || (repeatMode == .all && queue.songs.count > 1)
        center.playCommand.isEnabled = available && current != nil && !wantsPlayback
        center.pauseCommand.isEnabled = available && current != nil && wantsPlayback
        center.togglePlayPauseCommand.isEnabled = available && current != nil
        center.nextTrackCommand.isEnabled = available && hasNext
        center.previousTrackCommand.isEnabled = available && hasPrev
        center.changePlaybackPositionCommand.isEnabled = available && duration > 0
        center.likeCommand.isEnabled = current != nil && onToggleFavoriteCommand != nil
        center.likeCommand.isActive = isCurrentFavorite?() ?? false
        guard available, let current else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            MPNowPlayingInfoCenter.default().playbackState = .stopped
            return
        }
        let activelyAdvancing = isPlaying && !isSeeking && !isBuffering && !isLoading
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: current.title,
            MPMediaItemPropertyArtist: current.artist,
            MPMediaItemPropertyAlbumTitle: current.album,
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: activelyAdvancing ? avPlayer.rate : 0,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue
        ]
        if let artwork {
            let objID = ObjectIdentifier(artwork)
            if let cached = cachedNowPlayingArtwork, cached.objectID == objID {
                info[MPMediaItemPropertyArtwork] = cached.artwork
            } else {
                let mpArtwork = MPMediaItemArtwork(boundsSize: artwork.size) { _ in artwork }
                cachedNowPlayingArtwork = (objID, mpArtwork)
                info[MPMediaItemPropertyArtwork] = mpArtwork
            }
        } else {
            cachedNowPlayingArtwork = nil
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
        MPNowPlayingInfoCenter.default().playbackState = wantsPlayback ? .playing : .paused
    }

    private func deactivateAudio() {
        #if os(iOS)
        if integrateWithSystem { try? audio.setActive(false, options: .notifyOthersOnDeactivation) }
        #endif
    }

    private func persist() {
        lastSave = .now
        if !temporaryQueue { storage.save(snapshot) }
    }

    private func persistPositionOnly() {
        lastSave = .now
        if !temporaryQueue { storage.savePosition(position, songID: current?.id) }
    }

    private static func milliseconds(since start: ContinuousClock.Instant) -> Int {
        let elapsed = start.duration(to: .now).components
        return Int(elapsed.seconds * 1_000 + elapsed.attoseconds / 1_000_000_000_000_000)
    }

    private func record(_ event: ProbeEvent, profile: StreamProfile? = nil,
                        resolveMS: Int? = nil, startMS: Int? = nil, seekMS: Int? = nil, error: Error? = nil) {
        #if DEBUG
        log.append(makeRecord(event, song: current, target: target, duration: playerDuration, position: position,
                              profile: profile, resolveMS: resolveMS, startMS: startMS, seekMS: seekMS, error: error))
        #endif
    }

    private func makeRecord(_ event: ProbeEvent, song: Song?, target: StreamTarget?, duration: Double?, position: Double,
                            profile: StreamProfile? = nil, resolveMS: Int? = nil, startMS: Int? = nil,
                            seekMS: Int? = nil, error: Error? = nil) -> ProbeRecord {
        #if os(iOS)
        let sampleRate = audio.sampleRate
        let outputPorts = audio.currentRoute.outputs.map { $0.portType.rawValue }
        #else
        let metrics = Self.macCurrentAudioOutputMetrics(preferredUID: preferredAudioOutputDeviceUID)
        let sampleRate = metrics.sampleRate
        let outputPorts = metrics.outputPorts
        #endif
        return ProbeRecord(event: event, song: song, target: target, duration: duration, position: position,
                           sampleRate: sampleRate, outputPorts: outputPorts,
                           network: network, visibility: visibility, profile: profile, resolveMS: resolveMS,
                           startMS: startMS, seekMS: seekMS, error: error)
    }

    #if os(macOS)
    internal nonisolated static func macCurrentAudioOutputMetrics(preferredUID: String?) -> (sampleRate: Double, outputPorts: [String]) {
        let sysObj = AudioObjectID(kAudioObjectSystemObject)
        var deviceID: AudioDeviceID = 0

        if let uid = preferredUID, !uid.isEmpty {
            var cfUID: CFString = uid as CFString
            withUnsafeMutablePointer(to: &cfUID) { uidPtr in
                withUnsafeMutablePointer(to: &deviceID) { idPtr in
                    var translation = AudioValueTranslation(
                        mInputData: UnsafeMutableRawPointer(uidPtr),
                        mInputDataSize: UInt32(MemoryLayout<CFString>.size),
                        mOutputData: UnsafeMutableRawPointer(idPtr),
                        mOutputDataSize: UInt32(MemoryLayout<AudioDeviceID>.size)
                    )
                    var translateAddr = AudioObjectPropertyAddress(
                        mSelector: kAudioHardwarePropertyDeviceForUID,
                        mScope: kAudioObjectPropertyScopeGlobal,
                        mElement: kAudioObjectPropertyElementMain
                    )
                    var size = UInt32(MemoryLayout<AudioValueTranslation>.size)
                    _ = AudioObjectGetPropertyData(sysObj, &translateAddr, 0, nil, &size, &translation)
                }
            }
        }

        if deviceID == 0 {
            var defaultAddr = AudioObjectPropertyAddress(
                mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            var size = UInt32(MemoryLayout<AudioDeviceID>.size)
            _ = AudioObjectGetPropertyData(sysObj, &defaultAddr, 0, nil, &size, &deviceID)
        }

        guard deviceID != 0 else {
            return (48_000, ["macOS"])
        }

        var nominalRate: Float64 = 0
        var rateSize = UInt32(MemoryLayout<Float64>.size)
        var rateAddr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyNominalSampleRate,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let rateStatus = AudioObjectGetPropertyData(deviceID, &rateAddr, 0, nil, &rateSize, &nominalRate)
        let resolvedRate = (rateStatus == noErr && nominalRate.isFinite && nominalRate > 0) ? nominalRate : 48_000

        var nameRef: Unmanaged<CFString>?
        var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        var nameAddr = AudioObjectPropertyAddress(
            mSelector: kAudioObjectPropertyName,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let nameStatus = AudioObjectGetPropertyData(deviceID, &nameAddr, 0, nil, &nameSize, &nameRef)
        let deviceName = (nameStatus == noErr ? (nameRef?.takeRetainedValue() as String?) : nil)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let ports = (deviceName?.isEmpty == false) ? [deviceName!] : ["macOS"]
        return (resolvedRate, ports)
    }
    #endif
}

import Foundation
import Network
import Observation
import SwiftUI

struct UndoToast: Identifiable, Equatable {
    let id = UUID()
    let message: String
    let undoTitle: String?
    let undoAction: (() -> Void)?

    static func == (lhs: UndoToast, rhs: UndoToast) -> Bool { lhs.id == rhs.id }
}

/// Apple Music iOS 26 Library Pin (up to 6 pinned albums, playlists, or artists).
struct PinnedItem: Codable, Identifiable, Hashable {
    enum Kind: String, Codable, Hashable {
        case album
        case playlist
        case artist
    }

    let kind: Kind
    let itemID: String
    let title: String
    let subtitle: String
    let coverID: String?

    var id: String { "\(kind.rawValue):\(itemID)" }
}

struct PendingSongArtDraw: Equatable, Sendable {
    let isPortrait: Bool
    let baselineImageIDs: Set<Int>
}

struct CachedSongArtEntry: Codable, Equatable, Sendable {
    let songID: String
    let images: [SongArtImage]
    let coverImageId: Int?
    let landscapeCoverImageId: Int?
    let portraitCoverImageId: Int?
    let updatedAt: TimeInterval
}

@MainActor
@Observable
final class YinqiStore {
    static let liveShared = YinqiStore()
    static weak var shared: YinqiStore?

    let library: MusicLibrary
    let database: LibraryDatabase
    let cache: AudioCacheManager
    let player: MusicPlayer
    #if DEBUG
    let probe: PlaybackProbe
    #endif
    let router: AppRouter

    private(set) var isSyncingCatalog = false
    @ObservationIgnored private var needsAnotherCatalogSync = false
    @ObservationIgnored private var catalogSyncWaiters: [CheckedContinuation<Bool, Never>] = []
    private(set) var catalogCount = 0
    private(set) var catalogRevision = 0
    private(set) var favorites: [Song] = []
    private(set) var starredSongIDs: Set<String> = []
    private(set) var onlineStarOverrides: [String: Bool] = [:]
    var activeMoments: [String: MusicMoment] = [:]
    var avoidSongs: [AvoidSongItem] = []
    var isLoadingAvoidSongs = false
    @ObservationIgnored var momentOpSeq: [String: Int] = [:]
    @ObservationIgnored var autoContinueOpSeq: Int = 0
    @ObservationIgnored var activeRadioPromptSpecJSON: Data? {
        didSet {
            if let data = activeRadioPromptSpecJSON, let str = String(data: data, encoding: .utf8) {
                database.setMeta("active_radio_prompt_spec_v1", value: str)
            } else {
                database.setMeta("active_radio_prompt_spec_v1", value: "")
            }
        }
    }
    private(set) var recentSongs: [Song] = []
    private(set) var recentAlbums: [Album] = []
    private(set) var newestAlbums: [Album] = []
    private(set) var allAlbums: [Album] = []
    private(set) var allArtists: [Artist] = []
    private(set) var allPlaylists: [Playlist] = []
    private(set) var playlistCovers: [String: String] = [:]
    @ObservationIgnored private var starMutationClock: UInt64 = 0
    @ObservationIgnored private var recentLocalStarCommits: [String: (starred: Bool, clock: UInt64)] = [:]
    @ObservationIgnored private var starSyncTasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var starPendingTarget: [String: (song: Song, starred: Bool, baselineLocal: Bool, baselineOnline: Bool?)] = [:]
    var pinnedItems: [PinnedItem] = []
    var homeModules: [HomeModulePref] = HomeModuleKind.defaultPrefs
    var radarRequest = UUID()
    var onlineHomeFailed = false
    var onlineHome: OnlineHomeResponse?
    var historyEntries: [HistoryEntry] = []
    var tasteProfile: MusicTasteResponse?
    var autoContinueEnabled: Bool = false
    var autoMixEnabled: Bool = true {
        didSet {
            database.setMeta("automix_enabled", value: autoMixEnabled ? "1" : "0")
            player.autoMixEnabled = autoMixEnabled
        }
    }
    var isTuningRadio = false
    var isLoadingOnlineHome = false
    var isRefreshingFresh = false
    var isRefreshingDaily = false
    var isLoadingYTMHome = false
    var isRefreshingLiveHome = false
    var isRefreshingNeteaseFM = false
    var isLoadingSongArtGallery = false
    var isDrawingSongArt = false
    var freshDiscoverSongs: [Song] = []
    var broughtResponse: BroughtResponse?
    var ytmHome: OnlinePageBucket?
    var neteaseFMSongs: [Song] = []
    var liveHomeExcludedHeadIDs: Set<String> = []
    var audioSimilarSeedTitle: String?
    var audioSimilarSongs: [Song] = []
    var songArtSettings: SongArtSettingsResponse?
    var songArtTasteDNA: SongArtTasteDNA?
    var songArtTasteDNARatedCount: Int = 0
    var songArtVisualPresets: SongArtVisualPresetsResponse?
    var songArtGallery: [SongArtGalleryItem] = []
    @ObservationIgnored var galleryRequestSeq: Int = 0
    @ObservationIgnored var songArtSettingsSeq: Int = 0
    @ObservationIgnored var lastSongArtPrefsForegroundRefreshAt: Date? = nil
    var currentSongArtActiveJobs: Int = 0
    var currentSongArtRecentError: String?
    var songArtRecentErrorBySong: [String: String] = [:]
    var songArtQueueBySong: [String: [SongArtQueueItem]] = [:]
    var optimisticQueueItemsBySong: [String: [SongArtQueueItem]] = [:]
    @ObservationIgnored var pendingUserSongArtDraws: [String: PendingSongArtDraw] = [:]
    @ObservationIgnored var songArtLoadedForSongID: String?
    var currentMV: SongMVVideo?
    var currentAudioIntel: AudioTrackIntelligence?
    var addToPlaylistSong: Song?
    var saveQueueAsPlaylistRequested = false
    @ObservationIgnored var autoContinueTask: Task<Void, Never>?
    @ObservationIgnored var audioIntelTask: Task<Void, Never>?
    @ObservationIgnored var mvTask: Task<Void, Never>?
    @ObservationIgnored var songArtPollTask: Task<Void, Never>?
    @ObservationIgnored var songArtPollSongID: String?
    private(set) var radioStations: [RadioStation] = []
    private(set) var radioStyles: [RadioStyleOption] = [
        RadioStyleOption(id: "familiar", label: "熟悉", hint: nil),
        RadioStyleOption(id: "balanced", label: "平衡", hint: nil),
        RadioStyleOption(id: "explore", label: "探索", hint: nil)
    ]
    var selectedRadioStyle: String = "balanced"
    var dailyPick: DailyPick?
    private(set) var remoteHandoff: HandoffPayload?
    private(set) var isLoadingRadio = false
    private(set) var recentSearches: [String] = []

    // Lyrics state (scoped to current song ID to guarantee rapid-skip never cross-contaminates)
    private(set) var currentLyricsSongID: String?
    private(set) var currentLyrics: LyricsDocument?
    private(set) var currentLyricItems: [LyricDisplayItem] = []
    private(set) var isLoadingLyrics = false
    var lyricOffsetSeconds: Double = 0
    var showLyricTranslation: Bool = true {
        didSet {
            database.setMeta("show_lyric_translation", value: showLyricTranslation ? "1" : "0")
            syncLiveActivity(allowStartWhenPaused: isDemoMode)
        }
    }
    var liveActivityEnabled: Bool = false {
        didSet {
            database.setMeta("live_activity_opt_in", value: liveActivityEnabled ? "1" : "0")
            if liveActivityEnabled {
                syncLiveActivity(allowStartWhenPaused: isDemoMode || player.current != nil)
            } else {
                liveActivity.endImmediately()
            }
        }
    }

    // Song art (曲绘) & appearance & online ingest state — strictly isolated between portrait & landscape
    var currentSongArtSongID: String?
    var isLoadingSongArt = false
    var currentSongArtImages: [SongArtImage] = []
    var currentPortraitSongArtImages: [SongArtImage] = []
    var currentLandscapeSongArtImages: [SongArtImage] = []
    var currentSongArtCoverID: Int?
    var currentPortraitSongArtCoverID: Int?
    var currentLandscapeSongArtCoverID: Int?
    var currentAlbumAmbientPortrait: SongArtImage?
    var currentAlbumAmbientLandscape: SongArtImage?
    private(set) var songMemoriesByID: [String: SongMemoryResponse] = [:]
    var currentPortraitStories: [SongArtStory] = []
    var currentLandscapeStories: [SongArtStory] = []
    var activeStoryIDBySong: [String: Int] = [:]
    var currentSongArtQueue: [SongArtQueueItem] = []
    var currentSongArtArchivedCount: Int = 0
    var songArtLineups: [SongArtLineup] = []
    var currentSongArtDeck: SongArtDeckResponse?
    var isLoadingSongArtDeck = false
    var galleryLoadFailed = false
    var songArtGalleryTotal: Int = 0
    var songArtGalleryNextOffset: Int?
    var songArtGalleryFacets: SongArtGalleryFacets?
    var isLoadingMoreGallery = false
    var isSubmittingSongArtStory = false
    var albumArtPrefsCache: [String: SongArtAlbumPrefs] = [:]
    var artCropTransforms: [Int: ArtCropTransform] = [:]
    var ingestedSongIDs: Set<String> = []
    var ingestJobs: [IngestJob] = []
    var ingestJobsAvailable = true
    var ingestJobsInFlight = false
    var playlistSongWritesInFlight: Set<String> = []
    var appearance: YinqiAppearance = .system {
        didSet { database.setMeta("appearance_v2", value: appearance.rawValue) }
    }

    // UI transient overlays
    var preferredPlayerMode: PlayerDisplayMode = .cover {
        didSet { database.setMeta("player_display_mode", value: preferredPlayerMode.rawValue) }
    }
    var preferredArtLyricStyle: ArtLyricStyle = .caption {
        didSet { database.setMeta("art_lyric_style_v3", value: preferredArtLyricStyle.rawValue) }
    }
    var preferredArtPresentationLayout: SongArtPresentationLayout = .cinema {
        didSet { database.setMeta("art_presentation_layout_v1", value: preferredArtPresentationLayout.rawValue) }
    }
    #if DEBUG
    var showsProbe = false
    #endif
    var isPlayerPopupOpen = false
    var openPlayerInLyricsMode = false
    var openPlayerInArtMode = false
    var pendingArtLyricSeed: String?
    var infoSong: Song?
    var toast: UndoToast?
    var hasEverSignedIn: Bool = false

    @ObservationIgnored var dismissedStorySongIDs: Set<String> = []
    @ObservationIgnored var prewarmedOnlineAt: [String: Date] = [:]
    @ObservationIgnored var lastForegroundHandoffCheckAt: Date = .distantPast
    @ObservationIgnored var lastOnlineHomeFetchedAt: Date = .distantPast
    @ObservationIgnored var lastYTMHomeFetchedAt: Date = .distantPast
    @ObservationIgnored var lastHomeFeedFetchedAt: Date = .distantPast
    @ObservationIgnored var lastForegroundActivationAt: Date = .distantPast
    @ObservationIgnored var lastLocalPlaybackMutationAt: Date = .distantPast
    @ObservationIgnored var similarSeedCursor: Int = 0
    @ObservationIgnored var sayAboutCacheBySongID: [String: String] = [:]
    @ObservationIgnored private var songArtOfflineCache: [String: CachedSongArtEntry] = [:]
    @ObservationIgnored private var didLoadSongArtOfflineCache = false

    @ObservationIgnored let liveActivity = LiveActivityController()

    var canEnterApp: Bool {
        library.signedIn || hasEverSignedIn || catalogCount > 0 || !cache.cachedSongIDs.isEmpty
    }

    @ObservationIgnored private let monitor = NWPathMonitor()
    @ObservationIgnored private var didAutoProbe = false
    @ObservationIgnored private var delayedCacheTask: Task<Void, Never>?
    @ObservationIgnored private var lyricsTask: Task<Void, Never>?
    @ObservationIgnored private var lyricsRecheckTask: Task<Void, Never>?
    @ObservationIgnored private var songArtTask: Task<Void, Never>?
    @ObservationIgnored var songArtStoryTask: Task<Void, Never>?
    @ObservationIgnored var songArtStoryPollTask: Task<Void, Never>?
    @ObservationIgnored var songArtStoryPollTuple: SongArtIsolationTuple?
    @ObservationIgnored var lastGalleryQuery = SongArtGalleryQuery()
    @ObservationIgnored var demoStoriesBySong: [String: [SongArtStory]] = [:]
    @ObservationIgnored var demoAllGalleryItems: [SongArtGalleryItem] = []
    @ObservationIgnored var demoAlbumAmbientBySong: [String: (portrait: SongArtImage?, landscape: SongArtImage?)] = [:]
    @ObservationIgnored private var songMemoryOrder: [String] = []
    @ObservationIgnored private var songMemoryInFlight: Set<String> = []
    @ObservationIgnored private var prefetchedSongArtAt: [String: Date] = [:]
    @ObservationIgnored private var sessionHeartbeatTask: Task<Void, Never>?
    @ObservationIgnored private var sessionRevisionCounter: Int = 0
    @ObservationIgnored var isAppForegroundActive: Bool = true
    @ObservationIgnored private var radioLockTask: Task<Void, Never>?
    @ObservationIgnored private var radioBackoffUntil: Date = .distantPast
    @ObservationIgnored private var handoffTask: Task<Void, Never>?
    @ObservationIgnored private var dismissedHandoffKey: String?
    @ObservationIgnored private var artistLookupTask: Task<Void, Never>?
    @ObservationIgnored private var toastTask: Task<Void, Never>?
    @ObservationIgnored private var scrobbleFlushTask: Task<Void, Never>?
    @ObservationIgnored private var lyricOffsetSyncTask: Task<Void, Never>?
    @ObservationIgnored var reportedPresentedRecKeys: Set<String> = []
    @ObservationIgnored private var wasNetworkOnline = false
    @ObservationIgnored private var failedLocalCacheSongIDs: Set<String> = []
    @ObservationIgnored var isDemoMode = false
    /// True while a finger is scrolling the lyrics, so the player's pull-down-to-close stays out of the way.
    @ObservationIgnored var isLyricGestureActive = false

    init(database: LibraryDatabase? = nil, enableNetworkMonitor: Bool = true) {
        let log = ProbeLog()
        let library = MusicLibrary(log: log)
        let db = database ?? (try? LibraryDatabase(path: LibraryDatabase.defaultPath())) ?? (try! LibraryDatabase())
        self.library = library
        self.database = db
        self.router = AppRouter()
        self.cache = AudioCacheManager(
            db: db,
            resolveTarget: { song, profile in try await library.resolve(song, profile: profile) },
            fetchFile: { target in try await library.downloadAudio(target) }
        )
        self.player = MusicPlayer(
            log: log,
            initialSignedIn: library.signedIn,
            resolve: library.resolve,
            cover: library.cover,
            onUnauthorized: library.expire
        )
        #if DEBUG
        self.probe = PlaybackProbe(library: library, player: player)
        #endif

        self.showLyricTranslation = (db.meta("show_lyric_translation") ?? "1") != "0"
        self.liveActivityEnabled = db.meta("live_activity_opt_in") == "1"
        if !self.liveActivityEnabled {
            self.liveActivity.endImmediately()
        }
        self._appearance = db.meta("appearance_v2").flatMap(YinqiAppearance.init(rawValue:))
            ?? (db.meta("appearance") == YinqiAppearance.dark.rawValue ? .dark : .system)
        self._preferredPlayerMode = db.meta("player_display_mode").flatMap(PlayerDisplayMode.init(rawValue:)) ?? .cover
        self._preferredArtLyricStyle = db.meta("art_lyric_style_v3").flatMap(ArtLyricStyle.init(rawValue:)) ?? .caption
        self._preferredArtPresentationLayout = db.meta("art_presentation_layout_v1").flatMap(SongArtPresentationLayout.init(rawValue:)) ?? .cinema
        if let rawCrops = db.meta("art_crop_transforms")?.data(using: .utf8),
           let decoded = try? JSONDecoder().decode([String: ArtCropTransform].self, from: rawCrops) {
            var map: [Int: ArtCropTransform] = [:]
            for (k, v) in decoded where !v.isIdentity {
                if let id = Int(k) { map[id] = v }
            }
            self.artCropTransforms = map
        }
        if let rawOverrides = db.meta("online_star_overrides")?.data(using: .utf8),
           let decodedOverrides = try? JSONDecoder().decode([String: Bool].self, from: rawOverrides) {
            self.onlineStarOverrides = decodedOverrides
        } else if let rawOnlineStars = db.meta("online_starred_ids")?.data(using: .utf8),
                  let decodedStars = try? JSONDecoder().decode([String].self, from: rawOnlineStars),
                  !decodedStars.isEmpty {
            var migrated: [String: Bool] = [:]
            for sid in decodedStars { migrated[sid] = true }
            self.onlineStarOverrides = migrated
            if let data = try? JSONEncoder().encode(migrated),
               let json = String(data: data, encoding: .utf8) {
                db.setMeta("online_star_overrides", value: json)
            }
            db.setMeta("online_starred_ids", value: "")
        }
        self.hasEverSignedIn = library.signedIn || db.meta("has_signed_in") == "1"
        if let rawSearches = db.meta("recent_searches") {
            self.recentSearches = rawSearches.split(separator: "\n").map(String.init)
        }
        if let rawPins = db.meta("pinned_items")?.data(using: .utf8),
           let decodedPins = try? JSONDecoder().decode([PinnedItem].self, from: rawPins) {
            self.pinnedItems = Array(decodedPins.prefix(6))
        }
        if let rawDismissed = db.meta("dismissed_story_song_ids_v1")?.data(using: .utf8),
           let decodedDismissed = try? JSONDecoder().decode([String].self, from: rawDismissed) {
            self.dismissedStorySongIDs = Set(decodedDismissed)
        }
        self.player.replayGainEnabled = (db.meta("replay_gain") ?? "1") != "0"
        self.autoMixEnabled = (db.meta("automix_enabled") ?? "1") != "0"
        self.player.autoMixEnabled = self.autoMixEnabled
        if let rawSpec = db.meta("active_radio_prompt_spec_v1"), !rawSpec.isEmpty,
           self.player.activeRadioStationID != nil {
            self.activeRadioPromptSpecJSON = rawSpec.data(using: .utf8)
        }
        loadSavedHomeModules()
        Self.shared = self

        wireCallbacks(enableStreamProxy: enableNetworkMonitor)
        reloadFromDatabase()

        if enableNetworkMonitor {
            monitor.pathUpdateHandler = { [weak self] path in
                let kind = NetworkKind.classify(
                    connected: path.status == .satisfied,
                    cellular: path.usesInterfaceType(.cellular),
                    wifi: path.usesInterfaceType(.wifi),
                    expensive: path.isExpensive,
                    wired: path.usesInterfaceType(.wiredEthernet)
                )
                Task { @MainActor in self?.handleNetworkChange(kind) }
            }
            monitor.start(queue: DispatchQueue(label: "org.hakoniwa.yinqi.network"))
        }

        #if DEBUG
        let launchArgs = ProcessInfo.processInfo.arguments
        let envDemoDir = ProcessInfo.processInfo.environment["YINQI_DEMO_ART_DIR"] ?? ""
        if launchArgs.contains("-demo") || launchArgs.contains("-demo-song-art") || !envDemoDir.isEmpty {
            activateDemoData()
        }
        #endif
    }

    deinit { monitor.cancel() }

    private func wireCallbacks(enableStreamProxy: Bool) {
        library.onExpired = { [weak self] in
            guard let self else { return }
            #if DEBUG
            self.probe.cancel()
            #endif
            self.player.suspendForLogin()
            self.showToast("登录已失效，本地已存歌曲仍可离线听")
        }
        library.onSignedOut = { [weak self] in
            guard let self else { return }
            #if DEBUG
            self.probe.cancel()
            #endif
            self.delayedCacheTask?.cancel()
            self.lyricsTask?.cancel()
            self.lyricsRecheckTask?.cancel()
            self.songArtTask?.cancel()
            self.songArtStoryTask?.cancel()
            self.songArtStoryPollTask?.cancel()
            self.songArtPollTask?.cancel()
            self.autoContinueTask?.cancel()
            self.audioIntelTask?.cancel()
            self.mvTask?.cancel()
            self.stopMusicSessionHeartbeat()
            self.player.stopAndResetForSignOut()
            self.cache.clearAllCachedAudio()
            self.database.clearAllUserData()
            self.hasEverSignedIn = false
            self.isDemoMode = false
            self.catalogCount = 0
            self.catalogRevision &+= 1
            self.favorites = []
            self.starredSongIDs.removeAll()
            self.onlineStarOverrides.removeAll()
            self.activeMoments.removeAll()
            self.avoidSongs = []
            self.recentSongs = []
            self.recentAlbums = []
            self.newestAlbums = []
            self.allAlbums = []
            self.allArtists = []
            self.allPlaylists = []
            self.playlistCovers.removeAll()
            self.pinnedItems = []
            self.historyEntries = []
            self.tasteProfile = nil
            self.freshDiscoverSongs = []
            self.broughtResponse = nil
            self.onlineHome = nil
            self.ytmHome = nil
            self.neteaseFMSongs = []
            self.songArtGallery = []
            self.songArtSettings = nil
            self.songArtTasteDNA = nil
            self.songArtVisualPresets = nil
            self.radioStations = []
            self.dailyPick = nil
            self.remoteHandoff = nil
            self.recentSearches = []
            self.currentLyricsSongID = nil
            self.currentLyrics = nil
            self.currentLyricItems = []
            self.ingestJobs = []
            self.ingestedSongIDs.removeAll()
            self.isPlayerPopupOpen = false
        }

        router.onReturnToPlayer = { [weak self] in
            self?.isPlayerPopupOpen = true
        }

        player.hydrateSong = { [weak self] song in
            guard !song.isOnline else { return song }
            let needsHydration = (song.suffix?.isEmpty ?? true)
                || song.size == nil
                || song.bitRate == nil
            guard needsHydration, let libSong = self?.database.song(id: song.id) else {
                return song
            }
            return song.hydrated(with: libSong)
        }
        player.hasLocalTarget = { [weak self] song, network in
            self?.cache.hasLocalTarget(for: song, network: network) ?? false
        }
        player.cachedCoverSync = { [weak library] id in
            library?.cachedCoverSync(id)
        }
        player.localResolve = { [weak self] song, network in
            self?.cache.localTarget(for: song, network: network)
        }
        player.fallbackLocalResolve = { [weak self] song in
            self?.cache.fallbackLocalTarget(for: song)
        }
        if enableStreamProxy {
            LocalAudioCacheProxy.shared.startIfNeeded()
            player.needsProxyRebind = { url in
                LocalAudioCacheProxy.shared.needsRebind(url: url)
            }
            player.prepareProxyBeforeResume = {
                _ = await LocalAudioCacheProxy.shared.ensureStarted(timeoutSeconds: 1.5)
            }
            player.streamProxy = { [weak self] song, upstream in
                let effectiveSong: Song = {
                    guard !song.isOnline, (song.suffix?.isEmpty ?? true) || song.size == nil,
                          let libSong = self?.database.song(id: song.id) else {
                        return song
                    }
                    return song.hydrated(with: libSong)
                }()
                return LocalAudioCacheProxy.shared.proxyTarget(for: effectiveSong, upstream: upstream) { partURL, committedSong, variant, mime in
                    if committedSong.isOnline {
                        try? FileManager.default.removeItem(at: partURL)
                        return
                    }
                    Task { @MainActor [weak self] in
                        guard let self else {
                            try? FileManager.default.removeItem(at: partURL)
                            return
                        }
                        try? self.cache.commitDownloadedFile(
                            from: partURL,
                            song: committedSong,
                            variant: variant,
                            tier: .auto,
                            mimeType: mime
                        )
                    }
                }
            }
        }
        player.onLocalCacheFailed = { [weak self] song in
            self?.failedLocalCacheSongIDs.insert(song.id)
            self?.cache.removeDownload(songID: song.id)
        }

        player.onTrackSelected = { [weak self] song in
            guard let self else { return }
            self.ensureLyricsLoaded(for: song)
            self.ensureSongArtLoaded(for: song)
            self.ensureSongMemoryLoaded(for: song)
            self.ensureMVLoaded(for: song)
            self.analyzeCurrentTrackAudioIntelligence(for: song)
            self.triggerSessionHeartbeatNowIfActive()
            if self.player.wantsPlayback, song.recBatch != nil {
                self.reportRecPresented([song])
            }
        }
        player.onQueueReplaced = { [weak self] in
            self?.autoContinueTask?.cancel()
            self?.autoContinueTask = nil
        }

        player.onProtectedSongsChanged = { [weak self] ids in
            self?.cache.protectedSongIDs = ids
        }
        player.onPlaybackStarted = { [weak self] song, upcoming in
            guard let self else { return }
            var protected = self.player.protectedSongIDs
            protected.insert(song.id)
            if let next = upcoming.first { protected.insert(next.id) }
            self.cache.protectedSongIDs = protected
            self.recordLocalRecentPlay(song)
            self.ensureLyricsLoaded(for: song)
            self.ensureSongArtLoaded(for: song)
            self.ensureSongMemoryLoaded(for: song)
            self.analyzeCurrentTrackAudioIntelligence(for: song)
            self.triggerSessionHeartbeatNowIfActive()
            if song.recBatch != nil {
                self.reportRecPresented([song])
            }
            self.supplyAutoContinueIfNeeded()
            self.prewarmUpcomingOnlineTracks(upcoming)
            for nextSong in upcoming.prefix(2) {
                self.prefetchSongArtIfNeeded(for: nextSong)
            }
            self.delayedCacheTask?.cancel()
            self.delayedCacheTask = Task { [weak self] in
                try? await Task.sleep(for: .milliseconds(1500))
                guard !Task.isCancelled, let self, self.player.current?.id == song.id else { return }
                let net = self.player.network
                if !song.isOnline
                    && !self.failedLocalCacheSongIDs.contains(song.id)
                    && !LocalAudioCacheProxy.shared.isStreamingThroughProxy(songID: song.id) {
                    self.cache.scheduleAutoCache(for: song, network: net)
                }
                self.cache.prefetchUpcoming(
                    upcoming.filter { !$0.isOnline && !self.failedLocalCacheSongIDs.contains($0.id) },
                    network: net
                )
                for nextSong in upcoming {
                    self.prefetchLyricsIfMissing(for: nextSong)
                }
            }
        }

        player.onTrackSessionEnded = { [weak self] item in
            guard let self else { return }
            self.database.enqueueScrobble(item)
            self.flushScrobbleOutbox()
        }

        player.onNeedRadioMore = { [weak self] stationID in
            self?.supplyMoreRadio(stationID: stationID)
        }

        player.onHandoffChanged = { [weak self] in
            guard let self else { return }
            self.lastLocalPlaybackMutationAt = Date()
            if self.player.wantsPlayback {
                self.remoteHandoff = nil
            }
            self.scheduleHandoffReport()
            self.triggerSessionHeartbeatNowIfActive()
            self.syncLiveActivity(allowStartWhenPaused: self.isDemoMode)
        }

        player.onLiveActivityTick = { [weak self] in
            guard let self, self.liveActivityEnabled else { return }
            self.liveActivity.updateArtworkIfNeeded(
                self.player.artwork,
                forSongID: self.player.current?.id
            ) { [weak self] in
                self?.syncLiveActivity(allowStartWhenPaused: self?.isDemoMode == true)
            }
            self.syncLiveActivity(allowStartWhenPaused: self.isDemoMode)
        }

        player.isCurrentFavorite = { [weak self] in
            guard let self, let cur = self.player.current else { return false }
            return self.isStarred(cur)
        }
        player.onToggleFavoriteCommand = { [weak self] in
            guard let self, let cur = self.player.current else { return }
            self.toggleFavorite(cur)
        }
        player.onPlayNeedsReauth = { [weak self] in
            self?.showToast("登录已失效，请重新登录后播放在线曲目")
        }
        player.onTrackSkippedOnFailure = { [weak self] song in
            self?.showToast("「\(song.title)」暂时无法播放，已跳到下一首")
        }

        YinqiLiveActivityActionBridge.shared.onTogglePlay = { [weak self] in
            self?.player.toggle()
        }
        YinqiLiveActivityActionBridge.shared.onNext = { [weak self] in
            self?.player.next()
        }
        YinqiLiveActivityActionBridge.shared.onPrevious = { [weak self] in
            self?.player.previous()
        }
        YinqiLiveActivityActionBridge.shared.onToggleFavorite = { [weak self] in
            guard let self, let current = self.player.current else { return }
            self.toggleFavorite(current)
        }
    }

    func syncLiveActivity(allowStartWhenPaused: Bool = false) {
        guard liveActivityEnabled else { return }
        let song = player.current
        let activelyAdvancing = player.isPlaying && !player.isBuffering && !player.isLoading
        liveActivity.sync(
            enabled: true,
            song: song,
            isPlaying: activelyAdvancing,
            isFavorite: song.map(isStarred) ?? false,
            position: player.position,
            duration: player.duration,
            palette: player.artworkPalette,
            lyricItems: currentLyricsSongID == song?.id ? currentLyricItems : [],
            lyricOffset: lyricOffsetSeconds,
            showTranslation: showLyricTranslation,
            allowStartWhenPaused: allowStartWhenPaused
        )
    }

    private func handleNetworkChange(_ kind: NetworkKind) {
        let becameOnline = !wasNetworkOnline && kind.isOnline
        wasNetworkOnline = kind.isOnline
        player.updateNetwork(kind)
        cache.updateNetwork(kind)
        if kind.isOnline && library.signedIn {
            flushScrobbleOutbox()
            if kind.isUnmetered {
                cache.syncAutoPinFavorites(favorites, network: kind)
            }
            if becameOnline && !isDemoMode {
                if onlineHome == nil && !isLoadingOnlineHome {
                    Task { [weak self] in await self?.loadOnlineHome() }
                }
                if ytmHome == nil && !isLoadingYTMHome {
                    Task { [weak self] in await self?.loadYTMHome() }
                }
                if dailyPick == nil && !isSyncingCatalog {
                    Task { [weak self] in await self?.loadHomeFeed() }
                }
                if activeMoments.isEmpty {
                    Task { [weak self] in await self?.loadMoments() }
                }
                if let cur = player.current {
                    if songArtLoadedForSongID != cur.id {
                        loadSongArt(for: cur)
                    } else if currentSongArtActiveJobs > 0 || pendingUserSongArtDraws[cur.id] != nil {
                        refreshSongArtSilently(for: cur)
                        scheduleSongArtPollIfNeeded()
                    }
                }
            }
        }
    }

    func launchSession() async {
        guard !isDemoMode else { return }
        if library.signedIn {
            hasEverSignedIn = true
            database.setMeta("has_signed_in", value: "1")
            player.prepareRestoredQueue()
            cache.protectedSongIDs = player.protectedSongIDs
            if let cur = player.current {
                loadLyrics(for: cur, force: false)
                ensureSongMemoryLoaded(for: cur)
            }
            #if DEBUG
            if !didAutoProbe, ProcessInfo.processInfo.arguments.contains("-probe") {
                didAutoProbe = true
                showsProbe = true
                probe.start()
            }
            #endif
            await refreshAllOnlineData()
            startMusicSessionHeartbeatIfNeeded()
        } else if canEnterApp {
            player.prepareRestoredQueue(signedIn: false)
            cache.protectedSongIDs = player.protectedSongIDs
            if let cur = player.current {
                loadLyrics(for: cur, force: false)
            }
        }
    }

    @discardableResult
    func refreshAllOnlineData(forceFreshRecs: Bool = false) async -> Bool {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return false }
        if forceFreshRecs {
            recordLiveHomeHeadForRotation()
        }
        async let catalogOK = self.syncCatalog()
        await withTaskGroup(of: Void.self) { group in
            group.addTask { await self.loadHomeFeed(forceFresh: forceFreshRecs) }
            group.addTask { await self.loadOnlineHome(force: true) }
            if forceFreshRecs {
                group.addTask { await self.refreshNeteaseFM(silent: true) }
            }
            group.addTask { await self.loadYTMHome(force: true) }
            group.addTask { _ = await self.loadHistoryAndTaste() }
            group.addTask { await self.loadMoments() }
            group.addTask { await self.checkRemoteHandoff() }
        }
        let synced = await catalogOK
        if forceFreshRecs {
            await loadAudioSimilarRadar(rotateSeed: true)
        }
        flushScrobbleOutbox()
        if player.network.isUnmetered {
            cache.syncAutoPinFavorites(favorites, network: player.network)
        }
        return synced
    }

    @discardableResult
    func syncCatalog() async -> Bool {
        guard library.signedIn else { return false }
        if isSyncingCatalog {
            needsAnotherCatalogSync = true
            return await withCheckedContinuation { continuation in
                catalogSyncWaiters.append(continuation)
            }
        }
        isSyncingCatalog = true
        var lastResult = false
        repeat {
            needsAnotherCatalogSync = false
            let syncStartClock = starMutationClock
            let etag = database.meta("catalog_etag")
            do {
                if let snapshot = try await library.catalog(etag: etag) {
                    let home = try await database.replaceCatalogAsync(snapshot)
                    ingestedSongIDs.removeAll()
                    applyHomeSnapshot(home, syncStartedAtClock: syncStartClock)
                    cache.reloadIndex()
                }
                lastResult = true
            } catch {
                // Keep existing local catalog silently on network hiccup.
                lastResult = false
            }
        } while needsAnotherCatalogSync && library.signedIn

        isSyncingCatalog = false
        let waiters = catalogSyncWaiters
        catalogSyncWaiters.removeAll()
        for waiter in waiters {
            waiter.resume(returning: lastResult)
        }
        return lastResult
    }

    /// Applies a single-playlist local SQLite update immediately so playlist CRUD doesn't wait on a
    /// full-catalog FTS rebuild or suffer stale snapshots on rapid consecutive drags/edits.
    func applyIncrementalPlaylistUpdate(_ result: (playlists: [Playlist], covers: [String: String])?) {
        guard let result else { return }
        allPlaylists = result.playlists
        playlistCovers = result.covers
        catalogRevision &+= 1
    }

    func recordLocalRecentPlay(_ song: Song, at date: Date = Date()) {
        guard !song.id.isEmpty else { return }
        let iso = ISO8601DateFormatter().string(from: date)
        let entry = HistoryEntry(
            songID: song.id,
            title: song.title,
            artist: song.artist,
            album: song.album,
            albumId: song.albumId,
            duration: song.duration,
            at: iso,
            wherePlayed: "here",
            outcome: "playing"
        )
        var updated = historyEntries.filter { $0.songID != song.id }
        updated.insert(entry, at: 0)
        historyEntries = Array(updated.prefix(60))
    }

    func reloadFromDatabase() {
        let home = database.readHomeSnapshot()
        applyHomeSnapshot(home, syncStartedAtClock: nil)
        cache.reloadIndex()
    }

    /// Applies a fresh catalog snapshot while preserving any local favorite mutations that happened
    /// after `syncStartedAtClock` (whether still in-flight, succeeded, or rolled back), then prunes
    /// settled commits strictly older than `syncStartedAtClock`.
    func applyHomeSnapshot(
        _ home: LibraryDatabase.HomeSnapshot,
        syncStartedAtClock: UInt64? = nil
    ) {
        catalogCount = home.catalogCount
        catalogRevision &+= 1
        var nextStarred = home.starredSongIDs
        var nextFavorites = home.favorites

        var expiredIDs: [String] = []
        for (songID, entry) in recentLocalStarCommits {
            let isInFlight = starSyncTasks[songID] != nil || starPendingTarget[songID] != nil
            let happenedAfterSyncStarted = syncStartedAtClock.map { entry.clock > $0 } ?? true
            if isInFlight || happenedAfterSyncStarted {
                if entry.starred {
                    nextStarred.insert(songID)
                    if !nextFavorites.contains(where: { $0.id == songID }),
                       let dbSong = database.song(id: songID) {
                        nextFavorites.insert(dbSong, at: 0)
                    }
                } else {
                    nextStarred.remove(songID)
                    nextFavorites.removeAll { $0.id == songID }
                }
                if syncStartedAtClock != nil {
                    database.setStarredAsync(songID: songID, starred: entry.starred)
                }
            } else {
                expiredIDs.append(songID)
            }
        }
        for id in expiredIDs { recentLocalStarCommits.removeValue(forKey: id) }

        favorites = nextFavorites
        starredSongIDs = nextStarred
        recentSongs = home.recentSongs
        allAlbums = home.allAlbums
        recentAlbums = home.recentAlbums
        newestAlbums = home.newestAlbums
        allArtists = home.allArtists
        allPlaylists = home.allPlaylists
        playlistCovers = home.playlistCovers

        // Clean stale pinned items removed from the library after sync.
        if home.catalogCount > 0 && !pinnedItems.isEmpty {
            let validAlbumIDs = Set(home.allAlbums.map(\.id))
            let validPlaylistIDs = Set(home.allPlaylists.map(\.id))
            let validArtistIDs = Set(home.allArtists.map(\.id))
            let filtered = pinnedItems.filter { item in
                switch item.kind {
                case .album: validAlbumIDs.contains(item.itemID)
                case .playlist: validPlaylistIDs.contains(item.itemID)
                case .artist: validArtistIDs.contains(item.itemID)
                }
            }
            if filtered.count != pinnedItems.count {
                pinnedItems = filtered
                persistPins()
            }
        }
    }

    // MARK: - Apple Music iOS 26 Library Pins (up to 6 items)

    func isPinned(kind: PinnedItem.Kind, id: String) -> Bool {
        pinnedItems.contains { $0.kind == kind && $0.itemID == id }
    }

    func togglePin(kind: PinnedItem.Kind, id: String, title: String, subtitle: String, coverID: String?) {
        if let idx = pinnedItems.firstIndex(where: { $0.kind == kind && $0.itemID == id }) {
            pinnedItems.remove(at: idx)
            persistPins()
            showToast("已取消置顶「\(title)」")
            return
        }
        var updated = pinnedItems
        var droppedTitle: String?
        if updated.count >= 6 {
            droppedTitle = updated.removeLast().title
        }
        updated.insert(PinnedItem(kind: kind, itemID: id, title: title, subtitle: subtitle, coverID: coverID), at: 0)
        pinnedItems = updated
        persistPins()
        if let droppedTitle {
            showToast("已置顶「\(title)」（替换了「\(droppedTitle)」）")
        } else {
            showToast("已置顶「\(title)」")
        }
    }

    func openPinnedItem(_ item: PinnedItem) {
        switch item.kind {
        case .album:
            router.push(.album(id: item.itemID), zoomSourceID: "pin-\(item.kind.rawValue):\(item.itemID)")
        case .playlist:
            router.push(.playlist(id: item.itemID), zoomSourceID: "pin-\(item.kind.rawValue):\(item.itemID)")
        case .artist:
            router.push(.artist(id: item.itemID))
        }
    }

    private func persistPins() {
        guard let data = try? JSONEncoder().encode(pinnedItems),
              let str = String(data: data, encoding: .utf8) else { return }
        database.setMeta("pinned_items", value: str)
    }

    func loadHomeFeed(forceFresh: Bool = false) async {
        guard library.signedIn else { return }
        if let res = try? await library.radioStations() {
            if !res.styles.isEmpty { radioStyles = res.styles }
            if !res.style.isEmpty { selectedRadioStyle = res.style }
            radioStations = res.stations
        }
        if let fy = try? await library.forYou(refresh: forceFresh) {
            var daily = fy.daily
            if (daily?.songs?.isEmpty ?? true), player.network.isOnline,
               let refreshed = try? await library.refreshDailyPick(again: false, fast: true),
               let fallbackDaily = refreshed.daily {
                daily = fallbackDaily
            }
            dailyPick = daily
            if let fresh = fy.fresh?.songs, !fresh.isEmpty {
                freshDiscoverSongs = fresh
            }
            if let st = fy.style, !st.isEmpty {
                selectedRadioStyle = st
            }
            lastHomeFeedFetchedAt = Date()
        }
        if let br = try? await library.broughtSongs() {
            broughtResponse = br
        }
    }

    // MARK: - Radio (Single Re-entrancy Lock + Backoff)

    func startRadio(stationID: String, title: String, style: String? = nil) {
        Task { [weak self] in
            _ = await self?.startRadioAndWait(stationID: stationID, title: title, style: style)
        }
    }

    @discardableResult
    func startRadioAndWait(stationID: String, title: String, style: String? = nil) async -> Bool {
        guard !isLoadingRadio else { return false }
        autoContinueTask?.cancel()
        autoContinueTask = nil
        let chosenStyle = style ?? selectedRadioStyle
        if isDemoMode {
            let picks = Array(favorites.shuffled().prefix(8))
            if !picks.isEmpty {
                player.replaceQueue(picks, at: 0, radioStationID: stationID, radioTitle: title, playSource: "radio")
                return true
            }
            return false
        }
        guard library.signedIn && player.network.isOnline else {
            // Offline fallback: play locally cached favorites or cached songs!
            let offline = favorites.filter { cache.isCached($0.id) }
            let pool = offline.isEmpty ? database.allSongs().filter { cache.isCached($0.id) } : offline
            if !pool.isEmpty {
                player.replaceQueue(pool, at: 0, shuffled: true, playSource: "library")
                showToast("已离线播放本地已存曲目")
                return true
            } else {
                showToast("当前离线且暂无已存曲目")
                return false
            }
        }
        let revision = player.playbackRevision
        isLoadingRadio = true
        radioLockTask?.cancel()
        let task = Task<Bool, Never> { [weak self] in
            guard let self else { return false }
            defer { self.isLoadingRadio = false; self.radioLockTask = nil }
            do {
                let batch = try await self.library.radioNext(
                    station: stationID, style: chosenStyle, exclude: [], now: nil, count: 14, refresh: true
                )
                guard !batch.songs.isEmpty else {
                    self.showToast("电台暂时没有返回曲目")
                    return false
                }
                guard !Task.isCancelled, self.player.playbackRevision == revision else { return false }
                self.activeRadioPromptSpecJSON = nil
                self.player.replaceQueue(batch.songs, at: 0, radioStationID: batch.stationID ?? stationID, radioTitle: title, playSource: "radio")
                self.prewarmUpcomingOnlineTracks(Array(batch.songs.dropFirst().prefix(2)))
                return true
            } catch {
                self.showToast("电台启动失败，请稍后重试")
                return false
            }
        }
        radioLockTask = Task { _ = await task.value }
        return await task.value
    }

    private func supplyMoreRadio(stationID: String) {
        guard !isDemoMode, library.signedIn, player.network.isOnline, radioLockTask == nil, Date() >= radioBackoffUntil else { return }
        let exclude = player.queue.songs.map(\.id)
        let nowSong = player.current
        let style = selectedRadioStyle
        let promptSpec = activeRadioPromptSpecJSON
        radioLockTask = Task { [weak self] in
            guard let self else { return }
            defer { self.radioLockTask = nil }
            do {
                let batch = try await self.library.radioNext(
                    station: stationID, style: style, exclude: exclude, now: nowSong, count: 10, refresh: false, promptSpecJSON: promptSpec
                )
                if self.player.activeRadioStationID == stationID {
                    self.player.appendRadioSongs(batch.songs, playSource: "radio")
                }
            } catch {
                self.radioBackoffUntil = Date().addingTimeInterval(20)
            }
        }
    }

    private func radioExcludeSongs() -> [[String: String]] {
        var seen: Set<String> = []
        var out: [[String: String]] = []
        for song in player.queue.songs {
            guard !song.title.isEmpty else { continue }
            let key = "\(song.title)\u{0}\(song.artist)"
            if seen.insert(key).inserted {
                out.append(["title": song.title, "artist": song.artist])
            }
            if out.count >= 200 { break }
        }
        return out
    }

    private func sendRadioLikeFeedback(song: Song, stationID: String) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let exclude = player.queue.songs.map(\.id)
        let excludeSongs = radioExcludeSongs()
        let style = selectedRadioStyle
        let promptSpec = activeRadioPromptSpecJSON
        Task { [weak self] in
            guard let self else { return }
            if let res = try? await self.library.radioFeedback(
                station: stationID, style: style, song: song, action: "like",
                exclude: exclude, excludeSongs: excludeSongs, promptSpecJSON: promptSpec
            ), !res.songs.isEmpty, self.player.activeRadioStationID == stationID {
                self.player.replaceUpcomingRadioSongs(res.songs, playSource: "radio_feedback")
            }
        }
    }

    func loadAvoidSongs() async {
        guard !isDemoMode, library.signedIn, player.network.isOnline, !isLoadingAvoidSongs else { return }
        isLoadingAvoidSongs = true
        defer { isLoadingAvoidSongs = false }
        if let list = try? await library.avoidList() {
            avoidSongs = list
        }
    }

    func restoreAvoidedSong(_ item: AvoidSongItem) {
        let prev = avoidSongs
        avoidSongs.removeAll { $0.songId == item.songId }
        guard !isDemoMode, library.signedIn, player.network.isOnline else {
            showToast("已恢复推荐「\(item.title)」")
            return
        }
        let song = Song(id: item.songId, title: item.title, artist: item.artist, album: "")
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.avoidSong(song, on: false)
                self.showToast("已恢复推荐「\(item.title)」")
            } catch {
                self.avoidSongs = prev
                self.showToast("恢复推荐失败，请稍后重试")
            }
        }
    }

    func avoidSong(_ song: Song) {
        let activeStationID = player.activeRadioStationID
        let wasCurrent = player.current?.id == song.id
        let wasTailCurrent = wasCurrent && (player.queue.index + 1 >= player.queue.songs.count)
        if !isDemoMode && library.signedIn && !player.network.isOnline {
            showToast("需要联网才能提交少放反馈")
            return
        }
        if wasCurrent && !wasTailCurrent {
            player.next()
        }
        guard !isDemoMode, library.signedIn else {
            if wasTailCurrent { player.pause() }
            showToast("已设为少放「\(song.title)」")
            return
        }
        guard let stationID = activeStationID else {
            if wasTailCurrent { player.pause() }
            Task { [weak self] in
                guard let self else { return }
                do {
                    try await self.library.avoidSong(song, on: true)
                    self.showToast("已减少推荐「\(song.title)」")
                } catch {
                    self.showToast("设置少放失败，请稍后重试")
                }
            }
            return
        }
        let exclude = player.queue.songs.map(\.id)
        let excludeSongs = radioExcludeSongs()
        let style = selectedRadioStyle
        let promptSpec = activeRadioPromptSpecJSON
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.library.radioFeedback(
                    station: stationID, style: style, song: song,
                    exclude: exclude, excludeSongs: excludeSongs, promptSpecJSON: promptSpec
                )
                if self.player.activeRadioStationID == stationID && !res.songs.isEmpty {
                    self.player.replaceUpcomingRadioSongs(res.songs, playSource: "radio_feedback")
                    if wasTailCurrent && self.player.current?.id == song.id {
                        self.player.next()
                    }
                } else if wasTailCurrent && self.player.current?.id == song.id {
                    self.player.pause()
                }
                self.showToast("已减少推荐「\(song.title)」")
            } catch {
                self.showToast("反馈少放失败，请稍后重试")
            }
        }
    }

    // MARK: - Favorites, Lyrics, Handoff & Scrobble Outbox

    func isStarred(_ song: Song) -> Bool {
        if song.isOnline {
            return onlineStarOverrides[song.id] ?? song.isStarred
        }
        if starredSongIDs.contains(song.id) { return true }
        return catalogCount == 0 && song.isStarred
    }

    private func persistOnlineStarOverrides() {
        if let data = try? JSONEncoder().encode(onlineStarOverrides),
           let json = String(data: data, encoding: .utf8) {
            database.setMeta("online_star_overrides", value: json)
        }
    }

    private func applyLocalStarInMemory(_ song: Song, starred: Bool) {
        if starred {
            starredSongIDs.insert(song.id)
            if !favorites.contains(where: { $0.id == song.id }) {
                favorites.insert(song, at: 0)
            }
        } else {
            starredSongIDs.remove(song.id)
            favorites.removeAll { $0.id == song.id }
        }
    }

    func toggleFavorite(_ song: Song) {
        let currentStarred = isStarred(song)
        let next = !currentStarred
        let previousOverride = song.isOnline ? onlineStarOverrides[song.id] : nil
        starMutationClock &+= 1

        if song.isOnline {
            onlineStarOverrides[song.id] = next
            persistOnlineStarOverrides()
        } else {
            recentLocalStarCommits[song.id] = (starred: next, clock: starMutationClock)
            applyLocalStarInMemory(song, starred: next)
            database.setStarredAsync(songID: song.id, starred: next)
        }
        if player.current?.id == song.id {
            player.refreshNowPlayingMetadata()
            syncLiveActivity(allowStartWhenPaused: isDemoMode)
        }
        if next && !song.isOnline && cache.autoPinFavorites && player.network.isUnmetered {
            cache.pinDownloads([song])
        }
        if !next {
            showToast("已取消喜欢", undoTitle: "撤销") { [weak self] in
                self?.toggleFavorite(song)
            }
        } else if song.isOnline && !song.isAlreadyInLibrary {
            showToast("已标记喜欢，入库后将同步至「喜欢的歌」")
        }
        if next, let stationID = player.activeRadioStationID {
            sendRadioLikeFeedback(song: song, stationID: stationID)
        }
        guard !isDemoMode, library.signedIn else { return }

        if var existing = starPendingTarget[song.id] {
            existing.starred = next
            starPendingTarget[song.id] = existing
            return
        }
        starPendingTarget[song.id] = (
            song: song,
            starred: next,
            baselineLocal: currentStarred,
            baselineOnline: previousOverride
        )
        starSyncTasks[song.id] = Task { [weak self] in
            guard let self else { return }
            await self.drainStarSyncLoop(songID: song.id) { [weak self] targetSong, desired in
                guard let self else { return }
                try await self.library.star(
                    targetSong.id,
                    on: desired,
                    title: targetSong.title,
                    artist: targetSong.artist,
                    duration: targetSong.duration
                )
            }
        }
    }

    /// Serializes per-song star requests in strict FIFO order so rapid toggles converge on the server,
    /// and rolls back to the true baseline only if the user hasn't queued a newer intent.
    func drainStarSyncLoop(
        songID: String,
        remote: (Song, Bool) async throws -> Void
    ) async {
        defer {
            starSyncTasks.removeValue(forKey: songID)
            starPendingTarget.removeValue(forKey: songID)
        }
        while let pending = starPendingTarget[songID] {
            let sentDesired = pending.starred
            do {
                try await remote(pending.song, sentDesired)
                // If no newer toggle arrived while this request was in flight, we have converged!
                if starPendingTarget[songID]?.starred == sentDesired {
                    if !pending.song.isOnline {
                        starMutationClock &+= 1
                        recentLocalStarCommits[songID] = (starred: sentDesired, clock: starMutationClock)
                    }
                    return
                }
                // Otherwise update baseline to the last server-confirmed state and loop once more.
                if var updated = starPendingTarget[songID] {
                    updated.baselineLocal = sentDesired
                    updated.baselineOnline = sentDesired
                    starPendingTarget[songID] = updated
                }
            } catch {
                // If a newer toggle arrived while this failed, try converging to the newer intent!
                if let latest = starPendingTarget[songID], latest.starred != sentDesired {
                    continue
                }
                if pending.song.isOnline {
                    if let prev = pending.baselineOnline {
                        onlineStarOverrides[songID] = prev
                    } else {
                        onlineStarOverrides.removeValue(forKey: songID)
                    }
                    persistOnlineStarOverrides()
                } else {
                    starMutationClock &+= 1
                    recentLocalStarCommits[songID] = (starred: pending.baselineLocal, clock: starMutationClock)
                    applyLocalStarInMemory(pending.song, starred: pending.baselineLocal)
                    database.setStarredAsync(songID: songID, starred: pending.baselineLocal)
                }
                if player.current?.id == songID {
                    player.refreshNowPlayingMetadata()
                    syncLiveActivity(allowStartWhenPaused: isDemoMode)
                }
                showToast("收藏同步失败")
                return
            }
        }
    }

    /// Test hooks for deterministic eventual-consistency verification of serialized favorite sync + catalog sync.
    var currentStarMutationClockForTest: UInt64 { starMutationClock }

    func enqueueLocalFavoriteForTest(_ song: Song) -> Bool {
        let prev = isStarred(song)
        let next = !prev
        starMutationClock &+= 1
        recentLocalStarCommits[song.id] = (starred: next, clock: starMutationClock)
        applyLocalStarInMemory(song, starred: next)
        database.setStarred(songID: song.id, starred: next)
        if var existing = starPendingTarget[song.id] {
            existing.starred = next
            starPendingTarget[song.id] = existing
        } else {
            starPendingTarget[song.id] = (song: song, starred: next, baselineLocal: prev, baselineOnline: nil)
        }
        return next
    }

    func ensureLyricsLoaded(for song: Song) {
        if currentLyricsSongID == song.id {
            if isLoadingLyrics { return }
            if !currentLyricItems.isEmpty || currentLyrics?.isHidden == true { return }
        }
        loadLyrics(for: song, force: false)
    }

    func loadLyrics(for song: Song, force: Bool) {
        lyricsTask?.cancel()
        lyricsRecheckTask?.cancel()
        currentLyricsSongID = song.id
        isLoadingLyrics = false
        let cachedHit: LyricsDocument? = {
            guard !force,
                  let cached = database.cachedLyrics(songID: song.id),
                  (!cached.lines.isEmpty || cached.isHidden),
                  !cached.isChecking else { return nil }
            return cached
        }()
        if let cachedHit {
            applyLyrics(cachedHit, for: song.id)
            // Offline-first instant render; silently revalidate against server when online so edits/unhide/offset on Web/Mac sync cleanly.
            guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
            let targetID = song.id
            lyricsTask = Task { [weak self] in
                guard let self else { return }
                guard let fresh = try? await self.library.lyrics(targetID, refresh: false), !Task.isCancelled else { return }
                if (!fresh.lines.isEmpty || fresh.isHidden) && !fresh.isChecking {
                    self.database.saveLyrics(fresh, for: targetID)
                }
                if self.currentLyricsSongID == targetID && fresh != cachedHit {
                    self.applyLyrics(fresh, for: targetID)
                    if fresh.isChecking {
                        self.scheduleLyricsRecheck(for: song)
                    }
                }
            }
            return
        }
        currentLyrics = nil
        currentLyricItems = []
        lyricOffsetSeconds = 0
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        isLoadingLyrics = true
        let targetID = song.id
        lyricsTask = Task { [weak self] in
            guard let self else { return }
            defer { if self.currentLyricsSongID == targetID { self.isLoadingLyrics = false } }
            guard let doc = try? await self.library.lyrics(targetID, refresh: force) else { return }
            guard !Task.isCancelled else { return }
            if (!doc.lines.isEmpty || doc.isHidden) && !doc.isChecking {
                self.database.saveLyrics(doc, for: targetID)
            }
            if self.currentLyricsSongID == targetID {
                self.applyLyrics(doc, for: targetID)
                if doc.isChecking {
                    self.scheduleLyricsRecheck(for: song)
                }
            }
        }
    }

    private func scheduleLyricsRecheck(for song: Song) {
        lyricsRecheckTask?.cancel()
        let targetID = song.id
        lyricsRecheckTask = Task { [weak self] in
            for _ in 0..<5 {
                try? await Task.sleep(for: .seconds(4.5))
                guard !Task.isCancelled, let self, self.currentLyricsSongID == targetID else { return }
                guard let doc = try? await self.library.lyrics(targetID, refresh: false) else { continue }
                guard !Task.isCancelled, self.currentLyricsSongID == targetID else { return }
                if (!doc.lines.isEmpty || doc.isHidden) && !doc.isChecking {
                    self.database.saveLyrics(doc, for: targetID)
                }
                self.applyLyrics(doc, for: targetID)
                if !doc.isChecking { return }
            }
        }
    }

    private func prefetchLyricsIfMissing(for song: Song) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        if let cached = database.cachedLyrics(songID: song.id), (!cached.lines.isEmpty || cached.isHidden), !cached.isChecking {
            return
        }
        Task { [weak self] in
            guard let self, let doc = try? await self.library.lyrics(song.id, refresh: false) else { return }
            if (!doc.lines.isEmpty || doc.isHidden) && !doc.isChecking {
                self.database.saveLyrics(doc, for: song.id)
            }
        }
    }

    func ensureSongArtLoaded(for song: Song) {
        if currentSongArtSongID == song.id && (songArtLoadedForSongID == song.id || isLoadingSongArt) {
            return
        }
        loadSongArt(for: song)
    }

    /// Silent background refresh (e.g. returning from lock screen) that picks up newly finished artworks without flashing empty state.
    func refreshSongArtSilently(for song: Song) {
        guard !isDemoMode, library.signedIn, player.network.isOnline, currentSongArtSongID == song.id else { return }
        let targetID = song.id
        let albumID = song.albumId
        Task { [weak self] in
            guard let self, let res = try? await self.library.songArtImages(targetID, albumID: albumID) else { return }
            guard self.currentSongArtSongID == targetID else { return }
            self.applySongArtResponse(res)
        }
    }

    func loadSongArt(for song: Song) {
        songArtTask?.cancel()
        songArtPollTask?.cancel()
        songArtPollTask = nil
        songArtPollSongID = nil
        songArtStoryTask?.cancel()
        songArtStoryTask = nil
        songArtStoryPollTask?.cancel()
        songArtStoryPollTask = nil
        songArtStoryPollTuple = nil
        let isSameDemoSong = isDemoMode && currentSongArtSongID == song.id && !currentPortraitSongArtImages.isEmpty
        currentSongArtSongID = song.id
        if isSameDemoSong {
            currentPortraitStories = demoStoriesBySong[song.id] ?? currentPortraitStories
            isLoadingSongArt = false
            return
        }
        currentSongArtImages = []
        currentPortraitSongArtImages = []
        currentLandscapeSongArtImages = []
        currentAlbumAmbientPortrait = isDemoMode ? demoAlbumAmbientBySong[song.id]?.portrait : nil
        currentAlbumAmbientLandscape = isDemoMode ? demoAlbumAmbientBySong[song.id]?.landscape : nil
        currentPortraitStories = demoStoriesBySong[song.id] ?? []
        currentLandscapeStories = []
        currentSongArtCoverID = nil
        currentPortraitSongArtCoverID = nil
        currentLandscapeSongArtCoverID = nil
        currentSongArtActiveJobs = 0
        currentSongArtRecentError = nil
        songArtLoadedForSongID = nil
        currentSongArtQueue = optimisticQueueItemsBySong[song.id] ?? []
        currentSongArtArchivedCount = 0
        if let cached = cachedSongArt(for: song.id) {
            applyCachedSongArt(cached)
        }
        guard !isDemoMode, library.signedIn, player.network.isOnline else {
            isLoadingSongArt = false
            return
        }
        isLoadingSongArt = true
        let targetID = song.id
        let albumID = song.albumId
        songArtTask = Task { [weak self] in
            guard let self else { return }
            defer { if self.currentSongArtSongID == targetID { self.isLoadingSongArt = false } }
            guard let res = try? await self.library.songArtImages(targetID, albumID: albumID) else {
                if !Task.isCancelled, self.currentSongArtSongID == targetID { self.currentSongArtRecentError = "曲绘加载失败" }
                return
            }
            guard !Task.isCancelled, self.currentSongArtSongID == targetID else { return }
            self.applySongArtResponse(res)
        }
        #if os(macOS)
        loadSongArtStories(for: song, orientation: .landscape)
        #else
        loadSongArtStories(for: song)
        #endif
    }

    func songArtImages(forLandscape isLandscape: Bool) -> [SongArtImage] {
        isLandscape ? currentLandscapeSongArtImages : currentPortraitSongArtImages
    }

    /// 返回当前朝向的同专辑氛围兜底图；只要该朝向已有自有曲绘，严格返回 `nil`。
    func albumAmbientArt(forLandscape isLandscape: Bool) -> SongArtImage? {
        guard songArtImages(forLandscape: isLandscape).isEmpty else { return nil }
        return isLandscape ? currentAlbumAmbientLandscape : currentAlbumAmbientPortrait
    }

    func prefetchSongArtIfNeeded(for song: Song, now: Date = Date()) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        if let last = prefetchedSongArtAt[song.id], now.timeIntervalSince(last) < 90 {
            return
        }
        prefetchedSongArtAt[song.id] = now
        let targetID = song.id
        let albumID = song.albumId
        Task { [weak self] in
            guard let self,
                  let res = try? await self.library.songArtImages(targetID, albumID: albumID) else { return }
            if !res.images.isEmpty {
                self.saveSongArtOfflineCache(
                    songID: targetID,
                    images: res.images,
                    coverImageId: res.coverImageId,
                    landscapeCoverImageId: res.landscapeCoverImageId,
                    portraitCoverImageId: res.portraitCoverImageId
                )
            }
            #if os(macOS)
            let primaryPrefetch = Self.prioritizingCover(res.landscapeCoverImageId, in: res.images.filter { !$0.isPortrait }).first
                ?? res.albumAmbientLandscape
            #else
            let primaryPrefetch = Self.prioritizingCover(res.portraitCoverImageId, in: res.images.filter(\.isPortrait)).first
                ?? res.albumAmbientPortrait
            #endif
            if let path = primaryPrefetch?.url ?? res.images.first?.url,
               let url = self.library.http.absoluteURL(path: path) {
                _ = try? await self.library.imagePipeline.image(for: url)
            }
        }
    }

    func songArtCoverID(forLandscape isLandscape: Bool) -> Int? {
        isLandscape ? currentLandscapeSongArtCoverID : currentPortraitSongArtCoverID
    }

    func artCropTransform(for imageID: Int) -> ArtCropTransform {
        artCropTransforms[imageID] ?? .identity
    }

    func setArtCropTransform(_ transform: ArtCropTransform, for imageID: Int) {
        if transform.isIdentity {
            artCropTransforms.removeValue(forKey: imageID)
        } else {
            artCropTransforms[imageID] = transform
        }
        var serialized: [String: ArtCropTransform] = [:]
        for (k, v) in artCropTransforms where !v.isIdentity {
            serialized[String(k)] = v
        }
        if let data = try? JSONEncoder().encode(serialized),
           let str = String(data: data, encoding: .utf8) {
            database.setMeta("art_crop_transforms", value: str)
        }
    }

    static func prioritizingCover(_ coverID: Int?, in list: [SongArtImage]) -> [SongArtImage] {
        guard let coverID,
              let idx = list.firstIndex(where: { $0.imageId == coverID }),
              idx > 0 else {
            return list
        }
        var reordered = list
        let chosen = reordered.remove(at: idx)
        reordered.insert(chosen, at: 0)
        return reordered
    }

    func applySongArtResponse(_ res: SongArtImagesResponse) {
        let landCoverID = res.landscapeCoverImageId ?? res.coverImageId
        let portCoverID = res.portraitCoverImageId
        let portraitList = Self.prioritizingCover(portCoverID, in: res.images.filter(\.isPortrait))
        let landscapeList = Self.prioritizingCover(landCoverID, in: res.images.filter { !$0.isPortrait })
        currentPortraitSongArtImages = portraitList
        currentLandscapeSongArtImages = landscapeList
        currentSongArtImages = portraitList + landscapeList
        currentPortraitSongArtCoverID = portCoverID
        currentLandscapeSongArtCoverID = landCoverID
        currentSongArtCoverID = portCoverID ?? landCoverID
        currentAlbumAmbientPortrait = res.albumAmbientPortrait
        currentAlbumAmbientLandscape = res.albumAmbientLandscape
        currentSongArtArchivedCount = res.archivedCount
        if let songID = currentSongArtSongID {
            let serverTokens = Set(res.queue.map(\.clientToken).filter { !$0.isEmpty })
            var pendingOpt = optimisticQueueItemsBySong[songID] ?? []
            if res.activeJobs <= 0 && res.queue.isEmpty {
                pendingOpt = []
            } else {
                pendingOpt.removeAll { !$0.clientToken.isEmpty && serverTokens.contains($0.clientToken) }
            }
            optimisticQueueItemsBySong[songID] = pendingOpt.isEmpty ? nil : pendingOpt
            let mergedQueue = res.queue + pendingOpt
            currentSongArtQueue = mergedQueue
            songArtQueueBySong[songID] = mergedQueue
        } else {
            currentSongArtQueue = res.queue
        }
        currentSongArtActiveJobs = res.activeJobs
        let trimmedErr = res.recentError?.trimmingCharacters(in: .whitespacesAndNewlines)
        currentSongArtRecentError = (res.activeJobs <= 0 && !(trimmedErr?.isEmpty ?? true)) ? trimmedErr : nil
        if let songID = currentSongArtSongID {
            songArtRecentErrorBySong[songID] = currentSongArtRecentError
        }
        if let songID = currentSongArtSongID {
            songArtLoadedForSongID = songID
            if !res.images.isEmpty {
                saveSongArtOfflineCache(
                    songID: songID,
                    images: res.images,
                    coverImageId: res.coverImageId,
                    landscapeCoverImageId: res.landscapeCoverImageId,
                    portraitCoverImageId: res.portraitCoverImageId
                )
            }
        }
        if let songID = currentSongArtSongID,
           let pending = pendingUserSongArtDraws[songID],
           res.activeJobs <= 0 {
            let currentIDs = Set((pending.isPortrait ? portraitList : landscapeList).map(\.imageId))
            let hasNewImage = !currentIDs.subtracting(pending.baselineImageIDs).isEmpty
            pendingUserSongArtDraws.removeValue(forKey: songID)
            if hasNewImage {
                showToast("新曲绘已画好")
            } else if let err = currentSongArtRecentError {
                showToast("曲绘未画成：\(err)")
            } else {
                showToast("曲绘任务已结束，暂未收到新图，可点重画")
            }
        }
        if res.activeJobs > 0 {
            scheduleSongArtPollIfNeeded()
        }
    }

    func pinSongArt(songID: String, imageID: Int, isPortrait: Bool? = nil) {
        if !isDemoMode && library.signedIn && !player.network.isOnline {
            showToast("需要联网才能设置主曲绘")
            return
        }
        let resolvedPortrait: Bool = {
            if let isPortrait { return isPortrait }
            if let hit = currentSongArtImages.first(where: { $0.imageId == imageID }) {
                return hit.isPortrait
            }
            return true
        }()
        let isCurrentSong = (currentSongArtSongID == nil || currentSongArtSongID == songID)
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevPortraitImages = currentPortraitSongArtImages
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevLandscapeImages = currentLandscapeSongArtImages
        let prevCover = currentSongArtCoverID
        if isCurrentSong {
            if resolvedPortrait {
                currentPortraitSongArtCoverID = imageID
                currentPortraitSongArtImages = Self.prioritizingCover(imageID, in: currentPortraitSongArtImages)
            } else {
                currentLandscapeSongArtCoverID = imageID
                currentLandscapeSongArtImages = Self.prioritizingCover(imageID, in: currentLandscapeSongArtImages)
            }
            currentSongArtCoverID = imageID
        }
        guard !isDemoMode, library.signedIn else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.setSongArtCover(songID, imageID: imageID)
                self.showToast(resolvedPortrait ? "已设为竖屏主曲绘" : "已设为横屏主曲绘")
            } catch {
                if self.currentSongArtSongID == songID {
                    self.currentPortraitSongArtCoverID = prevPortraitCover
                    self.currentPortraitSongArtImages = prevPortraitImages
                    self.currentLandscapeSongArtCoverID = prevLandscapeCover
                    self.currentLandscapeSongArtImages = prevLandscapeImages
                    self.currentSongArtCoverID = prevCover
                }
                self.showToast("设置主曲绘失败")
            }
        }
    }

    func ingestTrack(_ song: Song, force: Bool = false) {
        guard !isDemoMode, library.signedIn else { return }
        guard player.network.isOnline else {
            showToast("需要联网才能提交入库")
            return
        }
        ingestedSongIDs.insert(song.id)
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.library.ingestSubmit(song: song, force: force)
                if res.duplicate == true {
                    self.showToast(res.detail ?? "曲库里已有这首歌")
                } else if res.ok == false {
                    self.ingestedSongIDs.remove(song.id)
                    self.showToast(res.detail ?? "提交入库失败")
                } else {
                    #if os(iOS)
                    self.showToast("已提交入库「\(song.title)」", undoTitle: "查看进度") { [weak self] in
                        guard let self else { return }
                        self.isPlayerPopupOpen = false
                        self.router.push(.ingestQueue)
                    }
                    #else
                    self.showToast("已提交入库「\(song.title)」")
                    #endif
                    await self.refreshIngestJobs()
                }
            } catch {
                self.ingestedSongIDs.remove(song.id)
                self.showToast("提交入库失败，请稍后重试")
            }
        }
    }

    // MARK: - Ingest job readback (A3)

    /// 拉取入库任务并按任务证据对账「已提交」标记：进行中的任务补回标记，失败/完成的摘掉，
    /// 没有任务证据的保持原样（任务窗口外的旧提交无法证伪）。退出登录/演示模式时清空。
    func refreshIngestJobs() async {
        // 退出登录的清理由 onSignedOut 负责；这里只在能真正读回时覆盖状态，
        // 避免离线或演示模式把已有任务证据抹掉。
        guard !isDemoMode, library.signedIn, player.network.isOnline, !ingestJobsInFlight else { return }
        ingestJobsInFlight = true
        defer { ingestJobsInFlight = false }
        do {
            let res = try await library.ingestJobs(limit: 160)
            guard !Task.isCancelled else { return }
            ingestJobs = Self.dedupeIngestJobs(res.jobs)
            ingestJobsAvailable = res.available != false
            applyIngestJobEvidence()
            let needsCatalogSync = ingestJobs.contains { job in
                job.isComplete && (job.libraryId.map { database.song(id: $0) == nil } ?? false)
            }
            if needsCatalogSync {
                _ = await syncCatalog()
                applyIngestJobEvidence()
            }
        } catch {
            // 保留旧任务列表，下轮刷新再对账
        }
    }

    func applyIngestJobEvidence() {
        ingestedSongIDs = Self.reconciledIngestedSongIDs(current: ingestedSongIDs, jobs: ingestJobs)
    }

    /// 服务端同一引用可能入过多次，列表靠前的是最新的一次。
    static func dedupeIngestJobs(_ jobs: [IngestJob]) -> [IngestJob] {
        var seen: Set<String> = []
        var result: [IngestJob] = []
        for job in jobs {
            let key = job.resolvedRef ?? job.id
            if seen.insert(key).inserted { result.append(job) }
        }
        return result
    }

    /// 「已提交入库」是纯客户端内存标记，不是入库凭证：用任务证据增删。
    /// 重新提交后活跃任务优先于同引用的旧失败/完成记录。
    static func reconciledIngestedSongIDs(current: Set<String>, jobs: [IngestJob]) -> Set<String> {
        var result = current
        var activeRefs: Set<String> = []
        var failedRefs: Set<String> = []
        var completeRefs: Set<String> = []
        for job in jobs {
            guard let ref = job.resolvedRef, !ref.isEmpty else { continue }
            if job.isComplete { completeRefs.insert(ref) }
            else if job.isFailed { failedRefs.insert(ref) }
            else { activeRefs.insert(ref) }
        }
        for ref in failedRefs.subtracting(activeRefs) { result.remove("online:\(ref)") }
        for ref in completeRefs.subtracting(activeRefs) { result.remove("online:\(ref)") }
        for ref in activeRefs { result.insert("online:\(ref)") }
        return result
    }

    var activeIngestJobCount: Int {
        ingestJobs.filter { !$0.isComplete && !$0.isFailed && !$0.isExcluded }.count
    }

    static func youtubeVideoID(for song: Song) -> String? {
        let parts = song.id.split(separator: ":", maxSplits: 2, omittingEmptySubsequences: false)
        guard parts.count == 3,
              parts[0] == "online",
              parts[1].lowercased() == "youtube" else { return nil }
        let vid = String(parts[2]).trimmingCharacters(in: .whitespacesAndNewlines)
        return vid.isEmpty ? nil : vid
    }

    static func similarRadioQuery(for song: Song) -> String {
        let primaryArtist = song.artist
            .split(whereSeparator: { "、/,&".contains($0) })
            .first
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) } ?? ""
        return [song.title.trimmingCharacters(in: .whitespacesAndNewlines), primaryArtist]
            .filter { !$0.isEmpty }
            .joined(separator: " ")
    }

    func playSimilar(to song: Song) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else {
            showToast("需要联网获取相似歌曲")
            return
        }
        Task { [weak self] in
            guard let self else { return }
            do {
                var songs: [Song] = []
                if !song.isOnline {
                    songs = (try? await self.library.similarSongs(song.id, limit: 20)) ?? []
                }
                if songs.isEmpty {
                    let page: OnlinePageBucket
                    if let vid = Self.youtubeVideoID(for: song) {
                        page = try await self.library.onlineBrowse(kind: "ytm-radio", id: vid)
                    } else {
                        let q = Self.similarRadioQuery(for: song)
                        page = try await self.library.onlineBrowse(kind: "ytm-radio", queryText: q)
                    }
                    let seedKey = "\(song.title.lowercased())\u{0}\(song.artist.lowercased())"
                    var seenIDs: Set<String> = [song.id]
                    songs = page.tracks.filter { track in
                        guard seenIDs.insert(track.id).inserted else { return false }
                        let key = "\(track.title.lowercased())\u{0}\(track.artist.lowercased())"
                        return key != seedKey
                    }
                }
                guard !songs.isEmpty else {
                    self.showToast("暂无相似歌曲")
                    return
                }
                let queueSongs = [song] + songs
                self.player.replaceQueue(queueSongs, at: 0, radioStationID: nil, radioTitle: "相似 · \(song.title)", playSource: "radio")
                self.prewarmUpcomingOnlineTracks(Array(songs.prefix(2)))
                self.showToast("已开启相似电台（\(songs.count) 首）")
            } catch {
                self.showToast("相似歌曲获取失败")
            }
        }
    }

    func openArtistByName(_ name: String, fromPlayer: Bool) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        artistLookupTask?.cancel()
        if let local = allArtists.first(where: { $0.name.caseInsensitiveCompare(trimmed) == .orderedSame }) {
            if fromPlayer {
                isPlayerPopupOpen = false
                router.openFromPlayer(.artist(id: local.id))
            } else {
                router.push(.artist(id: local.id))
            }
            return
        }
        guard !isDemoMode, library.signedIn, player.network.isOnline else {
            showToast("需要联网查看该歌手")
            return
        }
        let originTab = router.selectedTab
        artistLookupTask = Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.library.artistLookup(name: trimmed)
                guard !Task.isCancelled else { return }
                let route: AppRoute? = if let lib = res.library {
                    .artist(id: lib.id)
                } else if let onl = res.online {
                    .onlineArtist(provider: onl.provider, id: onl.id, name: onl.name)
                } else {
                    nil
                }
                if let route {
                    if fromPlayer && self.isPlayerPopupOpen {
                        self.isPlayerPopupOpen = false
                        self.router.openFromPlayer(route)
                    } else if self.router.selectedTab == originTab {
                        self.router.push(route)
                    }
                } else {
                    self.showToast("暂未找到歌手「\(trimmed)」")
                }
            } catch {
                if !Task.isCancelled {
                    self.showToast("暂未找到歌手「\(trimmed)」")
                }
            }
        }
    }

    func applyLyrics(_ doc: LyricsDocument, for songID: String) {
        guard currentLyricsSongID == songID else { return }
        currentLyrics = doc
        currentLyricItems = LyricModel.buildItems(from: doc)
        lyricOffsetSeconds = doc.effectiveOffsetSeconds
        syncLiveActivity(allowStartWhenPaused: isDemoMode)
    }

    @discardableResult
    func chooseLyricsCandidate(songID: String, candidateID: String) async -> Bool {
        guard !isDemoMode, library.signedIn else { return false }
        guard player.network.isOnline else {
            showToast("需要联网才能更换歌词")
            return false
        }
        do {
            let doc = try await library.chooseLyrics(songID, candidateID: candidateID)
            database.saveLyrics(doc, for: songID)
            applyLyrics(doc, for: songID)
            showToast("已更换歌词并记住选择")
            return true
        } catch {
            showToast("更换歌词失败")
            return false
        }
    }

    func adjustLyricOffset(deltaSeconds: Double) {
        guard let songID = currentLyricsSongID else { return }
        let updated = min(30.0, max(-30.0, round((lyricOffsetSeconds + deltaSeconds) * 20) / 20))
        setLyricOffset(seconds: updated, for: songID)
    }

    func resetLyricOffset() {
        guard let songID = currentLyricsSongID else { return }
        let previous = lyricOffsetSeconds
        setLyricOffset(seconds: 0, for: songID)
        showToast("已重置歌词偏移", undoTitle: "撤销") { [weak self] in
            self?.setLyricOffset(seconds: previous, for: songID)
        }
    }

    func setLyricsHidden(for song: Song, hidden: Bool) {
        let songID = song.id
        let prevDoc = (currentLyricsSongID == songID ? currentLyrics : nil) ?? database.cachedLyrics(songID: songID)
        let updatedDoc = LyricsDocument(
            synced: prevDoc?.synced ?? false,
            lines: prevDoc?.lines ?? [],
            from: prevDoc?.from,
            cid: prevDoc?.cid,
            hidden: hidden,
            offsetMS: prevDoc?.offsetMS,
            note: prevDoc?.note
        )
        database.saveLyrics(updatedDoc, for: songID)
        if currentLyricsSongID == songID {
            applyLyrics(updatedDoc, for: songID)
        }
        showToast(hidden ? "已标为纯音乐（隐藏歌词）" : "已恢复歌词显示", undoTitle: "撤销") { [weak self] in
            self?.setLyricsHidden(for: song, hidden: !hidden)
        }
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.setLyricsHidden(songID, hidden: hidden)
            } catch {
                if let prevDoc {
                    self.database.saveLyrics(prevDoc, for: songID)
                    if self.currentLyricsSongID == songID {
                        self.applyLyrics(prevDoc, for: songID)
                    }
                } else {
                    let reverted = LyricsDocument(synced: false, lines: [], from: nil, cid: nil, hidden: false, offsetMS: nil, note: nil)
                    self.database.saveLyrics(reverted, for: songID)
                    if self.currentLyricsSongID == songID {
                        self.currentLyrics = nil
                        self.currentLyricItems = []
                    }
                }
                self.showToast("更新歌词可见性失败")
            }
        }
    }

    // MARK: - Offline Song Art LRU Cache

    private static let songArtOfflineCacheKey = "song_art_offline_cache_v1"
    private static let songArtOfflineCacheMaxEntries = 60

    private func loadSongArtOfflineCacheIfNeeded() {
        guard !didLoadSongArtOfflineCache else { return }
        didLoadSongArtOfflineCache = true
        guard let raw = database.meta(Self.songArtOfflineCacheKey)?.data(using: .utf8),
              let entries = try? JSONDecoder().decode([CachedSongArtEntry].self, from: raw) else { return }
        var map: [String: CachedSongArtEntry] = [:]
        for entry in entries { map[entry.songID] = entry }
        songArtOfflineCache = map
    }

    func cachedSongArt(for songID: String) -> CachedSongArtEntry? {
        loadSongArtOfflineCacheIfNeeded()
        return songArtOfflineCache[songID]
    }

    func saveSongArtOfflineCache(
        songID: String,
        images: [SongArtImage],
        coverImageId: Int?,
        landscapeCoverImageId: Int?,
        portraitCoverImageId: Int?,
        now: Date = Date()
    ) {
        loadSongArtOfflineCacheIfNeeded()
        songArtOfflineCache[songID] = CachedSongArtEntry(
            songID: songID,
            images: images,
            coverImageId: coverImageId,
            landscapeCoverImageId: landscapeCoverImageId,
            portraitCoverImageId: portraitCoverImageId,
            updatedAt: now.timeIntervalSince1970
        )
        let trimmed = Array(
            songArtOfflineCache.values
                .sorted(by: { $0.updatedAt > $1.updatedAt })
                .prefix(Self.songArtOfflineCacheMaxEntries)
        )
        songArtOfflineCache = Dictionary(uniqueKeysWithValues: trimmed.map { ($0.songID, $0) })
        if let data = try? JSONEncoder().encode(trimmed),
           let str = String(data: data, encoding: .utf8) {
            database.setMeta(Self.songArtOfflineCacheKey, value: str)
        }
    }

    // MARK: - Single-Song Memory Plaque & Foreground Read-Only Session Heartbeat

    private static let songMemoryMaxEntries = 60
    private static let musicSessionIDKey = "music_session_uuid_v1"

    func songMemory(for songID: String) -> SongMemoryResponse? {
        songMemoriesByID[songID]
    }

    private func storeSongMemoryLRU(_ memory: SongMemoryResponse) {
        let key = memory.songId
        guard !key.isEmpty else { return }
        songMemoriesByID[key] = memory
        songMemoryOrder.removeAll { $0 == key }
        songMemoryOrder.append(key)
        while songMemoryOrder.count > Self.songMemoryMaxEntries {
            let evicted = songMemoryOrder.removeFirst()
            songMemoriesByID.removeValue(forKey: evicted)
        }
    }

    func ensureSongMemoryLoaded(for song: Song) {
        guard songMemoriesByID[song.id] == nil else { return }
        Task { [weak self] in
            await self?.loadSongMemory(for: song)
        }
    }

    func loadSongMemory(for song: Song, force: Bool = false) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        if !force && songMemoriesByID[song.id] != nil { return }
        guard !songMemoryInFlight.contains(song.id) else { return }
        songMemoryInFlight.insert(song.id)
        defer { songMemoryInFlight.remove(song.id) }
        if let mem = try? await library.songMemory(
            songID: song.id,
            title: song.title,
            artist: song.artist,
            album: song.album
        ) {
            storeSongMemoryLRU(mem)
        }
    }

    @discardableResult
    func saveSongMemoryNote(for song: Song, quote: String) async -> Bool {
        let clean = quote.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return false }
        let clipped = String(clean.prefix(400))
        if isDemoMode {
            let cur = songMemoriesByID[song.id] ?? SongMemoryResponse(songId: song.id, plays: max(1, song.playCount ?? 1))
            let note = SongMemoryNote(id: Int.random(in: 1000...9999), quote: clipped, createdAt: "2026-12-06")
            let updated = SongMemoryResponse(
                songId: song.id,
                plays: cur.plays,
                finished: cur.finished,
                firstPlayed: cur.firstPlayed,
                lastPlayed: cur.lastPlayed,
                band: cur.band,
                whisper: "「\(String(clipped.prefix(24)))」",
                notes: [note] + cur.notes,
                dayEchoes: cur.dayEchoes,
                loreFacts: cur.loreFacts
            )
            storeSongMemoryLRU(updated)
            showToast("已记下这首歌的感受")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能保存歌评笔记")
            return false
        }
        do {
            let res = try await library.addSongNote(
                songID: song.id,
                title: song.title,
                artist: song.artist,
                album: song.album,
                quote: clipped
            )
            guard res.ok == true, res.id != nil || res.duplicate == true else { return false }
            await loadSongMemory(for: song, force: true)
            showToast(res.duplicate == true ? "这句话已经记过了" : "已保存歌曲记忆")
            return true
        } catch {
            // The server can commit before the connection drops. Read before offering a retry.
            await loadSongMemory(for: song, force: true)
            if songMemory(for: song.id)?.notes.contains(where: { $0.quote == clipped }) == true { return true }
            showToast("未确认保存结果，请检查歌曲记忆")
            return false
        }
    }

    @ObservationIgnored private var cachedMusicSessionID: String?

    var persistentMusicSessionID: String {
        if let cached = cachedMusicSessionID {
            return cached
        }
        if let saved = database.meta(Self.musicSessionIDKey)?.lowercased(),
           saved.count == 36,
           UUID(uuidString: saved) != nil {
            cachedMusicSessionID = saved
            return saved
        }
        let fresh = UUID().uuidString.lowercased()
        database.setMeta(Self.musicSessionIDKey, value: fresh)
        cachedMusicSessionID = fresh
        return fresh
    }

    func setAppSceneActive(_ active: Bool) {
        isAppForegroundActive = active
        if active || player.wantsPlayback {
            startMusicSessionHeartbeatIfNeeded()
        } else {
            stopMusicSessionHeartbeat()
        }
    }

    func triggerSessionHeartbeatNowIfActive() {
        guard (isAppForegroundActive || player.wantsPlayback), !isDemoMode, library.signedIn, player.network.isOnline, player.current != nil else {
            stopMusicSessionHeartbeat()
            return
        }
        startMusicSessionHeartbeatIfNeeded()
    }

    func startMusicSessionHeartbeatIfNeeded() {
        sessionHeartbeatTask?.cancel()
        sessionHeartbeatTask = nil
        guard (isAppForegroundActive || player.wantsPlayback), !isDemoMode, library.signedIn, player.network.isOnline, player.current != nil else {
            return
        }
        sessionHeartbeatTask = Task { [weak self] in
            var tickCount = 0
            while !Task.isCancelled {
                guard let self,
                      (self.isAppForegroundActive || self.player.wantsPlayback),
                      !self.isDemoMode,
                      self.library.signedIn,
                      self.player.network.isOnline,
                      self.player.current != nil else {
                    return
                }
                await self.sendMusicSessionHeartbeatOnce()
                // Periodically refresh handoff position while actively playing so other devices take over at the exact second.
                if self.player.wantsPlayback && tickCount > 0 && tickCount % 2 == 0 {
                    await self.pushHandoffSnapshot(pauseOthers: false)
                }
                tickCount &+= 1
                // Keep polling faster while playing (5s foreground, 10s background) for cross-device pause/handoff; slower when paused (20s).
                let interval: Int = self.player.wantsPlayback ? (self.isAppForegroundActive ? 5 : 10) : 20
                try? await Task.sleep(for: .seconds(interval))
            }
        }
    }

    func stopMusicSessionHeartbeat() {
        sessionHeartbeatTask?.cancel()
        sessionHeartbeatTask = nil
    }

    private func sendMusicSessionHeartbeatOnce() async {
        guard (isAppForegroundActive || player.wantsPlayback), !isDemoMode, library.signedIn, player.network.isOnline,
              let song = player.current else { return }
        sessionRevisionCounter += 1
        let statePayload: [String: Any] = [
            "revision": sessionRevisionCounter,
            "status": player.wantsPlayback ? "playing" : "paused",
            "position": player.position,
            "duration": player.duration,
            "volume": Double(player.userVolume),
            "repeat": player.repeatMode.rawValue,
            "song": [
                "id": song.id,
                "title": song.title,
                "artist": song.artist,
                "album": song.album,
                "album_id": song.albumId ?? "",
                "duration": song.knownDuration
            ]
        ]
        guard let commands = try? await library.reportMusicSessionHeartbeat(
            sessionID: persistentMusicSessionID,
            state: statePayload,
            enabled: true
        ), !commands.isEmpty else { return }

        for cmd in commands {
            let (ok, detail) = executeRemoteSessionCommand(cmd)
            try? await library.acknowledgeMusicCommand(
                sessionID: persistentMusicSessionID,
                commandID: cmd.id,
                ok: ok,
                detail: detail
            )
        }
    }

    @discardableResult
    func executeRemoteSessionCommand(_ cmd: MusicSessionCommand) -> (Bool, String) {
        switch cmd.action {
        case "pause":
            if player.wantsPlayback {
                player.pause()
                showToast("已在另一台设备接力播放，本机已暂停")
            }
            return (true, "paused")
        case "resume":
            player.play()
            return (true, "resumed")
        case "next":
            player.next()
            return (true, "next")
        case "previous":
            player.previous()
            return (true, "previous")
        case "seek":
            if let pos = cmd.position, pos.isFinite {
                player.seek(to: pos)
                return (true, "seeked")
            }
            return (false, "missing position")
        case "volume":
            if let vol = cmd.volume, vol.isFinite {
                player.setUserVolume(Float(min(1.0, max(0.0, vol))))
                return (true, "volume")
            }
            return (false, "missing volume")
        case "play":
            if !cmd.songs.isEmpty {
                player.replaceQueue(cmd.songs, at: 0, playSource: "nijika", queuedBy: "nijika")
                return (true, "playing")
            }
            player.play()
            return (true, "playing")
        case "enqueue":
            guard !cmd.songs.isEmpty else { return (false, "empty songs") }
            for s in cmd.songs {
                player.appendToQueue(s.withPlaySource("nijika", queuedBy: "nijika"))
            }
            showToast("已将 \(cmd.songs.count) 首新排曲目加入队列")
            return (true, "enqueued")
        case "play_next":
            guard !cmd.songs.isEmpty else { return (false, "empty songs") }
            for s in cmd.songs.reversed() {
                player.playNext(s, playSource: "nijika", queuedBy: "nijika")
            }
            showToast("已插播 \(cmd.songs.first?.title ?? "曲目")")
            return (true, "play_next")
        case "append_picks":
            guard !cmd.songs.isEmpty else { return (false, "empty picks") }
            let tagged = cmd.songs.map { $0.withPlaySource("nijika", queuedBy: "nijika") }
            if cmd.next == true {
                for s in tagged.reversed() { player.playNext(s, playSource: "nijika", queuedBy: "nijika") }
            } else {
                for s in tagged { player.appendToQueue(s) }
            }
            showToast("已为你排入 \(tagged.count) 首新歌")
            return (true, "appended")
        default:
            return (false, "unsupported action: \(cmd.action)")
        }
    }

    private func applyCachedSongArt(_ entry: CachedSongArtEntry) {
        let landCoverID = entry.landscapeCoverImageId ?? entry.coverImageId
        let portCoverID = entry.portraitCoverImageId
        let portraitList = Self.prioritizingCover(portCoverID, in: entry.images.filter(\.isPortrait))
        let landscapeList = Self.prioritizingCover(landCoverID, in: entry.images.filter { !$0.isPortrait })
        currentPortraitSongArtImages = portraitList
        currentLandscapeSongArtImages = landscapeList
        currentSongArtImages = portraitList + landscapeList
        currentPortraitSongArtCoverID = portCoverID
        currentLandscapeSongArtCoverID = landCoverID
        currentSongArtCoverID = portCoverID ?? landCoverID
    }

    func setLyricOffset(seconds: Double, for songID: String) {
        let clamped = min(30.0, max(-30.0, round(seconds * 20) / 20))
        let ms = Int(round(clamped * 1000))
        let isViewingTarget = (currentLyricsSongID == songID)
        let targetDoc: LyricsDocument? = (isViewingTarget ? currentLyrics : nil) ?? database.cachedLyrics(songID: songID)
        if isViewingTarget {
            lyricOffsetSeconds = clamped
        }
        if let doc = targetDoc {
            let updated = LyricsDocument(synced: doc.synced, lines: doc.lines, from: doc.from, cid: doc.cid,
                                         hidden: doc.hidden, offsetMS: ms, note: doc.note)
            if isViewingTarget {
                currentLyrics = updated
            }
            database.saveLyrics(updated, for: songID)
        }
        if isViewingTarget {
            syncLiveActivity(allowStartWhenPaused: isDemoMode)
        }
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let cid = targetDoc?.cid
        lyricOffsetSyncTask?.cancel()
        lyricOffsetSyncTask = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(300))
            guard !Task.isCancelled else { return }
            _ = try? await self?.library.setLyricOffset(songID, offsetMS: ms, cid: cid)
        }
    }

    func toggleReplayGain() {
        player.replayGainEnabled.toggle()
        database.setMeta("replay_gain", value: player.replayGainEnabled ? "1" : "0")
    }

    func flushScrobbleOutbox() {
        guard !isDemoMode, library.signedIn, player.network.isOnline, scrobbleFlushTask == nil else { return }
        let items = database.pendingScrobbles(limit: 40)
        guard !items.isEmpty else { return }
        scrobbleFlushTask = Task { [weak self] in
            guard let self else { return }
            var consumedAny = false
            defer {
                self.scrobbleFlushTask = nil
                if consumedAny,
                   !self.isDemoMode,
                   self.library.signedIn,
                   self.player.network.isOnline,
                   !self.database.pendingScrobbles(limit: 1).isEmpty {
                    self.flushScrobbleOutbox()
                }
            }
            for item in items {
                var progress = item
                do {
                    if !progress.playRecorded {
                        try await self.library.recordPlay(progress)
                        progress.playRecorded = true
                        self.database.enqueueScrobble(progress)
                    }
                    if progress.shouldScrobbleLibrary {
                        try await self.library.scrobble(progress.song)
                    }
                    self.database.removeScrobble(id: progress.id)
                    consumedAny = true
                } catch MusicHTTPError.status(let code) where (400..<500).contains(code) && ![401, 408, 425, 429].contains(code) {
                    // Permanent client/payload rejection (poison pill): drop from outbox instead of blocking queue forever.
                    self.database.removeScrobble(id: progress.id)
                    consumedAny = true
                } catch {
                    break
                }
            }
        }
    }

    var localHandoffDeviceID: String {
        "\(PlatformDevice.handoffModelName) · \(String(persistentMusicSessionID.prefix(4)))"
    }

    private func handoffKey(_ handoff: HandoffPayload) -> String {
        "\(handoff.device)|\(handoff.song?.id ?? "")|\(handoff.updatedAt ?? "")"
    }

    /// Pure decision gate for whether a remote handoff banner should be shown to the user.
    /// Never prompts while this device is actively playing, never prompts to hand off from itself,
    /// never resurfaces a snapshot older than local playback, and ignores idle 0:00 paused shells.
    nonisolated static func shouldPresentRemoteHandoff(
        _ handoff: HandoffPayload,
        localDeviceID: String,
        localModelName: String,
        isLocalPlaying: Bool,
        localSongID: String?,
        localPosition: Double,
        lastLocalMutationAt: Date,
        dismissedKey: String?,
        now: Date = Date()
    ) -> Bool {
        guard let song = handoff.song, !song.id.isEmpty, !handoff.isStale(now: now) else { return false }
        if isLocalPlaying { return false }
        if handoff.device == localDeviceID { return false }
        let modelPrefix = localModelName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !modelPrefix.isEmpty, handoff.device.lowercased().hasPrefix("\(modelPrefix) · ") {
            return false
        }
        let key = "\(handoff.device)|\(song.id)|\(handoff.updatedAt ?? "")"
        if dismissedKey == key { return false }
        if let updated = HandoffPayload.parseISO8601(handoff.updatedAt), updated <= lastLocalMutationAt {
            return false
        }
        if handoff.status == "paused", handoff.position <= 0.5, localSongID != nil {
            return false
        }
        if let localSongID, localSongID == song.id, abs(handoff.effectivePosition(now: now) - localPosition) < 5.0 {
            return false
        }
        return true
    }

    func checkRemoteHandoff() async {
        guard library.signedIn else { return }
        guard !player.wantsPlayback else {
            remoteHandoff = nil
            return
        }
        guard let handoff = try? await library.handoff(),
              Self.shouldPresentRemoteHandoff(
                handoff,
                localDeviceID: localHandoffDeviceID,
                localModelName: PlatformDevice.handoffModelName,
                isLocalPlaying: player.wantsPlayback,
                localSongID: player.current?.id,
                localPosition: player.position,
                lastLocalMutationAt: lastLocalPlaybackMutationAt,
                dismissedKey: dismissedHandoffKey
              ) else {
            remoteHandoff = nil
            return
        }
        remoteHandoff = handoff
    }

    func dismissRemoteHandoff() {
        if let handoff = remoteHandoff {
            dismissedHandoffKey = handoffKey(handoff)
        }
        remoteHandoff = nil
    }

    func acceptRemoteHandoff() {
        guard let handoff = remoteHandoff else { return }
        dismissedHandoffKey = handoffKey(handoff)
        let compensated = HandoffPayload(
            device: handoff.device,
            song: handoff.song,
            queue: handoff.queue,
            queueIndex: handoff.queueIndex,
            position: handoff.effectivePosition(),
            duration: handoff.duration,
            status: handoff.status,
            repeat: handoff.repeat,
            updatedAt: handoff.updatedAt
        )
        player.restoreFromHandoff(compensated, play: handoff.status == "playing")
        remoteHandoff = nil
        lastLocalPlaybackMutationAt = Date()
        isPlayerPopupOpen = true
        // Immediately notify server so the previous device auto-pauses cleanly.
        Task { [weak self] in
            await self?.pushHandoffSnapshot(pauseOthers: true)
        }
    }

    private func pushHandoffSnapshot(pauseOthers: Bool) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline, player.current != nil else { return }
        // Don't overwrite another device's real progress with an idle 0:00 paused shell on launch.
        if !pauseOthers && !player.wantsPlayback && player.position <= 0.5 && lastLocalPlaybackMutationAt == .distantPast {
            return
        }
        remoteHandoff = nil
        try? await library.saveHandoff(
            device: localHandoffDeviceID,
            song: player.current,
            queue: player.queue.songs,
            queueIndex: player.queue.index,
            position: player.position,
            duration: player.duration,
            playing: player.wantsPlayback,
            repeatMode: player.repeatMode,
            sessionID: persistentMusicSessionID,
            pauseOthers: pauseOthers
        )
    }

    private func scheduleHandoffReport() {
        guard !isDemoMode, library.signedIn, player.network.isOnline, player.current != nil else { return }
        if player.wantsPlayback {
            remoteHandoff = nil
        }
        handoffTask?.cancel()
        handoffTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(1))
            guard !Task.isCancelled, let self else { return }
            await self.pushHandoffSnapshot(pauseOthers: false)
        }
    }

    func recordSearchQuery(_ q: String) {
        let clean = q
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        var list = recentSearches.filter { $0 != clean }
        list.insert(clean, at: 0)
        recentSearches = Array(list.prefix(12))
        database.setMeta("recent_searches", value: recentSearches.joined(separator: "\n"))
    }

    func removeRecentSearch(_ term: String) {
        recentSearches.removeAll { $0 == term }
        database.setMeta("recent_searches", value: recentSearches.joined(separator: "\n"))
    }

    func clearRecentSearches() {
        let previous = recentSearches
        recentSearches = []
        database.setMeta("recent_searches", value: "")
        showToast("已清空最近搜索", undoTitle: "撤销") { [weak self] in
            self?.recentSearches = previous
            self?.database.setMeta("recent_searches", value: previous.joined(separator: "\n"))
        }
    }

    func showToast(_ message: String, undoTitle: String? = nil, undoAction: (() -> Void)? = nil) {
        toastTask?.cancel()
        toast = UndoToast(message: message, undoTitle: undoTitle, undoAction: undoAction)
        toastTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(3.5))
            guard !Task.isCancelled else { return }
            self?.toast = nil
        }
    }

    func handleSongMenuAction(_ action: SongMenuAction, song: Song, fromPlayer: Bool = false) {
        switch action {
        case .playNext:
            player.playNext(song)
            showToast("已设为下一首播放")
        case .appendQueue:
            player.appendToQueue(song)
            showToast("已加入队列末尾")
        case .playSimilar:
            playSimilar(to: song)
        case .toggleFavorite:
            toggleFavorite(song)
        case .addToPlaylist:
            addToPlaylistSong = song
        case .momentMore:
            setSongMoment(song, kind: momentKind(for: song) == .more ? .off : .more)
        case .momentCool:
            setSongMoment(song, kind: momentKind(for: song) == .cool ? .off : .cool)
        case .goToAlbum(let id):
            if fromPlayer {
                isPlayerPopupOpen = false
                router.openFromPlayer(.album(id: id))
            } else {
                router.push(.album(id: id))
            }
        case .goToOnlineAlbum(let provider, let id, let title):
            let kind = provider?.lowercased() == "youtube" ? "ytm-album" : "album"
            let route = AppRoute.onlineCollection(kind: kind, id: id, title: title, provider: provider)
            if fromPlayer {
                isPlayerPopupOpen = false
                router.openFromPlayer(route)
            } else {
                router.push(route)
            }
        case .goToArtist(let id):
            if fromPlayer {
                isPlayerPopupOpen = false
                router.openFromPlayer(.artist(id: id))
            } else {
                router.push(.artist(id: id))
            }
        case .lookupArtist(let name):
            openArtistByName(name, fromPlayer: fromPlayer)
        case .downloadOffline:
            cache.pinDownloads([song])
            showToast("已加入离线下载")
        case .removeOffline:
            cache.removeDownload(songID: song.id)
            showToast("已移除本机下载")
        case .ingestOnline:
            ingestTrack(song)
        case .avoidSong:
            avoidSong(song)
        case .songInfo:
            infoSong = song
        }
    }

    #if DEBUG
    /// A silent track so the Simulator demo really plays: the clock, lyrics and transport all run on the real player.
    private static func demoSilentAudioURL(seconds: Int) -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-demo-silence-\(seconds)s.wav")
        if FileManager.default.fileExists(atPath: url.path) { return url }
        let sampleRate: UInt32 = 8000
        let dataSize = UInt32(seconds) * sampleRate * 2
        var header = Data()
        func append<T: FixedWidthInteger>(_ value: T) {
            withUnsafeBytes(of: value.littleEndian) { header.append(contentsOf: $0) }
        }
        header.append(contentsOf: Array("RIFF".utf8)); append(36 + dataSize)
        header.append(contentsOf: Array("WAVEfmt ".utf8)); append(UInt32(16)); append(UInt16(1)); append(UInt16(1))
        append(sampleRate); append(sampleRate * 2); append(UInt16(2)); append(UInt16(16))
        header.append(contentsOf: Array("data".utf8)); append(dataSize)
        try? (header + Data(count: Int(dataSize))).write(to: url)
        return url
    }

    func activateDemoData() {
        isDemoMode = true
        hasEverSignedIn = true
        let demoSongs: [Song] = [
            Song(id: "d1", title: "花鳥風月", artist: "SEKAI NO OWARI", album: "ENTERTAINMENT", duration: 306, suffix: "flac", bitRate: 980, coverArt: "demo-1", artistId: "ar1", albumId: "al1", track: 1, year: 2012, starred: true, size: 36_000_000, playCount: 42),
            Song(id: "d2", title: "不可思議のカルテ", artist: "桜島麻衣", album: "青春ブタ野郎", duration: 238, suffix: "flac", bitRate: 920, coverArt: "demo-2", artistId: "ar2", albumId: "al2", track: 1, year: 2018, starred: true, size: 28_000_000, playCount: 38),
            Song(id: "d3", title: "ギターと孤独と蒼い惑星", artist: "結束バンド", album: "結束バンド", duration: 229, suffix: "flac", bitRate: 1050, coverArt: "demo-3", artistId: "ar3", albumId: "al3", track: 5, year: 2022, starred: true, size: 31_000_000, playCount: 64),
            Song(id: "d4", title: "忘れじの言の葉", artist: "未来古代楽団", album: "グリムノーツ", duration: 281, suffix: "opus", bitRate: 140, coverArt: "demo-4", artistId: "ar4", albumId: "al4", track: 1, year: 2017, starred: true, size: 5_200_000, playCount: 29),
            Song(id: "d5", title: "過去を喰らう", artist: "花譜", album: "観測α", duration: 244, suffix: "flac", bitRate: 890, coverArt: "demo-5", artistId: "ar5", albumId: "al5", track: 4, year: 2019, starred: false, size: 27_000_000, playCount: 31),
            Song(id: "d6", title: "白春夢", artist: "ヨルシカ", album: "盗作", duration: 261, suffix: "mp3", bitRate: 320, coverArt: "demo-6", artistId: "ar6", albumId: "al6", track: 3, year: 2020, starred: true, size: 10_400_000, playCount: 25)
        ]
        let demoAlbums = demoSongs.enumerated().map { idx, s in
            Album(id: s.albumId!, name: s.album, artist: s.artist, artistId: s.artistId, year: s.year, songCount: 10 - idx, duration: 2400, coverArt: s.coverArt, starred: idx < 3, playCount: s.playCount, played: "2026-12-01", created: "2026-11-2\(idx)")
        }
        let demoArtists = demoSongs.map { s in
            Artist(id: s.artistId!, name: s.artist, albumCount: 3, coverArt: s.coverArt, starred: true)
        }
        let demoPlaylists = [
            Playlist(id: "pl1", name: "深夜散步", songCount: 6, duration: 1559, coverArt: "demo-1", comment: "", songIds: demoSongs.map(\.id)),
            Playlist(id: "pl2", name: "下北泽 Livehouse", songCount: 3, duration: 711, coverArt: "demo-3", comment: "", songIds: ["d3", "d5", "d6"])
        ]
        try? database.replaceCatalog(CatalogSnapshot(version: "demo", songs: demoSongs, albums: demoAlbums, artists: demoArtists, playlists: demoPlaylists))
        reloadFromDatabase()
        pinnedItems = [
            PinnedItem(kind: .album, itemID: "al6", title: "盗作", subtitle: "ヨルシカ", coverID: "demo-6"),
            PinnedItem(kind: .playlist, itemID: "pl1", title: "深夜散步", subtitle: "歌单 · 6 首", coverID: "demo-1"),
            PinnedItem(kind: .album, itemID: "al3", title: "結束バンド", subtitle: "結束バンド", coverID: "demo-3")
        ]
        radioStations = [
            RadioStation(id: "personal", title: "私人电台", kind: "personal", tag: "日常混音", style: "balanced", covers: ["demo-1"]),
            RadioStation(id: "t1", title: "常听顺耳", kind: "theme", tag: "熟悉", style: "familiar", covers: ["demo-2"]),
            RadioStation(id: "t2", title: "新歌雷达", kind: "theme", tag: "发现", style: "explore", covers: ["demo-3"]),
            RadioStation(id: "t3", title: "神椿与翻唱", kind: "theme", tag: "ACG", style: "balanced", covers: ["demo-5"]),
            RadioStation(id: "t4", title: "乐队与轻快", kind: "theme", tag: "摇滚", style: "balanced", covers: ["demo-3"]),
            RadioStation(id: "t5", title: "深夜静听", kind: "theme", tag: "夜晚", style: "familiar", covers: ["demo-4"]),
            RadioStation(id: "t6", title: "日语女声", kind: "theme", tag: "人声", style: "balanced", covers: ["demo-6"])
        ]
        dailyPick = DailyPick(date: "2026-12-01", title: "今日精选", note: "冬日深夜与微凉吉他的交错", songs: demoSongs)
        freshDiscoverSongs = Array(demoSongs.reversed())
        radioStations = [
            RadioStation(id: "personal", title: "私人电台", kind: "personal", tag: "无限续播", style: "balanced", covers: ["demo-1", "demo-2", "demo-3", "demo-4"]),
            RadioStation(id: "night-jp", title: "深夜日系独处", kind: "mood", tag: "静谧女声", style: "explore", covers: ["demo-4", "demo-5", "demo-6"]),
            RadioStation(id: "guitar-rock", title: "下北泽吉他摇滚", kind: "genre", tag: "高能乐队", style: "familiar", covers: ["demo-3", "demo-1", "demo-2"])
        ]
        broughtResponse = BroughtResponse(
            on: true, available: true, left: 2,
            songs: [
                BroughtSong(id: 1, ref: "netease:1", title: "春を告げる", artist: "yama", why: "和你最近常听的深夜疾走日系女声气场很合", status: "in_library", libraryId: "d2", day: "2026-12-01"),
                BroughtSong(id: 2, ref: "netease:2", title: "夜に駆ける", artist: "YOASOBI", why: "清透钢琴配律动贝斯，适合通勤切换节奏", status: "in_library", libraryId: "d3", day: "2026-12-01")
            ]
        )
        audioSimilarSeedTitle = demoSongs[0].title
        audioSimilarSongs = Array(demoSongs.dropFirst())
        ytmHome = OnlinePageBucket(
            title: "YouTube Music",
            sections: [
                OnlinePageSection(title: "为你精选的日系翻唱与现场", tracks: Array(demoSongs.prefix(4))),
                OnlinePageSection(title: "YouTube Music 推荐合集", items: [
                    OnlineCard(id: "ytm:mix-1", title: "J-Rock Live Sessions", subtitle: "YouTube Music", coverArt: "demo-3", provider: "youtube"),
                    OnlineCard(id: "ytm:mix-2", title: "Vocaloid & 歌い手精选", subtitle: "YouTube Music", coverArt: "demo-5", provider: "youtube")
                ])
            ]
        )
        songArtSettings = SongArtSettingsResponse(
            subject: "cast",
            style: "auto",
            styleFixed: "film",
            styleCatalog: SongArtStyleFamily.allDefaultCatalog,
            stylePool: ["film", "bonnard", "pencil", "shinhanga", "xilmo", "oil"],
            favoriteStyles: ["film", "bonnard", "pencil", "cel90s"],
            castCatalog: SongArtCastCatalog.fallbackDemo,
            autoFavorites: true,
            autoAll: false,
            autoAfter: 10,
            everywhere: true,
            keep: false,
            moment: false,
            albumReuse: false,
            cast: ["kessoku": nil],
            count: "auto",
            favorites: ["伊地知虹夏", "後藤ひとり"]
        )
        onlineHome = OnlineHomeResponse(
            available: true,
            accounts: ["netease": OnlineAccountState(loggedIn: true, nickname: "箱庭云音")],
            daily: OnlinePageBucket(title: "网易云每日推荐", tracks: demoSongs),
            fm: OnlinePageBucket(title: "网易云私人漫游", tracks: Array(demoSongs.reversed())),
            myPlaylists: OnlinePageBucket(items: [
                OnlineCard(id: "ne-pl-1", title: "深夜日系独处", subtitle: "网易云 · 48 首", coverArt: "demo-4", provider: "netease", songCount: 48),
                OnlineCard(id: "ne-pl-2", title: "下北泽吉他摇滚", subtitle: "网易云 · 32 首", coverArt: "demo-3", provider: "netease", songCount: 32)
            ]),
            playlists: OnlinePageBucket(items: [
                OnlineCard(id: "ne-rec-1", title: "日系女声 · 清透与治愈", subtitle: "网易云精选", coverArt: "demo-2", provider: "netease", songCount: 40),
                OnlineCard(id: "ne-rec-2", title: "神椿虚拟歌姬精选集", subtitle: "网易云精选", coverArt: "demo-5", provider: "netease", songCount: 36),
                OnlineCard(id: "ne-rec-3", title: "2026 日本独立乐队新声", subtitle: "网易云精选", coverArt: "demo-6", provider: "netease", songCount: 28)
            ]),
            newAlbums: OnlinePageBucket(items: [
                OnlineCard(id: "ne-alb-1", title: "盗作（新编版）", artist: "ヨルシカ", coverArt: "demo-6", provider: "netease"),
                OnlineCard(id: "ne-alb-2", title: "観測γ", artist: "花譜", coverArt: "demo-5", provider: "netease")
            ]),
            newSongs: OnlinePageBucket(tracks: Array(demoSongs.reversed()))
        )
        neteaseFMSongs = Array(demoSongs.reversed())
        historyEntries = demoSongs.enumerated().map { idx, s in
            HistoryEntry(songID: s.id, title: s.title, artist: s.artist, album: s.album, albumId: s.albumId,
                         duration: s.duration, at: "2026-12-01T14:\(String(format: "%02d", 50 - idx * 6)):00Z")
        }
        tasteProfile = MusicTasteResponse(
            days: 30,
            counts: .init(plays: 342, finished: 289, skipped: 28, partial: 25),
            topArtists: [
                .init(artist: "結束バンド", minutes: 412, finished: 64),
                .init(artist: "ヨルシカ", minutes: 328, finished: 51),
                .init(artist: "SEKAI NO OWARI", minutes: 245, finished: 42),
                .init(artist: "花譜", minutes: 190, finished: 31)
            ],
            onRepeat: [
                .init(songId: "d3", title: "ギターと孤独と蒼い惑星", artist: "結束バンド", finished: 14),
                .init(songId: "d1", title: "花鳥風月", artist: "SEKAI NO OWARI", finished: 11),
                .init(songId: "d6", title: "白春夢", artist: "ヨルシカ", finished: 9)
            ],
            byTime: [
                "深夜": ["ヨルシカ", "未来古代楽団"],
                "早上": ["結束バンド", "SEKAI NO OWARI"],
                "晚上": ["花譜", "ヨルシカ"]
            ]
        )
        autoContinueEnabled = true
        remoteHandoff = HandoffPayload(device: "MacBook Pro", song: demoSongs[2], queue: demoSongs, queueIndex: 2, position: 94, duration: 229, status: "paused", repeat: "off", updatedAt: "2026-12-01T12:00:00Z")
        let demoAudio = Self.demoSilentAudioURL(seconds: 306)
        player.localResolve = { _, network in
            StreamTarget(url: demoAudio, source: .local, variant: .apple, profile: network.profile, resolutionMS: 0)
        }
        player.restoreFromHandoff(HandoffPayload(device: "demo", song: demoSongs[0], queue: demoSongs, queueIndex: 0, position: 84, duration: 306, status: "paused", repeat: "off", updatedAt: nil), play: false)
        let demoImg = PlatformGraphics.renderImage(size: CGSize(width: 256, height: 256)) { cg in
            let colors = [PlatformColor(red: 0.16, green: 0.25, blue: 0.39, alpha: 1).cgColor,
                          PlatformColor(red: 0.35, green: 0.23, blue: 0.20, alpha: 1).cgColor] as CFArray
            if let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 1]) {
                cg.drawLinearGradient(grad, start: .zero, end: CGPoint(x: 256, y: 256), options: [])
            }
            cg.setFillColor(red: 0.90, green: 0.83, blue: 0.68, alpha: 0.9)
            cg.fillEllipse(in: CGRect(x: 132, y: 52, width: 80, height: 80))
        }
        player.setDemoArtwork(demoImg)
        currentLyricsSongID = demoSongs[0].id
        let demoDoc = LyricsDocument(
            synced: true,
            lines: [
                LyricLinePayload(t: 500, text: "作词：Fukase", sub: nil, d: 3000, duet: nil),
                LyricLinePayload(t: 9000, text: "夜の空に浮かぶ星を数えて", sub: "数着浮在夜空中的星辰", d: 4200, duet: nil),
                LyricLinePayload(t: 13600, text: "君と歩いた帰り道を思い出す", sub: "想起与你并肩走过的归途", d: 4300, duet: nil),
                LyricLinePayload(t: 18200, text: "小さな手のひら", sub: "小小的掌心", d: 2100, duet: nil),
                LyricLinePayload(t: 20500, text: "こぼれた涙", sub: "滑落的泪水", d: 2000, duet: nil),
                LyricLinePayload(t: 22700, text: "風に溶けてゆく", sub: "渐渐融进风里", d: 3400, duet: nil),
                LyricLinePayload(t: 26400, text: "いつか見た夢の続きを今でも探している僕らは", sub: "我们至今仍在寻找曾经梦见的后续", d: 6200, duet: nil),
                LyricLinePayload(t: 33000, text: "言葉にできない想いを", sub: "把无法言说的心绪", d: 3600, duet: nil),
                LyricLinePayload(t: 36900, text: "歌に乗せて届けよう", sub: "乘着歌声送达吧", d: 4100, duet: nil),
                LyricLinePayload(t: 52000, text: "春の匂い 夏の光", sub: "春的气息 夏的光亮", d: 3800, duet: nil),
                LyricLinePayload(t: 56000, text: "秋の夕暮れ 冬の静けさ", sub: "秋的黄昏 冬的寂静", d: 4400, duet: nil),
                LyricLinePayload(t: 60600, text: "巡る", sub: "流转", d: 1200, duet: nil),
                LyricLinePayload(t: 62000, text: "巡る", sub: "流转", d: 1200, duet: nil),
                LyricLinePayload(t: 63400, text: "世界は巡る", sub: "世界在流转", d: 3000, duet: nil),
                LyricLinePayload(t: 66800, text: "何度でも君に出会うために", sub: "只为一次次与你相遇", d: 5600, duet: nil),
                LyricLinePayload(t: 72800, text: "同じ空を見上げている", sub: "仰望着同一片天空", d: 4600, duet: nil),
                LyricLinePayload(t: 78000, text: "花鳥風月 移りゆく季節の中で", sub: "花鸟风月 在流转的四季之中", d: 9000, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 380, text: "花"),
                    LyricWord(offsetMS: 380, durationMS: 380, text: "鳥"),
                    LyricWord(offsetMS: 760, durationMS: 420, text: "風"),
                    LyricWord(offsetMS: 1180, durationMS: 620, text: "月 "),
                    LyricWord(offsetMS: 2050, durationMS: 420, text: "移"),
                    LyricWord(offsetMS: 2470, durationMS: 360, text: "り"),
                    LyricWord(offsetMS: 2830, durationMS: 440, text: "ゆ"),
                    LyricWord(offsetMS: 3270, durationMS: 530, text: "く"),
                    LyricWord(offsetMS: 4100, durationMS: 520, text: "季"),
                    LyricWord(offsetMS: 4620, durationMS: 580, text: "節"),
                    LyricWord(offsetMS: 5200, durationMS: 450, text: "の"),
                    LyricWord(offsetMS: 5650, durationMS: 700, text: "中"),
                    LyricWord(offsetMS: 6350, durationMS: 2100, text: "で")
                ]),
                LyricLinePayload(t: 88000, text: "変わらない光を胸に抱きしめて", sub: "将永恒不变的光芒紧拥在怀里", d: 5200, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 210, text: "変"),
                    LyricWord(offsetMS: 210, durationMS: 190, text: "わ"),
                    LyricWord(offsetMS: 400, durationMS: 190, text: "ら"),
                    LyricWord(offsetMS: 590, durationMS: 220, text: "な"),
                    LyricWord(offsetMS: 810, durationMS: 230, text: "い"),
                    LyricWord(offsetMS: 1040, durationMS: 460, text: "光"),
                    LyricWord(offsetMS: 1500, durationMS: 300, text: "を"),
                    LyricWord(offsetMS: 2180, durationMS: 380, text: "胸"),
                    LyricWord(offsetMS: 2560, durationMS: 240, text: "に"),
                    LyricWord(offsetMS: 2980, durationMS: 320, text: "抱"),
                    LyricWord(offsetMS: 3300, durationMS: 260, text: "き"),
                    LyricWord(offsetMS: 3560, durationMS: 280, text: "し"),
                    LyricWord(offsetMS: 3840, durationMS: 320, text: "め"),
                    LyricWord(offsetMS: 4160, durationMS: 920, text: "て")
                ]),
                LyricLinePayload(t: 93600, text: "遠く離れても声は届くから", sub: "纵使相隔遥远 声音依然能够抵达", d: 5000, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 360, text: "遠"),
                    LyricWord(offsetMS: 360, durationMS: 280, text: "く"),
                    LyricWord(offsetMS: 640, durationMS: 340, text: "離"),
                    LyricWord(offsetMS: 980, durationMS: 260, text: "れ"),
                    LyricWord(offsetMS: 1240, durationMS: 280, text: "て"),
                    LyricWord(offsetMS: 1520, durationMS: 340, text: "も"),
                    LyricWord(offsetMS: 2340, durationMS: 460, text: "声"),
                    LyricWord(offsetMS: 2800, durationMS: 280, text: "は"),
                    LyricWord(offsetMS: 3080, durationMS: 420, text: "届"),
                    LyricWord(offsetMS: 3500, durationMS: 300, text: "く"),
                    LyricWord(offsetMS: 3800, durationMS: 980, text: "から")
                ]),
                LyricLinePayload(t: 99000, text: "また同じ場所で笑い合える日まで", sub: "直到再次于同一处相视而笑的那一天", d: 6000, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 180, text: "ま"),
                    LyricWord(offsetMS: 180, durationMS: 180, text: "た"),
                    LyricWord(offsetMS: 360, durationMS: 240, text: "同"),
                    LyricWord(offsetMS: 600, durationMS: 200, text: "じ"),
                    LyricWord(offsetMS: 800, durationMS: 260, text: "場"),
                    LyricWord(offsetMS: 1060, durationMS: 260, text: "所"),
                    LyricWord(offsetMS: 1320, durationMS: 280, text: "で"),
                    LyricWord(offsetMS: 1920, durationMS: 340, text: "笑"),
                    LyricWord(offsetMS: 2260, durationMS: 240, text: "い"),
                    LyricWord(offsetMS: 2500, durationMS: 320, text: "合"),
                    LyricWord(offsetMS: 2820, durationMS: 260, text: "え"),
                    LyricWord(offsetMS: 3080, durationMS: 300, text: "る"),
                    LyricWord(offsetMS: 3520, durationMS: 540, text: "日"),
                    LyricWord(offsetMS: 4060, durationMS: 1600, text: "まで")
                ]),
                LyricLinePayload(t: 105400, text: "ありがとう", sub: "谢谢你", d: 2400, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 260, text: "あ"),
                    LyricWord(offsetMS: 260, durationMS: 240, text: "り"),
                    LyricWord(offsetMS: 500, durationMS: 280, text: "が"),
                    LyricWord(offsetMS: 780, durationMS: 320, text: "と"),
                    LyricWord(offsetMS: 1100, durationMS: 1150, text: "う")
                ]),
                LyricLinePayload(t: 108200, text: "さよならは言わないよ", sub: "不会说再见", d: 4000, duet: nil, w: [
                    LyricWord(offsetMS: 0, durationMS: 220, text: "さ"),
                    LyricWord(offsetMS: 220, durationMS: 220, text: "よ"),
                    LyricWord(offsetMS: 440, durationMS: 220, text: "な"),
                    LyricWord(offsetMS: 660, durationMS: 240, text: "ら"),
                    LyricWord(offsetMS: 900, durationMS: 320, text: "は"),
                    LyricWord(offsetMS: 1580, durationMS: 380, text: "言"),
                    LyricWord(offsetMS: 1960, durationMS: 280, text: "わ"),
                    LyricWord(offsetMS: 2240, durationMS: 280, text: "な"),
                    LyricWord(offsetMS: 2520, durationMS: 280, text: "い"),
                    LyricWord(offsetMS: 2800, durationMS: 1050, text: "よ")
                ]),
                LyricLinePayload(t: 126000, text: "夜の空に浮かぶ星を数えて", sub: "数着浮在夜空中的星辰", d: 4200, duet: nil),
                LyricLinePayload(t: 130600, text: "君と歩いた帰り道を思い出す", sub: "想起与你并肩走过的归途", d: 4300, duet: nil),
                LyricLinePayload(t: 135200, text: "小さな手のひら", sub: "小小的掌心", d: 2100, duet: nil),
                LyricLinePayload(t: 137500, text: "こぼれた涙", sub: "滑落的泪水", d: 2000, duet: nil),
                LyricLinePayload(t: 139700, text: "風に溶けてゆく", sub: "渐渐融进风里", d: 3400, duet: nil)
            ],
            from: "demo", cid: "demo-1", hidden: false, offsetMS: 0, note: nil
        )
        applyLyrics(demoDoc, for: demoSongs[0].id)
        // Seed 2 local portrait artworks (one narrow 540x1200 + one 1024x1536) for Simulator visual verification
        // of full-bleed aspect-fill, horizontal paging, framing adjust, and multi-mode lyrics.
        let demoArtDir = FileManager.default.temporaryDirectory.appendingPathComponent("yinqi-demo-arts", isDirectory: true)
        try? FileManager.default.createDirectory(at: demoArtDir, withIntermediateDirectories: true)
        func makeDemoArtFile(name: String, size: CGSize, top: PlatformColor, mid: PlatformColor, bot: PlatformColor, moon: CGRect, brightPaper: Bool = false) -> URL {
            let url = demoArtDir.appendingPathComponent(name)
            let img = PlatformGraphics.renderImage(size: size) { cg in
                let colors = [top.cgColor, mid.cgColor, bot.cgColor] as CFArray
                if let g = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0, 0.56, 1]) {
                    cg.drawLinearGradient(g, start: .zero, end: CGPoint(x: 0, y: size.height), options: [])
                }
                if brightPaper {
                    // Calm bright cream watercolor sky on upper half + detailed silhouette hills on lower half to verify auto charcoal-ink flip.
                    cg.setFillColor(red: 0.20, green: 0.25, blue: 0.24, alpha: 0.88)
                    let hill = CGMutablePath()
                    hill.move(to: CGPoint(x: 0, y: size.height * 0.64))
                    hill.addCurve(
                        to: CGPoint(x: size.width, y: size.height * 0.58),
                        control1: CGPoint(x: size.width * 0.34, y: size.height * 0.52),
                        control2: CGPoint(x: size.width * 0.68, y: size.height * 0.70)
                    )
                    hill.addLine(to: CGPoint(x: size.width, y: size.height))
                    hill.addLine(to: CGPoint(x: 0, y: size.height))
                    hill.closeSubpath()
                    cg.addPath(hill)
                    cg.fillPath()
                    cg.setFillColor(red: 0.92, green: 0.54, blue: 0.38, alpha: 0.82)
                    cg.fillEllipse(in: moon)
                } else {
                    cg.setFillColor(red: 0.96, green: 0.86, blue: 0.68, alpha: 0.92)
                    cg.fillEllipse(in: moon)
                }
            }
            if let data = img.pngDataCompat() { try? data.write(to: url) }
            return url
        }
        let art1URL = makeDemoArtFile(
            name: "demo_narrow_540x1200.png",
            size: CGSize(width: 540, height: 1200),
            top: PlatformColor(red: 0.14, green: 0.21, blue: 0.36, alpha: 1),
            mid: PlatformColor(red: 0.45, green: 0.32, blue: 0.38, alpha: 1),
            bot: PlatformColor(red: 0.16, green: 0.14, blue: 0.18, alpha: 1),
            moon: CGRect(x: 310, y: 210, width: 120, height: 120)
        )
        let art2URL = makeDemoArtFile(
            name: "demo_poster_1024x1536.png",
            size: CGSize(width: 1024, height: 1536),
            top: PlatformColor(red: 0.95, green: 0.93, blue: 0.89, alpha: 1),
            mid: PlatformColor(red: 0.91, green: 0.87, blue: 0.81, alpha: 1),
            bot: PlatformColor(red: 0.22, green: 0.25, blue: 0.24, alpha: 1),
            moon: CGRect(x: 680, y: 780, width: 180, height: 180),
            brightPaper: true
        )
        currentSongArtSongID = demoSongs[0].id
        configureDemoSongArtFixture(songs: demoSongs, fallbackDarkURL: art1URL, fallbackLightURL: art2URL)
        storeSongMemoryLRU(SongMemoryResponse(
            songId: demoSongs[0].id,
            plays: 42,
            finished: 38,
            firstPlayed: "2026-08-14",
            lastPlayed: "2026-12-06",
            band: "深夜",
            whisper: "2026-11-28 · 下北泽街角反光镜",
            notes: [SongMemoryNote(id: 801, quote: "前奏弦乐进来那两拍总是会安静下来", createdAt: "2026-11-28T23:12:00Z")],
            dayEchoes: [SongMemoryDayEcho(date: "2026-11-28", plays: 6, place: "下北泽 SHELTER", summary: "散步回家路上反复听完，微凉风里很安静。")],
            loreFacts: ["收录于 SEKAI NO OWARI 2012 年专辑《ENTERTAINMENT》，现场安可高频曲目。"]
        ))
        storeSongMemoryLRU(SongMemoryResponse(
            songId: demoSongs[2].id,
            plays: 64,
            finished: 59,
            firstPlayed: "2026-06-03",
            lastPlayed: "2026-12-05",
            band: "晚上",
            whisper: "「前奏失真吉他太利落了」",
            notes: [SongMemoryNote(id: 802, quote: "前奏失真吉他太利落了", createdAt: "2026-12-02T20:30:00Z")],
            dayEchoes: [],
            loreFacts: ["《孤独摇滚！》第五话 Live 曲，结束乐队初舞台代表作。"]
        ))
        liveActivity.updateArtworkIfNeeded(demoImg, forSongID: player.current?.id) { [weak self] in
            self?.syncLiveActivity(allowStartWhenPaused: true)
        }
        syncLiveActivity(allowStartWhenPaused: true)
    }
    #endif
}

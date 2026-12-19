import AuthenticationServices
import Nuke
import Observation
import Security
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

enum LoginStage: String, Encodable, Sendable {
    case options, passkey, verify, keychain
}

struct LoginFailure: Encodable, Sendable {
    let time = Date()
    let event = ProbeEvent.loginError
    let stage: LoginStage
    let domain: String
    let code: Int
    let localizedDescription: String?
    let localizedFailureReason: String?

    init?(stage: LoginStage, error: Error) {
        let value = error as NSError
        if stage == .passkey, value.domain == ASAuthorizationError.errorDomain,
           value.code == ASAuthorizationError.Code.canceled.rawValue {
            return nil
        }
        self.stage = stage
        switch value.domain {
        case NSURLErrorDomain, NSPOSIXErrorDomain, NSOSStatusErrorDomain, NSCocoaErrorDomain,
             ASAuthorizationError.errorDomain, "AVFoundationErrorDomain", "CoreMediaErrorDomain",
             "AVFAudioErrorDomain", MusicHTTPError.errorDomain, PlaybackError.errorDomain:
            domain = value.domain
        default:
            domain = "other"
        }
        code = value.code
        let safePasskey = stage == .passkey && value.domain == ASAuthorizationError.errorDomain
        localizedDescription = safePasskey ? value.localizedDescription : nil
        localizedFailureReason = safePasskey ? value.userInfo[NSLocalizedFailureReasonErrorKey] as? String : nil
    }

    var message: String {
        if domain == NSURLErrorDomain { return "连接失败，请重试" }
        return switch stage {
        case .passkey, .verify: "通行密钥验证失败，请重试"
        case .options, .keychain: "连接失败，请重试"
        }
    }
}

enum LoginResult {
    case signedIn
    case cancelled
    case failed(LoginFailure)

    init(stage: LoginStage, error: Error) {
        if let failure = LoginFailure(stage: stage, error: error) {
            self = .failed(failure)
        } else {
            self = .cancelled
        }
    }

    var didSignIn: Bool {
        if case .signedIn = self { return true }
        return false
    }
}

@MainActor
@Observable
final class MusicLibrary {
    let http = MusicHTTP()
    private let log: ProbeLog
    private var token: String?
    private var generation = 0
    @ObservationIgnored var onExpired: (() -> Void)?
    @ObservationIgnored var onSignedOut: (() -> Void)?
    @ObservationIgnored let imagePipeline: ImagePipeline

    var signedIn: Bool { token != nil }
    private(set) var needsReauth = false
    private(set) var isSigningIn = false
    private(set) var signInFailure: LoginFailure?
    var currentToken: String? { token }

    init(log: ProbeLog) {
        self.log = log
        let restoredToken = SessionKeychain.load()
        token = restoredToken
        let tokenBox = TokenBox(restoredToken)
        self.tokenBox = tokenBox
        let dataLoader = AuthenticatedDataLoader(server: http.server, tokenBox: tokenBox)
        let dataCache = try? DataCache(name: "org.hakoniwa.yinqi.covers")
        dataCache?.sizeLimit = 256 * 1024 * 1024
        var config = ImagePipeline.Configuration()
        config.dataLoader = dataLoader
        config.dataCache = dataCache
        config.dataCachePolicy = .automatic
        config.isDecompressionEnabled = true
        self.imagePipeline = ImagePipeline(configuration: config)
    }

    @ObservationIgnored private let tokenBox: TokenBox

    func signIn() async -> LoginResult {
        guard !isSigningIn else { return .cancelled }
        isSigningIn = true
        signInFailure = nil
        defer { isSigningIn = false }
        var stage = LoginStage.options
        do {
            let options = try await http.loginOptions()
            guard let host = http.server.host, let challenge = Base64URL.decode(options.options.challenge) else {
                throw MusicHTTPError.invalidResponse
            }
            stage = .passkey
            #if canImport(UIKit)
            let scene = UIApplication.shared.connectedScenes
                .compactMap { $0 as? UIWindowScene }
                .first { $0.activationState == .foregroundActive }
            guard let anchor = scene?.keyWindow ?? scene?.windows.first else { throw MusicHTTPError.invalidResponse }
            #elseif canImport(AppKit)
            guard let anchor = NSApplication.shared.keyWindow ?? NSApplication.shared.windows.first else {
                throw MusicHTTPError.invalidResponse
            }
            #endif
            let credential = try await PasskeySigner(anchor: anchor).sign(host: host, challenge: challenge)
            stage = .verify
            let verified = try await http.verify(challengeID: options.challenge_id, credential: credential)
            stage = .keychain
            try SessionKeychain.save(verified)
            token = verified
            tokenBox.set(verified)
            needsReauth = false
            generation += 1
            return .signedIn
        } catch {
            let result = LoginResult(stage: stage, error: error)
            if case let .failed(failure) = result {
                signInFailure = failure
                log.appendLoginFailure(failure)
            }
            return result
        }
    }

    func signOut() {
        let oldToken = token
        token = nil
        tokenBox.set(nil)
        needsReauth = false
        generation += 1
        SessionKeychain.clear()
        onSignedOut?()
        if let oldToken, !oldToken.isEmpty {
            let client = http
            Task.detached(priority: .utility) {
                await client.logout(token: oldToken)
            }
        }
    }

    func songs(offset: Int, seed: Int) async throws -> SongPage {
        try await authenticated { try await http.songs(offset: offset, seed: seed, token: $0) }
    }

    func catalog(etag: String?) async throws -> CatalogSnapshot? {
        try await authenticated { try await http.catalog(etag: etag, token: $0) }
    }

    func radioStations() async throws -> RadioStationsResponse {
        try await authenticated { try await http.radioStations(token: $0) }
    }

    func radioNext(station: String, style: String?, exclude: [String], excludeSongs: [[String: String]] = [],
                   now: Song?, count: Int = 12, refresh: Bool = false, promptSpecJSON: Data? = nil) async throws -> RadioBatchResponse {
        try await authenticated {
            try await http.radioNext(station: station, style: style, exclude: exclude, excludeSongs: excludeSongs,
                                     now: now, count: count, refresh: refresh, promptSpecJSON: promptSpecJSON, token: $0)
        }
    }

    func radioFeedback(station: String, style: String?, song: Song, action: String = "dislike", exclude: [String],
                       excludeSongs: [[String: String]] = [], promptSpecJSON: Data? = nil) async throws -> RadioBatchResponse {
        try await authenticated {
            try await http.radioFeedback(station: station, style: style, song: song, action: action, exclude: exclude,
                                         excludeSongs: excludeSongs, promptSpecJSON: promptSpecJSON, token: $0)
        }
    }

    func musicMoments() async throws -> MusicMomentsResponse {
        try await authenticated { try await http.musicMoments(token: $0) }
    }

    func setMusicMoment(song: Song, kind: MusicMomentKind) async throws -> MusicMomentSetResponse {
        try await authenticated { try await http.setMusicMoment(song: song, kind: kind, token: $0) }
    }

    func reportRecPresented(items: [RecPresentedItem]) async throws -> RecPresentedResponse {
        try await authenticated { try await http.reportRecPresented(items: items, token: $0) }
    }

    func avoidSong(_ song: Song, on: Bool = true) async throws {
        try await authenticated { try await http.avoidSong(song, on: on, token: $0) }
    }

    func forYou(refresh: Bool = false) async throws -> ForYouResponse {
        try await authenticated { try await http.forYou(refresh: refresh, token: $0) }
    }

    func refreshDailyPick(again: Bool = true, fast: Bool = true) async throws -> DailyPickRefreshResponse {
        try await authenticated { try await http.refreshDailyPick(again: again, fast: fast, token: $0) }
    }

    func setRecStyle(_ style: String) async throws {
        try await authenticated { try await http.setRecStyle(style, token: $0) }
    }

    func star(_ id: String, on: Bool, kind: String = "song", title: String? = nil, artist: String? = nil, duration: Double? = nil) async throws {
        try await authenticated { try await http.star(id, on: on, kind: kind, title: title, artist: artist, duration: duration, token: $0) }
    }

    func scrobble(_ id: String) async throws {
        try await authenticated { try await http.scrobble(id, token: $0) }
    }

    func scrobble(_ song: Song) async throws {
        try await authenticated { try await http.scrobble(song, token: $0) }
    }

    func recordPlay(_ item: ScrobbleOutboxItem) async throws {
        try await authenticated { try await http.recordPlay(item, token: $0) }
    }

    func lyrics(_ songID: String, refresh: Bool = false) async throws -> LyricsDocument {
        try await authenticated { try await http.lyrics(songID, refresh: refresh, token: $0) }
    }

    func lyricCandidates(_ songID: String, title: String = "", artist: String = "") async throws -> [LyricCandidate] {
        try await authenticated { try await http.lyricCandidates(songID, title: title, artist: artist, token: $0) }
    }

    func checkLyricCandidates(_ songID: String, title: String = "", artist: String = "") async throws -> LyricCandidateCheckResponse {
        try await authenticated { try await http.checkLyricCandidates(songID, title: title, artist: artist, token: $0) }
    }

    func prewarmOnline(_ songID: String) async throws -> Bool {
        try await authenticated { try await http.prewarmOnline(songID, token: $0) }
    }

    func chooseLyrics(_ songID: String, candidateID: String) async throws -> LyricsDocument {
        try await authenticated { try await http.chooseLyrics(songID, candidateID: candidateID, token: $0) }
    }

    func setLyricOffset(_ songID: String, offsetMS: Int, cid: String?) async throws {
        try await authenticated { try await http.setLyricOffset(songID, offsetMS: offsetMS, cid: cid, token: $0) }
    }

    func setLyricsHidden(_ songID: String, hidden: Bool) async throws {
        try await authenticated { try await http.setLyricsHidden(songID, hidden: hidden, token: $0) }
    }

    func onlineSearch(_ query: String, sources: String = "all") async throws -> OnlineSearchResponse {
        try await authenticated { try await http.onlineSearch(query, sources: sources, token: $0) }
    }

    func ingestSubmit(song: Song, force: Bool = false, playlistID: String? = nil) async throws -> IngestSubmitResponse {
        try await authenticated { try await http.ingestSubmit(song: song, force: force, playlistID: playlistID, token: $0) }
    }

    func retryIngestJob(_ job: IngestJob, resetSource: Bool = false) async throws {
        try await authenticated { try await http.retryIngestJob(job, resetSource: resetSource, token: $0) }
    }

    func controlIngestJob(_ job: IngestJob, action: IngestJobControlAction, reason: String = "") async throws {
        try await authenticated { try await http.controlIngestJob(job, action: action, reason: reason, token: $0) }
    }

    func sayAbout(songID: String) async throws -> MusicSayResponse {
        try await authenticated { try await http.sayAbout(songID: songID, token: $0) }
    }

    func ingestJobs(limit: Int = 80) async throws -> IngestJobsResponse {
        try await authenticated { try await http.ingestJobs(limit: limit, token: $0) }
    }

    func artistPage(_ id: String) async throws -> MergedArtistResponse {
        try await authenticated { try await http.artistPage(id, token: $0) }
    }

    func artistOnline(libraryID: String?, provider: String? = nil, onlineID: String? = nil,
                      name: String? = nil, sources: String? = nil, deep: Bool = false) async throws -> MergedArtistResponse {
        try await authenticated {
            try await http.artistOnline(libraryID: libraryID, provider: provider, onlineID: onlineID,
                                        name: name, sources: sources, deep: deep, token: $0)
        }
    }

    func artistLookup(name: String) async throws -> ArtistLookupResponse {
        try await authenticated { try await http.artistLookup(name: name, token: $0) }
    }

    func songArtImages(
        _ songID: String,
        albumID: String? = nil,
        orientation: String? = nil,
        includeArchived: Bool = false
    ) async throws -> SongArtImagesResponse {
        try await authenticated {
            try await http.fetchSongArtImages(
                songID: songID,
                albumID: albumID,
                orientation: orientation,
                includeArchived: includeArchived,
                token: $0
            )
        }
    }

    func setSongArtCover(_ songID: String, imageID: Int) async throws {
        try await authenticated { try await http.setSongArtCover(songID, imageID: imageID, token: $0) }
    }

    func similarSongs(_ songID: String, limit: Int = 20) async throws -> [Song] {
        try await authenticated { try await http.similarSongs(songID, limit: limit, token: $0) }
    }

    func createPlaylist(name: String, songIDs: [String] = []) async throws -> PlaylistCreateResponse {
        try await authenticated { try await http.createPlaylist(name: name, songIDs: songIDs, token: $0) }
    }

    func editPlaylist(_ id: String, rename: String? = nil, add: [String]? = nil,
                      remove: (index: Int, songID: String)? = nil,
                      move: (from: Int, to: Int, songID: String, orderHash: String)? = nil) async throws -> PlaylistEditResponse {
        try await authenticated { try await http.editPlaylist(id, rename: rename, add: add, remove: remove, move: move, token: $0) }
    }

    func deletePlaylist(_ id: String) async throws {
        try await authenticated { try await http.deletePlaylist(id, token: $0) }
    }

    func playlist(_ id: String) async throws -> PlaylistDetailResponse {
        try await authenticated { try await http.playlist(id, token: $0) }
    }

    func cancelPlaylistWait(playlistID: String, waitID: Int) async throws {
        try await authenticated { try await http.cancelPlaylistWait(playlistID: playlistID, waitID: waitID, token: $0) }
    }

    func onlineHome(refresh: Bool = false) async throws -> OnlineHomeResponse {
        try await authenticated { try await http.onlineHome(refresh: refresh, token: $0) }
    }

    func onlineBrowse(kind: String, id: String? = nil, provider: String? = nil, category: String? = nil,
                      queryText: String? = nil, offset: Int = 0, batches: Int? = nil, refresh: Bool = false) async throws -> OnlinePageBucket {
        try await authenticated {
            try await http.onlineBrowse(kind: kind, id: id, provider: provider, category: category,
                                        queryText: queryText, offset: offset, batches: batches, refresh: refresh, token: $0)
        }
    }

    func radioTune(prompt: String) async throws -> RadioBatchResponse {
        try await authenticated { try await http.radioTune(prompt: prompt, token: $0) }
    }

    func musicHistory() async throws -> MusicHistoryResponse {
        try await authenticated { try await http.musicHistory(token: $0) }
    }

    func musicTaste() async throws -> MusicTasteResponse {
        try await authenticated { try await http.musicTaste(token: $0) }
    }

    func autoContinueStatus() async throws -> Bool {
        try await authenticated { try await http.autoContinueStatus(token: $0) }
    }

    func setAutoContinue(on: Bool) async throws -> Bool {
        try await authenticated { try await http.setAutoContinue(on: on, token: $0) }
    }

    func fetchAutoContinue(now: Song?, queueIDs: [String]) async throws -> [Song] {
        try await authenticated { try await http.fetchAutoContinue(now: now, queueIDs: queueIDs, token: $0) }
    }

    func songMV(_ songID: String) async throws -> SongMVResponse {
        try await authenticated { try await http.songMV(songID, token: $0) }
    }

    func songArtSettings() async throws -> SongArtSettingsResponse {
        try await authenticated { try await http.songArtSettings(token: $0) }
    }

    func drawSongArtBatch(song: Song, subjects: [String], styles: [String], count: Int,
                          note: String, chips: [String], size: String) async throws -> SongArtDrawResponse {
        try await authenticated {
            try await http.drawSongArtBatch(song: song, subjects: subjects, styles: styles, count: count,
                                            note: note, chips: chips, size: size, token: $0)
        }
    }

    func songArtGallery(limit: Int = 80, orientation: String? = nil, filter: String? = nil,
                        offset: Int = 0) async throws -> SongArtGalleryResponse {
        try await authenticated {
            try await http.songArtGallery(limit: limit, orientation: orientation, filter: filter, offset: offset, token: $0)
        }
    }

    func deleteSongArt(imageID: Int, songID: String) async throws {
        try await authenticated { try await http.deleteSongArt(imageID: imageID, songID: songID, token: $0) }
    }

    func rateSongArt(imageID: Int, rating: Int) async throws {
        try await authenticated { try await http.rateSongArt(imageID: imageID, rating: rating, token: $0) }
    }

    func repairSongArt(imageID: Int, note: String, songID: String? = nil) async throws -> SongArtRepairResponse {
        try await authenticated { try await http.repairSongArt(imageID: imageID, note: note, songID: songID, token: $0) }
    }

    func broughtSongs() async throws -> BroughtResponse {
        try await authenticated { try await http.broughtSongs(token: $0) }
    }

    func triggerBringNewSongs() async throws -> BringTriggerResponse {
        try await authenticated { try await http.triggerBringNewSongs(token: $0) }
    }

    func ingestAlbum(albumID: String, provider: String, title: String, artist: String) async throws -> IngestSubmitResponse {
        try await authenticated {
            try await http.ingestAlbum(albumID: albumID, provider: provider, title: title, artist: artist, token: $0)
        }
    }

    func youtubePlan(url: String) async throws -> YouTubePlanResponse {
        try await authenticated { try await http.youtubePlan(url: url, token: $0) }
    }

    func ingestYouTube(url: String, title: String, artist: String, force: Bool = false) async throws -> IngestSubmitResponse {
        try await authenticated { try await http.ingestYouTube(url: url, title: title, artist: artist, force: force, token: $0) }
    }

    func handoff() async throws -> HandoffPayload? {
        try await authenticated { try await http.handoff(token: $0) }
    }

    func saveHandoff(device: String = "iphone-yinqi", song: Song?, queue: [Song], queueIndex: Int, position: Double, duration: Double,
                     playing: Bool, repeatMode: RepeatMode, sessionID: String? = nil, pauseOthers: Bool = false) async throws {
        try await authenticated {
            try await http.saveHandoff(device: device, song: song, queue: queue, queueIndex: queueIndex, position: position,
                                       duration: duration, playing: playing, repeatMode: repeatMode,
                                       sessionID: sessionID, pauseOthers: pauseOthers, token: $0)
        }
    }

    func songMemory(songID: String, title: String, artist: String, album: String) async throws -> SongMemoryResponse {
        try await authenticated {
            try await http.songMemory(songID: songID, title: title, artist: artist, album: album, token: $0)
        }
    }

    func addSongNote(songID: String, title: String, artist: String, album: String, quote: String) async throws -> SongNoteCreateResponse {
        try await authenticated {
            try await http.addSongNote(songID: songID, title: title, artist: artist, album: album, quote: quote, token: $0)
        }
    }

    func reportMusicSessionHeartbeat(sessionID: String, state: [String: Any], enabled: Bool = true) async throws -> [MusicSessionCommand] {
        try await authenticated {
            try await http.reportMusicSessionHeartbeat(sessionID: sessionID, state: state, enabled: enabled, token: $0)
        }
    }

    func acknowledgeMusicCommand(sessionID: String, commandID: Int, ok: Bool, detail: String = "") async throws {
        try await authenticated {
            try await http.acknowledgeMusicCommand(sessionID: sessionID, commandID: commandID, ok: ok, detail: detail, token: $0)
        }
    }

    func avoidList() async throws -> [AvoidSongItem] {
        try await authenticated { try await http.avoidList(token: $0) }
    }

    private func resolvedCoverURL(_ id: String, size: Int) -> URL? {
        if id.hasPrefix("http://") || id.hasPrefix("https://") || id.hasPrefix("/") {
            return http.absoluteURL(path: id)
        }
        return http.coverURL(id, size: size)
    }

    func cachedCoverSync(_ id: String) -> PlatformImage? {
        if let url = resolvedCoverURL(id, size: 640) {
            let request = ImageRequest(url: url)
            if let hit = imagePipeline.cache.cachedImage(for: request, caches: [.memory])?.image {
                CoverCacheBridge.shared.store(hit, for: id)
                return hit
            }
        }
        return CoverCacheBridge.shared.image(for: id)
    }

    func cover(_ id: String) async throws -> PlatformImage? {
        if let url = resolvedCoverURL(id, size: 640) {
            let request = ImageRequest(url: url)
            if let image = try? await imagePipeline.image(for: request) {
                CoverCacheBridge.shared.store(image, for: id)
                return image
            }
        }
        guard !id.hasPrefix("http://"), !id.hasPrefix("https://"), !id.hasPrefix("/") else {
            return CoverCacheBridge.shared.image(for: id)
        }
        let data = try await authenticated { try await http.cover(id, size: 640, token: $0) }
        let decoded: PlatformImage? = await Task.detached(priority: .utility) {
            PlatformImage(data: data)
        }.value
        if let decoded {
            CoverCacheBridge.shared.store(decoded, for: id)
        }
        return decoded
    }

    func resolve(_ song: Song, profile: StreamProfile) async throws -> StreamTarget {
        try await authenticated { try await http.resolve(song.id, profile: profile, token: $0) }
    }

    func downloadAudio(_ target: StreamTarget) async throws -> (URL, HTTPURLResponse) {
        if target.source == .hakoniwa {
            return try await authenticated { try await http.downloadAudio(target: target, token: $0) }
        }
        return try await http.downloadAudio(target: target, token: token)
    }

    /// 401 marks session for re-auth without kicking active local/offline playback.
    func expire() {
        guard signedIn || !needsReauth else { return }
        token = nil
        tokenBox.set(nil)
        needsReauth = true
        generation += 1
        SessionKeychain.clear()
        onExpired?()
    }

    func authed<T>(_ work: (MusicHTTP, String) async throws -> T) async throws -> T {
        try await authenticated { try await work(http, $0) }
    }

    func authenticated<T>(_ perform: (String) async throws -> T) async throws -> T {
        guard let token else { throw MusicHTTPError.noSession }
        let requestGeneration = generation
        do {
            let result = try await perform(token)
            try Task.checkCancellation()
            guard generation == requestGeneration else { throw CancellationError() }
            return result
        } catch {
            if (error as? MusicHTTPError) == .status(401), generation == requestGeneration {
                expire()
            }
            throw error
        }
    }
}

private final class TokenBox: @unchecked Sendable {
    private let lock = NSLock()
    private var value: String?
    init(_ value: String?) { self.value = value }
    func get() -> String? { lock.withLock { value } }
    func set(_ newValue: String?) { lock.withLock { value = newValue } }
}

private final class AuthenticatedDataLoader: DataLoading, @unchecked Sendable {
    private let server: URL
    private let tokenBox: TokenBox
    private let loader: DataLoader

    init(server: URL, tokenBox: TokenBox) {
        self.server = server
        self.tokenBox = tokenBox
        let config = DataLoader.defaultConfiguration
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        self.loader = DataLoader(configuration: config)
    }

    func loadData(with request: URLRequest, didReceiveData: @escaping @Sendable (Data, URLResponse) -> Void,
                  completion: @escaping @Sendable (Error?) -> Void) -> any Cancellable {
        var req = request
        req.httpShouldHandleCookies = false
        req.setValue(MusicHTTP.userAgent, forHTTPHeaderField: "User-Agent")
        if req.url?.host == server.host, let token = tokenBox.get() {
            req.setValue("\(MusicHTTP.activeSessionCookieName)=\(token)", forHTTPHeaderField: "Cookie")
        }
        return loader.loadData(with: req, didReceiveData: didReceiveData, completion: completion)
    }
}

private enum SessionKeychain {
    #if os(macOS)
    private static let storage = MacSessionKeychain(service: "org.hakoniwa.yinqi", account: MusicHTTP.sessionCookieName)
    static func load() -> String? {
        if let shared = HakoniwaSharedSessionStore.shared.load(), !shared.token.isEmpty {
            return shared.token
        }
        let local = storage.load().flatMap { String(data: $0, encoding: .utf8) }
        if let local, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }
    static func save(_ token: String) throws {
        let status = storage.save(Data(token.utf8))
        _ = HakoniwaSharedSessionStore.shared.saveToken(token)
        guard status == errSecSuccess else { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }
    static func clear() {
        let oldLocal = storage.load().flatMap { String(data: $0, encoding: .utf8) }
        storage.clear()
        HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
    }
    #else
    private static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "org.hakoniwa.yinqi",
        kSecAttrAccount as String: MusicHTTP.sessionCookieName
    ]

    static func load() -> String? {
        if let shared = HakoniwaSharedSessionStore.shared.load(), !shared.token.isEmpty {
            return shared.token
        }
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(request as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        let local = String(data: data, encoding: .utf8)
        if let local, !local.isEmpty {
            _ = HakoniwaSharedSessionStore.shared.saveToken(local)
        }
        return local
    }

    static func save(_ token: String) throws {
        let data = Data(token.utf8)
        var status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecItemNotFound {
            var item = query
            item[kSecValueData as String] = data
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(item as CFDictionary, nil)
        }
        _ = HakoniwaSharedSessionStore.shared.saveToken(token)
        guard status == errSecSuccess else { throw NSError(domain: NSOSStatusErrorDomain, code: Int(status)) }
    }

    static func clear() {
        var readReq = query
        readReq[kSecReturnData as String] = true
        readReq[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        var oldLocal: String?
        if SecItemCopyMatching(readReq as CFDictionary, &result) == errSecSuccess,
           let data = result as? Data {
            oldLocal = String(data: data, encoding: .utf8)
        }
        SecItemDelete(query as CFDictionary)
        HakoniwaSharedSessionStore.shared.clear(matchingToken: oldLocal)
    }
    #endif
}

private enum Base64URL {
    static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func decode(_ value: String) -> Data? {
        let base64 = value.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        return Data(base64Encoded: base64 + String(repeating: "=", count: (4 - base64.count % 4) % 4))
    }
}

@MainActor
private final class PasskeySigner: NSObject, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding {
    private let anchor: ASPresentationAnchor
    private var continuation: CheckedContinuation<ASAuthorizationPlatformPublicKeyCredentialAssertion, Error>?
    private var controller: ASAuthorizationController?

    init(anchor: ASPresentationAnchor) { self.anchor = anchor }

    func sign(host: String, challenge: Data) async throws -> [String: Any] {
        let assertion = try await withCheckedThrowingContinuation { continuation in
            self.continuation = continuation
            let provider = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: host)
            let request = provider.createCredentialAssertionRequest(challenge: challenge)
            request.userVerificationPreference = .required
            let controller = ASAuthorizationController(authorizationRequests: [request])
            controller.delegate = self
            controller.presentationContextProvider = self
            self.controller = controller
            controller.performRequests()
        }
        let id = Base64URL.encode(assertion.credentialID)
        let response = [
            "clientDataJSON": Base64URL.encode(assertion.rawClientDataJSON),
            "authenticatorData": Base64URL.encode(assertion.rawAuthenticatorData),
            "signature": Base64URL.encode(assertion.signature),
            "userHandle": Base64URL.encode(assertion.userID)
        ]
        return ["id": id, "rawId": id, "type": "public-key", "response": response,
                "clientExtensionResults": [String: Any]()]
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        if let assertion = authorization.credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion {
            continuation?.resume(returning: assertion)
        } else {
            continuation?.resume(throwing: MusicHTTPError.invalidResponse)
        }
        continuation = nil
        self.controller = nil
    }

    func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: Error) {
        continuation?.resume(throwing: error)
        continuation = nil
        self.controller = nil
    }

    func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor { anchor }
}

import CryptoKit
import Foundation
import SwiftUI

enum PlaylistWritePolicy: Equatable, Sendable {
    case editable
    case generatedMix
    case protectedSystem

    static func resolve(_ playlist: Playlist) -> PlaylistWritePolicy {
        let name = playlist.name.trimmingCharacters(in: .whitespacesAndNewlines)
        if name == "虹夏带来的" { return .protectedSystem }
        if name.hasPrefix("🟠") || name.hasPrefix("🟡") || name.hasPrefix("🔵") || name.lowercased().hasPrefix("artist radio") {
            return .generatedMix
        }
        return .editable
    }

    var canReceiveSongs: Bool { self == .editable }
    var canRenameOrDelete: Bool { self == .editable }
    var canRemoveSongs: Bool { self == .editable }

    var systemNote: String? {
        switch self {
        case .editable: return nil
        case .generatedMix: return "曲库自动编的合辑，会定期重排"
        case .protectedSystem: return "这张歌单由虹夏带歌使用，不能改名或删除"
        }
    }
}

enum PlaylistOrdering {
    /// 箱庭后端契约的完整顺序版本：包含重复歌曲，任何一处顺序或成员变化都会改变。
    static func orderHash(songIDs: [String]) -> String {
        let digest = SHA256.hash(data: Data(songIDs.joined(separator: "\u{1F}").utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    static func matchesSnapshot(_ displayed: [String], server: [String]) -> Bool {
        !displayed.isEmpty && displayed == server
    }

    static func moving(_ songIDs: [String], from: Int, to: Int) -> [String]? {
        guard songIDs.indices.contains(from), songIDs.indices.contains(to) else { return nil }
        var copy = songIDs
        let item = copy.remove(at: from)
        copy.insert(item, at: to)
        return copy
    }
}

struct PlaylistSongWriteFailure: Equatable, Sendable {
    let songID: String
    let title: String
    let reason: String
    let count: Int

    init(songID: String, title: String, reason: String, count: Int = 1) {
        self.songID = songID
        self.title = title
        self.reason = reason
        self.count = max(1, count)
    }
}

struct PlaylistCreatePlan: Equatable, Sendable {
    let directIDs: [String]
    let onlineToIngest: [Song]
    let deduplicatedCount: Int

    var uniqueRequestedCount: Int { directIDs.count + onlineToIngest.count }

    /// Splits incoming songs into direct library IDs and online tracks to ingest while preserving
    /// first-seen order and matching backend `playlist_add` deduplication semantics.
    static func make(from songs: [Song]) -> PlaylistCreatePlan {
        var directIDs: [String] = []
        var onlineToIngest: [Song] = []
        var seenDirect = Set<String>()
        var seenOnline = Set<String>()
        var deduplicated = 0

        for song in songs {
            if song.isOnline {
                if let libraryID = song.libraryId?.trimmingCharacters(in: .whitespacesAndNewlines), !libraryID.isEmpty {
                    if seenDirect.insert(libraryID).inserted {
                        directIDs.append(libraryID)
                    } else {
                        deduplicated += 1
                    }
                } else {
                    if seenOnline.insert(song.id).inserted {
                        onlineToIngest.append(song)
                    } else {
                        deduplicated += 1
                    }
                }
            } else {
                if seenDirect.insert(song.id).inserted {
                    directIDs.append(song.id)
                } else {
                    deduplicated += 1
                }
            }
        }
        return PlaylistCreatePlan(
            directIDs: directIDs,
            onlineToIngest: onlineToIngest,
            deduplicatedCount: deduplicated
        )
    }

    func savePromptMessage() -> String {
        var msg = "会按当前顺序保存 \(uniqueRequestedCount) 首曲目"
        if deduplicatedCount > 0 {
            msg += "（已自动合并 \(deduplicatedCount) 首重复项）"
        }
        if !onlineToIngest.isEmpty {
            msg += "；其中 \(onlineToIngest.count) 首在线曲目将在入库完成后自动加入。"
        } else {
            msg += "。"
        }
        return msg
    }
}

struct PlaylistCreateReport: Equatable, Sendable {
    let playlist: Playlist
    let requestedSongCount: Int
    let confirmedAddedCount: Int
    let queuedOnlineCount: Int
    let failedItems: [PlaylistSongWriteFailure]
    let catalogSynced: Bool
    let deduplicatedCount: Int

    init(
        playlist: Playlist,
        requestedSongCount: Int,
        confirmedAddedCount: Int,
        queuedOnlineCount: Int,
        failedItems: [PlaylistSongWriteFailure],
        catalogSynced: Bool,
        deduplicatedCount: Int = 0
    ) {
        self.playlist = playlist
        self.requestedSongCount = requestedSongCount
        self.confirmedAddedCount = confirmedAddedCount
        self.queuedOnlineCount = queuedOnlineCount
        self.failedItems = failedItems
        self.catalogSynced = catalogSynced
        self.deduplicatedCount = deduplicatedCount
    }

    var hasIncompleteWrites: Bool { !failedItems.isEmpty }
    var failedSongCount: Int { failedItems.reduce(0) { $0 + $1.count } }

    func feedbackMessage() -> String {
        var parts: [String] = []
        if confirmedAddedCount > 0 { parts.append("已加入 \(confirmedAddedCount) 首") }
        if queuedOnlineCount > 0 { parts.append("\(queuedOnlineCount) 首入库后自动加入") }
        if deduplicatedCount > 0 { parts.append("合并 \(deduplicatedCount) 首重复") }
        if failedSongCount > 0 { parts.append("\(failedSongCount) 首未加入") }

        var message: String
        if parts.isEmpty {
            message = "已新建歌单「\(playlist.name)」"
        } else {
            message = "已新建歌单「\(playlist.name)」：" + parts.joined(separator: "，")
        }
        if !catalogSynced {
            message += "。曲库刷新还没完成，已按服务端回执保留，稍后重读"
        }
        return message
    }
}

enum PlaylistCreateOutcome: Equatable, Sendable {
    case created(PlaylistCreateReport)
    case failed(String)
}

struct PlaylistSongAddResult: Equatable, Sendable {
    enum Status: String, Equatable, Sendable {
        case added
        case alreadyInPlaylist
        case queuedIngest
        case failed
    }

    let status: Status
    let message: String
    let catalogSynced: Bool

    static func failed(_ message: String) -> PlaylistSongAddResult {
        PlaylistSongAddResult(status: .failed, message: message, catalogSynced: false)
    }
}

extension YinqiStore {
    func reconnect() async {
        let result = await library.signIn()
        if result.didSignIn && library.signedIn { showToast("已重新登录") }
    }

    // MARK: - Home Modular Customization (Free Assembly + iOS 27 Drag Reorder)

    func loadSavedHomeModules() {
        guard let raw = database.meta("home_modules")?.data(using: .utf8),
              let saved = HomeModuleKind.decodeSaved(raw) else {
            homeModules = HomeModuleKind.defaultPrefs
            return
        }
        guard !saved.isEmpty else {
            homeModules = HomeModuleKind.defaultPrefs
            return
        }
        let existingKinds = Set(saved.map(\.kind))
        let missing = HomeModuleKind.defaultPrefs.filter { !existingKinds.contains($0.kind) }
        homeModules = saved + missing
    }

    func saveHomeModules() {
        guard let data = try? JSONEncoder().encode(homeModules),
              let str = String(data: data, encoding: .utf8) else { return }
        database.setMeta("home_modules", value: str)
    }

    func toggleHomeModule(_ kind: HomeModuleKind) {
        guard let idx = homeModules.firstIndex(where: { $0.kind == kind }) else { return }
        homeModules[idx].enabled.toggle()
        saveHomeModules()
    }

    func moveHomeModules(from source: IndexSet, to destination: Int) {
        homeModules.move(fromOffsets: source, toOffset: destination)
        saveHomeModules()
    }

    func resetHomeModules() {
        homeModules = HomeModuleKind.defaultPrefs
        saveHomeModules()
        showToast("已恢复默认首页布局")
    }

    func savePinnedItemsOrder() {
        guard let data = try? JSONEncoder().encode(pinnedItems),
              let str = String(data: data, encoding: .utf8) else { return }
        database.setMeta("pinned_items", value: str)
    }

    // MARK: - Full Playlist CRUD (Create / Rename / Add / Remove / Delete)

    func createPlaylist(name: String, songs: [Song] = [], showsFeedback: Bool = true) async -> Bool {
        switch await createPlaylistDetailed(name: name, songs: songs) {
        case .created(let report):
            if showsFeedback { showToast(report.feedbackMessage()) }
            return true
        case .failed(let message):
            if showsFeedback { showToast(message) }
            return false
        }
    }

    /// Creates a playlist and returns the server-confirmed write report.
    /// This method never treats an online-song ingest submission as a completed playlist write.
    func createPlaylistDetailed(name: String, songs: [Song] = []) async -> PlaylistCreateOutcome {
        let clean = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return .failed("歌单名称不能为空") }
        guard !isDemoMode, library.signedIn else { return .failed("登录后才能创建云端歌单") }
        guard player.network.isOnline else { return .failed("离线时无法创建云端歌单") }

        let plan = PlaylistCreatePlan.make(from: songs)
        let directIDs = plan.directIDs
        let onlineToIngest = plan.onlineToIngest

        do {
            let result = try await library.createPlaylist(name: clean, songIDs: directIDs)
            guard result.ok == true, let created = result.playlist else {
                return .failed("创建歌单失败")
            }

            var confirmedIDs = directIDs
            var confirmedAdded = max(0, result.added ?? 0)
            var failures: [PlaylistSongWriteFailure] = []
            if confirmedAdded != directIDs.count {
                let missing = max(0, directIDs.count - confirmedAdded)
                if missing > 0 {
                    failures.append(PlaylistSongWriteFailure(
                        songID: "library-batch",
                        title: "\(missing) 首曲库歌曲",
                        reason: "服务端没有确认全部加入",
                        count: missing
                    ))
                }
            }

            var queuedOnline = 0
            for onlineSong in onlineToIngest {
                do {
                    let ingestRes = try await library.ingestSubmit(song: onlineSong, force: false, playlistID: created.id)
                    if ingestRes.duplicate == true,
                       let libraryID = ingestRes.libraryId?.trimmingCharacters(in: .whitespacesAndNewlines), !libraryID.isEmpty {
                        do {
                            let edit = try await library.editPlaylist(created.id, add: [libraryID])
                            if edit.confirmsAddition {
                                confirmedAdded += max(1, edit.added ?? 1)
                                if !confirmedIDs.contains(libraryID) {
                                    confirmedIDs.append(libraryID)
                                }
                            } else {
                                failures.append(PlaylistSongWriteFailure(songID: onlineSong.id, title: onlineSong.title, reason: "服务端未确认加入歌单"))
                            }
                        } catch {
                            failures.append(PlaylistSongWriteFailure(songID: onlineSong.id, title: onlineSong.title, reason: "加入歌单请求失败"))
                        }
                    } else if ingestRes.ok == false {
                        failures.append(PlaylistSongWriteFailure(songID: onlineSong.id, title: onlineSong.title, reason: ingestRes.detail ?? "提交入库失败"))
                    } else {
                        queuedOnline += 1
                        ingestedSongIDs.insert(onlineSong.id)
                    }
                } catch {
                    failures.append(PlaylistSongWriteFailure(songID: onlineSong.id, title: onlineSong.title, reason: "提交入库请求失败"))
                }
            }

            // Immediately reflect the new playlist locally without waiting for a full-catalog FTS rebuild.
            applyIncrementalPlaylistUpdate(database.upsertPlaylistLocal(created, songIDs: confirmedIDs))
            let synced = await syncCatalog()
            let report = PlaylistCreateReport(
                playlist: created,
                requestedSongCount: plan.uniqueRequestedCount,
                confirmedAddedCount: confirmedAdded,
                queuedOnlineCount: queuedOnline,
                failedItems: failures,
                catalogSynced: synced,
                deduplicatedCount: plan.deduplicatedCount
            )
            return .created(report)
        } catch {
            return .failed("创建歌单失败，请稍后重试")
        }
    }

    func renamePlaylist(id: String, newName: String) async -> Bool {
        let clean = newName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return false }
        do {
            _ = try await library.editPlaylist(id, rename: clean)
            if let idx = pinnedItems.firstIndex(where: { $0.kind == .playlist && $0.itemID == id }) {
                let item = pinnedItems[idx]
                pinnedItems[idx] = PinnedItem(kind: .playlist, itemID: item.itemID, title: clean, subtitle: item.subtitle, coverID: item.coverID)
                savePinnedItemsOrder()
            }
            applyIncrementalPlaylistUpdate(database.renamePlaylistLocal(id: id, name: clean))
            let synced = await syncCatalog()
            showToast(synced ? "已重命名为「\(clean)」" : "已重命名为「\(clean)」，曲库稍后刷新")
            return true
        } catch {
            showToast("重命名失败")
            return false
        }
    }

    enum AddToPlaylistOutcome: Equatable {
        case added
        case queuedIngest
        case failed(String)
    }

    private func addLibrarySong(id libraryID: String, originalSong: Song, to playlist: Playlist, syncCatalogAfter: Bool = true) async -> PlaylistSongAddResult {
        do {
            let result = try await library.editPlaylist(playlist.id, add: [libraryID])
            guard result.confirmsAddition else {
                return .failed("服务端没有确认加入「\(playlist.name)」")
            }
            if (result.added ?? 0) > 0 {
                applyIncrementalPlaylistUpdate(database.addPlaylistTracksLocal(playlistID: playlist.id, songIDs: [libraryID]))
            }
            let synced = syncCatalogAfter ? await syncCatalog() : true
            let syncNote = synced ? "" : "；曲库刷新还没完成，稍后重读"
            if (result.added ?? 0) == 0 {
                return PlaylistSongAddResult(
                    status: .alreadyInPlaylist,
                    message: "「\(originalSong.title)」已经在「\(playlist.name)」里",
                    catalogSynced: synced
                )
            }
            return PlaylistSongAddResult(
                status: .added,
                message: "已把「\(originalSong.title)」加入「\(playlist.name)」\(syncNote)",
                catalogSynced: synced
            )
        } catch {
            return .failed("加入歌单失败，请稍后重试")
        }
    }

    /// Adds one song with an explicit, user-readable outcome.
    /// Online ingest is only a queued write until the backend wait settles; it is never reported as already added.
    func addSongToPlaylistDetailed(_ song: Song, playlist: Playlist, syncCatalogAfter: Bool = true) async -> PlaylistSongAddResult {
        let policy = PlaylistWritePolicy.resolve(playlist)
        guard policy.canReceiveSongs else {
            return .failed(policy.systemNote ?? "这张歌单由系统维护，不能手动加歌")
        }
        guard !isDemoMode, library.signedIn else {
            return .failed("登录后才能修改云端歌单")
        }
        guard player.network.isOnline else {
            return .failed(song.isOnline ? "需要联网才能提交入库并加入歌单" : "当前离线，无法修改歌单")
        }

        let writeKey = "\(playlist.id)|\(song.id)"
        guard playlistSongWritesInFlight.insert(writeKey).inserted else {
            return PlaylistSongAddResult(
                status: .alreadyInPlaylist,
                message: "「\(song.title)」正在加入「\(playlist.name)」，不用重复点",
                catalogSynced: false
            )
        }
        defer { playlistSongWritesInFlight.remove(writeKey) }

        if song.isOnline {
            if let libraryID = song.libraryId?.trimmingCharacters(in: .whitespacesAndNewlines), !libraryID.isEmpty {
                return await addLibrarySong(id: libraryID, originalSong: song, to: playlist, syncCatalogAfter: syncCatalogAfter)
            }
            do {
                let res = try await library.ingestSubmit(song: song, force: false, playlistID: playlist.id)
                if res.duplicate == true,
                   let libraryID = res.libraryId?.trimmingCharacters(in: .whitespacesAndNewlines), !libraryID.isEmpty {
                    return await addLibrarySong(id: libraryID, originalSong: song, to: playlist, syncCatalogAfter: syncCatalogAfter)
                }
                if res.ok == false {
                    return .failed(res.detail ?? "提交入库失败")
                }
                ingestedSongIDs.insert(song.id)
                return PlaylistSongAddResult(
                    status: .queuedIngest,
                    message: "「\(song.title)」正在入库，完成后会自动加入「\(playlist.name)」",
                    catalogSynced: false
                )
            } catch {
                return .failed("加入歌单失败，请稍后重试")
            }
        }
        return await addLibrarySong(id: song.id, originalSong: song, to: playlist, syncCatalogAfter: syncCatalogAfter)
    }

    @discardableResult
    func addSongToPlaylistAndNotify(_ song: Song, playlist: Playlist) async -> PlaylistSongAddResult.Status {
        let result = await addSongToPlaylistDetailed(song, playlist: playlist)
        showToast(result.message)
        return result.status
    }

    func addSongToPlaylistWithFeedback(_ song: Song, playlist: Playlist) async -> AddToPlaylistOutcome {
        switch await addSongToPlaylistDetailed(song, playlist: playlist).status {
        case .added, .alreadyInPlaylist:
            return .added
        case .queuedIngest:
            return .queuedIngest
        case .failed:
            return .failed("加入歌单失败")
        }
    }

    func addSong(_ song: Song, toPlaylist playlist: Playlist) async -> Bool {
        switch await addSongToPlaylistDetailed(song, playlist: playlist).status {
        case .added, .alreadyInPlaylist, .queuedIngest: return true
        case .failed: return false
        }
    }

    @discardableResult
    func removeSong(_ song: Song, atIndex index: Int, fromPlaylistID playlistID: String) async -> Bool {
        if let playlist = allPlaylists.first(where: { $0.id == playlistID }),
           !PlaylistWritePolicy.resolve(playlist).canRemoveSongs {
            showToast(PlaylistWritePolicy.resolve(playlist).systemNote ?? "这张歌单由系统维护，不能手动改歌")
            return false
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法修改歌单")
            return false
        }
        do {
            #if os(macOS)
            let displayed = database.playlistEntries(playlistID).map { $0.song.id }
            #endif
            let detail = try await library.playlist(playlistID)
            #if os(macOS)
            guard PlaylistOrdering.matchesSnapshot(displayed, server: detail.songs.map(\.id)) else {
                await syncCatalog()
                showToast("歌单已变动，请刷新后重新选择")
                return false
            }
            #endif
            guard detail.songs.indices.contains(index), detail.songs[index].id == song.id else {
                await syncCatalog()
                showToast("歌单内容已在其他设备变动，已刷新，请重新确认")
                return false
            }
            let res = try await library.editPlaylist(playlistID, remove: (index: index, songID: song.id))
            if res.removed != true {
                await syncCatalog()
                showToast("歌单顺序已在其他设备变动，已刷新，请重新确认")
                return false
            } else {
                applyIncrementalPlaylistUpdate(database.removePlaylistTrackLocal(playlistID: playlistID, index: index))
                let synced = await syncCatalog()
                showToast(synced ? "已从歌单移除「\(song.title)」" : "已从歌单移除「\(song.title)」，曲库稍后刷新")
                return true
            }
        } catch {
            showToast("移除失败")
            return false
        }
    }

    /// Persistently moves one playlist row using the server-side full-order version check.
    /// The indexes are the real playlist positions (zero-based), never filtered screen row numbers.
    @discardableResult
    func moveSong(atIndex from: Int, toIndex to: Int, inPlaylistID playlistID: String) async -> Bool {
        guard from != to else { return true }
        if let playlist = allPlaylists.first(where: { $0.id == playlistID }),
           !PlaylistWritePolicy.resolve(playlist).canRemoveSongs {
            showToast(PlaylistWritePolicy.resolve(playlist).systemNote ?? "这张歌单由系统维护，不能手动排序")
            return false
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法保存歌单顺序")
            return false
        }
        let writeKey = "move|\(playlistID)"
        guard playlistSongWritesInFlight.insert(writeKey).inserted else {
            showToast("正在保存这张歌单的顺序，请稍等")
            return false
        }
        defer { playlistSongWritesInFlight.remove(writeKey) }

        do {
            #if os(macOS)
            let displayed = database.playlistEntries(playlistID).map { $0.song.id }
            #endif
            let detail = try await library.playlist(playlistID)
            #if os(macOS)
            guard PlaylistOrdering.matchesSnapshot(displayed, server: detail.songs.map(\.id)) else {
                await syncCatalog()
                showToast("歌单已变动，请刷新后重新选择")
                return false
            }
            #endif
            guard detail.songs.indices.contains(from), detail.songs.indices.contains(to) else {
                await syncCatalog()
                showToast("歌单内容已在其他设备变动，已刷新，请重新确认")
                return false
            }
            let song = detail.songs[from]
            let orderHash = PlaylistOrdering.orderHash(songIDs: detail.songs.map(\.id))
            let res = try await library.editPlaylist(
                playlistID,
                move: (from: from, to: to, songID: song.id, orderHash: orderHash)
            )
            if res.moved == true {
                if res.unchanged == true {
                    return true
                }
                if res.verified != true {
                    await syncCatalog()
                    showToast("顺序已提交但回读不一致，已刷新，请再确认")
                    return false
                }
                applyIncrementalPlaylistUpdate(database.movePlaylistTrackLocal(playlistID: playlistID, from: from, to: to))
                let synced = await syncCatalog()
                showToast(synced ? "已保存歌单顺序" : "已保存歌单顺序，曲库稍后刷新")
                return true
            }
            await syncCatalog()
            showToast(res.detail ?? "歌单顺序已在其他设备变动，已刷新，请重新拖放")
            return false
        } catch {
            showToast("保存歌单顺序失败，请稍后重试")
            return false
        }
    }

    @discardableResult
    func cancelPlaylistWait(playlistID: String, waitID: Int, title: String? = nil, wasFailed: Bool = false) async -> Bool {
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法修改等入库列表")
            return false
        }
        do {
            try await library.cancelPlaylistWait(playlistID: playlistID, waitID: waitID)
            let subject = title.map { "「\($0)」" } ?? "这首歌"
            showToast(wasFailed
                ? "已把\(subject)从等入库列表移除"
                : "\(subject)不再加入这张歌单；入库任务本身仍会继续")
            return true
        } catch {
            showToast("操作失败，请稍后重试")
            return false
        }
    }

    func deletePlaylist(_ playlist: Playlist) async -> Bool {
        do {
            try await library.deletePlaylist(playlist.id)
            pinnedItems.removeAll { $0.kind == .playlist && $0.itemID == playlist.id }
            savePinnedItemsOrder()
            applyIncrementalPlaylistUpdate(database.deletePlaylistLocal(id: playlist.id))
            await syncCatalog()
            showToast("已删除歌单「\(playlist.name)」")
            return true
        } catch {
            showToast("删除歌单失败")
            return false
        }
    }

    // MARK: - NetEase / Multi-Source Discovery Home & AI Prompt Radio

    nonisolated static let recommendationTTL: TimeInterval = 15 * 60

    nonisolated static func localDayString(_ date: Date = Date(), timeZone: TimeZone = .current) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = timeZone
        let c = cal.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 1970, c.month ?? 1, c.day ?? 1)
    }

    nonisolated static func isDailyPickStale(
        _ daily: DailyPick?,
        now: Date = Date(),
        timeZone: TimeZone = .current
    ) -> Bool {
        guard let daily, let songs = daily.songs, !songs.isEmpty else { return true }
        guard let rawDate = daily.date?.trimmingCharacters(in: .whitespacesAndNewlines), !rawDate.isEmpty else {
            return false
        }
        return String(rawDate.prefix(10)) != localDayString(now, timeZone: timeZone)
    }

    static func shouldRefreshRecommendation(
        hasData: Bool,
        lastFetchedAt: Date,
        now: Date = Date(),
        ttl: TimeInterval = recommendationTTL,
        force: Bool = false
    ) -> Bool {
        if force || !hasData { return true }
        return now.timeIntervalSince(lastFetchedAt) >= ttl
    }

    /// Deduplicated live recommendation mix for Home: prioritizes fresh YouTube Music home tracks
    /// interleaved with personalized NetEase FM/Daily, then fresh discoveries and daily pick.
    var liveHomeRecommendations: [Song] {
        var ytmTracks: [Song] = []
        if let sections = ytmHome?.sections {
            for sec in sections where !sec.tracks.isEmpty {
                let playable = sec.tracks.filter { ($0.duration ?? 0) == 0 || ($0.duration ?? 0) <= 1200 }
                ytmTracks.append(contentsOf: playable.isEmpty ? sec.tracks : playable)
            }
        }
        let neTracks = neteaseLiveDiscoveryTracks
        let dailyTracks = dailyPick?.songs ?? []
        let freshTracks = freshDiscoverSongs
        let fallbackNewSongs = onlineHome?.newSongs.tracks ?? []

        var merged: [Song] = []
        var seenIDs = Set<String>()
        var seenKeys = Set<String>()
        func appendUnique(_ song: Song) {
            guard seenIDs.insert(song.id).inserted else { return }
            let normKey = "\(song.title.lowercased())|\(song.artist.lowercased())"
            guard seenKeys.insert(normKey).inserted else { return }
            merged.append(song)
        }

        // Interleave YTM and personalized NetEase (FM/Daily) with independent cursors so duplicates never break alternation.
        func appendNextUnique(from source: [Song], cursor: inout Int) -> Bool {
            while cursor < source.count {
                let candidate = source[cursor]
                cursor += 1
                let normKey = "\(candidate.title.lowercased())|\(candidate.artist.lowercased())"
                if seenIDs.insert(candidate.id).inserted && seenKeys.insert(normKey).inserted {
                    merged.append(candidate)
                    return true
                }
            }
            return false
        }

        var ytmIdx = 0
        var neIdx = 0
        while merged.count < 16 {
            let addedYTM = appendNextUnique(from: ytmTracks, cursor: &ytmIdx)
            let addedNE = appendNextUnique(from: neTracks, cursor: &neIdx)
            if !addedYTM && !addedNE { break }
        }
        for s in freshTracks { appendUnique(s) }
        for s in dailyTracks { appendUnique(s) }
        if merged.count < 12 {
            for s in fallbackNewSongs { appendUnique(s) }
        }
        let ordered: [Song]
        if !liveHomeExcludedHeadIDs.isEmpty {
            let unseen = merged.filter { !liveHomeExcludedHeadIDs.contains($0.id) }
            let previouslyShown = merged.filter { liveHomeExcludedHeadIDs.contains($0.id) }
            ordered = unseen.isEmpty ? merged : (unseen + previouslyShown)
        } else {
            ordered = merged
        }
        return Array(ordered.prefix(24))
    }

    /// Personalized NetEase recommendations combining uncached Personal FM + Daily Recommendations.
    /// Does not substitute static charts (`newSongs`) when NetEase is logged out, so stale charts never crowd out Home.
    var neteaseLiveDiscoveryTracks: [Song] {
        var out: [Song] = []
        var seen = Set<String>()
        for song in neteaseFMSongs + (onlineHome?.daily.tracks ?? []) {
            if seen.insert(song.id).inserted {
                out.append(song)
            }
        }
        return out
    }

    /// First track-bearing YouTube Music live recommendation section (e.g. 毎日のおすすめ / 曲のミックス).
    var primaryYTMTrackSection: OnlinePageSection? {
        guard let sections = ytmHome?.sections else { return nil }
        return sections.first { !$0.tracks.isEmpty }
    }

    /// First card-bearing YouTube Music shelf (e.g. 新作 / おすすめのミックス).
    var primaryYTMCardSection: OnlinePageSection? {
        guard let sections = ytmHome?.sections else { return nil }
        return sections.first { $0.tracks.isEmpty && !$0.items.isEmpty }
    }

    /// True chronological recent listening history (falls back to library top songs only if history is empty).
    var liveRecentPlayedSongs: [Song] {
        if !historyEntries.isEmpty {
            var seen = Set<String>()
            var out: [Song] = []
            for entry in historyEntries {
                guard !entry.songID.isEmpty, seen.insert(entry.songID).inserted else { continue }
                let resolved = database.song(id: entry.songID) ?? Song(
                    id: entry.songID,
                    title: entry.title,
                    artist: entry.artist,
                    album: entry.album,
                    duration: entry.duration,
                    coverArt: entry.resolvedCoverID,
                    albumId: entry.albumId
                )
                out.append(resolved)
                if out.count >= 24 { break }
            }
            if !out.isEmpty { return out }
        }
        return recentSongs
    }

    func loadOnlineHome(force: Bool = false) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        guard Self.shouldRefreshRecommendation(hasData: onlineHome != nil, lastFetchedAt: lastOnlineHomeFetchedAt, force: force) else { return }
        guard !isLoadingOnlineHome else { return }
        isLoadingOnlineHome = true
        defer { isLoadingOnlineHome = false }
        if let res = try? await library.onlineHome(refresh: force) {
            onlineHomeFailed = false
            onlineHome = res
            lastOnlineHomeFetchedAt = Date()
            neteaseFMSongs = res.fm.tracks
        } else if !Task.isCancelled { onlineHomeFailed = true }
    }

    func refreshNeteaseFM(silent: Bool = false) async {
        if isDemoMode {
            neteaseFMSongs.shuffle()
            if !silent { showToast("已换一批网易云漫游推荐") }
            return
        }
        guard library.signedIn, player.network.isOnline, !isRefreshingNeteaseFM else { return }
        isRefreshingNeteaseFM = true
        defer { isRefreshingNeteaseFM = false }
        if let page = try? await library.onlineBrowse(kind: "fm", batches: 3, refresh: true), !page.tracks.isEmpty {
            neteaseFMSongs = page.tracks
            if !silent { showToast("已换一批网易云推荐") }
        } else if !silent {
            showToast("暂时没有新的网易云漫游曲目")
        }
    }

    /// Records currently visible home recommendation head songs so "换一批" / pull-to-refresh
    /// rotates fresh tracks to the top even when upstream feeds overlap.
    func recordLiveHomeHeadForRotation() {
        #if os(macOS)
        let pageSize = 10
        let maxTracked = 60
        #else
        let pageSize = 6
        let maxTracked = 36
        #endif
        let currentHead = liveHomeRecommendations.prefix(pageSize).map(\.id)
        guard !currentHead.isEmpty else { return }
        if liveHomeExcludedHeadIDs.count >= maxTracked {
            liveHomeExcludedHeadIDs = Set(currentHead)
        } else {
            liveHomeExcludedHeadIDs.formUnion(currentHead)
        }
    }

    func refreshLiveRecommendations() async {
        if isDemoMode {
            if let sections = ytmHome?.sections {
                let shuffled = sections.map { sec in
                    OnlinePageSection(title: sec.title, tracks: sec.tracks.shuffled(), items: sec.items.shuffled())
                }
                ytmHome = OnlinePageBucket(title: ytmHome?.title, description: ytmHome?.description, tracks: ytmHome?.tracks ?? [], items: ytmHome?.items ?? [], sections: shuffled)
            }
            neteaseFMSongs.shuffle()
            freshDiscoverSongs.shuffle()
            if let songs = dailyPick?.songs {
                dailyPick = DailyPick(date: dailyPick?.date, title: dailyPick?.title, note: dailyPick?.note, songs: songs.shuffled())
            }
            showToast("已为你换一批最新推荐")
            return
        }
        guard library.signedIn, player.network.isOnline, !isRefreshingLiveHome else { return }
        isRefreshingLiveHome = true
        defer { isRefreshingLiveHome = false }
        recordLiveHomeHeadForRotation()
        await withTaskGroup(of: Void.self) { group in
            group.addTask { await self.loadYTMHome(force: true) }
            group.addTask { await self.refreshNeteaseFM(silent: true) }
            group.addTask { await self.loadOnlineHome(force: true) }
            group.addTask { await self.loadHomeFeed(forceFresh: true) }
        }
        showToast("已更新最新推荐")
    }

    func refreshStaleRecommendationsIfNeeded(now: Date = Date()) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let dailyStale = Self.isDailyPickStale(dailyPick, now: now)
        if dailyStale {
            liveHomeExcludedHeadIDs.removeAll()
        }
        let needOnline = dailyStale || Self.shouldRefreshRecommendation(hasData: onlineHome != nil, lastFetchedAt: lastOnlineHomeFetchedAt, now: now)
        let needYTM = dailyStale || Self.shouldRefreshRecommendation(hasData: ytmHome != nil, lastFetchedAt: lastYTMHomeFetchedAt, now: now)
        let needFeed = dailyStale || Self.shouldRefreshRecommendation(hasData: dailyPick != nil && !freshDiscoverSongs.isEmpty, lastFetchedAt: lastHomeFeedFetchedAt, now: now)
        guard needOnline || needYTM || needFeed else { return }
        let forceOnline = dailyStale || onlineHome != nil
        let forceYTM = dailyStale || ytmHome != nil
        let forceFeed = dailyStale || !freshDiscoverSongs.isEmpty
        await withTaskGroup(of: Void.self) { group in
            if needOnline { group.addTask { await self.loadOnlineHome(force: forceOnline) } }
            if needYTM { group.addTask { await self.loadYTMHome(force: forceYTM) } }
            if needFeed { group.addTask { await self.loadHomeFeed(forceFresh: forceFeed) } }
        }
    }

    func tuneRadioByPrompt(_ prompt: String) async throws -> Bool {
        let clean = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, !isTuningRadio else { return false }
        autoContinueTask?.cancel()
        autoContinueTask = nil
        isTuningRadio = true
        defer { isTuningRadio = false }
        let revision = player.playbackRevision
        let batch = try await library.radioTune(prompt: clean)
        guard !Task.isCancelled, revision == player.playbackRevision else { throw CancellationError() }
        guard !batch.songs.isEmpty else { return false }
        activeRadioPromptSpecJSON = batch.promptSpecJSON
        player.replaceQueue(batch.songs, at: 0, radioStationID: batch.stationID ?? "prompt", radioTitle: batch.station?.title ?? clean, playSource: "radio")
        prewarmUpcomingOnlineTracks(Array(batch.songs.dropFirst().prefix(2)))
        return true
    }

    // MARK: - History, Taste (Replay) & Infinite AutoContinue

    @discardableResult
    func loadHistoryAndTaste() async -> Bool {
        if isDemoMode { return true }
        guard library.signedIn, player.network.isOnline else { return false }
        async let histTask = try? library.musicHistory()
        async let tasteTask = try? library.musicTaste()
        async let acTask = try? library.autoContinueStatus()
        let (history, taste, autoContinue) = await (histTask, tasteTask, acTask)
        if let history { historyEntries = history.entries }
        if let taste { tasteProfile = taste }
        if let autoContinue {
            autoContinueEnabled = autoContinue
            if autoContinue {
                supplyAutoContinueIfNeeded()
            }
        }
        return history != nil && taste != nil
    }

    func toggleAutoContinue() {
        let previous = autoContinueEnabled
        let next = !previous
        if !isDemoMode && !(library.signedIn && player.network.isOnline) {
            showToast("当前离线，无法切换自动续播")
            return
        }
        autoContinueEnabled = next
        if !next {
            autoContinueTask?.cancel()
            autoContinueTask = nil
        }
        showToast(next ? "已开启无限自动续播" : "已关闭自动续播")
        if next {
            supplyAutoContinueIfNeeded()
        }
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        autoContinueOpSeq &+= 1
        let seq = autoContinueOpSeq
        Task { [weak self] in
            guard let self else { return }
            do {
                let confirmed = try await self.library.setAutoContinue(on: next)
                guard self.autoContinueOpSeq == seq else { return }
                self.autoContinueEnabled = confirmed
                if confirmed {
                    self.supplyAutoContinueIfNeeded()
                } else {
                    self.autoContinueTask?.cancel()
                    self.autoContinueTask = nil
                }
            } catch {
                guard self.autoContinueOpSeq == seq else { return }
                self.autoContinueEnabled = previous
                if !previous {
                    self.autoContinueTask?.cancel()
                    self.autoContinueTask = nil
                }
                self.showToast("切换自动续播失败，请稍后重试")
            }
        }
    }

    func supplyAutoContinueIfNeeded() {
        guard autoContinueEnabled,
              player.activeRadioStationID == nil,
              player.repeatMode == .off,
              player.queue.songs.count - 1 - player.queue.index <= 1,
              library.signedIn, player.network.isOnline else { return }
        autoContinueTask?.cancel()
        let originSongID = player.current?.id
        autoContinueTask = Task { [weak self] in
            guard let self else { return }
            let ids = self.player.queue.songs.map(\.id)
            if let added = try? await self.library.fetchAutoContinue(now: self.player.current, queueIDs: ids),
               !Task.isCancelled,
               self.player.current?.id == originSongID,
               self.player.activeRadioStationID == nil,
               self.autoContinueEnabled,
               !added.isEmpty {
                self.player.appendRadioSongs(added, playSource: "nijika", queuedBy: "nijika")
            }
        }
    }

    // MARK: - Song MV & iOS 27 MusicUnderstanding Audio Intelligence

    func ensureMVLoaded(for song: Song) {
        currentMV = nil
        mvTask?.cancel()
        guard library.signedIn, player.network.isOnline else { return }
        let songID = song.id
        mvTask = Task { [weak self] in
            guard let self else { return }
            if let res = try? await self.library.songMV(songID), !Task.isCancelled, self.player.current?.id == songID {
                self.currentMV = res.video
            }
        }
    }

    func analyzeCurrentTrackAudioIntelligence(for song: Song) {
        audioIntelTask?.cancel()
        let songID = song.id
        // Immediately activate server-computed BPM intelligence so beatPulse works on iOS 18/26 & macOS streams.
        let serverIntel = AudioTrackIntelligence.fromServerFeatures(song: song)
        currentAudioIntel = serverIntel
        guard let target = cache.localTarget(for: song, network: player.network) ?? cache.fallbackLocalTarget(for: song),
              target.url.isFileURL else {
            return
        }
        audioIntelTask = Task { [weak self] in
            guard let self else { return }
            let intel = await AudioIntelligenceEngine.shared.analyze(songID: songID, localURL: target.url)
            guard !Task.isCancelled, self.player.current?.id == songID else { return }
            if let intel {
                self.currentAudioIntel = intel
                self.player.analyzedOutroStart = intel.outroStartSeconds
                if let gain = intel.normalizationGain {
                    self.player.applyAnalyzedLoudnessGainIfMissingReplayGain(gain, for: songID)
                }
            }
        }
    }

    // MARK: - Discovery Radar (Fresh, Daily Refresh, Brought New Songs, Audio Similarity, YouTube Music)

    func refreshFreshDiscovery() async {
        if isDemoMode {
            freshDiscoverSongs.shuffle()
            showToast("已为你换一批新发现")
            return
        }
        guard library.signedIn, player.network.isOnline, !isRefreshingFresh else { return }
        isRefreshingFresh = true
        defer { isRefreshingFresh = false }
        if let fy = try? await library.forYou(refresh: true), let fresh = fy.fresh?.songs, !fresh.isEmpty {
            freshDiscoverSongs = fresh
            showToast("已换一批 \(fresh.count) 首未听新发现")
        } else {
            showToast("暂时没有更多新发现")
        }
    }

    func refreshDailyPickNow() async {
        if isDemoMode {
            if let songs = dailyPick?.songs {
                dailyPick = DailyPick(date: dailyPick?.date, title: dailyPick?.title, note: dailyPick?.note, songs: songs.shuffled())
            }
            showToast("今日精选已换新")
            return
        }
        guard library.signedIn, player.network.isOnline, !isRefreshingDaily else { return }
        isRefreshingDaily = true
        defer { isRefreshingDaily = false }
        if let res = try? await library.refreshDailyPick(again: true, fast: true), let daily = res.daily {
            dailyPick = daily
            showToast("今日精选已刷新")
        } else {
            showToast("今日精选刷新失败")
        }
    }

    func updateRecStyle(_ style: String) {
        selectedRadioStyle = style
        guard library.signedIn, player.network.isOnline else { return }
        Task { try? await library.setRecStyle(style) }
    }

    func loadBroughtSongs() async {
        guard library.signedIn, player.network.isOnline else { return }
        if let res = try? await library.broughtSongs() {
            broughtResponse = res
        }
    }

    func triggerBringMoreSongs() async {
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网触发带歌")
            return
        }
        if let res = try? await library.triggerBringNewSongs() {
            if res.started {
                showToast("已在后台替你跨平台挑新歌")
            } else {
                showToast(res.reason ?? "今天已经带过新歌了")
            }
            await loadBroughtSongs()
        }
    }

    func loadAudioSimilarRadar(seed: Song? = nil, rotateSeed: Bool = false) async {
        let target: Song? = {
            if let seed { return seed }
            if !rotateSeed, let localCurrent = player.current, !localCurrent.isOnline {
                return localCurrent
            }
            let recentLocal: [Song] = historyEntries.compactMap { entry in
                guard !entry.songID.hasPrefix("online:") else { return nil }
                return database.song(id: entry.songID)
            }
            var pool: [Song] = []
            var seen = Set<String>()
            for s in recentLocal + favorites.filter({ !$0.isOnline }) + recentSongs.filter({ !$0.isOnline }) {
                if seen.insert(s.id).inserted { pool.append(s) }
                if pool.count >= 24 { break }
            }
            guard !pool.isEmpty else { return nil }
            if rotateSeed {
                similarSeedCursor = (similarSeedCursor + 1) % pool.count
                return pool[similarSeedCursor]
            }
            return pool.first
        }()
        guard let target else { return }
        let request = UUID()
        radarRequest = request
        guard !isDemoMode, library.signedIn, player.network.isOnline else {
            if isDemoMode { audioSimilarSongs.shuffle() }
            return
        }
        if let songs = try? await library.similarSongs(target.id, limit: 18), !songs.isEmpty {
            guard !Task.isCancelled, radarRequest == request else { return }
            audioSimilarSeedTitle = target.title
            audioSimilarSongs = songs
        }
    }

    func loadYTMHome(force: Bool = false) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        guard Self.shouldRefreshRecommendation(hasData: ytmHome != nil, lastFetchedAt: lastYTMHomeFetchedAt, force: force) else { return }
        guard !isLoadingYTMHome else { return }
        isLoadingYTMHome = true
        defer { isLoadingYTMHome = false }
        if let page = try? await library.onlineBrowse(kind: "ytm-home", refresh: force) {
            ytmHome = page
            lastYTMHomeFetchedAt = Date()
        }
    }

    // MARK: - Mobile Portrait Song Art Studio & Gallery

    func loadSongArtSettingsIfNeeded(force: Bool = false) async {
        if songArtSettings != nil && !force { return }
        guard library.signedIn, player.network.isOnline else { return }
        if let res = try? await library.songArtSettings() {
            songArtSettings = res
        }
    }

    func drawMobileSongArt(
        for song: Song,
        subject: String,
        styleKey: String,
        count: Int,
        note: String,
        chips: [String],
        preset: SongArtAspectPreset = .mobileFull
    ) async -> Bool {
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能绘制曲绘")
            return false
        }
        isDrawingSongArt = true
        defer { isDrawingSongArt = false }
        let subjects = subject.isEmpty ? ["song"] : [subject]
        let styles = styleKey.isEmpty ? ["auto"] : [styleKey]
        let size = preset.sizeParam
        // Capture baseline image IDs for the exact submitted song BEFORE network roundtrip so switching songs mid-submit never corrupts B's UI or zeroes A's baseline.
        let baselineIDsBeforeSubmit: Set<Int>? = (currentSongArtSongID == song.id)
            ? Set((preset.isPortrait ? currentPortraitSongArtImages : currentLandscapeSongArtImages).map(\.imageId))
            : nil
        do {
            let res = try await library.drawSongArtBatch(
                song: song,
                subjects: subjects,
                styles: styles,
                count: count,
                note: note,
                chips: chips,
                size: size
            )
            if res.ok == false {
                showToast(res.error ?? "曲绘提交失败")
                return false
            }
            if let baselineIDsBeforeSubmit {
                pendingUserSongArtDraws[song.id] = PendingSongArtDraw(isPortrait: preset.isPortrait, baselineImageIDs: baselineIDsBeforeSubmit)
            }
            if currentSongArtSongID == song.id {
                currentSongArtRecentError = nil
                currentSongArtActiveJobs = max(currentSongArtActiveJobs + count, count)
                scheduleSongArtPollIfNeeded()
            }
            showToast(preset.isPortrait ? "已开始绘制\(preset.title)曲绘" : "已开始绘制桌面横屏曲绘")
            return true
        } catch {
            showToast("曲绘提交失败，请稍后重试")
            return false
        }
    }

    /// 切回前台时先检查本地流代理存活（防 iOS 后台回收监听端口导致继续播放断链），
    /// 再只读复核当前歌曲仍在转圈或待结单的曲绘状态（绝不自动重新提交生图）：
    /// 生成中自动续接轮询，已完成/失败立刻同步真实终态，防止后台切回后状态脱节或停在旧进度。
    func handleAppBecameActive(now: Date = Date()) {
        _ = LocalAudioCacheProxy.shared.ensureAlive()
        player.recoverProxyItemIfNeeded()
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let dailyStale = Self.isDailyPickStale(dailyPick, now: now)
        if !dailyStale && now.timeIntervalSince(lastForegroundActivationAt) < 2.0 {
            return
        }
        lastForegroundActivationAt = now
        refreshHandoffOnForeground(now: now)
        Task { [weak self] in
            await self?.refreshStaleRecommendationsIfNeeded(now: now)
        }
        guard let song = player.current, currentSongArtSongID == song.id else { return }
        guard currentSongArtActiveJobs > 0 || pendingUserSongArtDraws[song.id] != nil else { return }
        let targetID = song.id
        let targetAlbumID = song.albumId
        Task { [weak self] in
            guard let self else { return }
            await self.refreshSongArtOnForeground(songID: targetID) { id in
                try await self.library.songArtImages(id, albumID: targetAlbumID)
            }
        }
    }

    /// Throttled foreground handoff check (>10s) so switching from Mac/Web to iPhone always surfaces handoff without relaunching.
    func refreshHandoffOnForeground(now: Date = Date()) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        guard now.timeIntervalSince(lastForegroundHandoffCheckAt) >= 10 else { return }
        lastForegroundHandoffCheckAt = now
        Task { [weak self] in
            await self?.checkRemoteHandoff()
        }
    }

    /// Pre-resolves upcoming online stream tickets into server 720s TTL cache (300s local dedup TTL) to eliminate skip stalls.
    func prewarmUpcomingOnlineTracks(_ upcoming: [Song], now: Date = Date()) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let targets = collectOnlineIDsToPrewarm(from: upcoming, now: now, maxCount: 2)
        guard !targets.isEmpty else { return }
        Task { [weak self] in
            guard let self else { return }
            for songID in targets {
                _ = try? await self.library.prewarmOnline(songID)
            }
        }
    }

    func collectOnlineIDsToPrewarm(from upcoming: [Song], now: Date = Date(), ttlSeconds: TimeInterval = 300, maxCount: Int = 2) -> [String] {
        var picked: [String] = []
        for song in upcoming where song.isOnline {
            if let last = prewarmedOnlineAt[song.id], now.timeIntervalSince(last) < ttlSeconds {
                continue
            }
            prewarmedOnlineAt[song.id] = now
            picked.append(song.id)
            if picked.count >= maxCount { break }
        }
        return picked
    }

    /// On-demand「说说这首」(POST /api/music/say, trigger: "about" ONLY — never proactive per 2026-12-01 user decision).
    func fetchSayAbout(for song: Song) async -> (line: String?, message: String?) {
        if let cached = sayAboutCacheBySongID[song.id], !cached.isEmpty {
            return (cached, nil)
        }
        if isDemoMode {
            let demoLine = "《\(song.title)》由 \(song.artist) 演绎，是你曲库里深夜循环次数靠前的一首。旋律从安静的铺陈一路推向副歌，很适合一个人安静戴上耳机。"
            sayAboutCacheBySongID[song.id] = demoLine
            return (demoLine, nil)
        }
        guard library.signedIn, player.network.isOnline else {
            return (nil, "需要联网才能聊聊这首歌")
        }
        do {
            let res = try await library.sayAbout(songID: song.id)
            if let line = res.offer?.line.trimmingCharacters(in: .whitespacesAndNewlines), !line.isEmpty {
                sayAboutCacheBySongID[song.id] = line
                return (line, nil)
            }
            return (nil, res.reason ?? "暂时没有找到更多关于这首歌的背景")
        } catch {
            return (nil, "获取背景介绍失败，请稍后重试")
        }
    }

    func refreshSongArtOnForeground(
        songID targetID: String,
        fetch: @escaping (String) async throws -> SongArtImagesResponse
    ) async {
        guard currentSongArtSongID == targetID else { return }
        guard currentSongArtActiveJobs > 0 || pendingUserSongArtDraws[targetID] != nil else { return }
        guard let res = try? await fetch(targetID) else { return }
        guard currentSongArtSongID == targetID else { return }
        let oldIDs = Set(currentSongArtImages.map(\.imageId))
        let newIDs = Set(res.images.map(\.imageId))
        let hadNewImage = !newIDs.subtracting(oldIDs).isEmpty
        let hadPendingTrack = pendingUserSongArtDraws[targetID] != nil
        applySongArtResponse(res)
        if hadNewImage && (res.activeJobs > 0 || !hadPendingTrack) {
            showToast("新曲绘已画好")
        }
    }

    func scheduleSongArtPollIfNeeded() {
        guard let targetID = currentSongArtSongID, library.signedIn, player.network.isOnline else {
            songArtPollTask?.cancel()
            songArtPollTask = nil
            songArtPollSongID = nil
            return
        }
        if let existing = songArtPollTask, !existing.isCancelled, songArtPollSongID == targetID {
            return
        }
        let targetAlbumID = player.current?.id == targetID ? player.current?.albumId : database.song(id: targetID)?.albumId
        songArtPollTask?.cancel()
        songArtPollSongID = targetID
        songArtPollTask = Task { [weak self] in
            defer {
                if let self, self.songArtPollSongID == targetID {
                    self.songArtPollSongID = nil
                    self.songArtPollTask = nil
                }
            }
            var stagnantPolls = 0
            var sawServerActive = false
            var consecutiveEmpty = 0
            var lastActive = self?.currentSongArtActiveJobs ?? 0
            while stagnantPolls < 150 {
                try? await Task.sleep(for: .seconds(4))
                guard !Task.isCancelled, let self, self.currentSongArtSongID == targetID else { return }
                guard let res = try? await self.library.songArtImages(targetID, albumID: targetAlbumID) else {
                    stagnantPolls += 1
                    continue
                }
                guard !Task.isCancelled, self.currentSongArtSongID == targetID else { return }
                let oldIDs = Set(self.currentSongArtImages.map(\.imageId))
                let newIDs = Set(res.images.map(\.imageId))
                let hadNewImage = !newIDs.subtracting(oldIDs).isEmpty
                let hadPendingTrack = self.pendingUserSongArtDraws[targetID] != nil
                let hasErr = !(res.recentError?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
                // 刚提交的极短空窗：未见过服务端 activeJobs>0 且无新图无报错时，再核对一轮再收口
                if res.activeJobs <= 0 && !sawServerActive && !hadNewImage && !hasErr && hadPendingTrack && consecutiveEmpty == 0 {
                    consecutiveEmpty += 1
                    stagnantPolls += 1
                    continue
                }
                self.applySongArtResponse(res)
                if hadNewImage && (res.activeJobs > 0 || !hadPendingTrack) {
                    self.showToast("新曲绘已画好")
                }
                if res.activeJobs <= 0 {
                    return
                }
                sawServerActive = true
                consecutiveEmpty = 0
                if hadNewImage || res.activeJobs != lastActive {
                    stagnantPolls = 0
                } else {
                    stagnantPolls += 1
                }
                lastActive = res.activeJobs
            }
            guard !Task.isCancelled, let self, self.currentSongArtSongID == targetID else { return }
            if let finalRes = try? await self.library.songArtImages(targetID, albumID: targetAlbumID), self.currentSongArtSongID == targetID {
                self.applySongArtResponse(finalRes)
                if finalRes.activeJobs <= 0 { return }
            }
            self.currentSongArtActiveJobs = 0
            self.pendingUserSongArtDraws.removeValue(forKey: targetID)
            self.showToast("曲绘等待超时，可稍后下拉刷新或重画")
        }
    }

    @discardableResult
    func deleteSongArtImage(_ image: SongArtImage, songID: String) async -> Bool {
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能删除曲绘")
            return false
        }
        let prevAll = currentSongArtImages
        let prevPortrait = currentPortraitSongArtImages
        let prevLandscape = currentLandscapeSongArtImages
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevCover = currentSongArtCoverID

        if currentSongArtSongID == nil || currentSongArtSongID == songID {
            currentSongArtImages.removeAll { $0.imageId == image.imageId }
            currentPortraitSongArtImages.removeAll { $0.imageId == image.imageId }
            currentLandscapeSongArtImages.removeAll { $0.imageId == image.imageId }
            if currentPortraitSongArtCoverID == image.imageId {
                currentPortraitSongArtCoverID = currentPortraitSongArtImages.first?.imageId
            }
            if currentLandscapeSongArtCoverID == image.imageId {
                currentLandscapeSongArtCoverID = currentLandscapeSongArtImages.first?.imageId
            }
            if currentSongArtCoverID == image.imageId {
                currentSongArtCoverID = currentPortraitSongArtCoverID ?? currentLandscapeSongArtCoverID
            }
        }
        do {
            try await library.deleteSongArt(imageID: image.imageId, songID: songID)
            setArtCropTransform(.identity, for: image.imageId)
            songArtGallery.removeAll { $0.imageId == image.imageId }
            showToast("已删除曲绘")
            return true
        } catch {
            if currentSongArtSongID == nil || currentSongArtSongID == songID {
                currentSongArtImages = prevAll
                currentPortraitSongArtImages = prevPortrait
                currentLandscapeSongArtImages = prevLandscape
                currentPortraitSongArtCoverID = prevPortraitCover
                currentLandscapeSongArtCoverID = prevLandscapeCover
                currentSongArtCoverID = prevCover
            }
            showToast("删除曲绘失败")
            return false
        }
    }

    func repairSongArtImage(
        imageID: Int,
        songID: String,
        isPortrait: Bool,
        note: String
    ) async -> Bool {
        let clean = note.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else {
            showToast("请先写一句要修补哪一处")
            return false
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能发起局部修补")
            return false
        }
        isDrawingSongArt = true
        defer { isDrawingSongArt = false }
        let baselineIDsBeforeSubmit: Set<Int>? = (currentSongArtSongID == songID)
            ? Set((isPortrait ? currentPortraitSongArtImages : currentLandscapeSongArtImages).map(\.imageId))
            : nil
        do {
            let res = try await library.repairSongArt(imageID: imageID, note: clean, songID: songID)
            if res.ok == false {
                showToast(res.error ?? "局部修补提交失败")
                return false
            }
            if let baselineIDsBeforeSubmit {
                pendingUserSongArtDraws[songID] = PendingSongArtDraw(isPortrait: isPortrait, baselineImageIDs: baselineIDsBeforeSubmit)
            }
            if currentSongArtSongID == songID {
                currentSongArtRecentError = nil
                currentSongArtActiveJobs = max(currentSongArtActiveJobs + 1, 1)
                scheduleSongArtPollIfNeeded()
            }
            showToast("已排入局部修补，约 35 秒出图")
            return true
        } catch {
            showToast("局部修补提交失败，请稍后重试")
            return false
        }
    }

    // MARK: - Recommendation Exposure (Presented) & Short-Term Listening Moments

    func collectNewPresentedRecItems(from songs: [Song]) -> [RecPresentedItem] {
        var items: [RecPresentedItem] = []
        for song in songs {
            guard let rawBatch = song.recBatch?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !rawBatch.isEmpty else { continue }
            let songId = song.id.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !songId.isEmpty else { continue }
            let batch = String(rawBatch.prefix(64))
            let key = "\(batch):\(songId)"
            if reportedPresentedRecKeys.insert(key).inserted {
                items.append(RecPresentedItem(batch: batch, songId: songId))
                if items.count >= 50 { break }
            }
        }
        return items
    }

    func rollbackPresentedRecItems(_ items: [RecPresentedItem]) {
        for item in items {
            reportedPresentedRecKeys.remove("\(item.batch):\(item.songId)")
        }
    }

    @discardableResult
    func sendRecPresented(
        _ songs: [Song],
        using transport: @escaping ([RecPresentedItem]) async throws -> RecPresentedResponse
    ) async -> Int {
        let items = collectNewPresentedRecItems(from: songs)
        guard !items.isEmpty else { return 0 }
        do {
            let res = try await transport(items)
            return res.marked
        } catch {
            rollbackPresentedRecItems(items)
            return 0
        }
    }

    func reportRecPresented(_ songs: [Song]) {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let items = collectNewPresentedRecItems(from: songs)
        guard !items.isEmpty else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                _ = try await self.library.reportRecPresented(items: items)
            } catch {
                self.rollbackPresentedRecItems(items)
            }
        }
    }

    func momentKind(for song: Song) -> MusicMomentKind? {
        guard let moment = activeMoments[song.id], moment.kind != .off, moment.remaining > 0 else {
            return nil
        }
        return moment.kind
    }

    func loadMoments() async {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        guard let res = try? await library.musicMoments() else { return }
        var map: [String: MusicMoment] = [:]
        for item in res.moments where item.kind != .off && item.remaining > 0 {
            map[item.songId] = item
        }
        activeMoments = map
    }

    func setSongMoment(_ song: Song, kind: MusicMomentKind) {
        let previous = activeMoments[song.id]
        let undoTarget: MusicMomentKind = previous?.kind ?? .off
        if kind == .off {
            activeMoments.removeValue(forKey: song.id)
        } else {
            activeMoments[song.id] = MusicMoment(
                songId: song.id,
                kind: kind,
                title: song.title,
                artist: song.artist,
                remaining: 1.0,
                createdAt: nil
            )
        }

        let toastMessage: String = switch kind {
        case .cool: "先放一放，近期少推荐这首"
        case .more: "好，接下来多靠一点"
        case .off: "已取消短期听感"
        }

        if !isDemoMode && !(library.signedIn && player.network.isOnline) {
            if let previous {
                activeMoments[song.id] = previous
            } else {
                activeMoments.removeValue(forKey: song.id)
            }
            showToast("需要联网才能记录短期听感")
            return
        }

        // Cooling the currently playing song skips immediately (or pauses on the final track) so "听腻了" feels instant,
        // while Undo restores BOTH the previous moment and the skipped/paused track!
        var pausedCurrentForCool = false
        let skippedCurrentForCool: Bool = {
            guard kind == .cool, song.id == player.current?.id else { return false }
            if player.queue.index + 1 < player.queue.songs.count || player.repeatMode == .all {
                player.next()
                return true
            }
            if player.wantsPlayback {
                player.pause()
                pausedCurrentForCool = true
            }
            return false
        }()
        let restoreUndo: () -> Void = { [weak self] in
            guard let self else { return }
            self.setSongMoment(song, kind: undoTarget)
            if skippedCurrentForCool,
               let idx = self.player.queue.songs.firstIndex(where: { $0.id == song.id }) {
                self.player.jumpToQueueIndex(idx)
            } else if pausedCurrentForCool && self.player.current?.id == song.id {
                self.player.play()
            }
        }

        if isDemoMode {
            if kind != .off || undoTarget != .off {
                showToast(toastMessage, undoTitle: "撤销", undoAction: restoreUndo)
            } else {
                showToast(toastMessage)
            }
            return
        }

        if kind != .off || undoTarget != .off {
            showToast(toastMessage, undoTitle: "撤销", undoAction: restoreUndo)
        } else {
            showToast(toastMessage)
        }

        let seq = (momentOpSeq[song.id] ?? 0) + 1
        momentOpSeq[song.id] = seq
        let activeStationID = player.activeRadioStationID

        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.library.setMusicMoment(song: song, kind: kind)
                guard self.momentOpSeq[song.id] == seq else { return }
                if kind == .off {
                    self.activeMoments.removeValue(forKey: song.id)
                } else if let confirmed = res.moments.first(where: { $0.songId == song.id }) {
                    self.activeMoments[song.id] = confirmed
                }
                if let stationID = activeStationID, self.player.activeRadioStationID == stationID {
                    await self.refreshUpcomingRadioAfterMomentChange(
                        stationID: stationID,
                        cooledSongID: kind == .cool ? song.id : nil
                    )
                }
            } catch {
                guard self.momentOpSeq[song.id] == seq else { return }
                if let previous {
                    self.activeMoments[song.id] = previous
                } else {
                    self.activeMoments.removeValue(forKey: song.id)
                }
                self.showToast("记录听感失败，请稍后重试")
            }
        }
    }

    private func refreshUpcomingRadioAfterMomentChange(stationID: String, cooledSongID: String?) async {
        guard !isDemoMode, library.signedIn, player.network.isOnline,
              player.activeRadioStationID == stationID else { return }
        let keptSongs = Array(player.queue.songs.prefix(player.queue.index + 1))
        var exclude = keptSongs.map(\.id)
        if let cooledSongID, !exclude.contains(cooledSongID) {
            exclude.append(cooledSongID)
        }
        var seen: Set<String> = []
        var excludeSongs: [[String: String]] = []
        for s in keptSongs where !s.title.isEmpty {
            let key = "\(s.title)\u{0}\(s.artist)"
            if seen.insert(key).inserted {
                excludeSongs.append(["title": s.title, "artist": s.artist])
            }
            if excludeSongs.count >= 200 { break }
        }
        guard let batch = try? await library.radioNext(
            station: stationID,
            style: selectedRadioStyle,
            exclude: exclude,
            excludeSongs: excludeSongs,
            now: player.current,
            count: 10,
            refresh: false,
            promptSpecJSON: activeRadioPromptSpecJSON
        ) else { return }
        guard player.activeRadioStationID == stationID, !batch.songs.isEmpty else { return }
        player.replaceUpcomingRadioSongs(batch.songs, playSource: "radio")
    }
}

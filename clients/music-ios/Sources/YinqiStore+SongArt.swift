import Foundation
import SwiftUI

extension YinqiStore {
    // MARK: - Story Query & Timeline Frame Picking

    func stories(forLandscape isLandscape: Bool) -> [SongArtStory] {
        isLandscape ? currentLandscapeStories : currentPortraitStories
    }

    func activeStory(forLandscape isLandscape: Bool) -> SongArtStory? {
        guard let songID = currentSongArtSongID else { return nil }
        let list = stories(forLandscape: isLandscape)
        guard !list.isEmpty else { return nil }
        guard let selectedID = activeStoryIDBySong[songID] else { return nil }
        return list.first(where: { $0.id == selectedID })
    }

    /// 切换本曲当前激活的故事线；传 `nil` 切回单图模式，并持久化退出偏好防止重开 App 后再次强行拉回剧情模式。
    func selectActiveStory(_ storyID: Int?, forSong songID: String) {
        if let storyID {
            dismissedStorySongIDs.remove(songID)
            activeStoryIDBySong[songID] = storyID
        } else {
            dismissedStorySongIDs.insert(songID)
            activeStoryIDBySong.removeValue(forKey: songID)
        }
        persistDismissedStorySongIDs()
    }

    private func persistDismissedStorySongIDs() {
        let trimmed = Array(dismissedStorySongIDs.sorted().suffix(200))
        if let data = try? JSONEncoder().encode(trimmed),
           let json = String(data: data, encoding: .utf8) {
            database.setMeta("dismissed_story_song_ids_v1", value: json)
        }
    }

    /// 挑选故事当前应展示的分幕帧（与歌曲播放时间彻底解耦）：
    /// 1. 若用户选中了某幕（`manualPinSceneNo`）且已就绪，稳定停留在这一幕；
    /// 2. 否则返回首张已就绪幕，绝不按歌曲播放秒数强行跳切。
    func pickStoryFrame(
        in story: SongArtStory,
        atTimeMs timeMs: Int = 0,
        manualPinSceneNo: Int? = nil
    ) -> SongArtStoryScene? {
        _ = timeMs
        let ordered = story.sortedScenes
        let ready = ordered.filter(\.isReady)
        guard !ready.isEmpty else { return nil }

        if let pinned = manualPinSceneNo,
           let hit = ready.first(where: { $0.sceneNo == pinned }) {
            return hit
        }
        return ready.first
    }

    /// 返回当前幕之后的下一张已就绪分幕 URL，供舞台提前预解码防止闪黑。
    func nextReadySceneURL(in story: SongArtStory, after sceneNo: Int) -> String? {
        let ready = story.sortedScenes.filter(\.isReady)
        guard ready.count > 1 else { return nil }
        if let next = ready.first(where: { $0.sceneNo > sceneNo }) {
            return next.url
        }
        return ready.first?.url
    }

    // MARK: - Story Loading & 4-Tuple Isolated Polling

    func loadSongArtStories(for song: Song, orientation: SongArtOrientation = .portrait) {
        songArtStoryTask?.cancel()
        if isDemoMode {
            if let demoList = demoStoriesBySong[song.id] {
                applySongArtStories(demoList, forSongID: song.id, orientation: orientation)
            }
            return
        }
        guard library.signedIn, player.network.isOnline else { return }
        let tuple = SongArtIsolationTuple(songID: song.id, orientation: orientation)
        songArtStoryTask = Task { [weak self] in
            guard let self else { return }
            guard let list = try? await self.library.authed({ try await $0.fetchSongArtStories(songID: tuple.songID, orientation: tuple.orientation.rawValue, token: $1) }) else { return }
            guard !Task.isCancelled else { return }
            self.applySongArtStories(list, forSongID: tuple.songID, orientation: tuple.orientation)
        }
    }

    /// 严格按四元组 `(songID, orientation)` 校验回包，防切歌串台与横竖屏混用。
    @discardableResult
    func applySongArtStories(
        _ stories: [SongArtStory],
        forSongID songID: String,
        orientation: SongArtOrientation
    ) -> Bool {
        let tuple = SongArtIsolationTuple(songID: songID, orientation: orientation)
        guard tuple.matches(currentSongID: currentSongArtSongID) else {
            return false
        }
        let filtered = stories.filter { item in
            let itemSongMatches = item.songId.isEmpty || item.songId == songID
            let itemOrientationMatches = item.orientation.lowercased() == orientation.rawValue
            return itemSongMatches && itemOrientationMatches
        }
        if orientation.isLandscape {
            currentLandscapeStories = filtered
        } else {
            currentPortraitStories = filtered
        }
        if let activeID = activeStoryIDBySong[songID],
           !filtered.contains(where: { $0.id == activeID }) {
            // 若当前选中分支已不在该方向故事列表且另一方向也不存在，则清理无效指向
            let otherList = orientation.isLandscape ? currentPortraitStories : currentLandscapeStories
            if !otherList.contains(where: { $0.id == activeID }) {
                activeStoryIDBySong.removeValue(forKey: songID)
            }
        }
        // Never auto-enter story mode on load; story mode is strictly opt-in when the user explicitly selects or creates a story.
        if let inFlight = filtered.first(where: \.isInFlight) {
            scheduleSongArtStoryPollIfNeeded(for: songID, orientation: orientation, storyID: inFlight.id)
        }
        return true
    }

    func refreshSongArtStoriesOnForeground() {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        guard let song = player.current, currentSongArtSongID == song.id else { return }
        #if os(macOS)
        loadSongArtStories(for: song, orientation: .landscape)
        #else
        guard currentLandscapeStories.contains(where: \.isInFlight) || !currentPortraitStories.isEmpty else { return }
        loadSongArtStories(for: song, orientation: .portrait)
        #endif
    }

    /// 前台激活或唤醒时轻量刷新云端曲绘设置与画面预设，确保手机端改过的设定立即同步到 Mac。
    func refreshSongArtPreferencesOnForeground() {
        guard !isDemoMode, library.signedIn, player.network.isOnline else { return }
        let now = Date()
        if let last = lastSongArtPrefsForegroundRefreshAt, now.timeIntervalSince(last) < 4 {
            return
        }
        lastSongArtPrefsForegroundRefreshAt = now
        Task { [weak self] in
            guard let self else { return }
            async let sTask: Void = self.loadSongArtSettingsIfNeeded(force: true)
            async let pTask: Void = self.loadSongArtVisualPresets(force: true)
            _ = await (sTask, pTask)
        }
    }

    func scheduleSongArtStoryPollIfNeeded(
        for songID: String,
        orientation: SongArtOrientation = .portrait,
        storyID: Int? = nil
    ) {
        let tuple = SongArtIsolationTuple(songID: songID, orientation: orientation, storyID: storyID)
        guard !isDemoMode, library.signedIn, player.network.isOnline,
              tuple.matches(currentSongID: currentSongArtSongID) else {
            songArtStoryPollTask?.cancel()
            songArtStoryPollTask = nil
            songArtStoryPollTuple = nil
            return
        }
        if let existing = songArtStoryPollTask, !existing.isCancelled, songArtStoryPollTuple == tuple {
            return
        }
        songArtStoryPollTask?.cancel()
        songArtStoryPollTuple = tuple
        songArtStoryPollTask = Task { [weak self] in
            defer {
                if let self, self.songArtStoryPollTuple == tuple {
                    self.songArtStoryPollTuple = nil
                    self.songArtStoryPollTask = nil
                }
            }
            var ticks = 0
            while ticks < 150 {
                try? await Task.sleep(for: .seconds(4))
                guard !Task.isCancelled, let self else { return }
                guard tuple.matches(currentSongID: self.currentSongArtSongID) else { return }
                let stillInFlight = await self.pollSongArtStoriesOnce(tuple: tuple) { id, orient in
                    try await self.library.authed { try await $0.fetchSongArtStories(songID: id, orientation: orient.rawValue, token: $1) }
                }
                if !stillInFlight { return }
                ticks += 1
            }
        }
    }

    /// 单轮故事轮询校验（可注入 fetch 便于单元测试验证切歌四元组防串台隔离）
    @discardableResult
    func pollSongArtStoriesOnce(
        tuple: SongArtIsolationTuple,
        fetch: @escaping (String, SongArtOrientation) async throws -> [SongArtStory]
    ) async -> Bool {
        guard tuple.matches(currentSongID: currentSongArtSongID) else { return false }
        guard let fetched = try? await fetch(tuple.songID, tuple.orientation) else { return true }
        guard applySongArtStories(fetched, forSongID: tuple.songID, orientation: tuple.orientation) else {
            return false
        }
        let currentList = tuple.orientation.isLandscape ? currentLandscapeStories : currentPortraitStories
        return currentList.contains(where: \.isInFlight)
    }

    // MARK: - Story Creation, Branch, Scene Redraw & Delete

    @discardableResult
    func createSongArtStory(
        for song: Song,
        narrativeMode: SongArtNarrativeMode,
        sceneCount: Int? = nil,
        styleKey: String = "auto",
        stylePool: [String]? = nil,
        subject: String = "song",
        cast: [String: [String]?]? = nil,
        outfit: SongArtOutfitChip = .original,
        note: String = "",
        orientation: SongArtOrientation = .portrait,
        anchorImageID: Int? = nil
    ) async -> SongArtStory? {
        let resolvedCount = sceneCount ?? narrativeMode.defaultSceneCount
        let mergedNote: String = {
            let clean = note.trimmingCharacters(in: .whitespacesAndNewlines)
            if let outfitHint = outfit.storyNoteHint {
                return clean.isEmpty ? outfitHint : "\(outfitHint)；\(clean)"
            }
            return clean
        }()

        if isDemoMode {
            let demoID = Int.random(in: 9500...9899)
            let templateScenes = demoStoriesBySong[song.id]?.first?.scenes ?? currentPortraitStories.first?.scenes ?? []
            let count = min(max(2, resolvedCount), max(2, templateScenes.count))
            let pickedScenes = Array(templateScenes.prefix(count))
            let created = SongArtStory(
                id: demoID,
                songId: song.id,
                title: song.title,
                artist: song.artist,
                orientation: orientation.rawValue,
                narrativeMode: narrativeMode,
                narrativeLabel: narrativeMode.label,
                styleKey: styleKey == "auto" ? "film" : styleKey,
                storyTitle: "\(song.title) · \(narrativeMode.label)",
                logline: mergedNote.isEmpty ? "多幕纯画面叙事故事" : mergedNote,
                sceneCount: resolvedCount,
                durationMs: Int(((song.duration ?? 240) * 1000).rounded()),
                anchorImageId: anchorImageID ?? pickedScenes.first?.imageId,
                status: pickedScenes.isEmpty ? .anchoring : .ready,
                userNote: mergedNote,
                readyCount: pickedScenes.filter(\.isReady).count,
                scenes: pickedScenes
            )
            var existing = demoStoriesBySong[song.id] ?? currentPortraitStories
            existing.insert(created, at: 0)
            demoStoriesBySong[song.id] = existing
            if currentSongArtSongID == song.id {
                _ = applySongArtStories(existing, forSongID: song.id, orientation: orientation)
                selectActiveStory(created.id, forSong: song.id)
            }
            showToast(anchorImageID != nil ? "已以这帧为首幕开始续拍故事" : "已创建 \(resolvedCount) 幕\(narrativeMode.label)")
            return created
        }

        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能创建连续故事")
            return nil
        }

        isSubmittingSongArtStory = true
        defer { isSubmittingSongArtStory = false }
        let clientToken = "opt-story-\(UUID().uuidString.prefix(8))"
        let optimisticItem = SongArtQueueItem(
            id: clientToken,
            clientToken: clientToken,
            kind: "story",
            songId: song.id,
            label: "\(narrativeMode.shortLabel) \(resolvedCount) 幕",
            count: resolvedCount,
            note: mergedNote,
            state: "planning",
            orientation: orientation.rawValue
        )
        pushOptimisticQueueItem(optimisticItem, forSongID: song.id)

        do {
            let env = try await library.authed {
                try await $0.createSongArtStory(
                    song: song,
                    orientation: orientation.rawValue,
                    narrativeMode: narrativeMode,
                    styleKey: styleKey,
                    stylePool: stylePool,
                    subject: subject,
                    cast: cast,
                    outfit: outfit.rawValue,
                    sceneCount: resolvedCount,
                    note: mergedNote,
                    anchorImageID: anchorImageID,
                    clientToken: clientToken,
                    token: $1
                )
            }
            if env.ok == false || env.story == nil {
                removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
                showToast(env.error ?? "连续故事创建失败")
                return nil
            }
            let story = env.story!
            if currentSongArtSongID == song.id {
                upsertStoryLocally(story, orientation: orientation)
                selectActiveStory(story.id, forSong: song.id)
                if story.isInFlight {
                    scheduleSongArtStoryPollIfNeeded(for: song.id, orientation: orientation, storyID: story.id)
                }
            }
            removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
            showToast(anchorImageID != nil ? "已以这帧为首幕开始续拍故事" : "已开始构思 \(resolvedCount) 幕\(narrativeMode.label)")
            return story
        } catch {
            removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
            showToast("连续故事创建失败，请稍后重试")
            return nil
        }
    }

    /// 将任意单张自有曲绘无缝升格为多幕连续故事（第 1 幕直接锁定为当前帧，第 2~4 幕并发续拍，并继承用户选角参数）。
    @discardableResult
    func extendArtIntoStory(song: Song, art: SongArtImage, isLandscape: Bool, direction: String = "") async -> SongArtStory? {
        let s = songArtSettings
        let outfit = SongArtOutfitChip(rawValue: s?.defaultOutfit ?? "original") ?? .original
        return await createSongArtStory(
            for: song,
            narrativeMode: .film,
            sceneCount: 4,
            styleKey: (art.styleKey?.isEmpty == false) ? (art.styleKey ?? "auto") : "auto",
            subject: s?.subject ?? "song",
            cast: s?.cast,
            outfit: outfit,
            note: direction,
            orientation: isLandscape ? .landscape : .portrait,
            anchorImageID: art.imageId
        )
    }

    /// 失败故事一键重试：保留原故事的朝向、叙事形态、幕数、画风与备注重新发起生成，不打断当前播放。
    @discardableResult
    func retryFailedStory(_ story: SongArtStory) async -> SongArtStory? {
        let song: Song = {
            if let cur = player.current, cur.id == story.songId {
                return cur
            }
            return Song(
                id: story.songId,
                title: story.title.isEmpty ? story.songId : story.title,
                artist: story.artist,
                album: "",
                duration: story.durationMs > 0 ? Double(story.durationMs) / 1000.0 : nil
            )
        }()
        let orient = SongArtOrientation(rawValue: story.orientation.lowercased()) ?? .portrait
        let s = songArtSettings
        let outfit = SongArtOutfitChip(rawValue: s?.defaultOutfit ?? "original") ?? .original
        return await createSongArtStory(
            for: song,
            narrativeMode: story.narrativeMode,
            sceneCount: max(2, story.sceneCount),
            styleKey: story.styleKey.isEmpty ? "auto" : story.styleKey,
            subject: s?.subject ?? "song",
            cast: s?.cast,
            outfit: outfit,
            note: story.userNote,
            orientation: orient,
            anchorImageID: story.anchorImageId
        )
    }

    @discardableResult
    func branchStory(_ story: SongArtStory, fromScene: Int, note: String = "") async -> SongArtStory? {
        if isDemoMode {
            let clean = note.trimmingCharacters(in: .whitespacesAndNewlines)
            let branch = SongArtStory(
                id: Int.random(in: 9900...9999),
                songId: story.songId,
                title: story.title,
                artist: story.artist,
                orientation: story.orientation,
                narrativeMode: story.narrativeMode,
                narrativeLabel: story.narrativeLabel,
                styleKey: story.styleKey,
                storyTitle: "\(story.title) · 分支 @\(fromScene)幕",
                logline: clean.isEmpty ? "平行结局分支" : clean,
                sceneCount: story.sceneCount,
                durationMs: story.durationMs,
                parentStoryId: story.id,
                branchFromScene: fromScene,
                anchorImageId: story.anchorImageId,
                status: .ready,
                userNote: clean,
                readyCount: story.scenes.filter(\.isReady).count,
                scenes: story.scenes
            )
            let orient = SongArtOrientation(rawValue: story.orientation) ?? .portrait
            upsertStoryLocally(branch, orientation: orient)
            demoStoriesBySong[story.songId] = currentPortraitStories + currentLandscapeStories
            selectActiveStory(branch.id, forSong: story.songId)
            showToast("已从第 \(fromScene) 幕创建平行分支")
            return branch
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能分叉故事")
            return nil
        }
        do {
            let env = try await library.authed { try await $0.branchSongArtStory(storyID: story.id, fromScene: fromScene, note: note, token: $1) }
            guard env.ok != false, let branched = env.story else {
                showToast(env.error ?? "分叉失败")
                return nil
            }
            let orient = SongArtOrientation(rawValue: branched.orientation) ?? .portrait
            if currentSongArtSongID == branched.songId {
                upsertStoryLocally(branched, orientation: orient)
                selectActiveStory(branched.id, forSong: branched.songId)
                if branched.isInFlight {
                    scheduleSongArtStoryPollIfNeeded(for: branched.songId, orientation: orient, storyID: branched.id)
                }
            }
            showToast("已从第 \(fromScene) 幕展开新分支")
            return branched
        } catch {
            showToast("分叉失败，请稍后重试")
            return nil
        }
    }

    @discardableResult
    func redrawStoryScene(_ story: SongArtStory, sceneNo: Int, note: String = "") async -> SongArtStory? {
        if isDemoMode {
            showToast("已排入重画第 \(sceneNo) 幕")
            return story
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能重画分幕")
            return nil
        }
        do {
            let env = try await library.authed { try await $0.redrawSongArtStoryScene(storyID: story.id, sceneNo: sceneNo, note: note, token: $1) }
            guard env.ok != false, let updated = env.story else {
                showToast(env.error ?? "重画此幕失败")
                return nil
            }
            let orient = SongArtOrientation(rawValue: updated.orientation) ?? .portrait
            if currentSongArtSongID == updated.songId {
                upsertStoryLocally(updated, orientation: orient)
                if updated.isInFlight {
                    scheduleSongArtStoryPollIfNeeded(for: updated.songId, orientation: orient, storyID: updated.id)
                }
            }
            showToast("已排入重画第 \(sceneNo) 幕")
            return updated
        } catch {
            showToast("重画此幕失败，请稍后重试")
            return nil
        }
    }

    @discardableResult
    func deleteStory(_ story: SongArtStory) async -> Bool {
        if !isDemoMode {
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法删除连续故事")
                return false
            }
        }
        let orient = SongArtOrientation(rawValue: story.orientation) ?? .portrait
        let prevLandscape = currentLandscapeStories
        let prevPortrait = currentPortraitStories
        let prevActive = activeStoryIDBySong
        if orient.isLandscape {
            currentLandscapeStories.removeAll { $0.id == story.id }
        } else {
            currentPortraitStories.removeAll { $0.id == story.id }
        }
        if activeStoryIDBySong[story.songId] == story.id {
            activeStoryIDBySong.removeValue(forKey: story.songId)
        }
        if isDemoMode {
            demoStoriesBySong[story.songId]?.removeAll { $0.id == story.id }
            showToast("已删除连续故事")
            return true
        }
        do {
            try await library.authed { try await $0.deleteSongArtStory(storyID: story.id, token: $1) }
            showToast("已删除连续故事")
            return true
        } catch {
            if currentSongArtSongID == nil || currentSongArtSongID == story.songId {
                currentLandscapeStories = prevLandscape
                currentPortraitStories = prevPortrait
                activeStoryIDBySong = prevActive
            }
            showToast("删除连续故事失败")
            return false
        }
    }

    private func upsertStoryLocally(_ story: SongArtStory, orientation: SongArtOrientation) {
        if orientation.isLandscape {
            if let idx = currentLandscapeStories.firstIndex(where: { $0.id == story.id }) {
                currentLandscapeStories[idx] = story
            } else {
                currentLandscapeStories.insert(story, at: 0)
            }
        } else {
            if let idx = currentPortraitStories.firstIndex(where: { $0.id == story.id }) {
                currentPortraitStories[idx] = story
            } else {
                currentPortraitStories.insert(story, at: 0)
            }
        }
    }
}

extension YinqiStore {
    // MARK: - Creator Submit, Queue Cancel & Archive

    func queueItems(forSongID songID: String) -> [SongArtQueueItem] {
        if currentSongArtSongID == songID {
            return currentSongArtQueue
        }
        let server = songArtQueueBySong[songID] ?? []
        let serverTokens = Set(server.map(\.clientToken).filter { !$0.isEmpty })
        let optimistic = (optimisticQueueItemsBySong[songID] ?? []).filter {
            $0.clientToken.isEmpty || !serverTokens.contains($0.clientToken)
        }
        return server + optimistic
    }

    func recentArtError(forSongID songID: String) -> String? {
        if let perSong = songArtRecentErrorBySong[songID], !perSong.isEmpty {
            return perSong
        }
        if currentSongArtSongID == songID, let cur = currentSongArtRecentError, !cur.isEmpty {
            return cur
        }
        return nil
    }

    func refreshSongArtQueue(for song: Song) async {
        if isDemoMode { return }
        guard library.signedIn, player.network.isOnline else { return }
        guard let res = try? await library.songArtImages(song.id, albumID: song.albumId) else { return }
        let serverTokens = Set(res.queue.map(\.clientToken).filter { !$0.isEmpty })
        var pendingOpt = optimisticQueueItemsBySong[song.id] ?? []
        if res.activeJobs <= 0 && res.queue.isEmpty {
            pendingOpt = []
        } else {
            pendingOpt.removeAll { !$0.clientToken.isEmpty && serverTokens.contains($0.clientToken) }
        }
        optimisticQueueItemsBySong[song.id] = pendingOpt.isEmpty ? nil : pendingOpt
        songArtQueueBySong[song.id] = res.queue + pendingOpt
        let trimmedErr = res.recentError?.trimmingCharacters(in: .whitespacesAndNewlines)
        songArtRecentErrorBySong[song.id] = (res.activeJobs <= 0 && !(trimmedErr?.isEmpty ?? true)) ? trimmedErr : nil
        if currentSongArtSongID == song.id {
            applySongArtResponse(res)
        }
    }

    @discardableResult
    func submitCreatorDraw(
        for song: Song,
        mode: SongArtCreatorMode,
        drawCount: Int? = nil,
        batchMode: SongArtBatchMode = .diff,
        styleMode: String = "auto",
        styleKey: String = "film",
        stylePool: [String] = [],
        subject: String = "song",
        outfit: SongArtOutfitChip? = nil,
        shotChips: [SongArtShotChip] = [],
        note: String = "",
        ideaDraft: SongArtIdeaDraft? = nil,
        selectedRoles: [SongArtLineupRole] = [],
        preset: SongArtAspectPreset = .mobileFull,
        countOverride: Int? = nil,
        artForm: String? = nil,
        formRotation: SongArtFormRotation? = nil,
        lookSnapshot: [String: Any]? = nil,
        intentOverrides: [String: Any]? = nil
    ) async -> Bool {
        guard !isDrawingSongArt else { return false }
        let roles = ideaDraft?.roles ?? selectedRoles
        let rawCount = countOverride ?? drawCount ?? (mode == .triple ? 3 : 1)
        let count = ideaDraft != nil ? 1 : max(1, min(9, rawCount))
        var chipKeys = shotChips.map(\.rawValue)
        if let outfitKey = outfit?.chipKey, !chipKeys.contains(outfitKey) {
            chipKeys.insert(outfitKey, at: 0)
        }
        let resolvedStyles: [String] = {
            if let draft = ideaDraft { return [draft.styleKey] }
            if styleMode == "preset" { return [styleKey.isEmpty ? "film" : styleKey] }
            return [styleMode.isEmpty ? "auto" : styleMode]
        }()
        let resolvedStylePool: [String]? = {
            guard ideaDraft == nil, (styleMode == "rotate" || styleMode == "limited"), !stylePool.isEmpty else { return nil }
            return stylePool
        }()
        let groupedRoles = MusicHTTP.groupedIdeaCast(from: roles)
        // 后端约束：`idea_cast` 仅允许单张且明确 1 个画风（`n == 1 && len(styles) == 1`），格式为 `{team: [names]}`（1~3 位角色）
        let resolvedIdeaCast: [String: [String]]? = (count == 1 && resolvedStyles.count == 1) ? groupedRoles : nil
        let resolvedSubjects = subject.isEmpty ? ["song"] : [subject]
        let tokenPrefix = ideaDraft?.clientTokenPrefix ?? "opt-"
        let clientToken = "\(tokenPrefix)\(UUID().uuidString.prefix(8))"
        let styleLabel = ideaDraft?.isBlindMystery == true
            ? "命运盲盒"
            : SongArtStyleFamily.label(forKey: resolvedStyles.first ?? "auto", in: songArtSettings?.styleCatalog ?? [])
        let queueLabel = count > 1 ? "\(styleLabel) · \(count) 张" : "\(styleLabel) · 单张"
        let optimistic = SongArtQueueItem(
            id: clientToken,
            clientToken: clientToken,
            kind: "storyboarding",
            songId: song.id,
            label: queueLabel,
            count: count,
            note: ideaDraft?.isBlindMystery == true ? "" : note,
            state: "storyboarding",
            orientation: preset.isPortrait ? "portrait" : "landscape"
        )

        // 只要携带了 intent（含 art_form / form_rotation / intentOverrides / lookSnapshot），必须输出后端 `apply_batch_draw_intent` 要求的完整快照
        let shouldSendIntent = (artForm != nil || formRotation != nil || intentOverrides != nil || lookSnapshot != nil)
        let intentPayload: [String: Any]? = {
            guard shouldSendIntent else { return nil }
            let baseSettings = songArtSettings ?? SongArtSettingsResponse()
            let overrideSubject = (intentOverrides?["subject"] as? String) ?? subject
            let overrideStyle = (intentOverrides?["style"] as? String) ?? (ideaDraft != nil ? "preset" : styleMode)
            let overrideFixed = (intentOverrides?["style_fixed"] as? String) ?? (ideaDraft?.styleKey ?? styleKey)
            let overridePool = (intentOverrides?["style_pool"] as? [String]) ?? (stylePool.isEmpty ? nil : stylePool)
            let overrideCastCount = intentOverrides?["cast_count"] as? String
            let overrideMoment = intentOverrides?["moment"] as? Bool
            let castOverride: [String: [String]?]? = {
                if let groupedRoles, count > 1 {
                    return groupedRoles.mapValues { Optional($0) }
                }
                return nil
            }()
            var full = baseSettings.encodeBatchIntent(
                subjectOverride: overrideSubject,
                castOverride: castOverride,
                castCountOverride: overrideCastCount,
                styleOverride: overrideStyle,
                styleFixedOverride: overrideFixed,
                stylePoolOverride: overridePool,
                momentOverride: overrideMoment,
                artFormOverride: artForm ?? (intentOverrides?["art_form"] as? String),
                formRotationOverride: formRotation
            )
            if let extra = intentOverrides {
                for (k, v) in extra where full[k] == nil {
                    full[k] = v
                }
            }
            return full
        }()

        songArtRecentErrorBySong[song.id] = nil
        if currentSongArtSongID == song.id {
            currentSongArtRecentError = nil
        }

        if isDemoMode {
            pushOptimisticQueueItem(optimistic, forSongID: song.id)
            if currentSongArtSongID == song.id {
                currentSongArtActiveJobs = max(currentSongArtActiveJobs + count, count)
            }
            showToast(count > 1 ? "已排入连画 \(count) 张" : "已排入画一张")
            return true
        }

        guard library.signedIn, player.network.isOnline else {
            let msg = "需要联网才能绘制曲绘"
            songArtRecentErrorBySong[song.id] = msg
            if currentSongArtSongID == song.id { currentSongArtRecentError = msg }
            showToast(msg)
            return false
        }

        isDrawingSongArt = true
        defer { isDrawingSongArt = false }
        let baselineImageIDsBeforeSubmit: Set<Int>? = (currentSongArtSongID == song.id)
            ? Set((preset.isPortrait ? currentPortraitSongArtImages : currentLandscapeSongArtImages).map(\.imageId))
            : nil
        pushOptimisticQueueItem(optimistic, forSongID: song.id)

        do {
            let res = try await library.authed {
                try await $0.submitSongArtBatch(
                    song: song,
                    subjects: resolvedSubjects,
                    styles: resolvedStyles,
                    stylePool: resolvedStylePool,
                    outfit: outfit?.rawValue,
                    count: count,
                    mode: batchMode,
                    note: note,
                    chips: chipKeys,
                    size: preset.sizeParam,
                    ideaCast: resolvedIdeaCast,
                    intent: intentPayload,
                    lookSnapshot: lookSnapshot,
                    clientToken: clientToken,
                    token: $1
                )
            }
            if res.ok == false {
                removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
                let msg = res.error ?? "曲绘提交失败"
                songArtRecentErrorBySong[song.id] = msg
                if currentSongArtSongID == song.id { currentSongArtRecentError = msg }
                showToast(msg)
                return false
            }
            if res.mode == "hold" {
                removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
                let msg = res.reason == "locked" ? "曲绘队列正在维护或已锁定，暂未入队" : "当前暂未排入绘制"
                songArtRecentErrorBySong[song.id] = msg
                if currentSongArtSongID == song.id { currentSongArtRecentError = msg }
                showToast(msg)
                return false
            }
            if res.mode == "canceled" {
                removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
                showToast("该次排画已撤回")
                return false
            }
            if let baselineImageIDsBeforeSubmit {
                pendingUserSongArtDraws[song.id] = PendingSongArtDraw(isPortrait: preset.isPortrait, baselineImageIDs: baselineImageIDsBeforeSubmit)
            }
            if currentSongArtSongID == song.id {
                currentSongArtRecentError = nil
                currentSongArtActiveJobs = max(currentSongArtActiveJobs + count, count)
                scheduleSongArtPollIfNeeded()
            } else {
                Task { [weak self] in
                    await self?.refreshSongArtQueue(for: song)
                }
            }
            showToast(count > 1 ? "已排入连画 \(count) 张" : "已开始绘制曲绘")
            return true
        } catch {
            removeOptimisticQueueItem(id: clientToken, forSongID: song.id)
            let msg = "曲绘提交失败，请稍后重试"
            songArtRecentErrorBySong[song.id] = msg
            if currentSongArtSongID == song.id { currentSongArtRecentError = msg }
            showToast(msg)
            return false
        }
    }

    /// 对应箱庭「换个角度画 1 张」：保留当前图画风与角色线索，换机位景别和瞬间新画 1 张。
    @discardableResult
    func submitAngleVariation(
        for song: Song,
        source: SongArtImage,
        preset: SongArtAspectPreset = .desktop3x2
    ) async -> Bool {
        let roles: [SongArtLineupRole] = (source.ideaCast ?? [:]).flatMap { team, names in
            names.map { SongArtLineupRole(team: team, name: $0) }
        }
        let styleKey = source.styleKey ?? "film"
        let angleNote = "沿用这张图的画风与气质，但换一个完全不同的机位角度、景别与叙事瞬间重新构图，不重复原构图姿势"
        return await submitCreatorDraw(
            for: song,
            mode: .single,
            batchMode: .diff,
            styleMode: source.styleKey != nil ? "preset" : "auto",
            styleKey: styleKey,
            subject: roles.isEmpty ? (songArtSettings?.subject ?? "song") : (Set(roles.map(\.team)).count > 1 ? "mix" : "cast"),
            note: angleNote,
            selectedRoles: roles,
            preset: preset,
            countOverride: 1
        )
    }

    @discardableResult
    func cancelSongArtQueueItem(_ item: SongArtQueueItem) async -> Bool {
        let targetSongID = item.songId.isEmpty ? (currentSongArtSongID ?? "") : item.songId
        if !isDemoMode {
            if item.isOptimistic && !library.signedIn {
                removeOptimisticQueueItem(id: item.id, forSongID: targetSongID)
                showToast("已移除本地待确认项，登录后请核对队列")
                return false
            }
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法撤回任务")
                return false
            }
            do {
                let res = try await library.authed { try await $0.cancelSongArtQueue(itemID: item.id, token: $1) }
                guard res.ok == true, res.cancelled != false else { showToast(res.error ?? "撤回未确认"); return false }
            } catch {
                showToast("撤回未确认，请刷新队列")
                return false
            }
        }
        removeOptimisticQueueItem(id: item.id, forSongID: targetSongID)
        if var cached = songArtQueueBySong[targetSongID] {
            cached.removeAll { $0.id == item.id }
            songArtQueueBySong[targetSongID] = cached.isEmpty ? nil : cached
        }
        if currentSongArtSongID == targetSongID {
            currentSongArtQueue.removeAll { $0.id == item.id }
            currentSongArtActiveJobs = max(0, currentSongArtActiveJobs - item.count)
        }
        showToast("已撤回排画任务")
        return true
    }

    private func adjustGalleryFacetCounts(
        deltaAll: Int = 0,
        deltaStarred: Int = 0,
        deltaArchived: Int = 0,
        deltaDefects: Int = 0
    ) {
        guard let cur = songArtGalleryFacets else { return }
        let c = cur.counts
        songArtGalleryFacets = SongArtGalleryFacets(
            counts: SongArtGalleryCounts(
                all: max(0, c.all + deltaAll),
                starred: max(0, c.starred + deltaStarred),
                defects: max(0, c.defects + deltaDefects),
                archived: max(0, c.archived + deltaArchived),
                landscape: c.landscape,
                portrait: c.portrait
            ),
            albums: cur.albums,
            artists: cur.artists,
            styles: cur.styles
        )
    }

    @discardableResult
    func archiveSongArtImage(imageID: Int, archived: Bool, songID: String) async -> Bool {
        if !isDemoMode {
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法同步归档")
                return false
            }
        }

        let prevAll = currentSongArtImages
        let prevPortrait = currentPortraitSongArtImages
        let prevLandscape = currentLandscapeSongArtImages
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevCover = currentSongArtCoverID
        let prevArchivedCount = currentSongArtArchivedCount
        let prevGallery = songArtGallery
        let prevGalleryTotal = songArtGalleryTotal
        let prevFacets = songArtGalleryFacets

        let matchesCurrentSong = (currentSongArtSongID == nil || currentSongArtSongID == songID)
        let capturedGallerySeq = galleryRequestSeq
        let oldGalleryItem = songArtGallery.first(where: { $0.imageId == imageID })
            ?? demoAllGalleryItems.first(where: { $0.imageId == imageID })
        let wasArchived = oldGalleryItem?.archived == true
        let wasStarred = oldGalleryItem?.starred == true
            || currentSongArtImages.first(where: { $0.imageId == imageID })?.starred == true

        if archived {
            if matchesCurrentSong {
                currentSongArtImages.removeAll { $0.imageId == imageID }
                currentPortraitSongArtImages.removeAll { $0.imageId == imageID }
                currentLandscapeSongArtImages.removeAll { $0.imageId == imageID }
                if currentPortraitSongArtCoverID == imageID {
                    currentPortraitSongArtCoverID = currentPortraitSongArtImages.first?.imageId
                }
                if currentLandscapeSongArtCoverID == imageID {
                    currentLandscapeSongArtCoverID = currentLandscapeSongArtImages.first?.imageId
                }
                if currentSongArtCoverID == imageID {
                    currentSongArtCoverID = currentPortraitSongArtCoverID ?? currentLandscapeSongArtCoverID
                }
                currentSongArtArchivedCount += 1
            }
            if lastGalleryQuery.filter != "archived" && lastGalleryQuery.filter != "defects" {
                let before = songArtGallery.count
                songArtGallery.removeAll { $0.imageId == imageID }
                if songArtGallery.count < before { songArtGalleryTotal = max(0, songArtGalleryTotal - 1) }
            } else {
                songArtGallery = songArtGallery.map { $0.imageId == imageID ? $0.withArchived(true) : $0 }
            }
            if !wasArchived {
                adjustGalleryFacetCounts(
                    deltaAll: -1,
                    deltaStarred: wasStarred ? -1 : 0,
                    deltaArchived: 1
                )
            }
        } else {
            if matchesCurrentSong {
                currentSongArtArchivedCount = max(0, currentSongArtArchivedCount - 1)
            }
            if lastGalleryQuery.filter == "archived" {
                let before = songArtGallery.count
                songArtGallery.removeAll { $0.imageId == imageID }
                if songArtGallery.count < before { songArtGalleryTotal = max(0, songArtGalleryTotal - 1) }
            } else {
                songArtGallery = songArtGallery.map { $0.imageId == imageID ? $0.withArchived(false) : $0 }
            }
            if wasArchived {
                adjustGalleryFacetCounts(
                    deltaAll: 1,
                    deltaStarred: wasStarred ? 1 : 0,
                    deltaArchived: -1
                )
            }
        }

        func rollback() {
            if currentSongArtSongID == nil || currentSongArtSongID == songID {
                currentSongArtImages = prevAll
                currentPortraitSongArtImages = prevPortrait
                currentLandscapeSongArtImages = prevLandscape
                currentPortraitSongArtCoverID = prevPortraitCover
                currentLandscapeSongArtCoverID = prevLandscapeCover
                currentSongArtCoverID = prevCover
                currentSongArtArchivedCount = prevArchivedCount
            }
            if galleryRequestSeq == capturedGallerySeq {
                songArtGallery = prevGallery
                songArtGalleryTotal = prevGalleryTotal
                songArtGalleryFacets = prevFacets
            }
        }

        if isDemoMode {
            if let idx = demoAllGalleryItems.firstIndex(where: { $0.imageId == imageID }) {
                demoAllGalleryItems[idx] = demoAllGalleryItems[idx].withArchived(archived)
            }
            showToast(archived ? "已归档隐藏，可在画册「已隐藏」恢复" : "已恢复曲绘")
            return true
        }

        do {
            let res = try await library.authed { try await $0.archiveSongArtImage(imageID: imageID, archived: archived, songID: songID, token: $1) }
            if res.ok == false {
                rollback()
                showToast(res.error ?? (archived ? "归档失败" : "恢复失败"))
                return false
            }
            showToast(archived ? "已归档隐藏，可在画册「已隐藏」恢复" : "已恢复曲绘")
            if !archived, let song = player.current, song.id == songID {
                refreshSongArtSilently(for: song)
            }
            return true
        } catch {
            rollback()
            showToast(archived ? "归档失败" : "恢复失败")
            return false
        }
    }

    func pushOptimisticQueueItem(_ item: SongArtQueueItem, forSongID songID: String) {
        var list = optimisticQueueItemsBySong[songID] ?? []
        list.removeAll { $0.id == item.id }
        list.insert(item, at: 0)
        optimisticQueueItemsBySong[songID] = list
        if currentSongArtSongID == songID {
            currentSongArtQueue.removeAll { $0.id == item.id }
            currentSongArtQueue.insert(item, at: 0)
        }
    }

    func removeOptimisticQueueItem(id: String, forSongID songID: String) {
        if var list = optimisticQueueItemsBySong[songID] {
            list.removeAll { $0.id == id }
            optimisticQueueItemsBySong[songID] = list.isEmpty ? nil : list
        }
        if currentSongArtSongID == songID {
            currentSongArtQueue.removeAll { $0.id == id }
        }
    }

    // MARK: - Gallery Filtered Loading & Infinite Pagination

    func loadSongArtGalleryFiltered(
        reset: Bool = true,
        filter: String = "all",
        orientation: String = "",
        style: String = "",
        albumID: String = "",
        artist: String = "",
        query: String = "",
        limit: Int = 90
    ) async {
        let nextQuery = SongArtGalleryQuery(
            filter: filter,
            orientation: orientation,
            style: style,
            albumID: albumID,
            artist: artist,
            query: query,
            limit: limit
        )
        if reset {
            if nextQuery != lastGalleryQuery {
                songArtGallery = []
                songArtGalleryNextOffset = nil
                songArtGalleryTotal = 0
            }
            lastGalleryQuery = nextQuery
        }

        if isDemoMode {
            galleryLoadFailed = false
            let filtered = filterDemoGalleryItems(using: nextQuery)
            songArtGallery = filtered
            songArtGalleryTotal = filtered.count
            songArtGalleryNextOffset = nil
            return
        }

        guard library.signedIn, player.network.isOnline else { galleryLoadFailed = true; return }
        galleryLoadFailed = false
        let offset: Int
        let seq: Int
        if reset {
            galleryRequestSeq &+= 1
            seq = galleryRequestSeq
            isLoadingSongArtGallery = true
            isLoadingMoreGallery = false
            offset = 0
        } else {
            guard !isLoadingMoreGallery, !isLoadingSongArtGallery, let nextOff = songArtGalleryNextOffset else { return }
            seq = galleryRequestSeq
            isLoadingMoreGallery = true
            offset = nextOff
        }
        defer {
            if galleryRequestSeq == seq {
                if reset { isLoadingSongArtGallery = false } else { isLoadingMoreGallery = false }
            }
        }

        if let res = try? await library.authed({
            try await $0.fetchSongArtGallery(
                filter: filter,
                orientation: orientation,
                style: style,
                albumID: albumID,
                artist: artist,
                query: query,
                limit: limit,
                offset: offset,
                token: $1
            )
        }) {
            guard !Task.isCancelled, galleryRequestSeq == seq, lastGalleryQuery == nextQuery else { return }
            if reset {
                songArtGallery = res.items
            } else {
                let existingIDs = Set(songArtGallery.map(\.imageId))
                let appended = res.items.filter { !existingIDs.contains($0.imageId) }
                songArtGallery.append(contentsOf: appended)
            }
            songArtGalleryTotal = res.total ?? songArtGallery.count
            songArtGalleryNextOffset = res.nextOffset
            if let facets = res.facets {
                songArtGalleryFacets = facets
            }
        } else if !Task.isCancelled, galleryRequestSeq == seq, lastGalleryQuery == nextQuery {
            galleryLoadFailed = true
        }
    }

    func loadMoreSongArtGalleryIfNeeded() async {
        guard songArtGalleryNextOffset != nil, !isLoadingMoreGallery, !isLoadingSongArtGallery else { return }
        let q = lastGalleryQuery
        await loadSongArtGalleryFiltered(
            reset: false,
            filter: q.filter,
            orientation: q.orientation,
            style: q.style,
            albumID: q.albumID,
            artist: q.artist,
            query: q.query,
            limit: q.limit
        )
    }

    private func filterDemoGalleryItems(using q: SongArtGalleryQuery) -> [SongArtGalleryItem] {
        let lowQ = q.query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return demoAllGalleryItems.filter { item in
            let isArch = item.archived == true
            if q.filter == "archived" {
                if !isArch { return false }
            } else if q.filter == "defects" {
                if item.defectTags.isEmpty { return false }
            } else {
                if isArch { return false }
                if q.filter == "starred" && !item.starred { return false }
            }
            if !q.orientation.isEmpty {
                let wantPortrait = q.orientation.lowercased() == "portrait"
                if item.isPortrait != wantPortrait { return false }
            }
            if !q.style.isEmpty && item.styleKey != q.style { return false }
            if !q.albumID.isEmpty && item.albumId != q.albumID { return false }
            if !q.artist.isEmpty && item.artist != q.artist { return false }
            if !lowQ.isEmpty {
                let hay = "\(item.title) \(item.artist) \(item.album) \(item.styleLabel ?? "")".lowercased()
                if !hay.contains(lowQ) { return false }
            }
            return true
        }
    }

    // MARK: - Cast Lineups & Character Reference Deck

    func loadSongArtLineups() async {
        if isDemoMode { return }
        guard library.signedIn, player.network.isOnline else { return }
        if let list = try? await library.authed({ try await $0.fetchSongArtLineups(includeHistory: false, token: $1) }) {
            songArtLineups = list
        }
    }

    @discardableResult
    func saveSongArtLineup(operation: String, roles: [SongArtLineupRole]) async -> Bool {
        let lineup = SongArtLineup(roles: roles)
        if isDemoMode {
            songArtLineups.removeAll { $0.id == lineup.id }
            if operation == "add" { songArtLineups.insert(lineup, at: 0) }
            showToast(operation == "add" ? "已收藏该角色阵容" : "已移出收藏阵容")
            return true
        }
        guard library.signedIn, player.network.isOnline else { return false }
        do {
            songArtLineups = try await library.authed { try await $0.saveSongArtLineup(operation: operation, roles: roles, token: $1) }
            showToast(operation == "add" ? "已收藏该角色阵容" : "已移出收藏阵容")
            return true
        } catch {
            showToast("阵容更新失败")
            return false
        }
    }

    func loadSongArtDeck(for song: Song) async {
        if let deck = await fetchSongArtDeckSnapshot(for: song) {
            if currentSongArtSongID == nil || currentSongArtSongID == song.id || player.current?.id == song.id {
                currentSongArtDeck = deck
            }
        }
    }

    /// 独立的按歌曲拉取底牌快照方法（不污染当前播放曲目的 `currentSongArtDeck`）
    func fetchSongArtDeckSnapshot(for song: Song) async -> SongArtDeckResponse? {
        if isDemoMode {
            if let cur = currentSongArtDeck, cur.songId == song.id { return cur }
            return SongArtDeckResponse(
                ok: true,
                songId: song.id,
                artistKey: song.artist,
                canLockArtist: !song.artist.isEmpty,
                active: SongArtDeckActive(scope: "auto", characterName: "", imageIds: [], sourceUrl: ""),
                candidates: currentSongArtDeck?.candidates ?? []
            )
        }
        guard library.signedIn, player.network.isOnline else { return nil }
        isLoadingSongArtDeck = true
        defer { isLoadingSongArtDeck = false }
        return try? await library.authed {
            try await $0.fetchSongArtDeck(
                songID: song.id,
                title: song.title,
                artist: song.artist,
                album: song.album,
                token: $1
            )
        }
    }

    func searchSongArtDeck(for song: Song, query: String) async -> [SongArtDeckCandidate] {
        let clean = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return [] }
        if isDemoMode {
            return currentSongArtDeck?.candidates.filter { $0.label.localizedCaseInsensitiveContains(clean) } ?? []
        }
        guard library.signedIn, player.network.isOnline else { return [] }
        let res = try? await library.authed {
            try await $0.searchSongArtDeck(
                songID: song.id,
                query: clean,
                title: song.title,
                artist: song.artist,
                album: song.album,
                token: $1
            )
        }
        return res?.candidates ?? []
    }

    @discardableResult
    func saveSongArtDeck(
        for song: Song,
        scope: String,
        characterName: String,
        imageIDs: [Int],
        imageURLs: [String] = [],
        dataURL: String = "",
        clearArtist: Bool = false
    ) async -> Bool {
        if isDemoMode {
            let nextActive = SongArtDeckActive(
                scope: scope == "clear" ? "auto" : scope,
                characterName: scope == "clear" ? "" : characterName,
                imageIds: scope == "clear" ? [] : Array(imageIDs.prefix(SongArtDeckResponse.maxLockedLooks)),
                sourceUrl: imageURLs.first ?? ""
            )
            currentSongArtDeck = SongArtDeckResponse(
                ok: true,
                songId: song.id,
                artistKey: song.artist,
                canLockArtist: !song.artist.isEmpty,
                active: nextActive,
                candidates: currentSongArtDeck?.candidates ?? []
            )
            showToast(scope == "clear" ? "已恢复自动识别参考图" : "已保存角色参考底牌")
            return true
        }
        guard library.signedIn, player.network.isOnline else { return false }
        do {
            let updated = try await library.authed {
                try await $0.saveSongArtDeck(
                    songID: song.id,
                    scope: scope,
                    characterName: characterName,
                    imageIDs: imageIDs,
                    imageURLs: imageURLs,
                    dataURL: dataURL,
                    clearArtist: clearArtist,
                    title: song.title,
                    artist: song.artist,
                    album: song.album,
                    token: $1
                )
            }
            if updated.ok == false {
                showToast(updated.error ?? "底牌保存失败")
                return false
            }
            if currentSongArtSongID == nil || currentSongArtSongID == song.id || player.current?.id == song.id {
                currentSongArtDeck = updated
            }
            showToast(scope == "clear" ? "已恢复自动识别参考图" : "已保存角色参考底牌")
            return true
        } catch {
            showToast("底牌保存失败，请稍后重试")
            return false
        }
    }

    // MARK: - Album Art Prefs & Batch Fill

    func loadAlbumArtPrefs(albumID: String) async -> SongArtAlbumPrefs? {
        if let cached = albumArtPrefsCache[albumID], isDemoMode {
            return cached
        }
        if isDemoMode {
            let fallback = SongArtAlbumPrefs(albumId: albumID, styleKey: "", styleLabel: "跟随全局")
            albumArtPrefsCache[albumID] = fallback
            return fallback
        }
        guard library.signedIn, player.network.isOnline else { return albumArtPrefsCache[albumID] }
        if let prefs = try? await library.authed({ try await $0.fetchAlbumArtPrefs(albumID: albumID, token: $1) }) {
            albumArtPrefsCache[albumID] = prefs
            return prefs
        }
        return albumArtPrefsCache[albumID]
    }

    @discardableResult
    func saveAlbumArtPrefs(
        albumID: String,
        albumName: String,
        artistName: String,
        styleKey: String?,
        subject: String? = nil
    ) async -> SongArtAlbumPrefs? {
        if isDemoMode {
            let key = styleKey ?? ""
            let label = key.isEmpty ? "跟随全局" : SongArtStyleFamily.label(forKey: key)
            let saved = SongArtAlbumPrefs(
                albumId: albumID,
                albumName: albumName,
                artistName: artistName,
                styleKey: key,
                styleLabel: label,
                subject: subject ?? ""
            )
            albumArtPrefsCache[albumID] = saved
            showToast(key.isEmpty ? "本专画风已改为跟随全局" : "已为本专定为「\(label)」")
            return saved
        }
        guard library.signedIn, player.network.isOnline else { return nil }
        do {
            let saved = try await library.authed {
                try await $0.saveAlbumArtPrefs(
                    albumID: albumID,
                    albumName: albumName,
                    artistName: artistName,
                    styleKey: styleKey,
                    subject: subject,
                    token: $1
                )
            }
            albumArtPrefsCache[albumID] = saved
            showToast(saved.styleKey.isEmpty ? "本专画风已改为跟随全局" : "已为本专定为「\(saved.styleLabel)」")
            return saved
        } catch {
            showToast("保存专辑画风失败")
            return nil
        }
    }

    @discardableResult
    func fillAlbumArt(
        albumID: String,
        albumName: String,
        artistName: String,
        songs: [Song],
        styleKey: String = ""
    ) async -> SongArtAlbumFillResponse? {
        if isDemoMode {
            let total = songs.count
            let queued = min(8, max(1, total))
            let rem = max(0, total - queued)
            let res = SongArtAlbumFillResponse(
                ok: true,
                albumId: albumID,
                styleKey: styleKey,
                styleLabel: styleKey.isEmpty ? "胶片水彩" : SongArtStyleFamily.label(forKey: styleKey),
                queued: queued,
                alreadyReady: 0,
                pending: 0,
                remaining: rem,
                totalTracks: total
            )
            showToast(res.toastSummary)
            return res
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("需要联网才能补画本专")
            return nil
        }
        do {
            let res = try await library.authed {
                try await $0.fillAlbumArt(
                    albumID: albumID,
                    albumName: albumName,
                    artistName: artistName,
                    songs: songs,
                    styleKey: styleKey,
                    token: $1
                )
            }
            showToast(res.toastSummary)
            return res
        } catch {
            showToast("整专补画提交失败")
            return nil
        }
    }

    // MARK: - Rules, Settings & Rating Local Sync

    static func mergedSongArtSettings(
        _ updated: SongArtSettingsResponse,
        preserving previous: SongArtSettingsResponse?
    ) -> SongArtSettingsResponse {
        SongArtSettingsResponse(
            subject: updated.subject,
            style: updated.style,
            styleFixed: updated.styleFixed,
            styleCatalog: updated.styleCatalog.isEmpty ? (previous?.styleCatalog ?? []) : updated.styleCatalog,
            stylePool: updated.stylePool.isEmpty ? (previous?.stylePool ?? []) : updated.stylePool,
            favoriteStyles: updated.favoriteStyles.isEmpty ? (previous?.favoriteStyles ?? []) : updated.favoriteStyles,
            castCatalog: (updated.castCatalog?.allUnits.isEmpty == false) ? updated.castCatalog : previous?.castCatalog,
            autoFavorites: updated.autoFavorites,
            autoAll: updated.autoAll,
            autoAfter: updated.autoAfter,
            everywhere: updated.everywhere,
            keep: updated.keep,
            moment: updated.moment,
            albumReuse: updated.albumReuse,
            cast: updated.cast,
            count: updated.count,
            favorites: updated.favorites,
            drawCount: updated.drawCount,
            defaultOutfit: updated.defaultOutfit,
            storyMode: updated.storyMode,
            storyScenes: updated.storyScenes,
            artForm: updated.artForm,
            formRotation: updated.formRotation
        )
    }

    @discardableResult
    func updateSongArtRules(_ rules: SongArtRulesConfig) async -> Bool {
        let prevSettings = songArtSettings
        if let cur = prevSettings {
            songArtSettings = SongArtSettingsResponse(
                subject: cur.subject,
                style: cur.style,
                styleFixed: cur.styleFixed,
                styleCatalog: cur.styleCatalog,
                stylePool: cur.stylePool,
                favoriteStyles: cur.favoriteStyles,
                castCatalog: cur.castCatalog,
                autoFavorites: rules.autoFavorites,
                autoAll: rules.autoAll,
                autoAfter: rules.autoAfter,
                everywhere: rules.everywhere,
                keep: rules.keep,
                moment: rules.moment,
                albumReuse: rules.albumReuse,
                cast: cur.cast,
                count: cur.count,
                favorites: cur.favorites,
                drawCount: cur.drawCount,
                defaultOutfit: cur.defaultOutfit,
                storyMode: cur.storyMode,
                storyScenes: cur.storyScenes,
                artForm: cur.artForm,
                formRotation: cur.formRotation
            )
        }
        if isDemoMode {
            showToast("已保存曲绘规则")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            songArtSettings = prevSettings
            showToast("当前离线，无法保存曲绘规则")
            return false
        }
        do {
            let updated = try await library.authed { try await $0.saveSongArtSettings(rules.toPayload(), token: $1) }
            songArtSettings = Self.mergedSongArtSettings(updated, preserving: prevSettings)
            showToast("已保存曲绘规则")
            return true
        } catch {
            songArtSettings = prevSettings
            showToast("保存曲绘规则失败")
            return false
        }
    }

    @discardableResult
    func updateSongArtSettings(
        subject: String? = nil,
        style: String? = nil,
        styleFixed: String? = nil,
        stylePool: [String]? = nil,
        cast: [String: [String]?]? = nil,
        count: String? = nil,
        favorites: [String]? = nil,
        drawCount: Int? = nil,
        defaultOutfit: String? = nil,
        storyMode: String? = nil,
        storyScenes: Int? = nil,
        artForm: String? = nil,
        formRotation: SongArtFormRotation? = nil,
        rules: SongArtRulesConfig? = nil,
        toastMessage: String? = nil
    ) async -> Bool {
        var payload: [String: Any] = rules?.toPayload() ?? [:]
        if let subject { payload["subject"] = subject }
        if let style { payload["style"] = style }
        if let styleFixed { payload["style_fixed"] = styleFixed }
        if let stylePool, !stylePool.isEmpty { payload["style_pool"] = stylePool }
        if let count { payload["count"] = count }
        if let favorites { payload["favorites"] = favorites }
        let clampedDrawCount = drawCount.map { max(1, min(9, $0)) }
        if let clampedDrawCount { payload["draw_count"] = clampedDrawCount }
        if let defaultOutfit { payload["default_outfit"] = defaultOutfit }
        if let storyMode { payload["story_mode"] = storyMode }
        if let storyScenes { payload["story_scenes"] = max(2, min(8, storyScenes)) }
        if let artForm { payload["art_form"] = artForm }
        if let formRotation { payload["form_rotation"] = formRotation.toPayload() }
        if let cast {
            var encoded: [String: Any] = [:]
            for (k, v) in cast {
                if let list = v { encoded[k] = list } else { encoded[k] = NSNull() }
            }
            payload["cast"] = encoded
        }
        songArtSettingsSeq &+= 1
        let capturedSeq = songArtSettingsSeq
        let prevSettings = songArtSettings
        let cur = prevSettings ?? SongArtSettingsResponse()
        songArtSettings = SongArtSettingsResponse(
            subject: subject ?? cur.subject,
            style: style ?? cur.style,
            styleFixed: styleFixed ?? cur.styleFixed,
            styleCatalog: cur.styleCatalog,
            stylePool: (stylePool?.isEmpty == false ? stylePool! : cur.stylePool),
            favoriteStyles: cur.favoriteStyles,
            castCatalog: cur.castCatalog,
            autoFavorites: rules?.autoFavorites ?? cur.autoFavorites,
            autoAll: rules?.autoAll ?? cur.autoAll,
            autoAfter: rules?.autoAfter ?? cur.autoAfter,
            everywhere: rules?.everywhere ?? cur.everywhere,
            keep: rules?.keep ?? cur.keep,
            moment: rules?.moment ?? cur.moment,
            albumReuse: rules?.albumReuse ?? cur.albumReuse,
            cast: cast ?? cur.cast,
            count: count ?? cur.count,
            favorites: favorites ?? cur.favorites,
            drawCount: clampedDrawCount ?? cur.drawCount,
            defaultOutfit: defaultOutfit ?? cur.defaultOutfit,
            storyMode: storyMode ?? cur.storyMode,
            storyScenes: storyScenes ?? cur.storyScenes,
            artForm: artForm ?? cur.artForm,
            formRotation: formRotation ?? cur.formRotation
        )
        if isDemoMode {
            if let toastMessage { showToast(toastMessage) }
            return true
        }
        guard !payload.isEmpty, library.signedIn, player.network.isOnline else {
            if songArtSettingsSeq == capturedSeq {
                songArtSettings = prevSettings
            }
            if !payload.isEmpty { showToast("当前离线，无法保存曲绘默认参数") }
            return false
        }
        do {
            let updated = try await library.authed { try await $0.saveSongArtSettings(payload, token: $1) }
            if songArtSettingsSeq == capturedSeq {
                songArtSettings = Self.mergedSongArtSettings(updated, preserving: prevSettings)
            }
            if let toastMessage { showToast(toastMessage) }
            return true
        } catch {
            if songArtSettingsSeq == capturedSeq {
                songArtSettings = prevSettings
            }
            showToast("保存曲绘默认参数失败")
            return false
        }
    }

    /// 保存曲绘结构化畸形标注（可选联动评分与一键归档并自动切走坏画）。
    @discardableResult
    func saveSongArtDefects(
        imageID: Int,
        defectTags: [String],
        rating: Int? = nil,
        archive: Bool = false,
        songID: String? = nil
    ) async -> Bool {
        if !isDemoMode {
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法同步标注")
                return false
            }
        }

        let validSet = Set(SongArtDefectTag.allCases.map(\.rawValue))
        let cleanTags = SongArtDefectTag.allCases.map(\.rawValue).filter { validSet.contains($0) && defectTags.contains($0) }
        if archive && cleanTags.isEmpty {
            showToast("请先至少勾选一项畸形标签")
            return false
        }
        let oldItem = songArtGallery.first(where: { $0.imageId == imageID })
            ?? demoAllGalleryItems.first(where: { $0.imageId == imageID })
        let oldImage = currentSongArtImages.first(where: { $0.imageId == imageID })
        let existingRating = oldItem?.rating ?? oldImage?.rating ?? 0
        let effectiveRating: Int? = {
            if let rating { return max(0, min(5, rating)) }
            if !cleanTags.isEmpty && (existingRating == 0 || existingRating >= 3) { return 2 }
            return nil
        }()

        let capturedGallerySeq = galleryRequestSeq
        let prevAll = currentSongArtImages
        let prevPortrait = currentPortraitSongArtImages
        let prevLandscape = currentLandscapeSongArtImages
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevCover = currentSongArtCoverID
        let prevArchivedCount = currentSongArtArchivedCount
        let prevGallery = songArtGallery
        let prevGalleryTotal = songArtGalleryTotal
        let prevFacets = songArtGalleryFacets

        let hadDefects = !(oldItem?.defectTags.isEmpty ?? (oldImage?.defectTags.isEmpty ?? true))
        let hasDefectsNow = !cleanTags.isEmpty
        let wasArchived = oldItem?.archived == true || oldImage?.archived == true
        let wasStarred = oldItem?.starred ?? (oldImage?.starred == true)
        let nextStarred: Bool = {
            guard let r = effectiveRating else { return wasStarred }
            return r >= 4 ? true : ((r <= 2 || existingRating >= 4) ? false : wasStarred)
        }()
        let matchesCurrentSong = (songID == nil || currentSongArtSongID == nil || currentSongArtSongID == songID)

        if archive {
            if matchesCurrentSong {
                currentPortraitSongArtImages.removeAll { $0.imageId == imageID }
                currentLandscapeSongArtImages.removeAll { $0.imageId == imageID }
                currentSongArtImages.removeAll { $0.imageId == imageID }
                if currentPortraitSongArtCoverID == imageID {
                    currentPortraitSongArtCoverID = currentPortraitSongArtImages.first?.imageId
                }
                if currentLandscapeSongArtCoverID == imageID {
                    currentLandscapeSongArtCoverID = currentLandscapeSongArtImages.first?.imageId
                }
                if currentSongArtCoverID == imageID {
                    currentSongArtCoverID = currentPortraitSongArtCoverID ?? currentLandscapeSongArtCoverID
                }
                if !wasArchived {
                    currentSongArtArchivedCount += 1
                }
            }
        } else if matchesCurrentSong {
            currentPortraitSongArtImages = currentPortraitSongArtImages.map { $0.imageId == imageID ? $0.withDefects(cleanTags, rating: effectiveRating) : $0 }
            currentLandscapeSongArtImages = currentLandscapeSongArtImages.map { $0.imageId == imageID ? $0.withDefects(cleanTags, rating: effectiveRating) : $0 }
            currentSongArtImages = currentSongArtImages.map { $0.imageId == imageID ? $0.withDefects(cleanTags, rating: effectiveRating) : $0 }
        }

        songArtGallery = songArtGallery.map { item in
            item.imageId == imageID ? item.withDefects(cleanTags, rating: effectiveRating, archived: archive ? true : item.archived) : item
        }
        if archive && lastGalleryQuery.filter != "archived" && lastGalleryQuery.filter != "defects" {
            let before = songArtGallery.count
            songArtGallery.removeAll { $0.imageId == imageID }
            if songArtGallery.count < before { songArtGalleryTotal = max(0, songArtGalleryTotal - 1) }
        } else if !hasDefectsNow && lastGalleryQuery.filter == "defects" {
            let before = songArtGallery.count
            songArtGallery.removeAll { $0.imageId == imageID }
            if songArtGallery.count < before { songArtGalleryTotal = max(0, songArtGalleryTotal - 1) }
        }

        adjustGalleryFacetCounts(
            deltaAll: (archive && !wasArchived) ? -1 : 0,
            deltaStarred: (nextStarred == wasStarred) ? 0 : (nextStarred ? 1 : -1),
            deltaArchived: (archive && !wasArchived) ? 1 : 0,
            deltaDefects: (hasDefectsNow == hadDefects) ? 0 : (hasDefectsNow ? 1 : -1)
        )

        func rollback() {
            if songID == nil || currentSongArtSongID == nil || currentSongArtSongID == songID {
                currentSongArtImages = prevAll
                currentPortraitSongArtImages = prevPortrait
                currentLandscapeSongArtImages = prevLandscape
                currentPortraitSongArtCoverID = prevPortraitCover
                currentLandscapeSongArtCoverID = prevLandscapeCover
                currentSongArtCoverID = prevCover
                currentSongArtArchivedCount = prevArchivedCount
            }
            if galleryRequestSeq == capturedGallerySeq {
                songArtGallery = prevGallery
                songArtGalleryTotal = prevGalleryTotal
                songArtGalleryFacets = prevFacets
            }
        }

        if isDemoMode {
            demoAllGalleryItems = demoAllGalleryItems.map { item in
                item.imageId == imageID ? item.withDefects(cleanTags, rating: effectiveRating, archived: archive ? true : item.archived) : item
            }
            if archive {
                showToast("已标畸形（\(cleanTags.prefix(2).joined(separator: "·"))）并归档")
            } else {
                showToast(cleanTags.isEmpty ? "已保存曲绘评分" : "已标注畸形：\(cleanTags.prefix(2).joined(separator: "·"))")
            }
            return true
        }

        do {
            let res = try await library.authed {
                try await $0.saveSongArtDefects(
                    imageID: imageID,
                    defectTags: cleanTags,
                    rating: effectiveRating,
                    archive: archive,
                    songID: songID,
                    token: $1
                )
            }
            if res.ok == false {
                rollback()
                showToast(res.error ?? "畸形标注提交失败，请稍后重试")
                return false
            }
            if archive {
                showToast("已标畸形（\(cleanTags.prefix(2).joined(separator: "·"))）并归档")
            } else {
                showToast(cleanTags.isEmpty ? "已保存曲绘评分" : "已标注畸形：\(cleanTags.prefix(2).joined(separator: "·"))")
            }
            return true
        } catch {
            rollback()
            showToast("畸形标注提交失败，请稍后重试")
            return false
        }
    }

    /// 统一保存曲绘评价：正负向快标、畸形标注与好感评分（可选一键标畸形并归档）。
    @discardableResult
    func saveSongArtFeedback(
        imageID: Int,
        tasteTags: [String],
        defectTags: [String],
        rating: Int? = nil,
        archive: Bool = false,
        songID: String? = nil
    ) async -> Bool {
        let cleanTaste = SongArtTasteTag.normalized(tasteTags)
        let validDefects = Set(SongArtDefectTag.allCases.map(\.rawValue))
        let cleanDefects = SongArtDefectTag.allCases.map(\.rawValue).filter { validDefects.contains($0) && defectTags.contains($0) }

        if archive {
            let ok = await saveSongArtDefects(
                imageID: imageID,
                defectTags: cleanDefects,
                rating: rating,
                archive: true,
                songID: songID
            )
            if ok && !cleanTaste.isEmpty {
                if isDemoMode {
                    demoAllGalleryItems = demoAllGalleryItems.map { item in
                        item.imageId == imageID ? item.withFeedback(tasteTags: cleanTaste, defectTags: item.defectTags, rating: item.rating, archived: item.archived) : item
                    }
                    songArtGallery = songArtGallery.map { item in
                        item.imageId == imageID ? item.withFeedback(tasteTags: cleanTaste, defectTags: item.defectTags, rating: item.rating, archived: item.archived) : item
                    }
                } else {
                    _ = try? await library.authed {
                        try await $0.saveSongArtTasteTags(imageID: imageID, tasteTags: cleanTaste, songID: songID, token: $1)
                    }
                }
            }
            return ok
        }

        if !isDemoMode {
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法同步评价")
                return false
            }
        }

        let oldItem = songArtGallery.first(where: { $0.imageId == imageID })
            ?? demoAllGalleryItems.first(where: { $0.imageId == imageID })
        let oldImage = currentSongArtImages.first(where: { $0.imageId == imageID })
        let existingRating = oldItem?.rating ?? oldImage?.rating ?? 0
        let effectiveRating: Int? = {
            if let rating { return max(0, min(5, rating)) }
            if !cleanDefects.isEmpty && (existingRating == 0 || existingRating >= 3) { return 2 }
            return nil
        }()

        let capturedGallerySeq = galleryRequestSeq
        let prevAll = currentSongArtImages
        let prevPortrait = currentPortraitSongArtImages
        let prevLandscape = currentLandscapeSongArtImages
        let prevGallery = songArtGallery
        let prevGalleryTotal = songArtGalleryTotal
        let prevFacets = songArtGalleryFacets

        let hadDefects = !(oldItem?.defectTags.isEmpty ?? (oldImage?.defectTags.isEmpty ?? true))
        let hasDefectsNow = !cleanDefects.isEmpty
        let wasStarred = oldItem?.starred ?? (oldImage?.starred == true)
        let nextStarred: Bool = {
            guard let r = effectiveRating else { return wasStarred }
            return r >= 4 ? true : ((r <= 2 || existingRating >= 4) ? false : wasStarred)
        }()
        let matchesCurrentSong = (songID == nil || currentSongArtSongID == nil || currentSongArtSongID == songID)

        if matchesCurrentSong {
            currentPortraitSongArtImages = currentPortraitSongArtImages.map {
                $0.imageId == imageID ? $0.withFeedback(tasteTags: cleanTaste, defectTags: cleanDefects, rating: effectiveRating) : $0
            }
            currentLandscapeSongArtImages = currentLandscapeSongArtImages.map {
                $0.imageId == imageID ? $0.withFeedback(tasteTags: cleanTaste, defectTags: cleanDefects, rating: effectiveRating) : $0
            }
            currentSongArtImages = currentSongArtImages.map {
                $0.imageId == imageID ? $0.withFeedback(tasteTags: cleanTaste, defectTags: cleanDefects, rating: effectiveRating) : $0
            }
        }
        songArtGallery = songArtGallery.map { item in
            item.imageId == imageID ? item.withFeedback(tasteTags: cleanTaste, defectTags: cleanDefects, rating: effectiveRating) : item
        }
        if !hasDefectsNow && lastGalleryQuery.filter == "defects" {
            let before = songArtGallery.count
            songArtGallery.removeAll { $0.imageId == imageID }
            if songArtGallery.count < before { songArtGalleryTotal = max(0, songArtGalleryTotal - 1) }
        }
        adjustGalleryFacetCounts(
            deltaAll: 0,
            deltaStarred: (nextStarred == wasStarred) ? 0 : (nextStarred ? 1 : -1),
            deltaArchived: 0,
            deltaDefects: (hasDefectsNow == hadDefects) ? 0 : (hasDefectsNow ? 1 : -1)
        )

        func rollback() {
            if songID == nil || currentSongArtSongID == nil || currentSongArtSongID == songID {
                currentSongArtImages = prevAll
                currentPortraitSongArtImages = prevPortrait
                currentLandscapeSongArtImages = prevLandscape
            }
            if galleryRequestSeq == capturedGallerySeq {
                songArtGallery = prevGallery
                songArtGalleryTotal = prevGalleryTotal
                songArtGalleryFacets = prevFacets
            }
        }

        let summaryToast: String = {
            let allPicked = cleanTaste + cleanDefects
            if !allPicked.isEmpty {
                return "已标感觉：\(allPicked.prefix(2).joined(separator: "·"))"
            }
            return "已保存曲绘评价"
        }()

        if isDemoMode {
            demoAllGalleryItems = demoAllGalleryItems.map { item in
                item.imageId == imageID ? item.withFeedback(tasteTags: cleanTaste, defectTags: cleanDefects, rating: effectiveRating) : item
            }
            showToast(summaryToast)
            return true
        }

        do {
            let res = try await library.authed {
                try await $0.saveSongArtTasteTags(
                    imageID: imageID,
                    tasteTags: cleanTaste,
                    defectTags: cleanDefects,
                    rating: effectiveRating,
                    songID: songID,
                    token: $1
                )
            }
            if res.ok == false {
                rollback()
                showToast(res.error ?? "评价同步失败，请稍后重试")
                return false
            }
            showToast(summaryToast)
            return true
        } catch {
            rollback()
            showToast("评价同步失败，请稍后重试")
            return false
        }
    }

    func loadSongArtTasteDNA(force: Bool = false) async {
        if songArtTasteDNA != nil && !force { return }
        if isDemoMode {
            if songArtTasteDNA == nil {
                songArtTasteDNA = .seedDefault
                songArtTasteDNARatedCount = 12
            }
            return
        }
        guard library.signedIn, player.network.isOnline else { return }
        if let res = try? await library.authed({ try await $0.fetchSongArtTasteDNA(token: $1) }),
           res.ok != false, let dna = res.dna {
            songArtTasteDNA = dna
            if let cnt = res.ratedCount { songArtTasteDNARatedCount = cnt }
        }
    }

    @discardableResult
    func saveSongArtTasteDNA(
        enabled: Bool? = nil,
        summary: String? = nil,
        userNote: String? = nil,
        autoEvolve: Bool? = nil,
        toastMessage: String? = "已保存私人美学 DNA"
    ) async -> Bool {
        let prev = songArtTasteDNA ?? .seedDefault
        var next = prev
        if let enabled { next.enabled = enabled }
        if let summary {
            let clean = summary.trimmingCharacters(in: .whitespacesAndNewlines)
            next.summary = clean
            if !clean.isEmpty { next.source = "manual" }
        }
        if let userNote { next.userNote = userNote.trimmingCharacters(in: .whitespacesAndNewlines) }
        if let autoEvolve { next.autoEvolve = autoEvolve }
        songArtTasteDNA = next

        if isDemoMode {
            if let toastMessage { showToast(toastMessage) }
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            songArtTasteDNA = prev
            showToast("当前离线，无法保存美学 DNA")
            return false
        }
        do {
            let res = try await library.authed {
                try await $0.saveSongArtTasteDNA(
                    enabled: enabled,
                    summary: summary,
                    userNote: userNote,
                    autoEvolve: autoEvolve,
                    token: $1
                )
            }
            if res.ok == false {
                songArtTasteDNA = prev
                showToast(res.error ?? "保存美学 DNA 失败")
                return false
            }
            if let saved = res.dna { songArtTasteDNA = saved }
            if let toastMessage { showToast(toastMessage) }
            return true
        } catch {
            songArtTasteDNA = prev
            showToast("保存美学 DNA 失败")
            return false
        }
    }

    @discardableResult
    func analyzeSongArtTasteDNA() async -> Bool {
        if isDemoMode {
            var cur = songArtTasteDNA ?? .seedDefault
            cur.source = "vision"
            cur.analyzedCount = max(songArtTasteDNARatedCount, 12)
            cur.sampleIds = [101, 102, 103, 104, 105]
            songArtTasteDNA = cur
            showToast("已看 5 张实图更新美学 DNA")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法看实图进化")
            return false
        }
        do {
            let res = try await library.authed { try await $0.analyzeSongArtTasteDNA(token: $1) }
            if res.ok == false {
                showToast(res.error ?? "视觉分析暂时不可用")
                return false
            }
            if let dna = res.dna {
                songArtTasteDNA = dna
                songArtTasteDNARatedCount = max(songArtTasteDNARatedCount, dna.analyzedCount)
            }
            showToast("已看 \(res.seenImages ?? 0) 张实图更新美学 DNA")
            return true
        } catch {
            showToast("视觉分析失败，请稍后再试")
            return false
        }
    }

    func loadSongArtVisualPresets(force: Bool = false) async {
        if songArtVisualPresets != nil && !force { return }
        if isDemoMode {
            if songArtVisualPresets == nil {
                songArtVisualPresets = SongArtVisualPresetsResponse()
            }
            return
        }
        guard library.signedIn, player.network.isOnline else { return }
        do {
            let res = try await library.authed { try await $0.fetchSongArtVisualPresets(token: $1) }
            if res.ok != false {
                songArtVisualPresets = res
            }
        } catch MusicHTTPError.status(404) {
            if songArtVisualPresets == nil {
                songArtVisualPresets = SongArtVisualPresetsResponse()
            }
        } catch {
            // 非 404 加载失败保持静默，由调用方维持现有草稿/兜底态
        }
    }

    private func showVisualPresetMutationError(_ error: Error, fallback: String) {
        if (error as? MusicHTTPError) == .status(404) {
            showToast("服务端预设接口尚未上线，暂不可同步")
        } else {
            showToast(fallback)
        }
    }

    @discardableResult
    func selectSongArtVisualPreset(presetID: String) async -> Bool {
        let cur = songArtVisualPresets ?? SongArtVisualPresetsResponse()
        let all = cur.builtins + cur.state.custom
        if isDemoMode {
            let picked = all.first(where: { $0.id == presetID }) ?? cur.builtins.first!
            let nextState = SongArtVisualPresetsState(activeId: picked.id, draft: picked.params, custom: cur.state.custom)
            songArtVisualPresets = SongArtVisualPresetsResponse(
                catalog: cur.catalog, builtins: cur.builtins, state: nextState,
                effectiveParams: picked.params, activeName: picked.name,
                summary: SongArtVisualPresetsResponse.summaryFor(params: picked.params, activeName: picked.name, catalog: cur.catalog)
            )
            showToast("已切换预设：\(picked.name)")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法切换预设")
            return false
        }
        do {
            let res = try await library.authed {
                try await $0.mutateSongArtVisualPresets(["action": "select", "preset_id": presetID], token: $1)
            }
            guard res.ok != false else {
                showToast(res.error ?? "切换预设失败")
                return false
            }
            songArtVisualPresets = res
            showToast("已切换预设：\(res.summary)")
            return true
        } catch {
            showVisualPresetMutationError(error, fallback: "切换预设失败")
            return false
        }
    }

    @discardableResult
    func updateSongArtVisualPresetDraft(_ params: SongArtVisualPresetParams, note: String? = nil, toastMessage: String? = "已应用画面参数") async -> Bool {
        let cur = songArtVisualPresets ?? SongArtVisualPresetsResponse()
        let nextNote = note ?? cur.effectiveNote
        if isDemoMode {
            let activeId = params.isAllAuto ? "preset_auto" : "custom_draft"
            let sum = SongArtVisualPresetsResponse.summaryFor(params: params, catalog: cur.catalog)
            let nextState = SongArtVisualPresetsState(activeId: activeId, draft: params, custom: cur.state.custom)
            songArtVisualPresets = SongArtVisualPresetsResponse(
                catalog: cur.catalog, builtins: cur.builtins, state: nextState,
                effectiveParams: params, effectiveNote: nextNote, activeName: sum, summary: sum
            )
            if let toastMessage { showToast(toastMessage) }
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法保存画面参数")
            return false
        }
        do {
            var payload: [String: Any] = ["action": "update_draft", "params": params.toPayload()]
            if let note { payload["note"] = note }
            let res = try await library.authed {
                try await $0.mutateSongArtVisualPresets(payload, token: $1)
            }
            guard res.ok != false else {
                showToast(res.error ?? "保存画面参数失败")
                return false
            }
            songArtVisualPresets = res
            if let toastMessage { showToast(toastMessage) }
            return true
        } catch {
            showVisualPresetMutationError(error, fallback: "保存画面参数失败")
            return false
        }
    }

    @discardableResult
    func saveCustomSongArtVisualPreset(name: String, params: SongArtVisualPresetParams, presetID: String? = nil) async -> Bool {
        let cleanName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanName.isEmpty else {
            showToast("请先给这套预设起个名字")
            return false
        }
        let cur = songArtVisualPresets ?? SongArtVisualPresetsResponse()
        if isDemoMode {
            let pid = presetID ?? "u_\(UUID().uuidString.prefix(8).lowercased())"
            var custom = cur.state.custom.filter { $0.id != pid }
            custom.append(SongArtVisualPresetItem(id: pid, name: cleanName, builtin: false, params: params))
            let nextState = SongArtVisualPresetsState(activeId: pid, draft: params, custom: custom)
            songArtVisualPresets = SongArtVisualPresetsResponse(
                catalog: cur.catalog, builtins: cur.builtins, state: nextState,
                effectiveParams: params, activeName: cleanName, summary: cleanName
            )
            showToast("已保存预设：\(cleanName)")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法保存预设")
            return false
        }
        var payload: [String: Any] = ["action": "save_custom", "name": cleanName, "params": params.toPayload()]
        if let presetID, !presetID.isEmpty { payload["preset_id"] = presetID }
        do {
            let res = try await library.authed { try await $0.mutateSongArtVisualPresets(payload, token: $1) }
            guard res.ok != false else {
                showToast(res.error ?? "保存预设失败")
                return false
            }
            songArtVisualPresets = res
            showToast("已保存预设：\(cleanName)")
            return true
        } catch {
            showVisualPresetMutationError(error, fallback: "保存预设失败")
            return false
        }
    }

    @discardableResult
    func deleteCustomSongArtVisualPreset(presetID: String) async -> Bool {
        let cur = songArtVisualPresets ?? SongArtVisualPresetsResponse()
        if isDemoMode {
            let custom = cur.state.custom.filter { $0.id != presetID }
            let nextActive = cur.state.activeId == presetID ? "preset_auto" : cur.state.activeId
            let nextParams = nextActive == "preset_auto" ? SongArtVisualPresetParams.allAuto : cur.effectiveParams
            let nextState = SongArtVisualPresetsState(activeId: nextActive, draft: nextParams, custom: custom)
            let sum = SongArtVisualPresetsResponse.summaryFor(params: nextParams, catalog: cur.catalog)
            songArtVisualPresets = SongArtVisualPresetsResponse(
                catalog: cur.catalog, builtins: cur.builtins, state: nextState,
                effectiveParams: nextParams, activeName: sum, summary: sum
            )
            showToast("已删除自定义预设")
            return true
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法删除预设")
            return false
        }
        do {
            let res = try await library.authed {
                try await $0.mutateSongArtVisualPresets(["action": "delete_custom", "preset_id": presetID], token: $1)
            }
            guard res.ok != false else {
                showToast(res.error ?? "删除预设失败")
                return false
            }
            songArtVisualPresets = res
            showToast("已删除自定义预设")
            return true
        } catch {
            showVisualPresetMutationError(error, fallback: "删除预设失败")
            return false
        }
    }

    /// 更新单张曲绘 0..5 评分并同步更新本地列表的 `rating` 与 `starred`（≥4 自动星标，≤2 或由高分改 3 清除）。
    func updateSongArtRating(imageID: Int, rating: Int, songID: String? = nil) {
        if !isDemoMode {
            guard library.signedIn, player.network.isOnline else {
                showToast("当前离线，无法保存曲绘评分")
                return
            }
        }
        let clamped = max(0, min(5, rating))
        let capturedGallerySeq = galleryRequestSeq
        let prevPortrait = currentPortraitSongArtImages
        let prevLandscape = currentLandscapeSongArtImages
        let prevAll = currentSongArtImages
        let prevGallery = songArtGallery
        let prevFacets = songArtGalleryFacets
        let oldItem = songArtGallery.first(where: { $0.imageId == imageID })
        let wasStarred = oldItem?.starred ?? false
        let nextStarred = clamped >= 4 ? true : ((clamped <= 2 || (oldItem?.rating ?? 0) >= 4) ? false : wasStarred)
        if songID == nil || currentSongArtSongID == nil || currentSongArtSongID == songID {
            currentPortraitSongArtImages = currentPortraitSongArtImages.map { $0.imageId == imageID ? $0.withRating(clamped) : $0 }
            currentLandscapeSongArtImages = currentLandscapeSongArtImages.map { $0.imageId == imageID ? $0.withRating(clamped) : $0 }
            currentSongArtImages = currentSongArtImages.map { $0.imageId == imageID ? $0.withRating(clamped) : $0 }
        }
        songArtGallery = songArtGallery.map { $0.imageId == imageID ? $0.withRating(clamped) : $0 }
        if nextStarred != wasStarred {
            adjustGalleryFacetCounts(deltaStarred: nextStarred ? 1 : -1)
        }
        if isDemoMode {
            demoAllGalleryItems = demoAllGalleryItems.map { $0.imageId == imageID ? $0.withRating(clamped) : $0 }
            showToast(clamped >= 4 ? "已标记喜欢这张画风" : (clamped == 0 ? "已撤销评分" : "已记录审美反馈"))
            return
        }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.rateSongArt(imageID: imageID, rating: clamped)
                self.showToast(clamped >= 4 ? "已标记喜欢这张画风" : (clamped == 0 ? "已撤销评分" : "已记录审美反馈"))
                if clamped >= 4 {
                    await self.loadSongArtSettingsIfNeeded(force: true)
                }
            } catch {
                if songID == nil || self.currentSongArtSongID == nil || self.currentSongArtSongID == songID {
                    self.currentPortraitSongArtImages = prevPortrait
                    self.currentLandscapeSongArtImages = prevLandscape
                    self.currentSongArtImages = prevAll
                }
                if self.galleryRequestSeq == capturedGallerySeq {
                    self.songArtGallery = prevGallery
                    self.songArtGalleryFacets = prevFacets
                }
                self.showToast("评分提交失败")
            }
        }
    }

    func unpinSongArtCover(songID: String, isPortrait: Bool, song: Song? = nil) {
        guard isDemoMode || (library.signedIn && player.network.isOnline) else {
            showToast("当前离线，无法取消主曲绘")
            return
        }
        let isCurrentSong = (currentSongArtSongID == nil || currentSongArtSongID == songID)
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevCover = currentSongArtCoverID
        let prevGallery = songArtGallery
        if isCurrentSong {
            if isPortrait { currentPortraitSongArtCoverID = nil }
            else { currentLandscapeSongArtCoverID = nil }
            currentSongArtCoverID = isPortrait ? currentLandscapeSongArtCoverID : currentPortraitSongArtCoverID
        }
        songArtGallery = songArtGallery.map { entry in
            guard entry.songId == songID, entry.isPortrait == isPortrait else { return entry }
            return entry.withCoverFlag(false)
        }
        if isDemoMode {
            showToast("已取消主封面锁定")
            return
        }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.authed {
                    try await $0.setSongArtCoverWithOrientation(
                        songID: songID,
                        imageID: nil,
                        orientation: isPortrait ? "portrait" : "landscape",
                        song: song,
                        token: $1
                    )
                }
                self.showToast("已取消主封面锁定")
            } catch {
                if self.currentSongArtSongID == songID {
                    self.currentPortraitSongArtCoverID = prevPortraitCover
                    self.currentLandscapeSongArtCoverID = prevLandscapeCover
                    self.currentSongArtCoverID = prevCover
                }
                self.songArtGallery = prevGallery
                self.showToast("取消主封面失败，请稍后重试")
            }
        }
    }

    func pinSongArtWithOrientation(songID: String, imageID: Int, isPortrait: Bool, song: Song? = nil) {
        guard isDemoMode || (library.signedIn && player.network.isOnline) else {
            showToast("当前离线，无法设置主曲绘")
            return
        }
        let isCurrentSong = (currentSongArtSongID == nil || currentSongArtSongID == songID)
        let prevPortraitCover = currentPortraitSongArtCoverID
        let prevPortraitImages = currentPortraitSongArtImages
        let prevLandscapeCover = currentLandscapeSongArtCoverID
        let prevLandscapeImages = currentLandscapeSongArtImages
        let prevCover = currentSongArtCoverID
        if isCurrentSong {
            if isPortrait {
                currentPortraitSongArtCoverID = imageID
                currentPortraitSongArtImages = Self.prioritizingCover(imageID, in: currentPortraitSongArtImages)
            } else {
                currentLandscapeSongArtCoverID = imageID
                currentLandscapeSongArtImages = Self.prioritizingCover(imageID, in: currentLandscapeSongArtImages)
            }
            currentSongArtCoverID = imageID
        }
        func markCover() {
            songArtGallery = songArtGallery.map { entry in
                guard entry.songId == songID, entry.isPortrait == isPortrait else { return entry }
                return entry.withCoverFlag(entry.imageId == imageID)
            }
        }
        if isDemoMode {
            markCover()
            demoAllGalleryItems = demoAllGalleryItems.map { entry in
                guard entry.songId == songID, entry.isPortrait == isPortrait else { return entry }
                return entry.withCoverFlag(entry.imageId == imageID)
            }
            showToast(isPortrait ? "已设为竖屏主曲绘" : "已设为横屏主曲绘")
            return
        }
        guard library.signedIn, player.network.isOnline else {
            showToast("当前离线，无法设置主曲绘")
            return
        }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.library.authed {
                    try await $0.setSongArtCoverWithOrientation(
                        songID: songID,
                        imageID: imageID,
                        orientation: isPortrait ? "portrait" : "landscape",
                        song: song,
                        token: $1
                    )
                }
                markCover()
                self.showToast(isPortrait ? "已设为竖屏主曲绘" : "已设为横屏主曲绘")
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
}

#if DEBUG
extension YinqiStore {
    /// 模拟器真实曲绘演示装配：
    /// 优先读取环境变量 `YINQI_DEMO_ART_DIR` 或 `-demoArtDir` 目录内的真实本地图（零污染生产包，不拷入仓库）；
    /// 当参数含 `-demo-song-art` 或提供有效目录时，自动装入暗调图 + 亮色水彩图 + 6 幕完整竖屏故事 + 1 条在途队列 + 9 张画册条目。
    func configureDemoSongArtFixture(songs: [Song], fallbackDarkURL: URL, fallbackLightURL: URL) {
        let args = ProcessInfo.processInfo.arguments
        let envDir = ProcessInfo.processInfo.environment["YINQI_DEMO_ART_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let argDir = UserDefaults.standard.string(forKey: "demoArtDir")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let dirPath = !envDir.isEmpty ? envDir : argDir
        let isSongArtDemo = args.contains("-demo-song-art") || !dirPath.isEmpty

        let files: [URL] = {
            guard !dirPath.isEmpty else { return [] }
            let folder = URL(fileURLWithPath: dirPath, isDirectory: true)
            return ((try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? [])
                .filter { ["png", "jpg", "jpeg", "webp"].contains($0.pathExtension.lowercased()) }
                .sorted { $0.lastPathComponent < $1.lastPathComponent }
        }()

        func findFile(prefix: String) -> URL? {
            files.first { $0.lastPathComponent.lowercased().hasPrefix(prefix.lowercased()) }
        }

        func imageDims(_ url: URL, defaultSize: (Int, Int)) -> (Int, Int) {
            if let sz = PlatformImage.fromFilePath(url.path)?.size, sz.width > 0, sz.height > 0 {
                return (Int(sz.width), Int(sz.height))
            }
            return defaultSize
        }

        let darkURL = findFile(prefix: "dark-twilight") ?? fallbackDarkURL
        let lightURL = findFile(prefix: "light-watercolor") ?? fallbackLightURL
        let extraTrainURL = findFile(prefix: "gallery-twilight-train") ?? darkURL
        let sceneURLs: [URL] = (1...6).map { idx in
            findFile(prefix: "story-scene-\(idx)") ?? (idx % 2 == 1 ? darkURL : lightURL)
        }

        let darkDims = imageDims(darkURL, defaultSize: (540, 1200))
        let lightDims = imageDims(lightURL, defaultSize: (1024, 1536))
        let s1Dims = imageDims(sceneURLs[0], defaultSize: (480, 720))

        let stagePortraitImages: [SongArtImage] = [
            SongArtImage(
                imageId: 9001, url: darkURL.absoluteString, thumbUrl: darkURL.absoluteString,
                width: darkDims.0, height: darkDims.1, orientation: "portrait",
                styleLabel: "胶片水彩", rating: 5, starred: true, styleKey: "film", isCover: true
            ),
            SongArtImage(
                imageId: 9002, url: lightURL.absoluteString, thumbUrl: lightURL.absoluteString,
                width: lightDims.0, height: lightDims.1, orientation: "portrait",
                styleLabel: "彩铅水粉绘本", rating: 4, starred: true, styleKey: "pencil", isCover: false
            ),
            SongArtImage(
                imageId: 9003, url: sceneURLs[0].absoluteString, thumbUrl: sceneURLs[0].absoluteString,
                width: s1Dims.0, height: s1Dims.1, orientation: "portrait",
                styleLabel: "杂志编辑风", rating: 4, starred: true, styleKey: "editorial", isCover: false
            )
        ]

        let demoQueue: [SongArtQueueItem] = isSongArtDemo ? [
            SongArtQueueItem(
                id: "opt-demo-running",
                clientToken: "opt-demo-running",
                kind: "atelier",
                songId: songs.first?.id ?? "d1",
                variant: "song-preset.bonnard",
                label: "色粉斑驳点彩 · 单张",
                count: 1,
                note: "雨后街角暖黄橱窗与胶片颗粒",
                state: "running",
                orientation: "portrait"
            )
        ] : []

        applySongArtResponse(SongArtImagesResponse(
            ok: true,
            images: stagePortraitImages,
            coverImageId: 9001,
            landscapeCoverImageId: nil,
            portraitCoverImageId: 9001,
            activeJobs: demoQueue.count,
            recentError: nil,
            queue: demoQueue,
            archivedCount: 1
        ))

        // 6 幕完整竖屏故事（彻底零对白气泡）
        let song0 = songs.first ?? Song(id: "d1", title: "花鳥風月", artist: "SEKAI NO OWARI", album: "ENTERTAINMENT", duration: 306)
        let summaries = [
            "下北泽街角反光镜前集合，阳光刚落上吉他盒",
            "黄昏阶梯上并肩小憩，橘色逆光拖长了影子",
            "Livehouse 后台顶灯下调校军鼓，演出前最后的安静",
            "末班电车微晃的车窗边，怀抱乐器盒听着余韵",
            "深夜吧台暖灯与汽水气泡，回忆起刚才的安可",
            "雨后无人的窄巷尽头，远方天际泛起一点微蓝"
        ]
        let transitions: [SongArtStoryTransition] = [.dissolve, .drift, .cut, .breath, .dissolve, .breath]
        let storyScenes: [SongArtStoryScene] = (0..<6).map { idx in
            let url = sceneURLs[idx].absoluteString
            return SongArtStoryScene(
                id: 9201 + idx,
                sceneNo: idx + 1,
                summary: summaries[idx],
                sectionId: "sec-\(idx + 1)",
                startMs: idx * 50_000,
                endMs: (idx + 1) * 50_000,
                transition: transitions[idx],
                shotType: idx % 2 == 0 ? "wide" : "closeup",
                isDetailShot: idx == 2,
                characters: ["伊地知虹夏", "後藤ひとり"],
                imageId: 9301 + idx,
                url: url,
                thumbUrl: url,
                status: .ready
            )
        }
        let mainStory = SongArtStory(
            id: 9401,
            songId: song0.id,
            title: song0.title,
            artist: song0.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "film",
            storyTitle: "\(song0.title) · 下北泽黄昏物语",
            logline: "从午后集合到深夜归途的六幕胶片手绘短片",
            sceneCount: 6,
            durationMs: 306_000,
            anchorImageId: 9301,
            status: .ready,
            readyCount: 6,
            scenes: storyScenes
        )
        let branchStory = SongArtStory(
            id: 9402,
            songId: song0.id,
            title: song0.title,
            artist: song0.artist,
            orientation: "portrait",
            narrativeMode: .comic4,
            narrativeLabel: "四格漫画",
            styleKey: "editorial",
            storyTitle: "\(song0.title) · 雨夜分支",
            logline: "从第 2 幕改道去海边车站的平行四格",
            sceneCount: 4,
            durationMs: 306_000,
            parentStoryId: 9401,
            branchFromScene: 2,
            anchorImageId: 9301,
            status: .ready,
            readyCount: 4,
            scenes: Array(storyScenes.prefix(4))
        )
        demoStoriesBySong[song0.id] = [mainStory, branchStory]
        currentPortraitStories = [mainStory, branchStory]
        demoAlbumAmbientBySong["d2"] = (
            portrait: SongArtImage(
                imageId: 9102,
                url: lightURL.absoluteString,
                thumbUrl: lightURL.absoluteString,
                width: lightDims.0,
                height: lightDims.1,
                orientation: "portrait",
                styleLabel: "同专辑氛围",
                styleKey: "pencil",
                sourceSongId: song0.id,
                sourceSongTitle: song0.title,
                isAlbumAmbient: true
            ),
            landscape: nil
        )

        // 9 张画册条目（含竖屏 480×720 与横屏 480×320 混排，验证 PinPix 3 列真瀑布流）
        let galleryDefs: [(Int, URL, String, String, String, String, String, Bool, Bool, Int)] = [
            (9601, sceneURLs[0], "d3", "ギターと孤独と蒼い惑星", "結束バンド", "film", "胶片水彩", true, true, 4),
            (9602, darkURL, "d1", "花鳥風月", "SEKAI NO OWARI", "bonnard", "色粉斑驳点彩", true, true, 3),
            (9603, sceneURLs[1], "d2", "不可思議のカルテ", "桜島麻衣", "editorial", "杂志编辑风", true, false, 2),
            (9604, lightURL, "d6", "白春夢", "ヨルシカ", "pencil", "彩铅水粉绘本", true, true, 2),
            (9605, sceneURLs[2], "d3", "ギターと孤独と蒼い惑星", "結束バンド", "shinhanga", "新版画木刻", false, false, 4),
            (9606, extraTrainURL, "d4", "忘れじの言の葉", "未来古代楽団", "nihonga", "岩彩烧银箔", true, false, 1),
            (9607, sceneURLs[3], "d5", "過去を喰らう", "花譜", "cel90s", "90年代赛璐珞", false, false, 2),
            (9608, sceneURLs[4], "d3", "ギターと孤独と蒼い惑星", "結束バンド", "pastel", "炭笔色粉速写", true, false, 4),
            (9609, sceneURLs[5], "d1", "花鳥風月", "SEKAI NO OWARI", "movie", "清透剧场美术", false, false, 3)
        ]
        let galleryItems: [SongArtGalleryItem] = galleryDefs.map { def in
            let dims = imageDims(def.1, defaultSize: (480, 720))
            let isPort = dims.1 >= dims.0
            let songObj = songs.first(where: { $0.id == def.2 })
            return SongArtGalleryItem(
                imageId: def.0,
                songId: def.2,
                title: def.3,
                artist: def.4,
                album: songObj?.album ?? "",
                url: def.1.absoluteString,
                thumbUrl: def.1.absoluteString,
                width: dims.0,
                height: dims.1,
                styleLabel: def.6,
                starred: def.7,
                orientation: isPort ? "portrait" : "landscape",
                songImageCount: def.9,
                styleKey: def.5,
                archived: false,
                isCover: def.8,
                albumId: songObj?.albumId,
                rating: def.7 ? 5 : 3
            )
        }
        demoAllGalleryItems = galleryItems
        songArtGallery = galleryItems
        songArtGalleryTotal = galleryItems.count
        songArtGalleryNextOffset = nil
        songArtGalleryFacets = SongArtGalleryFacets(
            counts: SongArtGalleryCounts(
                all: galleryItems.count,
                starred: galleryItems.filter(\.starred).count,
                defects: galleryItems.filter { !$0.defectTags.isEmpty }.count,
                archived: 0,
                landscape: galleryItems.filter { !$0.isPortrait }.count,
                portrait: galleryItems.filter(\.isPortrait).count
            ),
            albums: songs.prefix(4).enumerated().map { idx, s in
                SongArtGalleryAlbumFacet(
                    albumId: s.albumId ?? "al\(idx + 1)",
                    album: s.album,
                    artist: s.artist,
                    count: idx == 2 ? 4 : 2,
                    coverThumb: sceneURLs[idx % sceneURLs.count].absoluteString,
                    styleKey: "film",
                    styleLabel: "胶片水彩"
                )
            },
            artists: [
                SongArtGalleryArtistFacet(artist: "結束バンド", count: 3),
                SongArtGalleryArtistFacet(artist: "SEKAI NO OWARI", count: 2),
                SongArtGalleryArtistFacet(artist: "ヨルシカ", count: 1)
            ],
            styles: [
                SongArtGalleryStyleFacet(styleKey: "film", styleLabel: "胶片水彩", count: 3),
                SongArtGalleryStyleFacet(styleKey: "editorial", styleLabel: "杂志编辑风", count: 2),
                SongArtGalleryStyleFacet(styleKey: "pencil", styleLabel: "彩铅水粉绘本", count: 2),
                SongArtGalleryStyleFacet(styleKey: "bonnard", styleLabel: "色粉斑驳点彩", count: 2)
            ]
        )

        songArtLineups = [
            SongArtLineup(roles: [
                SongArtLineupRole(team: "kessoku", name: "伊地知虹夏"),
                SongArtLineupRole(team: "kessoku", name: "後藤ひとり")
            ]),
            SongArtLineup(roles: [
                SongArtLineupRole(team: "kessoku", name: "伊地知虹夏"),
                SongArtLineupRole(team: "mygo", name: "高松燈"),
                SongArtLineupRole(team: "togenashi", name: "井芹仁菜")
            ])
        ]

        currentSongArtDeck = SongArtDeckResponse(
            ok: true,
            songId: song0.id,
            artistKey: song0.artist,
            canLockArtist: true,
            active: SongArtDeckActive(scope: "auto", characterName: "伊地知虹夏", imageIds: [9301], sourceUrl: sceneURLs[0].absoluteString),
            candidates: [
                SongArtDeckCandidate(imageId: 9301, url: sceneURLs[0].absoluteString, label: "伊地知虹夏 · 默认立绘", source: "cast"),
                SongArtDeckCandidate(imageId: 9302, url: sceneURLs[1].absoluteString, label: "後藤ひとり · 黄昏便服", source: "song")
            ]
        )

        if args.contains("-demo-song-art") {
            preferredPlayerMode = .art
            isPlayerPopupOpen = true
        }
    }
}
#endif

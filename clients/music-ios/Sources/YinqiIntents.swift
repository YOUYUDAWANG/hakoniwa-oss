import AppIntents
import Foundation

/// Native Siri & Shortcuts AppIntents for instant silent hands-free playback on iOS 26/27.
struct PlayPersonalRadioIntent: AppIntent {
    static var title: LocalizedStringResource = "播放 Tone 私人电台"
    static var description = IntentDescription("后台静默启动 Tone 并播放你的专属私人电台")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        let started = await store.startRadioAndWait(stationID: "personal", title: "私人电台")
        if started {
            return .result(dialog: "正在为你播放私人电台")
        }
        return .result(dialog: "暂时无法启动私人电台")
    }
}

struct PlayFavoritesIntent: AppIntent {
    static var title: LocalizedStringResource = "随机播放喜欢的歌"
    static var description = IntentDescription("后台静默随机播放你在 Tone 中收藏的红心歌曲")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        let pool = store.player.network.isOnline
            ? store.favorites
            : store.favorites.filter { store.cache.isCached($0.id) }
        if !pool.isEmpty {
            store.player.replaceQueue(pool, at: 0, shuffled: true, playSource: "external")
            return .result(dialog: "开始随机播放喜欢的歌")
        }
        return .result(dialog: store.player.network.isOnline ? "曲库里还没有喜欢的歌" : "离线时没有已下载的红心歌曲")
    }
}

struct SearchAndPlaySongIntent: AppIntent {
    static var title: LocalizedStringResource = "在 Tone 里搜歌并播放"
    static var description = IntentDescription("按歌名或歌手在你的 Tone 曲库里静默搜索并立即播放")
    static var openAppWhenRun: Bool = false

    @Parameter(title: "歌名或歌手")
    var query: String

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        let rawHits = store.database.searchLocal(query: query).songs
        let hit = store.player.network.isOnline
            ? rawHits
            : rawHits.filter { store.cache.isCached($0.id) }
        if let first = hit.first {
            store.player.replaceQueue(hit, at: 0, playSource: "external")
            return .result(dialog: "正在播放 \(first.title)")
        }
        return .result(dialog: store.player.network.isOnline ? "本地曲库没有找到「\(query)」" : "离线状态下没有找到已缓存的「\(query)」")
    }
}

struct ToggleFavoriteCurrentTrackIntent: AppIntent {
    static var title: LocalizedStringResource = "喜欢或取消喜欢当前歌曲"
    static var description = IntentDescription("无需打开 Tone，一键红心或取消红心当前正在播放的曲目")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        guard let current = store.player.current else {
            return .result(dialog: "当前没有正在播放的歌曲")
        }
        let wasStarred = store.isStarred(current)
        store.toggleFavorite(current)
        return .result(dialog: wasStarred ? "已取消喜欢 \(current.title)" : "已将 \(current.title) 加入喜欢")
    }
}

struct PlaySimilarRadioIntent: AppIntent {
    static var title: LocalizedStringResource = "播放相似歌曲电台"
    static var description = IntentDescription("以 Tone 当前播放的曲目为种子，立即延展相似电台")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        guard let current = store.player.current else {
            return .result(dialog: "当前没有正在播放的歌曲")
        }
        store.playSimilar(to: current)
        return .result(dialog: "正在为你延展与 \(current.title) 相似的电台")
    }
}

struct CoolDownCurrentTrackIntent: AppIntent {
    static var title: LocalizedStringResource = "这首暂时听腻了"
    static var description = IntentDescription("标记 Tone 当前歌曲暂时听腻，并通知电台近期少推")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = YinqiStore.liveShared
        guard let current = store.player.current else {
            return .result(dialog: "当前没有正在播放的歌曲")
        }
        store.setSongMoment(current, kind: .cool)
        store.player.next()
        return .result(dialog: "已记下暂时听腻 \(current.title)，已为你切下一首")
    }
}

struct YinqiAppShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: PlayPersonalRadioIntent(),
            phrases: [
                "用\(.applicationName)放私人电台",
                "在\(.applicationName)听歌",
                "打开\(.applicationName)私人电台"
            ],
            shortTitle: "私人电台",
            systemImageName: "waveform"
        )
        AppShortcut(
            intent: PlayFavoritesIntent(),
            phrases: [
                "用\(.applicationName)放喜欢的歌",
                "在\(.applicationName)随机放收藏"
            ],
            shortTitle: "喜欢的歌",
            systemImageName: "heart.fill"
        )
        AppShortcut(
            intent: SearchAndPlaySongIntent(),
            phrases: [
                "在\(.applicationName)搜歌"
            ],
            shortTitle: "搜歌播放",
            systemImageName: "magnifyingglass"
        )
        AppShortcut(
            intent: ToggleFavoriteCurrentTrackIntent(),
            phrases: [
                "在\(.applicationName)喜欢这首歌",
                "用\(.applicationName)红心当前歌曲"
            ],
            shortTitle: "红心当前歌",
            systemImageName: "heart"
        )
        AppShortcut(
            intent: PlaySimilarRadioIntent(),
            phrases: [
                "用\(.applicationName)放类似的歌",
                "在\(.applicationName)开启相似电台"
            ],
            shortTitle: "相似电台",
            systemImageName: "dot.radiowaves.left.and.right"
        )
        AppShortcut(
            intent: CoolDownCurrentTrackIntent(),
            phrases: [
                "在\(.applicationName)这首听腻了",
                "用\(.applicationName)暂时少放这首"
            ],
            shortTitle: "暂时听腻了",
            systemImageName: "snowflake"
        )
    }
}

import SwiftUI

/// 原版音栖 macOS 风格详情页主操作胶囊（墨白极简、克制 5.5% 浅底）
struct MacAlbumActionStyle: ButtonStyle {
    var prominent: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(prominent ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
            .background(
                prominent
                    ? YinqiTheme.primaryButtonBg.opacity(configuration.isPressed ? 0.84 : 1.0)
                    : Color.primary.opacity(configuration.isPressed ? 0.12 : 0.055),
                in: Capsule()
            )
    }
}

// MARK: - 桌面曲库排序

enum MacSongSort: String, CaseIterable, Identifiable {
    case title, artist, album, duration, mostPlayed
    var id: String { rawValue }
    var label: String {
        switch self {
        case .title: "标题"
        case .artist: "艺人"
        case .album: "专辑"
        case .duration: "时长"
        case .mostPlayed: "常听在前"
        }
    }
    func apply(to songs: [Song]) -> [Song] {
        switch self {
        case .title:
            songs.sorted { $0.title.localizedCaseInsensitiveCompare($1.title) == .orderedAscending }
        case .artist:
            songs.sorted {
                let c = $0.artist.localizedCaseInsensitiveCompare($1.artist)
                if c != .orderedSame { return c == .orderedAscending }
                let a = $0.album.localizedCaseInsensitiveCompare($1.album)
                if a != .orderedSame { return a == .orderedAscending }
                return ($0.track ?? 0) < ($1.track ?? 0)
            }
        case .album:
            songs.sorted {
                let a = $0.album.localizedCaseInsensitiveCompare($1.album)
                if a != .orderedSame { return a == .orderedAscending }
                return ($0.track ?? 0) < ($1.track ?? 0)
            }
        case .duration:
            songs.sorted { $0.knownDuration > $1.knownDuration }
        case .mostPlayed:
            songs.sorted {
                if ($0.starred == true) != ($1.starred == true) { return $0.starred == true }
                return ($0.playCount ?? 0) > ($1.playCount ?? 0)
            }
        }
    }
}

enum MacAlbumSort: String, CaseIterable, Identifiable {
    case name, artist, year, mostPlayed
    var id: String { rawValue }
    var label: String {
        switch self {
        case .name: "名称"
        case .artist: "艺人"
        case .year: "年份"
        case .mostPlayed: "常听在前"
        }
    }
    func apply(to albums: [Album]) -> [Album] {
        switch self {
        case .name:
            albums.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        case .artist:
            albums.sorted {
                let c = $0.artist.localizedCaseInsensitiveCompare($1.artist)
                if c != .orderedSame { return c == .orderedAscending }
                return ($0.year ?? 0) < ($1.year ?? 0)
            }
        case .year:
            albums.sorted { ($0.year ?? 0) > ($1.year ?? 0) }
        case .mostPlayed:
            albums.sorted { ($0.playCount ?? 0) > ($1.playCount ?? 0) }
        }
    }
}

enum MacArtistSort: String, CaseIterable, Identifiable {
    case name, albumCount
    var id: String { rawValue }
    var label: String { self == .name ? "名称" : "专辑数" }
    func apply(to artists: [Artist]) -> [Artist] {
        switch self {
        case .name:
            artists.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        case .albumCount:
            artists.sorted { ($0.albumCount ?? 0) > ($1.albumCount ?? 0) }
        }
    }
}

/// 排序选择按页面键持久化：临时筛选不改变它，和歌单的持久顺序互不相干。
enum MacSortPersistence {
    static func value<T: RawRepresentable>(_ type: T.Type, key: String, default def: T) -> T where T.RawValue == String {
        guard let raw = UserDefaults.standard.string(forKey: "mac.sort.\(key)") else { return def }
        return T(rawValue: raw) ?? def
    }
    static func set<T: RawRepresentable>(_ value: T, key: String) where T.RawValue == String {
        UserDefaults.standard.set(value.rawValue, forKey: "mac.sort.\(key)")
    }
}

/// 排序缓存：仅在歌曲 ID 列表或排序方式变化时重排，避免每次 hover / Toast / 播放进度刷新在 body 中重排 5000 首。
struct MacSongSortCache {
    struct Key: Equatable {
        let songIDs: [String]
        let sort: MacSongSort
    }

    private(set) var key: Key?
    private(set) var sorted: [Song] = []
    private(set) var recomputeCount = 0

    mutating func updateIfNeeded(songs: [Song], sort: MacSongSort) -> [Song] {
        let nextKey = Key(songIDs: songs.map(\.id), sort: sort)
        if key == nextKey {
            return sorted
        }
        sorted = sort.apply(to: songs)
        key = nextKey
        recomputeCount += 1
        return sorted
    }
}

struct MacSongListPage: View {
    let title: String
    let songs: [Song]
    @Bindable var store: YinqiStore
    let playSource: String
    let onNavigate: (MacDetailRoute) -> Void
    /// 曲库实际总数；大于传入行数时提示尾部被截断，不能无提示漏歌。
    var totalCount: Int? = nil

    @State private var selection: Set<String> = []
    @State private var sort: MacSongSort = .title
    @State private var sortCache = MacSongSortCache()

    private var songIDs: [String] { songs.map(\.id) }
    private var displayedSongs: [Song] {
        sortCache.key == nil ? songs : sortCache.sorted
    }

    var body: some View {
        let displayed = displayedSongs
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                HStack(alignment: .firstTextBaseline, spacing: 14) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(title)
                            .font(.system(size: 32, weight: .bold))
                            .tracking(-0.7)
                        Text("\(songs.count) 首歌曲")
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Menu {
                        Picker("排序", selection: Binding(
                            get: { sort },
                            set: { sort = $0; MacSortPersistence.set($0, key: "songs.\(playSource)") }
                        )) {
                            ForEach(MacSongSort.allCases) { option in
                                Text(option.label).tag(option)
                            }
                        }
                    } label: {
                        Label(sort.label, systemImage: "arrow.up.arrow.down")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(Color.primary.opacity(0.05), in: .capsule)
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .help("列表排序（仅当前视图，不影响歌单顺序）")
                    if !displayed.isEmpty {
                        HStack(spacing: 10) {
                            Button {
                                store.player.replaceQueue(displayed, at: 0, shuffled: true, playSource: playSource)
                            } label: {
                                Image(systemName: "shuffle")
                                    .font(.system(size: 13, weight: .semibold))
                                    .frame(width: 34, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle())
                            .help("随机播放")

                            Button {
                                store.player.replaceQueue(displayed, at: 0, playSource: playSource)
                            } label: {
                                Image(systemName: "play.fill")
                                    .font(.system(size: 12, weight: .bold))
                                    .offset(x: 1)
                                    .frame(width: 34, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle(prominent: true))
                            .help("播放全部")
                        }
                    }
                }

                if !selection.isEmpty {
                    MacBatchSelectionBar(
                        selection: selection,
                        songs: displayed,
                        store: store,
                        onClear: { selection = [] }
                    )
                }

                if displayed.isEmpty {
                    ContentUnavailableView("暂无曲目", systemImage: "music.note")
                        .frame(maxWidth: .infinity, minHeight: 260)
                } else {
                    VStack(spacing: 0) {
                        HStack(spacing: 12) {
                            Text("曲目")
                                .frame(maxWidth: .infinity, alignment: .leading)
                            Text("专辑")
                                .frame(width: 170, alignment: .leading)
                            Text("时长")
                                .frame(width: 44, alignment: .trailing)
                        }
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.tertiary)
                        .padding(.horizontal, 10)
                        .padding(.bottom, 8)
                        Divider().opacity(0.45)

                        MacSongRows(
                            songs: displayed,
                            store: store,
                            playSource: playSource,
                            onNavigate: onNavigate,
                            showsAlbumColumn: true,
                            selection: $selection
                        )
                    }
                    if let totalCount, totalCount > displayed.count {
                        Text("曲库共 \(totalCount) 首，当前显示前 \(displayed.count) 首；用上方筛选缩小范围")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .center)
                            .padding(.top, 14)
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .onAppear {
            sort = MacSortPersistence.value(MacSongSort.self, key: "songs.\(playSource)", default: .title)
            _ = sortCache.updateIfNeeded(songs: songs, sort: sort)
        }
        .onChange(of: sort) { _, newSort in
            _ = sortCache.updateIfNeeded(songs: songs, sort: newSort)
        }
        .onChange(of: songIDs) { _, _ in
            _ = sortCache.updateIfNeeded(songs: songs, sort: sort)
        }
    }
}

/// 批量操作的菜单形态：右键作用到选区时复用同一组动作。
struct MacBatchMenuItems: View {
    let selectedSongs: [Song]
    @Bindable var store: YinqiStore
    let onDone: () -> Void

    var body: some View {
        Button("待播 \(selectedSongs.count) 首") {
            for song in selectedSongs.reversed() { store.player.playNext(song, playSource: "batch") }
            store.showToast("已加入待播 \(selectedSongs.count) 首")
            onDone()
        }
        Menu("加歌单") {
            Button("新建歌单…") {
                if let name = MacPlaylistDialogs.playlistNamePrompt(
                    title: "新建歌单",
                    message: "将加入选中的 \(selectedSongs.count) 首（按当前列表顺序）。",
                    confirm: "创建"
                ), !name.isEmpty {
                    Task {
                        switch await store.createPlaylistDetailed(name: name, songs: selectedSongs) {
                        case .created(let report):
                            store.showToast(report.feedbackMessage())
                        case .failed(let error):
                            store.showToast(error)
                        }
                    }
                }
                onDone()
            }
            let editable = store.allPlaylists.filter { PlaylistWritePolicy.resolve($0).canReceiveSongs }
            if !editable.isEmpty {
                Divider()
                ForEach(editable) { playlist in
                    Button(playlist.name) {
                        Task { await addAll(to: playlist) }
                    }
                }
            }
        }
        let offlineables = selectedSongs.filter { !$0.isOnline }
        if !offlineables.isEmpty {
            Button("离线下载 \(offlineables.count) 首") {
                store.cache.pinDownloads(offlineables)
                store.showToast("已开始下载 \(offlineables.count) 首")
                onDone()
            }
        }
    }

    /// 逐首加入并统计成败：逐项失败能定位，循环结束后统一刷新一次曲库。
    private func addAll(to playlist: Playlist) async {
        var added = 0, waiting = 0, failed: [String] = []
        for song in selectedSongs {
            let result = await store.addSongToPlaylistDetailed(song, playlist: playlist, syncCatalogAfter: false)
            switch result.status {
            case .added, .alreadyInPlaylist: added += 1
            case .queuedIngest: waiting += 1
            default: failed.append(song.title)
            }
        }
        if added > 0 {
            _ = await store.syncCatalog()
        }
        await MainActor.run {
            var parts: [String] = []
            if added > 0 { parts.append("\(added) 首已加入「\(playlist.name)」") }
            if waiting > 0 { parts.append("\(waiting) 首入库后自动加入") }
            if !failed.isEmpty { parts.append("\(failed.count) 首失败：\(failed.prefix(2).joined(separator: "、"))") }
            store.showToast(parts.isEmpty ? "没有可加入的曲目" : parts.joined(separator: "；"))
            onDone()
        }
    }
}

/// 批量选区操作条：待播、加歌单、离线下载，逐项统计成败，不在逐首循环里整库刷新。
struct MacBatchSelectionBar: View {
    let selection: Set<String>
    let songs: [Song]
    @Bindable var store: YinqiStore
    let onClear: () -> Void

    private var selectedSongs: [Song] {
        // 按当前列表顺序取选中项，筛选后隐藏的行不在其中。
        songs.filter { selection.contains($0.id) }
    }

    var body: some View {
        HStack(spacing: 12) {
            Text("已选 \(selectedSongs.count) 首")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)
            Spacer()
            Button("待播") {
                for song in selectedSongs.reversed() { store.player.playNext(song, playSource: "batch") }
                store.showToast("已加入待播 \(selectedSongs.count) 首")
                onClear()
            }
            .font(.system(size: 12, weight: .medium))
            .buttonStyle(.plain)
            .foregroundStyle(YinqiTheme.primary)

            Menu("加歌单") {
                Button("新建歌单…") {
                    if let name = MacPlaylistDialogs.playlistNamePrompt(
                        title: "新建歌单",
                        message: "将加入选中的 \(selectedSongs.count) 首（按当前列表顺序）。",
                        confirm: "创建"
                    ), !name.isEmpty {
                        Task {
                            switch await store.createPlaylistDetailed(name: name, songs: selectedSongs) {
                            case .created(let report):
                                store.showToast(report.feedbackMessage())
                            case .failed(let error):
                                store.showToast(error)
                            }
                        }
                    }
                    onClear()
                }
                let editable = store.allPlaylists.filter { PlaylistWritePolicy.resolve($0).canReceiveSongs }
                if !editable.isEmpty {
                    Divider()
                    ForEach(editable) { playlist in
                        Button(playlist.name) {
                            Task { await addAll(to: playlist) }
                        }
                    }
                }
            }
            .font(.system(size: 12, weight: .medium))
            .menuStyle(.borderlessButton)

            Button("离线下载") {
                store.cache.pinDownloads(selectedSongs.filter { !$0.isOnline })
                store.showToast("已开始下载 \(selectedSongs.filter { !$0.isOnline }.count) 首")
                onClear()
            }
            .font(.system(size: 12, weight: .medium))
            .buttonStyle(.plain)
            .foregroundStyle(YinqiTheme.primary)

            Button("取消") { onClear() }
                .font(.system(size: 12, weight: .medium))
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(YinqiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    /// 逐首加入并统计成败：逐项失败能定位，循环结束后统一刷新一次曲库。
    private func addAll(to playlist: Playlist) async {
        var added = 0, waiting = 0, failed: [String] = []
        for song in selectedSongs {
            let result = await store.addSongToPlaylistDetailed(song, playlist: playlist, syncCatalogAfter: false)
            switch result.status {
            case .added, .alreadyInPlaylist: added += 1
            case .queuedIngest: waiting += 1
            default: failed.append(song.title)
            }
        }
        if added > 0 {
            _ = await store.syncCatalog()
        }
        await MainActor.run {
            var parts: [String] = []
            if added > 0 { parts.append("\(added) 首已加入「\(playlist.name)」") }
            if waiting > 0 { parts.append("\(waiting) 首入库后自动加入") }
            if !failed.isEmpty { parts.append("\(failed.count) 首失败：\(failed.prefix(2).joined(separator: "、"))") }
            store.showToast(parts.isEmpty ? "没有可加入的曲目" : parts.joined(separator: "；"))
            onClear()
        }
    }
}

struct MacSongRows: View {
    let songs: [Song]
    @Bindable var store: YinqiStore
    let playSource: String
    let onNavigate: (MacDetailRoute) -> Void
    var showsTrackNumbers = false
    var showsSourceBadge = false
    var showsAlbumColumn = false
    var albumArtist: String? = nil
    var playlistID: String? = nil
    var playlistPositions: [Int]? = nil
    var allowsPlaylistReorder = false
    var onPlaylistReorder: ((Int, Int) -> Void)? = nil
    /// 桌面多选：⌘ 逐项切换、⇧ 从锚点连选；传入后普通点击仍是播放，右键作用到选区。
    var selection: Binding<Set<String>>? = nil

    @State private var selectionAnchor: Int? = nil

    private func selectionTap(index: Int, song: Song) {
        guard let selection else { return }
        let mods = NSEvent.modifierFlags
        if mods.contains(.shift), let anchor = selectionAnchor {
            let range = min(anchor, index)...max(anchor, index)
            var ids = mods.contains(.command) ? selection.wrappedValue : []
            for i in range where songs.indices.contains(i) {
                ids.insert(songs[i].id)
            }
            selection.wrappedValue = ids
        } else {
            var ids = selection.wrappedValue
            if ids.contains(song.id) { ids.remove(song.id) } else { ids.insert(song.id) }
            selection.wrappedValue = ids
            selectionAnchor = index
        }
    }

    private struct IdentifiedSongRow: Identifiable {
        let id: String
        let index: Int
        let song: Song
    }

    private var identifiedRows: [IdentifiedSongRow] {
        var seen: [String: Int] = [:]
        seen.reserveCapacity(songs.count)
        return songs.enumerated().map { index, song in
            let count = seen[song.id, default: 0]
            seen[song.id] = count + 1
            let rowID = count == 0 ? song.id : "\(song.id)#\(count)"
            return IdentifiedSongRow(id: rowID, index: index, song: song)
        }
    }

    var body: some View {
        LazyVStack(spacing: 0) {
            ForEach(identifiedRows) { item in
                let index = item.index
                let song = item.song
                if showsTrackNumbers {
                    MacAlbumTrackRow(
                        song: song,
                        number: song.track ?? (index + 1),
                        albumArtist: albumArtist,
                        store: store,
                        playSource: playSource,
                        onPlay: {
                            store.player.replaceQueue(songs, at: index, playSource: playSource)
                        },
                        onNavigate: onNavigate
                    )
                } else {
                    let position = playlistPositions?.indices.contains(index) == true ? playlistPositions?[index] : nil
                    MacPlaylistRowReorderWrapper(
                        playlistID: playlistID,
                        position: position,
                        enabled: allowsPlaylistReorder,
                        onMove: onPlaylistReorder
                    ) {
                        MacSongRow(
                            song: song,
                            index: index,
                            showsTrackNumber: false,
                            showsSourceBadge: showsSourceBadge,
                            showsAlbumColumn: showsAlbumColumn,
                            store: store,
                            onPlay: {
                                store.player.replaceQueue(songs, at: index, playSource: playSource)
                            },
                            onNavigate: onNavigate,
                            playSource: playSource,
                            playlistID: playlistID,
                            playlistPosition: position,
                            isSelected: selection?.wrappedValue.contains(song.id) == true,
                            onSelectTap: selection == nil ? nil : { selectionTap(index: index, song: song) },
                            batchMenu: batchMenuForRow(song: song)
                        )
                    }
                    Divider()
                        .opacity(0.45)
                        .padding(.leading, 60)
                }
            }
        }
    }
    /// 右键落在多选选区里时，菜单作用到整个选区；选区外仍是单曲菜单。
    private func batchMenuForRow(song: Song) -> AnyView? {
        guard let selection,
              selection.wrappedValue.contains(song.id),
              selection.wrappedValue.count > 1 else { return nil }
        let chosen = songs.filter { selection.wrappedValue.contains($0.id) }
        return AnyView(
            MacBatchMenuItems(selectedSongs: chosen, store: store, onDone: { selection.wrappedValue = [] })
        )
    }
}

private struct MacPlaylistRowReorderWrapper<Content: View>: View {
    let playlistID: String?
    let position: Int?
    let enabled: Bool
    let onMove: ((Int, Int) -> Void)?
    @ViewBuilder let content: Content

    @State private var isDropTargeted = false

    private var payload: String? {
        guard let playlistID, let position else { return nil }
        return "yinqi-playlist-move|\(playlistID)|\(position)"
    }

    var body: some View {
        Group {
            if enabled, let payload {
                content.draggable(payload)
            } else {
                content
            }
        }
        .overlay(alignment: .leading) {
            if isDropTargeted {
                Rectangle()
                    .fill(YinqiTheme.primary)
                    .frame(width: 3)
                    .padding(.vertical, 5)
            }
        }
        .dropDestination(for: String.self) { items, _ in
            guard enabled, let position, let onMove,
                  let first = items.first,
                  let source = Self.parse(first, playlistID: playlistID),
                  source != position else { return false }
            onMove(source, position)
            return true
        } isTargeted: { targeted in
            isDropTargeted = targeted && enabled
        }
    }

    private static func parse(_ payload: String, playlistID: String?) -> Int? {
        guard let playlistID else { return nil }
        let parts = payload.split(separator: "|", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0] == "yinqi-playlist-move", parts[1] == playlistID else { return nil }
        return Int(parts[2])
    }
}

/// 1:1 继承原版 `AlbumTrackRow`（42pt 行高、悬停左侧编号切播放图标、0.45 细分割线，仅在合辑/不同艺人时展示艺人副行）
struct MacAlbumTrackRow: View {
    let song: Song
    let number: Int
    var albumArtist: String? = nil
    @Bindable var store: YinqiStore
    let playSource: String
    let onPlay: () -> Void
    let onNavigate: (MacDetailRoute) -> Void

    @State private var hovered = false

    private var showsArtistSubtitle: Bool {
        guard !song.artist.isEmpty else { return false }
        guard let albumArtist, !albumArtist.isEmpty else { return false }
        return song.artist.caseInsensitiveCompare(albumArtist) != .orderedSame
    }

    var body: some View {
        let isCurrent = store.player.current?.id == song.id
        let isStarred = store.isStarred(song)

        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Button(action: onPlay) {
                    Group {
                        if hovered {
                            Image(systemName: "play.fill")
                                .foregroundStyle(YinqiTheme.primary)
                        } else if isCurrent {
                            MacPlayingWaveformBars(isPlaying: store.player.wantsPlayback, color: YinqiTheme.primary, height: 11)
                        } else {
                            Text("\(number)")
                                .foregroundStyle(.secondary)
                        }
                    }
                    .font(.system(size: 12).monospacedDigit())
                    .frame(width: 28)
                }
                .buttonStyle(.plain)
                .help("播放")

                VStack(alignment: .leading, spacing: 1) {
                    Text(song.title)
                        .font(.system(size: 13.5, weight: isCurrent ? .semibold : .regular))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    if showsArtistSubtitle {
                        Text(song.artist)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }

                Spacer(minLength: 12)

                if store.cache.isCached(song.id) {
                    Image(systemName: "arrow.down.circle.fill")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                }

                if isStarred || hovered {
                    Button { store.toggleFavorite(song) } label: {
                        Image(systemName: isStarred ? "heart.fill" : "heart")
                            .font(.system(size: 11.5))
                            .foregroundStyle(isStarred ? YinqiTheme.amber : .secondary)
                    }
                    .buttonStyle(.plain)
                }

                Text(formatDuration(song.knownDuration))
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .frame(width: 40, alignment: .trailing)

                Menu {
                    MacSongContextMenuItems(song: song, store: store, playSource: playSource, onPlay: onPlay, onNavigate: onNavigate)
                } label: {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .opacity(hovered ? 1 : 0)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .frame(width: 24)
            }
            .padding(.horizontal, 8)
            .frame(height: showsArtistSubtitle ? 46 : 42)
            .background(Color.primary.opacity(isCurrent ? 0.055 : hovered ? 0.035 : 0), in: RoundedRectangle(cornerRadius: 6, style: .continuous))

            Divider()
                .padding(.leading, 48)
                .opacity(0.45)
        }
        .contentShape(Rectangle())
        .onHover { hovered = $0 }
        .onTapGesture(count: 2, perform: onPlay)
        .contextMenu {
            MacSongContextMenuItems(song: song, store: store, playSource: playSource, onPlay: onPlay, onNavigate: onNavigate)
        }
    }
}

struct MacSongRow: View {
    let song: Song
    let index: Int
    let showsTrackNumber: Bool
    var showsSourceBadge = false
    var showsAlbumColumn = false
    @Bindable var store: YinqiStore
    let onPlay: () -> Void
    let onNavigate: (MacDetailRoute) -> Void
    let playSource: String
    var playlistID: String? = nil
    var playlistPosition: Int? = nil
    var isSelected = false
    var onSelectTap: (() -> Void)? = nil
    var batchMenu: AnyView? = nil

    @State private var isHovered = false

    var body: some View {
        let isCurrent = store.player.current?.id == song.id
        let isStarred = store.isStarred(song)
        let isCached = store.cache.isCached(song.id)

        Button {
            let mods = NSEvent.modifierFlags
            if let onSelectTap, mods.contains(.command) || mods.contains(.shift) {
                onSelectTap()
            } else {
                onPlay()
            }
        } label: {
            HStack(spacing: 12) {
                if showsTrackNumber {
                    Group {
                        if isCurrent {
                            MacPlayingWaveformBars(isPlaying: store.player.wantsPlayback, color: YinqiTheme.primary, height: 11)
                        } else {
                            Text("\(song.track ?? (index + 1))")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(YinqiTheme.tertiary)
                        }
                    }
                    .frame(width: 24, alignment: .trailing)
                } else {
                    ZStack {
                        CoverView(
                            coverID: song.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 42,
                            cornerRadius: 6
                        )
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(.black.opacity(isHovered ? 0.40 : (isCurrent ? 0.30 : 0)))
                            .frame(width: 42, height: 42)
                        if isCurrent && !isHovered {
                            MacPlayingWaveformBars(isPlaying: store.player.wantsPlayback, color: .white, height: 12)
                        } else {
                            Image(systemName: isCurrent && store.player.wantsPlayback ? "pause.fill" : "play.fill")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(.white)
                                .opacity(isHovered ? 1 : 0)
                        }
                    }
                }

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(song.title)
                            .font(.system(size: 13.5, weight: isCurrent ? .semibold : .medium))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)

                        if showsSourceBadge, let badge = song.displaySourceLabel, song.isOnline {
                            Text(badge)
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(YinqiTheme.secondary)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1)
                                .background(YinqiTheme.surfaceSubtle, in: .capsule)
                        }

                        if isCached {
                            Image(systemName: "arrow.down.circle.fill")
                                .font(.system(size: 10))
                                .foregroundStyle(YinqiTheme.tertiary)
                        }
                    }

                    Text(showsAlbumColumn || song.album.isEmpty || showsTrackNumber ? song.artist : "\(song.artist) · \(song.album)")
                        .font(.system(size: 12))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }

                Spacer(minLength: 12)

                if showsAlbumColumn && !song.album.isEmpty {
                    Text(song.album)
                        .font(.system(size: 12))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                        .frame(maxWidth: 220, alignment: .leading)
                }

                if song.isOnline && !song.isAlreadyInLibrary {
                    let alreadyIngested = store.ingestedSongIDs.contains(song.id)
                    if alreadyIngested {
                        Text("已提交")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(YinqiTheme.tertiary)
                            .padding(.horizontal, 9)
                            .frame(height: 22)
                            .background(YinqiTheme.surfaceSubtle, in: .capsule)
                    } else if isHovered {
                        Button("入库") {
                            store.ingestTrack(song)
                        }
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                        .padding(.horizontal, 9)
                        .frame(height: 22)
                        .background(YinqiTheme.buttonSoft, in: .capsule)
                        .buttonStyle(.plain)
                    }
                }

                Button {
                    store.toggleFavorite(song)
                } label: {
                    Image(systemName: isStarred ? "heart.fill" : "heart")
                        .font(.system(size: 11.5))
                        .foregroundStyle(isStarred ? YinqiTheme.amber : YinqiTheme.secondary)
                }
                .buttonStyle(.plain)
                .opacity(isStarred || isHovered ? 1 : 0)
                .allowsHitTesting(isStarred || isHovered)

                Text(formatDuration(song.knownDuration))
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(YinqiTheme.tertiary)
                    .frame(width: 38, alignment: .trailing)

                if showsAlbumColumn {
                    Menu {
                        MacSongContextMenuItems(song: song, store: store, playSource: playSource, onPlay: onPlay, onNavigate: onNavigate, playlistID: playlistID, playlistPosition: playlistPosition)
                    } label: {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 12))
                            .foregroundStyle(YinqiTheme.secondary)
                            .opacity(isHovered ? 1 : 0)
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .frame(width: 22)
                }
            }
            .padding(.vertical, 7)
            .padding(.horizontal, 8)
            .background(
                isSelected
                    ? Color.primary.opacity(0.11)
                    : Color.primary.opacity(isCurrent ? 0.06 : isHovered ? 0.035 : 0),
                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            isHovered = hovering
        }
        .draggable(song.id)
        .contextMenu {
            if let batchMenu {
                batchMenu
            } else {
                MacSongContextMenuItems(song: song, store: store, playSource: playSource, onPlay: onPlay, onNavigate: onNavigate, playlistID: playlistID, playlistPosition: playlistPosition)
            }
        }
    }
}

struct MacAddToPlaylistMenuItems: View {
    let song: Song
    @Bindable var store: YinqiStore

    private var editablePlaylists: [Playlist] {
        store.allPlaylists.filter { PlaylistWritePolicy.resolve($0).canReceiveSongs }
    }

    private var playlistIDsContainingSong: Set<String> {
        let libraryID = song.isOnline ? song.libraryId : song.id
        guard let libraryID, !libraryID.isEmpty, (!song.isOnline || song.isAlreadyInLibrary) else { return [] }
        return Set(store.database.playlistIDs(containing: libraryID))
    }

    var body: some View {
        Button("新建歌单并加入…") {
            MacPlaylistDialogs.createPlaylistWithSong(song, store: store)
        }
        if !editablePlaylists.isEmpty {
            Divider()
            ForEach(editablePlaylists) { playlist in
                Button {
                    Task { _ = await store.addSongToPlaylistAndNotify(song, playlist: playlist) }
                } label: {
                    if playlistIDsContainingSong.contains(playlist.id) {
                        Label(playlist.name, systemImage: "checkmark")
                    } else {
                        Text(playlist.name)
                    }
                }
            }
        }
    }
}


// MARK: - 歌曲记忆与百科（桌面面板）

extension Notification.Name {
    static let yinqiShowSongMemory = Notification.Name("yinqiShowSongMemory")
}

/// 时光铭牌 + 百科：区分确有资料、部分资料、无匹配，缺失不编数。
struct MacSongMemoryPanel: View {
    let song: Song
    @Bindable var store: YinqiStore

    @Environment(\.dismiss) private var dismiss
    @State private var draft = ""
    @State private var loading = true
    @State private var saving = false
    @State private var result = ""
    private var quote: String { draft.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var share: String {
        ["《\(song.title)》 · \(song.artist)", quote].filter { !$0.isEmpty }.joined(separator: "\n")
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 10) {
            TextField("记下此刻的感受…", text: $draft, axis: .vertical)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .lineLimit(2...6)
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .background(YinqiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            HStack(spacing: 10) {
                if store.currentLyricsSongID == song.id, let doc = store.currentLyrics, doc.hidden != true {
                    Menu {
                        ForEach(Array(doc.lines.enumerated()), id: \.offset) { _, line in
                            Button(line.text) { draft += (draft.isEmpty ? "" : "\n") + line.text }
                        }
                    } label: {
                        Label("摘录歌词", systemImage: "quote.opening")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(YinqiTheme.secondary)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(YinqiTheme.surfaceSubtle, in: Capsule())
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .fixedSize()
                }
                ShareLink(item: share, preview: SharePreview(share)) {
                    Label("分享", systemImage: "square.and.arrow.up")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(YinqiTheme.surfaceSubtle, in: Capsule())
                }
                .buttonStyle(.plain)
                .help(share)
                Spacer()
                if !quote.isEmpty {
                    Text("\(quote.count)/400").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Button("清空") { draft = ""; result = "" }
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .buttonStyle(.plain)
                }
                Button(saving ? "保存中…" : "保存") {
                    let text = quote
                    saving = true
                    Task {
                        let ok = await store.saveSongMemoryNote(for: song, quote: text)
                        if ok { draft = "" }
                        result = !ok ? "保存未确认，请核对后再试" :
                            (store.songMemory(for: song.id)?.notes.contains { $0.quote == text } == true ? "已保存" : "服务端已接收，等待刷新")
                        saving = false
                    }
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle((quote.isEmpty || quote.count > 400 || loading) ? YinqiTheme.tertiary : YinqiTheme.primaryButtonFg)
                .padding(.horizontal, 14)
                .padding(.vertical, 5)
                .background(
                    (quote.isEmpty || quote.count > 400 || loading) ? YinqiTheme.surfaceSubtle : YinqiTheme.primaryButtonBg,
                    in: Capsule()
                )
                .buttonStyle(.plain)
                .disabled(quote.isEmpty || quote.count > 400 || loading)
            }
            if !result.isEmpty { Text(result).font(.caption).foregroundStyle(.secondary) }
        }.disabled(saving)
    }

    var body: some View {
        let mem = store.songMemory(for: song.id)
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(spacing: 14) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 56,
                        cornerRadius: 8
                    )
                    VStack(alignment: .leading, spacing: 3) {
                        Text(song.title)
                            .font(.system(size: 17, weight: .semibold))
                        Text("\(song.artist)\(song.album.isEmpty ? "" : " · \(song.album)")")
                            .font(.system(size: 12.5))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("完成") { dismiss() }.keyboardShortcut(.cancelAction).disabled(saving)
                }
                editor

                if let mem {
                    if mem.plays > 0 {
                        memorySection("听歌足迹") {
                            let parts = [
                                "听过 \(mem.plays) 次",
                                mem.finished > 0 ? "听完 \(mem.finished) 次" : nil,
                                mem.band.isEmpty ? nil : "常在\(mem.band)",
                                mem.firstPlayed.isEmpty ? nil : "初听 \(mem.firstPlayed)"
                            ].compactMap { $0 }
                            Text(parts.joined(separator: " · "))
                                .font(.system(size: 12.5))
                                .foregroundStyle(YinqiTheme.primary)
                        }
                    }

                    if !mem.dayEchoes.isEmpty {
                        memorySection("往日回响") {
                            VStack(alignment: .leading, spacing: 10) {
                                ForEach(mem.dayEchoes) { echo in
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(echo.date)
                                                .font(.caption.weight(.medium).monospacedDigit())
                                                .foregroundStyle(.secondary)
                                            if !echo.place.isEmpty {
                                                Text(echo.place)
                                                    .font(.caption.weight(.semibold))
                                                    .foregroundStyle(YinqiTheme.primary)
                                            }
                                        }
                                        if !echo.summary.isEmpty {
                                            Text(echo.summary)
                                                .font(.system(size: 12))
                                                .foregroundStyle(YinqiTheme.primary)
                                                .lineLimit(2)
                                        }
                                    }
                                }
                            }
                        }
                    }

                    if !mem.notes.isEmpty {
                        memorySection("当时的话") {
                            VStack(alignment: .leading, spacing: 8) {
                                ForEach(mem.notes) { note in
                                    Text("「\(note.quote)」")
                                        .font(.system(size: 12.5))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .lineSpacing(3)
                                }
                            }
                        }
                    }

                    memorySection("音乐百科") {
                        if mem.loreFacts.isEmpty {
                            Text("暂无匹配的百科资料")
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                        } else {
                            VStack(alignment: .leading, spacing: 8) {
                                ForEach(Array(mem.loreFacts.prefix(6).enumerated()), id: \.offset) { _, fact in
                                    Text(fact)
                                        .font(.system(size: 12))
                                        .foregroundStyle(.secondary)
                                        .lineSpacing(3)
                                }
                            }
                        }
                    }
                } else {
                    if loading { ProgressView("正在读取记忆…") }
                    else {
                        Button("记忆未能加载，重试") {
                            loading = true
                            Task { await store.loadSongMemory(for: song, force: true); loading = false }
                        }
                    }
                }
            }
            .padding(24)
        }
        .frame(width: 460, height: 520)
        .background(YinqiTheme.canvas)
        .interactiveDismissDisabled(saving)
        .task { await store.loadSongMemory(for: song); loading = false }
    }

    private func memorySection<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.secondary)
            content()
        }
    }
}

@MainActor
func macLookupArtist(
    named name: String,
    store: YinqiStore,
    onNavigate: @escaping @MainActor (MacDetailRoute) -> Void
) {
    let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return }
    if let local = store.allArtists.first(where: { $0.name.caseInsensitiveCompare(trimmed) == .orderedSame }) {
        onNavigate(.artist(id: local.id))
        return
    }
    guard !store.isDemoMode, store.library.signedIn, store.player.network.isOnline else {
        store.showToast("需要联网查看该歌手")
        return
    }
    Task { @MainActor in
        do {
            let res = try await store.library.artistLookup(name: trimmed)
            if let lib = res.library {
                onNavigate(.artist(id: lib.id))
            } else if let onl = res.online {
                onNavigate(.onlineArtist(provider: onl.provider, id: onl.id, name: onl.name))
            } else {
                store.showToast("暂未找到歌手「\(trimmed)」")
            }
        } catch {
            store.showToast("暂未找到歌手「\(trimmed)」")
        }
    }
}

struct MacSongContextMenuItems: View {
    let song: Song
    @Bindable var store: YinqiStore
    let playSource: String
    let onPlay: () -> Void
    let onNavigate: (MacDetailRoute) -> Void
    var playlistID: String? = nil
    var playlistPosition: Int? = nil

    var body: some View {
        let isStarred = store.isStarred(song)
        let moment = store.momentKind(for: song)

        Button("立即播放", action: onPlay)
        Button("下一首播放") { store.player.playNext(song, playSource: playSource) }
        Button("加入队尾") { store.player.appendToQueue(song, playSource: playSource) }
        Button("相似电台") { store.playSimilar(to: song) }

        Divider()

        Button(isStarred ? "取消喜欢" : "喜欢") { store.toggleFavorite(song) }
        Menu("加入歌单") {
            MacAddToPlaylistMenuItems(song: song, store: store)
        }
        if song.isOnline && !song.isAlreadyInLibrary {
            if store.ingestedSongIDs.contains(song.id) {
                Button("已提交入库") {}.disabled(true)
            } else {
                Button("加入曲库") { store.ingestTrack(song) }
            }
        } else if !song.isOnline {
            if store.cache.isPinned(song.id) {
                Button("移除离线下载") { store.cache.removeDownload(songID: song.id) }
            } else {
                Button("下载到本机") { store.cache.pinDownloads([song]) }
            }
        }

        if let playlistID, let playlistPosition,
           let playlist = store.allPlaylists.first(where: { $0.id == playlistID }) {
            Divider()
            if PlaylistWritePolicy.resolve(playlist).canRemoveSongs {
                let trackCount = store.database.playlistEntries(playlistID).count
                Button("上移一位") {
                    Task { _ = await store.moveSong(atIndex: playlistPosition, toIndex: playlistPosition - 1, inPlaylistID: playlistID) }
                }
                .disabled(playlistPosition <= 0)
                Button("下移一位") {
                    Task { _ = await store.moveSong(atIndex: playlistPosition, toIndex: playlistPosition + 1, inPlaylistID: playlistID) }
                }
                .disabled(playlistPosition + 1 >= trackCount)
                Button("从这张歌单移出", role: .destructive) {
                    Task { _ = await store.removeSong(song, atIndex: playlistPosition, fromPlaylistID: playlistID) }
                }
            } else {
                Button(PlaylistWritePolicy.resolve(playlist) == .protectedSystem ? "由虹夏维护，不能移出" : "系统合辑不能手动移出") {}
                    .disabled(true)
            }
        }

        if !song.isOnline {
            Divider()
            if let albumID = song.albumId, !albumID.isEmpty {
                Button("前往专辑") { onNavigate(.album(id: albumID)) }
            }
            if let artistID = song.artistId, !artistID.isEmpty {
                Button("前往艺人") { onNavigate(.artist(id: artistID)) }
            }
        } else {
            Divider()
            if let onlineAlbumID = song.onlineAlbumId, !onlineAlbumID.isEmpty,
               let prov = song.provider, !prov.isEmpty {
                let kind = prov.lowercased() == "youtube" ? "ytm-album" : "album"
                Button("前往在线专辑") {
                    onNavigate(.onlineCollection(kind: kind, id: onlineAlbumID, title: song.album, provider: prov))
                }
            }
            if !song.artist.isEmpty {
                Button("前往艺人") {
                    macLookupArtist(named: song.artist, store: store, onNavigate: onNavigate)
                }
            }
        }

        Divider()

        Menu("更多") {
            Button("曲绘创作与任务…") { NotificationCenter.default.post(name: .macCreateArt, object: song) }
            Button("歌曲记忆与百科") {
                NotificationCenter.default.post(name: .yinqiShowSongMemory, object: nil, userInfo: ["song": song])
            }
            Divider()
            Button(moment == .more ? "取消还想继续听" : "还想继续听") {
                store.setSongMoment(song, kind: moment == .more ? .off : .more)
            }
            Button(moment == .cool ? "取消暂时听腻" : "暂时听腻了") {
                store.setSongMoment(song, kind: moment == .cool ? .off : .cool)
            }
            if !song.isOnline {
                Divider()
                if let albumID = song.albumId, !albumID.isEmpty {
                    Button(store.isPinned(kind: .album, id: albumID) ? "取消固定专辑" : "固定专辑到首页") {
                        store.togglePin(kind: .album, id: albumID, title: song.album, subtitle: "", coverID: song.coverArt)
                    }
                }
                if let artistID = song.artistId, !artistID.isEmpty {
                    Button(store.isPinned(kind: .artist, id: artistID) ? "取消固定艺人" : "固定艺人到首页") {
                        store.togglePin(kind: .artist, id: artistID, title: song.artist, subtitle: "", coverID: song.coverArt)
                    }
                }
            }
            Divider()
            Button("以后少放这首", role: .destructive) {
                store.avoidSong(song)
            }
        }
    }
}

/// 继承原版无框专辑封面卡片：封面即主角、8pt 干净间距、悬停右下角浮起播放圆钮；size 为 nil 时自适应铺满网格列宽
struct MacAlbumCard: View {
    let album: Album
    @Bindable var store: YinqiStore
    var size: CGFloat? = 158
    var onOpen: (() -> Void)? = nil
    var onHoverCover: ((Bool) -> Void)? = nil

    @State private var isHovered = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ZStack(alignment: .bottomTrailing) {
                Group {
                    if let size {
                        CoverView(
                            coverID: album.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: size,
                            cornerRadius: 11
                        )
                    } else {
                        FlexibleCoverView(
                            coverID: album.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            cornerRadius: 11,
                            requestPixelSize: 320
                        )
                    }
                }

                Button {
                    let tracks = store.database.songsInAlbum(album.id)
                    if !tracks.isEmpty {
                        store.player.replaceQueue(tracks, at: 0, playSource: "album")
                    }
                } label: {
                    Image(systemName: "play.fill")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(YinqiTheme.ink)
                        .offset(x: 1)
                        .frame(width: 34, height: 34)
                        .background(Color.white.opacity(0.95), in: .circle)
                }
                .buttonStyle(.plain)
                .padding(10)
                .opacity(isHovered ? 1 : 0)
                .allowsHitTesting(isHovered)
            }
            .contentShape(Rectangle())
            .onTapGesture { onOpen?() }

            VStack(alignment: .leading, spacing: 2) {
                Text(album.name)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                Text(album.artist)
                    .font(.system(size: 12))
                    .foregroundStyle(YinqiTheme.secondary)
                    .lineLimit(1)
            }
            .contentShape(Rectangle())
            .onTapGesture { onOpen?() }
        }
        .frame(width: size, alignment: .leading)
        .frame(maxWidth: size == nil ? .infinity : nil, alignment: .leading)
        .onHover { hovering in
            isHovered = hovering
            onHoverCover?(hovering)
        }
    }
}

struct MacAlbumsGridPage: View {
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    private let columns = [GridItem(.adaptive(minimum: 155, maximum: 220), spacing: 20)]

    @State private var sort: MacAlbumSort = .name

    private var filteredAlbums: [Album] {
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let base: [Album]
        if q.isEmpty {
            base = store.allAlbums
        } else {
            base = store.allAlbums.filter {
                $0.name.localizedCaseInsensitiveContains(q) || $0.artist.localizedCaseInsensitiveContains(q)
            }
        }
        return sort.apply(to: base)
    }

    var body: some View {
        let albums = filteredAlbums
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("专辑")
                            .font(.system(size: 32, weight: .bold))
                            .tracking(-0.7)
                        Text("\(albums.count) 张")
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Menu {
                        Picker("排序", selection: Binding(
                            get: { sort },
                            set: { sort = $0; MacSortPersistence.set($0, key: "albums") }
                        )) {
                            ForEach(MacAlbumSort.allCases) { option in
                                Text(option.label).tag(option)
                            }
                        }
                    } label: {
                        Label(sort.label, systemImage: "arrow.up.arrow.down")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(Color.primary.opacity(0.05), in: .capsule)
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                }

                if albums.isEmpty {
                    ContentUnavailableView("没有匹配的专辑", systemImage: "square.stack")
                        .frame(maxWidth: .infinity, minHeight: 240)
                } else {
                    LazyVGrid(columns: columns, alignment: .leading, spacing: 24) {
                        ForEach(albums) { album in
                            MacAlbumCard(album: album, store: store, size: nil) {
                                onNavigate(.album(id: album.id))
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .onAppear { sort = MacSortPersistence.value(MacAlbumSort.self, key: "albums", default: .name) }
    }
}

struct MacArtistsGridPage: View {
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    private let columns = [GridItem(.adaptive(minimum: 136, maximum: 184), spacing: 20)]

    @State private var sort: MacArtistSort = .name

    private var filteredArtists: [Artist] {
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = q.isEmpty ? store.allArtists : store.allArtists.filter { $0.name.localizedCaseInsensitiveContains(q) }
        return sort.apply(to: base)
    }

    var body: some View {
        let artists = filteredArtists
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("艺人")
                            .font(.system(size: 32, weight: .bold))
                            .tracking(-0.7)
                        Text("\(artists.count) 位")
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Menu {
                        Picker("排序", selection: Binding(
                            get: { sort },
                            set: { sort = $0; MacSortPersistence.set($0, key: "artists") }
                        )) {
                            ForEach(MacArtistSort.allCases) { option in
                                Text(option.label).tag(option)
                            }
                        }
                    } label: {
                        Label(sort.label, systemImage: "arrow.up.arrow.down")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(Color.primary.opacity(0.05), in: .capsule)
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                }

                if artists.isEmpty {
                    ContentUnavailableView("没有匹配的艺人", systemImage: "music.mic")
                        .frame(maxWidth: .infinity, minHeight: 240)
                } else {
                    LazyVGrid(columns: columns, alignment: .leading, spacing: 24) {
                        ForEach(artists) { artist in
                            Button {
                                onNavigate(.artist(id: artist.id))
                            } label: {
                                VStack(spacing: 10) {
                                    GeometryReader { geo in
                                        let side = max(1, geo.size.width)
                                        CoverView(
                                            coverID: artist.resolvedCoverID,
                                            pipeline: store.library.imagePipeline,
                                            http: store.library.http,
                                            size: side,
                                            cornerRadius: side / 2,
                                            requestPixelSize: 360
                                        )
                                    }
                                    .aspectRatio(1, contentMode: .fit)
                                    .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)

                                    VStack(spacing: 2) {
                                        Text(artist.name)
                                            .font(.system(size: 13, weight: .medium))
                                            .foregroundStyle(YinqiTheme.primary)
                                            .lineLimit(1)
                                        if let count = artist.albumCount, count > 0 {
                                            Text("\(count) 张专辑")
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(YinqiTheme.secondary)
                                        }
                                    }
                                }
                                .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .onAppear { sort = MacSortPersistence.value(MacArtistSort.self, key: "artists", default: .name) }
    }
}

/// 1:1 继承原版 `Views.swift:449-486` 专辑详情页比例（270×270 封面 + 柔影 + 27pt 标题 + 胶囊播放/随机 + 44pt 曲目行）
struct MacAlbumDetailView: View {
    let albumID: String
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    var body: some View {
        let album = store.database.album(id: albumID)
        let allSongs = store.database.songsInAlbum(albumID)
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let songs = q.isEmpty ? allSongs : allSongs.filter {
            $0.title.localizedCaseInsensitiveContains(q) || $0.artist.localizedCaseInsensitiveContains(q)
        }
        let totalMinutes = max(1, Int(allSongs.reduce(0.0) { $0 + $1.knownDuration } / 60))
        let heroCoverID = album?.resolvedCoverID ?? allSongs.first?.resolvedCoverID

        ZStack(alignment: .top) {
            MacAmbientHeaderWash(
                coverID: heroCoverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                height: 360
            )

            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    HStack(alignment: .bottom, spacing: 32) {
                        CoverView(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 256,
                            cornerRadius: 14,
                            requestPixelSize: 640
                        )
                        .macColoredCoverGlow(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            cornerRadius: 14,
                            hovered: false,
                            prominent: true
                        )

                        VStack(alignment: .leading, spacing: 6) {
                            Spacer(minLength: 0)

                            Text(album?.name ?? allSongs.first?.album ?? "专辑")
                                .font(.system(size: 28, weight: .bold))
                                .tracking(-0.6)
                                .lineLimit(3)

                            if let artistID = album?.artistId, !artistID.isEmpty {
                                Button {
                                    onNavigate(.artist(id: artistID))
                                } label: {
                                    HStack(spacing: 4) {
                                        Text(album?.artist ?? allSongs.first?.artist ?? "")
                                            .font(.system(size: 19, weight: .medium))
                                            .foregroundStyle(YinqiTheme.primary.opacity(0.84))
                                            .lineLimit(2)
                                        Image(systemName: "chevron.right")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(YinqiTheme.tertiary)
                                    }
                                }
                                .buttonStyle(.plain)
                            } else {
                                Text(album?.artist ?? allSongs.first?.artist ?? "")
                                    .font(.system(size: 19, weight: .medium))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }

                            HStack(spacing: 6) {
                                if let year = album?.year, year > 0 {
                                    Text("\(String(year)) ·")
                                }
                                Text("\(allSongs.count) 首 · \(totalMinutes) 分钟")
                            }
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                            .padding(.bottom, 12)

                            HStack(spacing: 12) {
                                Button {
                                    guard !allSongs.isEmpty else { return }
                                    store.player.replaceQueue(allSongs, at: 0, playSource: "album")
                                } label: {
                                    Label("播放", systemImage: "play.fill")
                                        .font(.system(size: 13.5, weight: .semibold))
                                        .frame(width: 108, height: 34)
                                }
                                .buttonStyle(MacAlbumActionStyle(prominent: true))

                                Button {
                                    guard !allSongs.isEmpty else { return }
                                    store.player.replaceQueue(allSongs, at: 0, shuffled: true, playSource: "album")
                                } label: {
                                    Image(systemName: "shuffle")
                                        .font(.system(size: 13.5, weight: .semibold))
                                        .frame(width: 34, height: 34)
                                }
                                .buttonStyle(MacAlbumActionStyle())
                                .help("随机播放")

                                Button {
                                    store.cache.pinDownloads(allSongs)
                                    store.showToast("已将专辑加入离线下载")
                                } label: {
                                    Image(systemName: "arrow.down.circle")
                                        .font(.system(size: 16))
                                        .foregroundStyle(.secondary)
                                        .frame(width: 34, height: 34)
                                }
                                .buttonStyle(.plain)
                                .help("下载整张专辑到本机")
                            }
                            .disabled(allSongs.isEmpty)
                        }
                        .frame(maxWidth: .infinity, minHeight: 256, alignment: .bottomLeading)
                    }

                    MacSongRows(
                        songs: songs,
                        store: store,
                        playSource: "album",
                        onNavigate: onNavigate,
                        showsTrackNumbers: true,
                        albumArtist: album?.artist
                    )
                }
                .padding(.horizontal, 36)
                .padding(.top, 56)
                .padding(.bottom, 104)
            }
            .scrollIndicators(.hidden)
        }
        .background(YinqiTheme.canvas)
    }
}

struct MacArtistDetailView: View {
    let artistID: String
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var onlineSongs: [Song] = []
    @State private var onlineAlbums: [MergedArtistAlbum] = []
    @State private var bioText = ""
    @State private var photoRef: String?
    @State private var isLoadingOnline = false
    @State private var onlineFailed = false

    var body: some View {
        let artist = store.database.artist(id: artistID)
        let albums = store.database.albumsByArtist(artistID)
        let allSongs = store.database.songsByArtist(artistID)
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let songs = q.isEmpty ? allSongs : allSongs.filter {
            $0.title.localizedCaseInsensitiveContains(q) || $0.album.localizedCaseInsensitiveContains(q)
        }
        let heroCoverID = photoRef ?? artist?.resolvedCoverID ?? albums.first?.resolvedCoverID

        ZStack(alignment: .top) {
            MacAmbientHeaderWash(
                coverID: heroCoverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                height: 300
            )

            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    HStack(spacing: 24) {
                        CoverView(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 136,
                            cornerRadius: 68
                        )
                        .macColoredCoverGlow(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            cornerRadius: 68,
                            hovered: false,
                            prominent: true
                        )

                        VStack(alignment: .leading, spacing: 8) {
                            Text(artist?.name ?? allSongs.first?.artist ?? "艺人")
                                .font(.system(size: 30, weight: .bold))
                                .tracking(-0.6)
                            Text("\(albums.count) 张专辑 · \(allSongs.count) 首")
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                            HStack(spacing: 10) {
                                Button {
                                    guard !allSongs.isEmpty else { return }
                                    store.player.replaceQueue(allSongs, at: 0, playSource: "artist")
                                } label: {
                                    Label("播放", systemImage: "play.fill")
                                        .font(.system(size: 13, weight: .semibold))
                                        .padding(.horizontal, 18)
                                        .frame(height: 34)
                                }
                                .buttonStyle(MacAlbumActionStyle(prominent: true))

                                Button {
                                    guard !allSongs.isEmpty else { return }
                                    store.player.replaceQueue(allSongs, at: 0, shuffled: true, playSource: "artist")
                                } label: {
                                    Image(systemName: "shuffle")
                                        .font(.system(size: 13, weight: .semibold))
                                        .frame(width: 34, height: 34)
                                }
                                .buttonStyle(MacAlbumActionStyle())
                                .help("随机播放")
                            }
                            .padding(.top, 4)
                        }
                        Spacer()
                    }

                if !albums.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("专辑")
                            .font(.system(size: 18, weight: .semibold))
                        ScrollView(.horizontal, showsIndicators: false) {
                            LazyHStack(alignment: .top, spacing: 20) {
                                ForEach(albums) { album in
                                    MacAlbumCard(album: album, store: store, size: 154) {
                                        onNavigate(.album(id: album.id))
                                    }
                                }
                            }
                            .padding(.bottom, 6)
                        }
                    }
                }

                if !songs.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("歌曲")
                            .font(.system(size: 18, weight: .semibold))
                        MacSongRows(songs: songs, store: store, playSource: "artist", onNavigate: onNavigate, showsAlbumColumn: true)
                    }
                }

                // 在线热门：排除已在本地曲库出现的同名同艺人曲目，源徽标区分。
                let localKeys = Set(allSongs.map { "\($0.title.lowercased())|\($0.artist.lowercased())" })
                let extraSongs = onlineSongs.filter {
                    $0.isOnline && !localKeys.contains("\($0.title.lowercased())|\($0.artist.lowercased())")
                }
                if !extraSongs.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("在线热门")
                            .font(.system(size: 18, weight: .semibold))
                        MacSongRows(songs: Array(extraSongs.prefix(20)), store: store, playSource: "artist_online", onNavigate: onNavigate, showsSourceBadge: true, showsAlbumColumn: true)
                    }
                }

                let extraAlbums = onlineAlbums.filter { !$0.inLibrary }
                if !extraAlbums.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("在线专辑")
                            .font(.system(size: 18, weight: .semibold))
                        ScrollView(.horizontal, showsIndicators: false) {
                            LazyHStack(alignment: .top, spacing: 20) {
                                ForEach(extraAlbums) { album in
                                    MacOnlineAlbumCard(album: album, store: store) {
                                        let kind = album.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                                        onNavigate(.onlineCollection(kind: kind, id: album.id, title: album.name, provider: album.provider))
                                    }
                                }
                            }
                            .padding(.bottom, 6)
                        }
                    }
                }

                if !bioText.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("简介")
                            .font(.system(size: 18, weight: .semibold))
                        Text(bioText)
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                            .lineSpacing(5)
                    }
                } else if onlineFailed {
                    HStack(spacing: 8) {
                        Text("在线作品暂时不可用")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Button("重试") { Task { await loadOnline() } }
                            .font(.caption.weight(.semibold))
                            .buttonStyle(.plain)
                            .foregroundStyle(YinqiTheme.primary)
                        if isLoadingOnline { ProgressView().controlSize(.mini) }
                    }
                } else if isLoadingOnline {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.mini)
                        Text("正在合并在线作品…")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 56)
            .padding(.bottom, 104)
        }
        .scrollIndicators(.hidden)
        }
        .background(YinqiTheme.canvas)
        .task(id: artistID) { await loadOnline() }
    }

    /// 先本地后在线：artistPage 给快速合并结果，artistOnline 浅深两批补齐。
    /// 切艺人后旧任务被取消，过期响应不会覆盖新页面。
    private func loadOnline() async {
        guard store.library.signedIn, store.player.network.isOnline else { return }
        onlineFailed = false
        if let page = try? await store.library.artistPage(artistID) {
            try? Task.checkCancellation()
            applyMerged(page, overwriteEmpty: false)
        }
        isLoadingOnline = true
        defer { isLoadingOnline = false }
        do {
            let name = store.database.artist(id: artistID)?.name
            let first = try await store.library.artistOnline(libraryID: artistID, name: name, deep: false)
            try Task.checkCancellation()
            applyMerged(first, overwriteEmpty: first.available != false)
            if first.hasMore == true {
                let deep = try await store.library.artistOnline(libraryID: artistID, name: name, deep: true)
                try Task.checkCancellation()
                applyMerged(deep, overwriteEmpty: false)
            }
        } catch {
            if !Task.isCancelled, onlineSongs.isEmpty, onlineAlbums.isEmpty {
                onlineFailed = true
            }
        }
    }

    private func applyMerged(_ res: MergedArtistResponse, overwriteEmpty: Bool) {
        if !res.songs.isEmpty || overwriteEmpty { onlineSongs = res.songs }
        if !res.albums.isEmpty || overwriteEmpty { onlineAlbums = res.albums }
        if let photo = res.photo, !photo.isEmpty { photoRef = photo }
        if let bio = res.bio, !bio.isEmpty { bioText = bio }
    }
}

/// 在线专辑卡片：带来源角标，点进在线集合页。
struct MacOnlineAlbumCard: View {
    let album: MergedArtistAlbum
    @Bindable var store: YinqiStore
    let onOpen: () -> Void

    var body: some View {
        Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 7) {
                ZStack(alignment: .topTrailing) {
                    FlexibleCoverView(
                        coverID: album.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        cornerRadius: 10,
                        requestPixelSize: 380
                    )
                    .frame(width: 154, height: 154)
                    .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)
                    if let provider = album.provider, !provider.isEmpty {
                        Text(OnlinePlatformSource(rawValue: provider.lowercased())?.label ?? provider)
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3)
                            .background(.black.opacity(0.62), in: .capsule)
                            .padding(7)
                    }
                }
                Text(album.name)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                    .frame(width: 154, alignment: .leading)
                Text(album.releaseDate ?? (album.year.map(String.init) ?? ""))
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
        }
        .buttonStyle(.plain)
    }
}

struct MacOnlineCollectionView: View {
    let kind: String
    let collectionID: String
    let title: String
    let provider: String?
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var tracks: [Song] = []
    @State private var subtitle: String = ""
    @State private var isLoading = true
    @State private var errorMessage: String?
    @State private var showIngestConfirmation = false
    @State private var isSubmittingIngest = false

    private var isAlbumKind: Bool { kind == "album" || kind == "ytm-album" }

    /// 整专辑入库前的真实范围核对：已有项按曲目自带的服务端标记与已提交标记算，不猜。
    private var ingestScopeSummary: String {
        let inLibraryCount = tracks.filter { $0.inLibrary == true }.count
        let submittedCount = tracks.filter { store.ingestedSongIDs.contains($0.id) }.count
        var parts = ["共 \(tracks.count) 首曲目"]
        if inLibraryCount > 0 { parts.append("\(inLibraryCount) 首已在曲库") }
        if submittedCount > 0 { parts.append("\(submittedCount) 首已提交过") }
        return parts.joined(separator: "，")
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(title)
                            .font(.system(size: 30, weight: .bold))
                            .tracking(-0.6)
                        Text(subtitle.isEmpty ? "\(tracks.count) 首" : subtitle)
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    Spacer()
                    if !tracks.isEmpty {
                        if isAlbumKind {
                            Button {
                                showIngestConfirmation = true
                            } label: {
                                Group {
                                    if isSubmittingIngest {
                                        ProgressView().controlSize(.mini)
                                    } else {
                                        Image(systemName: "square.and.arrow.down")
                                            .font(.system(size: 13, weight: .semibold))
                                    }
                                }
                                .frame(width: 34, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle())
                            .disabled(isSubmittingIngest)
                            .help("整张专辑入库")
                        }
                        Button {
                            store.player.replaceQueue(tracks, at: 0, playSource: "online_collection")
                        } label: {
                            Label("全部播放", systemImage: "play.fill")
                                .font(.system(size: 13, weight: .semibold))
                                .padding(.horizontal, 16)
                                .frame(height: 34)
                        }
                        .buttonStyle(MacAlbumActionStyle(prominent: true))
                    }
                }

                if isLoading {
                    ProgressView("正在加载在线曲目…")
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else if let errorMessage {
                    ContentUnavailableView("加载失败", systemImage: "exclamationmark.triangle", description: Text(errorMessage))
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else {
                    MacSongRows(songs: tracks, store: store, playSource: "online_collection", onNavigate: onNavigate, showsAlbumColumn: true)
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 56)
            .padding(.bottom, 104)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .alert("整张专辑入库", isPresented: $showIngestConfirmation) {
            Button("取消", role: .cancel) {}
            Button("提交入库") { submitAlbumIngest() }
        } message: {
            Text("将把「\(title)」送到服务端曲库（\(ingestScopeSummary)）。入库在服务端进行，进度可在侧栏「入库任务」查看。")
        }
        .task(id: "\(kind):\(collectionID)") {
            isLoading = true
            errorMessage = nil
            do {
                let bucket = try await store.library.onlineBrowse(kind: kind, id: collectionID, provider: provider)
                tracks = bucket.tracks
                subtitle = bucket.description ?? "\(bucket.tracks.count) 首"
            } catch {
                errorMessage = "暂时无法拉取在线内容"
            }
            isLoading = false
        }
    }

    private func submitAlbumIngest() {
        guard !isSubmittingIngest, !tracks.isEmpty else { return }
        isSubmittingIngest = true
        let artist = tracks.first?.artist ?? ""
        Task {
            defer { isSubmittingIngest = false }
            do {
                let res = try await store.library.ingestAlbum(albumID: collectionID, provider: provider ?? "netease", title: title, artist: artist)
                if res.ok != false {
                    store.showToast("已提交整张专辑入库，进度在「入库任务」查看")
                    await store.refreshIngestJobs()
                } else {
                    store.showToast(res.detail ?? "整张专辑入库提交失败")
                }
            } catch {
                store.showToast("整张专辑入库提交失败，请稍后重试")
            }
        }
    }
}

struct MacDownloadsView: View {
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    var body: some View {
        let allDownloaded = store.database.downloadedSongs()
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        let downloaded = q.isEmpty ? allDownloaded : allDownloaded.filter {
            $0.title.localizedCaseInsensitiveContains(q)
                || $0.artist.localizedCaseInsensitiveContains(q)
                || $0.album.localizedCaseInsensitiveContains(q)
        }
        let summary = store.cache.summary

        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("已下载")
                            .font(.system(size: 32, weight: .bold))
                            .tracking(-0.7)
                        Text("永久保存 \(summary.pinnedCount) 首（\(formatBytes(summary.pinnedBytes))） · 自动缓存 \(summary.autoCount) 首（\(formatBytes(summary.autoBytes))）")
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()

                    if summary.autoCount > 0 {
                        Button("清理自动缓存") {
                            store.cache.clearAutoCache()
                            store.showToast("已清理自动缓存")
                        }
                        .font(.system(size: 12.5, weight: .medium))
                        .padding(.horizontal, 14)
                        .frame(height: 30)
                        .background(Color.primary.opacity(0.055), in: .capsule)
                        .buttonStyle(.plain)
                    }
                }

                if !store.cache.activeDownloads.isEmpty || !store.cache.pendingQueue.isEmpty {
                    VStack(spacing: 0) {
                        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                        HStack(spacing: 12) {
                            ProgressView().controlSize(.small)
                            Text("正在下载 \(store.cache.activeDownloads.count) 首，排队 \(store.cache.pendingQueue.count) 首")
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button(store.cache.isPaused ? "继续下载" : "暂停下载") {
                                if store.cache.isPaused {
                                    store.cache.resumeAll()
                                } else {
                                    store.cache.pauseAll()
                                }
                            }
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(YinqiTheme.primary)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 5)
                            .background(YinqiTheme.buttonSoft, in: Capsule())
                            .buttonStyle(.plain)
                        }
                        .padding(.vertical, 12)
                        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                    }
                }

                if !store.cache.failedDownloads.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("下载失败")
                                .font(.system(size: 17, weight: .semibold))
                            Text("\(store.cache.failedDownloads.count) 首")
                                .font(.system(size: 12).monospacedDigit())
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button("全部重试") {
                                store.cache.retryFailedDownloads()
                            }
                            .font(.system(size: 12.5, weight: .medium))
                            .padding(.horizontal, 14)
                            .frame(height: 30)
                            .background(Color.primary.opacity(0.055), in: .capsule)
                            .buttonStyle(.plain)
                            Button("清除记录") {
                                store.cache.clearFailedDownloads()
                            }
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 14)
                            .frame(height: 30)
                            .background(Color.primary.opacity(0.035), in: .capsule)
                            .buttonStyle(.plain)
                        }
                        VStack(spacing: 0) {
                            ForEach(store.cache.failedDownloads) { item in
                                HStack(spacing: 12) {
                                    CoverView(
                                        coverID: item.song.coverArt,
                                        pipeline: store.library.imagePipeline,
                                        http: store.library.http,
                                        size: 36,
                                        cornerRadius: 6,
                                        requestPixelSize: 108
                                    )
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(item.song.title)
                                            .font(.system(size: 13, weight: .medium))
                                            .foregroundStyle(YinqiTheme.primary)
                                            .lineLimit(1)
                                        let reasonText: String = {
                                            if !store.player.network.isOnline {
                                                return "当前离线，恢复网络后可重试"
                                            }
                                            if let msg = item.errorMessage?.trimmingCharacters(in: .whitespacesAndNewlines), !msg.isEmpty {
                                                return msg
                                            }
                                            return "上次下载没有完成，重试不重复占用空间"
                                        }()
                                        Text(reasonText)
                                            .font(.system(size: 11))
                                            .foregroundStyle(.secondary)
                                            .lineLimit(2)
                                    }
                                    Spacer()
                                    Button {
                                        store.cache.retryDownload(item.song)
                                    } label: {
                                        Text("重试")
                                            .font(.system(size: 12, weight: .semibold))
                                            .padding(.horizontal, 12)
                                            .padding(.vertical, 5)
                                    }
                                    .buttonStyle(MacAlbumActionStyle())
                                    .disabled(!store.player.network.isOnline)
                                }
                                .padding(.vertical, 6)
                                if item.id != store.cache.failedDownloads.last?.id {
                                    Divider().opacity(0.45).padding(.leading, 48)
                                }
                            }
                        }
                        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                    }
                }

                if downloaded.isEmpty {
                    ContentUnavailableView(
                        "尚未离线保存歌曲",
                        systemImage: "arrow.down.circle",
                        description: Text("在任意歌曲或专辑上右键选择「下载到本机」，或开启喜欢的歌自动保存")
                    )
                    .frame(maxWidth: .infinity, minHeight: 240)
                } else {
                    MacSongRows(songs: downloaded, store: store, playSource: "downloads", onNavigate: onNavigate, showsAlbumColumn: true)
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
    }
}

enum MacSettingsTab: String, CaseIterable, Identifiable {
    case general = "常规"
    case shortcuts = "快捷键"

    var id: String { rawValue }
}

struct MacSettingsView: View {
    @Bindable var store: YinqiStore
    var desktop: MacDesktopController? = nil
    @State private var confirmsSignOut = false
    @State private var fallbackTab: MacSettingsTab = .general

    private var activeTabBinding: Binding<MacSettingsTab> {
        if let desktop {
            return Binding(
                get: { desktop.settingsTab },
                set: { desktop.settingsTab = $0 }
            )
        }
        return $fallbackTab
    }

    var body: some View {
        VStack(spacing: 0) {
            if desktop != nil {
                Picker("", selection: activeTabBinding) {
                    ForEach(MacSettingsTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 196)
                .padding(.top, 14)
                .padding(.bottom, 8)
            }

            if let desktop, desktop.settingsTab == .shortcuts {
                MacShortcutsSettingsView(shortcuts: desktop.shortcuts)
            } else {
                generalSettingsForm
            }
        }
    }

    private var generalSettingsForm: some View {
        Form {
            Section("外观") {
                Picker("主题模式", selection: $store.appearance) {
                    ForEach(YinqiAppearance.allCases) { item in
                        Text(item.label).tag(item)
                    }
                }
                .pickerStyle(.segmented)
            }

            Section("播放与听感") {
                Toggle("音量均衡", isOn: Binding(
                    get: { store.player.replayGainEnabled },
                    set: { enabled in
                        if enabled != store.player.replayGainEnabled {
                            store.toggleReplayGain()
                        }
                    }
                ))
                Toggle("曲间衔接", isOn: $store.autoMixEnabled)
                Toggle("显示歌词译文", isOn: $store.showLyricTranslation)
                Toggle("播完后自动续播电台", isOn: Binding(
                    get: { store.autoContinueEnabled },
                    set: { _ in store.toggleAutoContinue() }
                ))
            }

            if let desktop {
                Section("桌面悬浮歌词") {
                    Toggle("显示桌面悬浮歌词 (⌥⌘L)", isOn: Binding(
                        get: { desktop.showsDesktopLyrics },
                        set: { desktop.setDesktopLyrics($0, store: store) }
                    ))
                    Toggle("锁定点击穿透 (⌥⇧⌘L)", isOn: Binding(
                        get: { desktop.desktopLyrics.isClickThroughLocked },
                        set: { desktop.desktopLyrics.isClickThroughLocked = $0 }
                    ))
                    LabeledContent("歌词字号") {
                        HStack(spacing: 8) {
                            Slider(
                                value: Binding(
                                    get: { desktop.desktopLyrics.fontSize },
                                    set: { desktop.desktopLyrics.fontSize = $0 }
                                ),
                                in: MacDesktopLyricsController.minFontSize...MacDesktopLyricsController.maxFontSize,
                                step: 1
                            )
                            .frame(width: 150)
                            Text("\(Int(desktop.desktopLyrics.fontSize.rounded())) pt")
                                .monospacedDigit()
                                .foregroundStyle(YinqiTheme.secondary)
                                .frame(width: 40, alignment: .trailing)
                        }
                    }
                    LabeledContent("透明度") {
                        HStack(spacing: 8) {
                            Slider(
                                value: Binding(
                                    get: { desktop.desktopLyrics.opacity },
                                    set: { desktop.desktopLyrics.opacity = $0 }
                                ),
                                in: MacDesktopLyricsController.minOpacity...MacDesktopLyricsController.maxOpacity
                            )
                            .frame(width: 150)
                            Text("\(Int((desktop.desktopLyrics.opacity * 100).rounded()))%")
                                .monospacedDigit()
                                .foregroundStyle(YinqiTheme.secondary)
                                .frame(width: 40, alignment: .trailing)
                        }
                    }
                }
            }

            Section("离线与缓存") {
                Toggle("自动下载喜欢的歌", isOn: Binding(
                    get: { store.cache.autoPinFavorites },
                    set: { store.cache.autoPinFavorites = $0 }
                ))
                Toggle("仅在 Wi-Fi / 有线网络下载", isOn: Binding(
                    get: { store.cache.wifiOnlyDownloads },
                    set: { store.cache.wifiOnlyDownloads = $0 }
                ))
                Picker("离线缓存上限", selection: Binding(
                    get: { store.cache.maxBudgetGB },
                    set: { store.cache.maxBudgetGB = $0 }
                )) {
                    ForEach(AudioCacheManager.budgetOptionsGB, id: \.self) { gb in
                        Text("\(gb) GB").tag(gb)
                    }
                }
                LabeledContent("已占用空间") {
                    Text("\(formatBytes(store.cache.summary.pinnedBytes + store.cache.summary.autoBytes))（上限 \(store.cache.maxBudgetGB) GB）")
                        .monospacedDigit()
                        .foregroundStyle(YinqiTheme.secondary)
                }
                HStack {
                    Text("自动缓存 \(store.cache.summary.autoCount) 首（\(formatBytes(store.cache.summary.autoBytes))）")
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Button("清理自动缓存") {
                        store.cache.clearAutoCache()
                        store.showToast("已清理自动缓存")
                    }
                    .disabled(store.cache.summary.autoCount == 0)
                }
            }

            Section("推荐与忽略列表") {
                if store.isLoadingAvoidSongs && store.avoidSongs.isEmpty {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("正在加载少放列表…")
                            .font(.caption)
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                } else if store.avoidSongs.isEmpty {
                    Text("当前没有被忽略（少放）的曲目")
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                } else {
                    ForEach(store.avoidSongs) { item in
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.title)
                                    .font(.subheadline.weight(.medium))
                                    .lineLimit(1)
                                if !item.artist.isEmpty {
                                    Text(item.artist)
                                        .font(.caption)
                                        .foregroundStyle(YinqiTheme.secondary)
                                        .lineLimit(1)
                                }
                            }
                            Spacer()
                            Button("恢复推荐") {
                                store.restoreAvoidedSong(item)
                            }
                            .buttonStyle(.borderless)
                            .foregroundStyle(YinqiTheme.primary)
                        }
                    }
                }
            }

            Section("账号与同步") {
                LabeledContent("当前设备") {
                    Text(store.localHandoffDeviceID)
                        .foregroundStyle(YinqiTheme.secondary)
                }
                HStack {
                    Button("同步曲库") {
                        Task { _ = await store.syncCatalog() }
                    }
                    Spacer()
                    Button("退出登录", role: .destructive) {
                        confirmsSignOut = true
                    }
                }
            }
        }
        .formStyle(.grouped)
        .confirmationDialog(
            "确定退出登录吗？",
            isPresented: $confirmsSignOut,
            titleVisibility: .visible
        ) {
            Button("退出并清除本地曲库", role: .destructive) {
                store.library.signOut()
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("退出后会停止播放并清除本机缓存的曲库、离线音频与播放队列。")
        }
        .task {
            await store.loadAvoidSongs()
        }
    }
}

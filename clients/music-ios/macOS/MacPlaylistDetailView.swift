import SwiftUI

/// macOS 歌单详情：专辑式大封面头图、原生菜单写入、等入库状态区。
/// 布局继承现有 Mac 专辑页比例，不把移动端 sheet 交互照搬过来。
struct MacPlaylistDetailView: View {
    let playlistID: String
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void
    let onDeleted: () -> Void

    @State private var serverPlaylist: Playlist?
    @State private var cachedEntries: [LibraryDatabase.PlaylistTrackEntry] = []
    @State private var waitingItems: [PlaylistWaitingItem] = []
    @State private var waitingLoadFailed = false
    @State private var cancelingWaitIDs: Set<Int> = []
    @State private var reorderInFlight = false

    private var playlist: Playlist? {
        store.allPlaylists.first { $0.id == playlistID } ?? serverPlaylist
    }

    private var entries: [LibraryDatabase.PlaylistTrackEntry] {
        cachedEntries
    }

    private var filteredEntries: [LibraryDatabase.PlaylistTrackEntry] {
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return entries }
        return entries.filter {
            $0.song.title.localizedCaseInsensitiveContains(q)
                || $0.song.artist.localizedCaseInsensitiveContains(q)
                || $0.song.album.localizedCaseInsensitiveContains(q)
        }
    }

    private var songs: [Song] { filteredEntries.map(\.song) }
    private var allSongs: [Song] { entries.map(\.song) }

    var body: some View {
        let pl = playlist
        let policy = pl.map { PlaylistWritePolicy.resolve($0) } ?? .editable
        let totalMinutes = allSongs.isEmpty ? 0 : max(1, Int(allSongs.reduce(0.0) { $0 + $1.knownDuration } / 60))
        let reorderEnabled = policy.canRemoveSongs && filter.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let heroCoverID = pl.flatMap { store.playlistCovers[$0.id] ?? $0.coverArt } ?? allSongs.first?.resolvedCoverID

        ZStack(alignment: .top) {
            MacAmbientHeaderWash(
                coverID: heroCoverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                height: 340
            )

            ScrollView {
                VStack(alignment: .leading, spacing: 26) {
                    HStack(alignment: .bottom, spacing: 30) {
                        CoverView(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 224,
                            cornerRadius: 14,
                            requestPixelSize: 560
                        )
                        .macColoredCoverGlow(
                            coverID: heroCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            cornerRadius: 14,
                            hovered: false,
                            prominent: true
                        )

                    VStack(alignment: .leading, spacing: 7) {
                        Spacer(minLength: 0)

                        Text(pl?.name ?? "歌单")
                            .font(.system(size: 30, weight: .bold))
                            .tracking(-0.6)
                            .lineLimit(3)

                        if let comment = pl?.comment?.trimmingCharacters(in: .whitespacesAndNewlines), !comment.isEmpty {
                            Text(comment)
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }

                        HStack(spacing: 6) {
                            Text("\(allSongs.count) 首歌曲")
                            if totalMinutes > 0 {
                                Text("· \(totalMinutes) 分钟")
                            }
                            if !waitingItems.isEmpty {
                                Text("· \(waitingItems.count) 首等入库")
                            }
                            if reorderInFlight {
                                Text("· 正在保存顺序…")
                            }
                        }
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)

                        if let note = policy.systemNote {
                            Text(note)
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                        }

                        HStack(spacing: 12) {
                            Button {
                                guard !allSongs.isEmpty else { return }
                                store.player.replaceQueue(allSongs, at: 0, playSource: "playlist")
                            } label: {
                                Label("播放", systemImage: "play.fill")
                                    .font(.system(size: 14, weight: .semibold))
                                    .frame(width: 112, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle(prominent: true))
                            .disabled(allSongs.isEmpty)

                            Button {
                                guard !allSongs.isEmpty else { return }
                                store.player.replaceQueue(allSongs, at: 0, shuffled: true, playSource: "playlist")
                            } label: {
                                Image(systemName: "shuffle")
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .frame(width: 34, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle())
                            .disabled(allSongs.isEmpty)

                            if let pl, policy.canRenameOrDelete {
                                Menu {
                                    Button("重命名歌单…") {
                                        MacPlaylistDialogs.renamePlaylist(pl, store: store)
                                    }
                                    Divider()
                                    Button("删除歌单…", role: .destructive) {
                                        deletePlaylist(pl)
                                    }
                                } label: {
                                    Image(systemName: "ellipsis")
                                        .font(.system(size: 13, weight: .semibold))
                                        .frame(width: 34, height: 34)
                                }
                                .menuStyle(.borderlessButton)
                                .menuIndicator(.hidden)
                                .background(Color.primary.opacity(0.055), in: .circle)
                                .help("歌单选项")
                            }
                        }
                        .padding(.top, 6)
                    }

                    Spacer(minLength: 0)
                }
                .padding(.top, 8)

                if entries.isEmpty {
                    emptyState(policy: policy)
                } else if filteredEntries.isEmpty {
                    ContentUnavailableView("没有匹配的歌曲", systemImage: "line.3.horizontal.decrease.circle")
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else {
                    MacSongRows(
                        songs: songs,
                        store: store,
                        playSource: "playlist",
                        onNavigate: onNavigate,
                        showsAlbumColumn: true,
                        playlistID: playlistID,
                        playlistPositions: filteredEntries.map(\.position),
                        allowsPlaylistReorder: reorderEnabled,
                        onPlaylistReorder: moveSong
                    )
                }

                if !waitingItems.isEmpty {
                    waitingSection
                } else if waitingLoadFailed {
                    HStack(spacing: 8) {
                        Image(systemName: "exclamationmark.circle")
                            .foregroundStyle(.secondary)
                        Text("暂时读不到等入库状态，歌曲列表不受影响")
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                        Button("重试") {
                            Task { await refreshServerDetail() }
                        }
                        .font(.system(size: 12, weight: .semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(YinqiTheme.primary)
                    }
                    .padding(.top, 4)
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 56)
            .padding(.bottom, 104)
        }
        .scrollIndicators(.hidden)
        }
        .background(YinqiTheme.canvas)
        .task(id: "\(playlistID)|\(store.catalogRevision)") {
            cachedEntries = await store.database.playlistEntriesAsync(playlistID)
        }
        .task(id: playlistID) {
            await refreshServerDetail()
            while !Task.isCancelled {
                let delay: UInt64 = waitingItems.isEmpty ? 12_000_000_000 : 4_000_000_000
                try? await Task.sleep(nanoseconds: delay)
                guard !Task.isCancelled else { break }
                await refreshServerDetail()
            }
        }
    }

    private func emptyState(policy: PlaylistWritePolicy) -> some View {
        VStack(spacing: 10) {
            Image(systemName: "music.note.list")
                .font(.system(size: 30, weight: .light))
                .foregroundStyle(.tertiary)
            Text(entries.isEmpty && !filter.isEmpty ? "没有匹配的歌曲" : "这张歌单还是空的")
                .font(.system(size: 15, weight: .medium))
            Text(policy.canReceiveSongs
                 ? "在任何一首歌的「⋯」菜单里选「加入歌单」，网上搜到的歌也可以入库后加入。"
                 : (policy.systemNote ?? "这张歌单由系统维护。"))
                .font(.system(size: 12.5))
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, minHeight: 210)
    }

    private var waitingSection: some View {
        MacPlaylistWaitingSection(
            items: waitingItems,
            cancelingIDs: cancelingWaitIDs,
            onCancel: cancelWaiting
        )
        .padding(.top, 12)
    }

    private func refreshServerDetail() async {
        guard store.library.signedIn else { return }
        do {
            let detail = try await store.library.playlist(playlistID)
            serverPlaylist = detail.playlist
            waitingItems = detail.waiting
            waitingLoadFailed = false
        } catch {
            waitingLoadFailed = waitingItems.isEmpty
        }
    }

    private func moveSong(from: Int, to: Int) {
        reorderInFlight = true
        Task {
            _ = await store.moveSong(atIndex: from, toIndex: to, inPlaylistID: playlistID)
            reorderInFlight = false
        }
    }

    private func cancelWaiting(_ item: PlaylistWaitingItem) {
        cancelingWaitIDs.insert(item.id)
        Task {
            let ok = await store.cancelPlaylistWait(
                playlistID: playlistID,
                waitID: item.id,
                title: item.title,
                wasFailed: item.isFailed
            )
            cancelingWaitIDs.remove(item.id)
            if ok { await refreshServerDetail() }
        }
    }

    private func deletePlaylist(_ playlist: Playlist) {
        guard MacPlaylistDialogs.confirmDeletePlaylist(playlist, songCount: allSongs.count) else { return }
        Task {
            if await store.deletePlaylist(playlist) {
                onDeleted()
            }
        }
    }
}

/// 等入库列表单独成组件：详情页使用真实服务端数据，测试和视觉验收可以直接挂载同一实现。
struct MacPlaylistWaitingSection: View {
    let items: [PlaylistWaitingItem]
    let cancelingIDs: Set<Int>
    let onCancel: (PlaylistWaitingItem) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 7) {
                Text("等入库")
                    .font(.system(size: 17, weight: .semibold))
                Text("\(items.count)")
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.bottom, 8)

            ForEach(items) { item in
                HStack(spacing: 12) {
                    Image(systemName: item.isFailed ? "exclamationmark.circle" : "clock")
                        .font(.system(size: 13))
                        .foregroundStyle(item.isFailed ? Color.red.opacity(0.82) : .secondary)
                        .frame(width: 22)

                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.title)
                            .font(.system(size: 13, weight: .medium))
                            .lineLimit(1)
                        Text(item.artist)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }

                    Spacer(minLength: 12)

                    Text(item.displayMessage)
                        .font(.system(size: 11.5))
                        .foregroundStyle(item.isFailed ? Color.red.opacity(0.82) : .secondary)
                        .lineLimit(1)

                    Button(item.isFailed ? "不再显示" : "不加了") {
                        onCancel(item)
                    }
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .padding(.horizontal, 9)
                    .frame(height: 22)
                    .background(YinqiTheme.buttonSoft, in: .capsule)
                    .buttonStyle(.plain)
                    .disabled(cancelingIDs.contains(item.id))
                    .opacity(cancelingIDs.contains(item.id) ? 0.45 : 1)
                }
                .padding(.vertical, 8)
                .overlay(alignment: .bottom) {
                    Divider().opacity(0.45).padding(.leading, 34)
                }
            }
        }
    }
}

import SwiftUI

private enum QueueTab: String, CaseIterable, Identifiable {
    case playlist = "队列"
    case history = "最近播放"
    var id: String { rawValue }
}

/// True full active playlist & listening history sheet.
/// Always preserves and displays EVERY song in the active playlist (`0..<songs.count`),
/// highlighting the active track in place — jumping ahead NEVER shrinks or hides earlier songs.
struct QueueSheet: View {
    @Bindable var store: YinqiStore
    @Environment(\.dismiss) private var dismiss

    @State private var tab: QueueTab = .playlist
    @State private var editMode: EditMode = .inactive
    @State private var showSavePlaylistAlert = false
    @State private var newPlaylistName = ""
    @State private var scrollToCurrentToken = 0
    @State private var haptic = 0
    @State private var resolvedHistorySongs: [String: Song] = [:]

    private var player: MusicPlayer { store.player }

    var body: some View {
        VStack(spacing: 0) {
            sheetHeaderBar
                .padding(.horizontal, 20)
                .padding(.top, 16)
                .padding(.bottom, 10)

            if !editMode.isEditing {
                tabSwitcherBar
                    .padding(.horizontal, 20)
                    .padding(.bottom, 8)
            }

            if tab == .playlist {
                fullPlaylistView
            } else {
                historyList
            }
        }
        .foregroundStyle(YinqiTheme.primary)
        .tint(YinqiTheme.primary)
        .background(YinqiTheme.canvas.ignoresSafeArea())
        .alert("将当前播放列表存为歌单", isPresented: $showSavePlaylistAlert) {
            TextField("歌单名称", text: $newPlaylistName)
            Button("取消", role: .cancel) {}
            Button("保存") {
                let name = newPlaylistName
                let songs = player.queue.songs
                Task { _ = await store.createPlaylist(name: name, songs: songs) }
            }
            .disabled(newPlaylistName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        } message: {
            Text(PlaylistCreatePlan.make(from: player.queue.songs).savePromptMessage())
        }
        .task {
            if store.historyEntries.isEmpty {
                await store.loadHistoryAndTaste()
            }
        }
        .onChange(of: store.isPlayerPopupOpen) { _, open in
            if !open { dismiss() }
        }
        .presentationDetents([.fraction(0.78), .large])
        .presentationDragIndicator(.visible)
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    private var sheetHeaderBar: some View {
        HStack(spacing: 8) {
            if editMode.isEditing {
                Spacer()
                Button("完成") { withAnimation { editMode = .inactive } }
                    .font(.body.weight(.semibold))
                    .frame(minHeight: 44)
            } else {
                if tab == .playlist {
                    Text("播放列表")
                        .font(.headline)
                        .accessibilityAddTraits(.isHeader)
                    Text("\(player.queue.songs.count) 首")
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    if !player.queue.songs.isEmpty { queueMenu }
                } else {
                    Text("最近播放")
                        .font(.headline)
                        .accessibilityAddTraits(.isHeader)
                    if !store.historyEntries.isEmpty {
                        Text("\(min(60, store.historyEntries.count)) 首")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                    Spacer()
                }

                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                        .frame(width: 34, height: 34)
                        .background(YinqiTheme.buttonSoft, in: .circle)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭")
            }
        }
    }

    private var queueMenu: some View {
        Menu {
            if player.preservedQueueSnapshot != nil {
                Button("恢复电台前队列", systemImage: "arrow.uturn.backward.circle") {
                    haptic += 1
                    player.restorePreservedQueue()
                    store.showToast("已恢复之前的播放队列")
                }
            }
            Button("定位当前曲目", systemImage: "scope") {
                haptic += 1
                scrollToCurrentToken += 1
            }
            if player.queue.songs.count > 1 {
                Button("编辑顺序", systemImage: "list.bullet") {
                    withAnimation { editMode = .active }
                }
            }
            Toggle("自动续播", isOn: Binding(
                get: { store.autoContinueEnabled },
                set: { _ in store.toggleAutoContinue() }
            ))
            Button("存为歌单", systemImage: "text.badge.plus") {
                newPlaylistName = ""
                showSavePlaylistAlert = true
            }
            if let current = player.current {
                Button("听相似歌曲", systemImage: "sparkles") {
                    store.playSimilar(to: current)
                    dismiss()
                }
            }
            if player.queue.songs.count > 1 {
                Divider()
                if player.queue.index + 1 < player.queue.songs.count {
                    Button("清空待播（保留已播）", systemImage: "text.badge.minus", role: .destructive) {
                        haptic += 1
                        player.clearUpcomingQueue()
                        store.showToast("已清空后续待播")
                    }
                }
                Button("清空其他歌曲", systemImage: "trash", role: .destructive) {
                    haptic += 1
                    player.keepOnlyCurrentSong()
                    store.showToast("已清空其他歌曲")
                }
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.body.weight(.semibold))
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel("播放列表操作")
    }

    private var tabSwitcherBar: some View {
        HStack(spacing: 4) {
            Picker("播放列表范围", selection: $tab) {
                ForEach(QueueTab.allCases) { item in
                    Text(item.rawValue).tag(item)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(maxWidth: 200)

            Spacer(minLength: 4)

            if tab == .playlist {
                modeButton(
                    icon: "shuffle",
                    label: "随机播放",
                    value: player.shuffleEnabled ? "开启" : "关闭",
                    active: player.shuffleEnabled
                ) {
                    haptic += 1
                    player.toggleShuffle()
                }
                let repeatValue = switch player.repeatMode {
                case .off: "关闭"
                case .all: "整列循环"
                case .one: "单曲循环"
                }
                modeButton(
                    icon: player.repeatMode.icon,
                    label: "循环播放",
                    value: repeatValue,
                    active: player.repeatMode != .off
                ) {
                    haptic += 1
                    player.cycleRepeatMode()
                }
            }
        }
        .frame(minHeight: 44)
    }

    private func modeButton(icon: String, label: String, value: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.body.weight(.semibold))
                .foregroundStyle(active ? YinqiTheme.primary : YinqiTheme.secondary)
                .frame(width: 34, height: 34)
                .background(active ? YinqiTheme.buttonSoft : .clear, in: .circle)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityValue(value)
        .accessibilityAddTraits(active ? .isSelected : [])
    }

    private struct IndexedQueueRow: Identifiable {
        let index: Int
        let song: Song
        let id: String
    }

    private var indexedRows: [IndexedQueueRow] {
        var counts: [String: Int] = [:]
        return player.queue.songs.enumerated().map { idx, song in
            let n = counts[song.id, default: 0]
            counts[song.id] = n + 1
            return IndexedQueueRow(index: idx, song: song, id: "\(song.id)#\(n)")
        }
    }

    private var fullPlaylistView: some View {
        let rows = indexedRows
        let activeIdx = player.queue.index
        let activeRowID = rows.indices.contains(activeIdx) ? rows[activeIdx].id : nil
        return ScrollViewReader { proxy in
            List {
                if rows.isEmpty {
                    VStack(spacing: 8) {
                        Text("播放列表为空")
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 48)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                } else {
                    ForEach(rows) { row in
                        queueRow(song: row.song, index: row.index, isCurrent: row.index == activeIdx, isPast: row.index < activeIdx)
                            .id(row.id)
                    }
                    .onMove { source, destination in
                        player.moveQueueItem(from: source, to: destination)
                    }
                    .onDelete { offsets in
                        for idx in offsets.sorted(by: >) {
                            player.removeQueueItem(at: idx)
                        }
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .environment(\.editMode, $editMode)
            .onAppear {
                if let activeRowID {
                    proxy.scrollTo(activeRowID, anchor: .center)
                }
            }
            .onChange(of: scrollToCurrentToken) {
                let currentRows = indexedRows
                if currentRows.indices.contains(player.queue.index) {
                    withAnimation(.snappy(duration: 0.25)) {
                        proxy.scrollTo(currentRows[player.queue.index].id, anchor: .center)
                    }
                }
            }
        }
    }

    private var historyList: some View {
        let entries = Array(store.historyEntries.prefix(60))
        let entryIDs = entries.map(\.songID)
        return List {
            if entries.isEmpty {
                Text("暂无最近播放记录")
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 40)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            } else {
                ForEach(entries) { entry in
                    let targetSong: Song = resolvedHistorySongs[entry.songID] ?? Song(
                        id: entry.songID, title: entry.title, artist: entry.artist, album: entry.album,
                        duration: entry.duration, suffix: nil, bitRate: nil, coverArt: entry.resolvedCoverID,
                        artistId: nil, albumId: entry.albumId, track: nil, year: nil, starred: false, size: nil, playCount: nil
                    )
                    Button {
                        haptic += 1
                        if let existingIdx = player.queue.songs.firstIndex(where: { $0.id == entry.songID }) {
                            player.jumpToQueueIndex(existingIdx)
                            return
                        }
                        if player.queue.songs.isEmpty {
                            player.replaceQueue([targetSong], at: 0, playSource: "library")
                        } else {
                            // Insert right after current and jump to it without wiping the active playlist
                            player.playNext(targetSong, playSource: "library")
                            player.jumpToQueueIndex(min(player.queue.index + 1, player.queue.songs.count - 1))
                        }
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(
                                coverID: entry.resolvedCoverID,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                size: 42,
                                cornerRadius: 7,
                                requestPixelSize: 160
                            )
                            VStack(alignment: .leading, spacing: 2) {
                                Text(entry.title)
                                    .font(.subheadline.weight(.medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(1)
                                Text(entry.artist)
                                    .font(.caption)
                                    .foregroundStyle(YinqiTheme.secondary)
                                    .lineLimit(1)
                            }
                            Spacer()
                            if let rel = ReplayView.relativeTimeLabel(entry.at) {
                                Text(rel)
                                    .font(.caption2.monospacedDigit())
                                    .foregroundStyle(YinqiTheme.tertiary)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .contextMenu {
                        SongMenuItems(
                            song: targetSong,
                            store: store,
                            context: SongMenuContext(
                                isCurrentPlaying: player.current?.id == targetSong.id,
                                isPinnedOffline: store.cache.isPinned(targetSong.id),
                                isAlreadyIngested: store.ingestedSongIDs.contains(targetSong.id)
                            ),
                            fromPlayer: true
                        )
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .task(id: "\(entryIDs.joined(separator: ","))|\(store.catalogRevision)") {
            guard !entryIDs.isEmpty else {
                resolvedHistorySongs = [:]
                return
            }
            resolvedHistorySongs = await store.database.songsAsync(ids: entryIDs)
        }
    }

    private func queueRow(song: Song, index: Int, isCurrent: Bool, isPast: Bool) -> some View {
        Button {
            haptic += 1
            if isCurrent {
                player.toggle()
            } else {
                player.jumpToQueueIndex(index)
            }
        } label: {
            HStack(spacing: 11) {
                Group {
                    if isCurrent {
                        Image(systemName: player.wantsPlayback ? "waveform" : "play.fill")
                            .font(.system(size: 12.5, weight: .bold))
                            .foregroundStyle(YinqiTheme.primary)
                    } else {
                        Text("\(index + 1)")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                }
                .frame(width: 22, alignment: .center)

                CoverView(
                    coverID: song.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 40,
                    cornerRadius: 7,
                    requestPixelSize: 140
                )

                VStack(alignment: .leading, spacing: 2) {
                    Text(song.title)
                        .font(.subheadline.weight(isCurrent ? .semibold : .medium))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    Text(song.artist)
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }

                Spacer()
            }
            .opacity(isPast ? 0.52 : 1.0)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(isCurrent && player.wantsPlayback ? "暂停" : "播放")：\(song.title)")
        .accessibilityAddTraits(isCurrent ? .isSelected : [])
        .onAppear {
            if song.recBatch != nil {
                store.reportRecPresented([song])
            }
        }
        .contextMenu {
            SongMenuItems(
                song: song,
                store: store,
                context: SongMenuContext(
                    isCurrentPlaying: isCurrent,
                    isPinnedOffline: store.cache.isPinned(song.id),
                    showAvoid: true
                ),
                fromPlayer: true
            )
        }
        .listRowBackground(isCurrent ? YinqiTheme.surfaceSubtle : Color.clear)
        .listRowSeparatorTint(YinqiTheme.hairline)
    }
}

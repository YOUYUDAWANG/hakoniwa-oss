import SwiftUI

/// Single unified song row used everywhere in Yinqi:
/// - Marks the current track with weight and playback state.
/// - Single trailing ellipsis menu driven by `SongMenuSpec` (5 fixed groups).
/// - Dims unavailable tracks when offline.
struct SongRow: View {
    let song: Song
    let store: YinqiStore
    var trackNumber: Int? = nil
    var showCover: Bool = true
    var menuContext: SongMenuContext = SongMenuContext()
    var onRemoveFromPlaylist: (() -> Void)? = nil
    var minimumHeight: CGFloat = 48
    var recommendation: BroughtSong? = nil
    var showsRecommendationReason = false
    var playSource: String? = nil
    let onTap: () -> Void

    private var attributedSong: Song {
        playSource != nil ? song.withPlaySource(playSource) : song
    }

    private var isPlayingCurrent: Bool { store.player.current?.id == song.id }
    private var isCached: Bool { store.cache.isCached(song.id) }
    private var isPinned: Bool { store.cache.isPinned(song.id) }
    private var isUnavailableOffline: Bool { !store.player.network.isOnline && !isCached }

    private var effectiveContext: SongMenuContext {
        var ctx = menuContext
        ctx.isCurrentPlaying = isPlayingCurrent
        ctx.isPinnedOffline = isPinned
        ctx.isAlreadyIngested = store.ingestedSongIDs.contains(song.id)
        return ctx
    }

    var body: some View {
        HStack(spacing: 12) {
            Button {
                if isPlayingCurrent {
                    if !store.player.wantsPlayback {
                        store.player.play()
                    }
                    store.isPlayerPopupOpen = true
                } else {
                    onTap()
                }
            } label: {
                HStack(spacing: 12) {
                    if showCover {
                        CoverView(
                            coverID: song.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 46,
                            cornerRadius: 7,
                            requestPixelSize: 180
                        )
                        .shadow(color: YinqiTheme.coverShadow, radius: 3, y: 1)
                    } else if let num = trackNumber {
                        Text("\(num)")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(YinqiTheme.secondary)
                            .frame(width: 24, alignment: .trailing)
                    }

                    VStack(alignment: .leading, spacing: 3) {
                        let title = recommendation?.title ?? song.title
                        Text(title.isEmpty ? "无标题" : title)
                            .font(.body.weight(isPlayingCurrent ? .semibold : .regular))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)

                        HStack(spacing: 5) {
                            if isPlayingCurrent && store.player.wantsPlayback {
                                Image(systemName: "waveform")
                                    .font(.system(size: 10, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .accessibilityLabel("正在播放")
                            }
                            if isPinned {
                                Image(systemName: "arrow.down.circle.fill")
                                    .font(.system(size: 10))
                                    .foregroundStyle(YinqiTheme.primary)
                            }
                            let artist = recommendation?.artist ?? song.artist
                            let artistText = artist.isEmpty ? "未知歌手" : artist
                            let source = recommendation?.playableSong.displaySourceLabel ?? (song.isOnline ? song.displaySourceLabel : nil)
                            let subtitle = source.map { "\(artistText) · \($0)" } ?? artistText
                            Text(subtitle)
                                .font(.footnote)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                        if showsRecommendationReason, let reason = recommendation?.why, !reason.isEmpty {
                            Text(reason)
                                .font(.footnote)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(2)
                        }
                    }
                    Spacer(minLength: 4)
                }
                .frame(minHeight: minimumHeight)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(isUnavailableOffline)

            if song.isOnline && !song.isAlreadyInLibrary {
                let submitted = store.ingestedSongIDs.contains(song.id)
                Button {
                    if !submitted { store.ingestTrack(song) }
                } label: {
                    Text(submitted ? "已提交" : "入库")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(submitted ? YinqiTheme.secondary : YinqiTheme.primary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(YinqiTheme.surfaceSubtle, in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(submitted || isUnavailableOffline)
            }

            Menu {
                SongMenuItems(
                    song: attributedSong,
                    store: store,
                    context: effectiveContext,
                    onRemoveFromPlaylist: onRemoveFromPlaylist
                )
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(width: 34, height: 44)
                    .contentShape(Rectangle())
            }
            .accessibilityLabel("更多操作")
        }
        .opacity(isUnavailableOffline ? 0.36 : 1)
        .contextMenu {
            SongMenuItems(
                song: attributedSong,
                store: store,
                context: effectiveContext,
                onRemoveFromPlaylist: onRemoveFromPlaylist
            )
        }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            if !isPlayingCurrent && !isUnavailableOffline {
                Button {
                    store.handleSongMenuAction(.playNext, song: attributedSong)
                } label: {
                    Label("下一首播放", systemImage: "text.insert")
                }
                .tint(YinqiTheme.amber)
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            if let onRemoveFromPlaylist {
                Button(role: .destructive, action: onRemoveFromPlaylist) {
                    Label("移出歌单", systemImage: "minus.circle")
                }
            }
            if !isPlayingCurrent && !isUnavailableOffline {
                Button {
                    store.handleSongMenuAction(.appendQueue, song: attributedSong)
                } label: {
                    Label("加入队尾", systemImage: "text.append")
                }
                .tint(Color(red: 0.36, green: 0.35, blue: 0.42))
            }
        }
    }
}

struct SongMenuItems: View {
    let song: Song
    let store: YinqiStore
    let context: SongMenuContext
    var fromPlayer: Bool = false
    var onRemoveFromPlaylist: (() -> Void)? = nil

    var body: some View {
        let groups = SongMenuSpec.groups(for: song, context: context)
        let primaryActions: Set<SongMenuAction> = [
            .playNext, .appendQueue, .toggleFavorite, .playSimilar,
            .momentMore, .momentCool, .addToPlaylist,
            .downloadOffline, .removeOffline, .ingestOnline
        ]
        let allActions = groups.flatMap(\.actions)
        let isNavAction: (SongMenuAction) -> Bool = { action in
            switch action {
            case .goToArtist, .lookupArtist, .goToAlbum, .goToOnlineAlbum: return true
            default: return false
            }
        }
        let topList = allActions.filter { primaryActions.contains($0) || isNavAction($0) }
        let secondaryList = allActions.filter { !primaryActions.contains($0) && !isNavAction($0) }

        ForEach(topList, id: \.self) { action in
            actionButton(action)
        }
        if let onRemoveFromPlaylist {
            Divider()
            Button(role: .destructive, action: onRemoveFromPlaylist) {
                Label("移出此歌单", systemImage: "minus.circle")
            }
        }
        if !secondaryList.isEmpty {
            Divider()
            Menu {
                ForEach(secondaryList, id: \.self) { action in
                    actionButton(action)
                }
            } label: {
                Label("更多", systemImage: "ellipsis.circle")
            }
        }
    }

    private func descriptor(for action: SongMenuAction) -> (title: String, icon: String, destructive: Bool) {
        switch action {
        case .playNext: ("下一首播放", "text.insert", false)
        case .appendQueue: ("加入队尾", "text.append", false)
        case .playSimilar: ("听相似的歌", "waveform.badge.magnifyingglass", false)
        case .toggleFavorite:
            store.isStarred(song) ? ("取消喜欢", "heart.slash", false) : ("喜欢", "heart", false)
        case .addToPlaylist: ("加入歌单", "text.badge.plus", false)
        case .momentMore:
            store.momentKind(for: song) == .more ? ("取消还想继续听", "checkmark", false) : ("还想继续听", "sparkles", false)
        case .momentCool:
            store.momentKind(for: song) == .cool ? ("取消暂时听腻", "checkmark", false) : ("暂时听腻了", "pause.circle", false)
        case .goToAlbum, .goToOnlineAlbum: ("前往专辑", "square.stack", false)
        case .goToArtist, .lookupArtist: ("前往歌手", "person", false)
        case .downloadOffline: ("下载到本机", "arrow.down.circle", false)
        case .removeOffline: ("移除本机下载", "trash", true)
        case .ingestOnline: ("入库到曲库", "square.and.arrow.down", false)
        case .avoidSong: ("少放这首", "hand.thumbsdown", true)
        case .songInfo: ("歌曲资料", "info.circle", false)
        }
    }

    @ViewBuilder
    private func actionButton(_ action: SongMenuAction) -> some View {
        let item = descriptor(for: action)
        Button(role: item.destructive ? .destructive : nil) {
            store.handleSongMenuAction(action, song: song, fromPlayer: fromPlayer)
        } label: {
            Label(item.title, systemImage: item.icon)
        }
    }
}

struct SongInfoSheet: View {
    let song: Song
    let store: YinqiStore
    @Environment(\.dismiss) private var dismiss
    @State private var aboutLine: String?
    @State private var aboutStatusMessage: String?
    @State private var isLoadingAbout = false
    @State private var draftNote: String = ""
    @State private var isSavingNote = false

    var body: some View {
        NavigationStack {
            List {
                memoryPlaqueSection

                Section {
                    if let aboutLine, !aboutLine.isEmpty {
                        Text(aboutLine)
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.primary)
                            .lineSpacing(4)
                            .padding(.vertical, 4)
                            .listRowBackground(Color.clear)
                    } else {
                        Button {
                            Task { await loadAbout() }
                        } label: {
                            HStack(spacing: 8) {
                                if isLoadingAbout {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: "sparkles")
                                        .font(.subheadline.weight(.medium))
                                        .foregroundStyle(YinqiTheme.primary)
                                }
                                Text(isLoadingAbout ? "正在整理这首歌的背景与记忆…" : "说说这首")
                                    .font(.subheadline.weight(.medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                Spacer()
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(isLoadingAbout)
                        .listRowBackground(Color.clear)

                        if let aboutStatusMessage {
                            Text(aboutStatusMessage)
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                                .listRowBackground(Color.clear)
                        }
                    }
                }

                Section {
                    infoRow("歌名", song.title)
                    if !song.artist.isEmpty { infoRow("歌手", song.artist) }
                    if !song.album.isEmpty { infoRow("专辑", song.album) }
                    if let year = song.year, year > 0 { infoRow("年份", String(year)) }
                    if song.knownDuration > 0 { infoRow("时长", formatDuration(song.knownDuration)) }
                    if !song.format.isEmpty { infoRow("格式", song.format.uppercased()) }
                    if let br = song.bitRate, br > 0 { infoRow("码率", "\(br) kbps") }
                    if let size = song.size, size > 0 { infoRow("文件大小", formatBytes(size)) }
                    if let gain = song.trackGain { infoRow("音量均衡", String(format: "%+.1f dB", gain)) }
                    if let source = song.displaySourceLabel { infoRow("来源", source) }
                    infoRow("本地状态", store.cache.isPinned(song.id) ? "已永久下载" : (store.cache.isCached(song.id) ? "已自动缓存" : "仅云端"))
                }
            }
            .scrollContentBackground(.hidden)
            .background(YinqiTheme.canvas)
            .navigationTitle("歌曲资料")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                }
            }
            .task(id: song.id) {
                aboutLine = store.sayAboutCacheBySongID[song.id]
                await store.loadSongMemory(for: song)
            }
        }
        .presentationDetents([.medium, .large])
    }

    @ViewBuilder
    private var memoryPlaqueSection: some View {
        let mem = store.songMemory(for: song.id)
        Section("时光铭牌") {
            if let mem, mem.plays > 0 {
                let parts = [
                    "听过 \(mem.plays) 次",
                    mem.finished > 0 ? "听完 \(mem.finished) 次" : nil,
                    mem.band.isEmpty ? nil : "常在\(mem.band)",
                    mem.firstPlayed.isEmpty ? nil : "初听 \(mem.firstPlayed)"
                ].compactMap { $0 }
                Text(parts.joined(separator: " · "))
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.primary)
                    .listRowBackground(Color.clear)
            }

            if let mem {
                ForEach(mem.dayEchoes) { echo in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(echo.date)
                                .font(.caption.weight(.medium).monospacedDigit())
                                .foregroundStyle(YinqiTheme.secondary)
                            if !echo.place.isEmpty {
                                Text(echo.place)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                            }
                        }
                        if !echo.summary.isEmpty {
                            Text(echo.summary)
                                .font(.footnote)
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(2)
                        }
                    }
                    .listRowBackground(Color.clear)
                }

                ForEach(mem.notes) { note in
                    Text("「\(note.quote)」")
                        .font(.subheadline)
                        .foregroundStyle(YinqiTheme.primary)
                        .lineSpacing(3)
                        .listRowBackground(Color.clear)
                }

                ForEach(Array(mem.loreFacts.prefix(3).enumerated()), id: \.offset) { _, fact in
                    Text(fact)
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineSpacing(3)
                        .listRowBackground(Color.clear)
                }
            }

            HStack(spacing: 8) {
                TextField("记下这首歌此刻的感受…", text: $draftNote)
                    .font(.subheadline)
                    .textInputAutocapitalization(.never)
                    .submitLabel(.done)
                    .onSubmit {
                        Task { await submitNote() }
                    }
                if isSavingNote {
                    ProgressView().controlSize(.small)
                } else {
                    Button("记下") {
                        Task { await submitNote() }
                    }
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(draftNote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? YinqiTheme.tertiary : YinqiTheme.primary)
                    .disabled(draftNote.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .listRowBackground(Color.clear)
        }
    }

    private func submitNote() async {
        guard !isSavingNote else { return }
        let text = draftNote.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        isSavingNote = true
        defer { isSavingNote = false }
        if await store.saveSongMemoryNote(for: song, quote: text) {
            draftNote = ""
        }
    }

    private func loadAbout() async {
        guard !isLoadingAbout else { return }
        isLoadingAbout = true
        aboutStatusMessage = nil
        defer { isLoadingAbout = false }
        let res = await store.fetchSayAbout(for: song)
        aboutLine = res.line
        aboutStatusMessage = res.message
    }

    private func infoRow(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label).foregroundStyle(YinqiTheme.secondary)
            Spacer()
            Text(value)
                .foregroundStyle(YinqiTheme.primary)
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
        .listRowBackground(Color.clear)
    }
}

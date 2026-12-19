import SwiftUI

enum ReplayContentState: Equatable {
    case content, loading, empty, unavailable

    static func resolve(hasContent: Bool, synchronized: Bool?) -> Self {
        if hasContent { return .content }
        switch synchronized {
        case nil: return .loading
        case true: return .empty
        case false: return .unavailable
        }
    }
}

/// Personal listening profile (Apple Music Replay × Mercari crisp big-number dashboard) + cross-device history.
struct ReplayView: View {
    @Bindable var store: YinqiStore
    @State private var synchronized: Bool?
    @State private var isLoading = false

    private var contentState: ReplayContentState {
        let hasTaste = store.tasteProfile.map {
            ($0.counts?.plays ?? 0) > 0 || !$0.topArtists.isEmpty || !$0.onRepeat.isEmpty || !$0.byTime.isEmpty
        } ?? false
        return .resolve(
            hasContent: hasTaste || !store.historyEntries.isEmpty || !forgottenFavorites.isEmpty,
            synchronized: synchronized
        )
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 26) {
                switch contentState {
                case .content:
                    replaySections
                case .loading:
                    ProgressView()
                        .frame(maxWidth: .infinity)
                        .padding(.top, 48)
                        .accessibilityLabel("正在同步")
                case .empty:
                    ContentUnavailableView("暂无听歌记录", systemImage: "clock")
                case .unavailable:
                    ContentUnavailableView {
                        Label("暂时无法同步", systemImage: "wifi.exclamationmark")
                    } actions: {
                        Button("重试") { Task { await load() } }
                    }
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 10)
            .padding(.bottom, 120)
        }
        .scrollIndicators(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .navigationTitle("听歌档案")
        .navigationBarTitleDisplayMode(.large)
        .refreshable { await load() }
        .task {
            if synchronized == nil { await load() }
        }
    }

    @ViewBuilder
    private var replaySections: some View {
        if let taste = store.tasteProfile {
            if let counts = taste.counts {
                summaryMetrics(counts, days: taste.days ?? 30)
            }
            if !taste.topArtists.isEmpty { topArtistsSection(taste.topArtists) }
            if !taste.onRepeat.isEmpty { onRepeatSection(taste.onRepeat) }
            if !taste.byTime.isEmpty { timeBandsSection(taste.byTime) }
        }
        let forgotten = forgottenFavorites
        if !forgotten.isEmpty {
            forgottenFavoritesSection(forgotten)
        }
        if !store.historyEntries.isEmpty { recentFootprintsSection }
    }

    private var forgottenFavorites: [Song] {
        var recentIDs = Set(store.historyEntries.map(\.songID))
        if let repeatSongs = store.tasteProfile?.onRepeat {
            for item in repeatSongs { recentIDs.insert(item.songId) }
        }
        return store.database.forgottenFavoriteCandidates(excluding: recentIDs, limit: 10)
    }

    private func load() async {
        guard !isLoading else { return }
        isLoading = true
        defer { isLoading = false }
        synchronized = nil
        let result = await store.loadHistoryAndTaste()
        if !Task.isCancelled { synchronized = result }
    }

    private func summaryMetrics(_ counts: MusicTasteResponse.Counts, days: Int) -> some View {
        let completionRate = counts.plays > 0 ? Int(round(Double(counts.finished) / Double(counts.plays) * 100)) : 0
        return VStack(spacing: 0) {
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
            HStack(spacing: 0) {
                metricTile(label: "近 \(days) 天播放", value: "\(counts.plays)", unit: "次")
                Rectangle().fill(YinqiTheme.hairline).frame(width: 0.5, height: 34)
                metricTile(label: "完整听完", value: "\(counts.finished)", unit: "首")
                Rectangle().fill(YinqiTheme.hairline).frame(width: 0.5, height: 34)
                metricTile(label: "完播率", value: "\(completionRate)", unit: "%")
            }
            .padding(.vertical, 14)
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
        }
    }

    private func metricTile(label: String, value: String, unit: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption)
                .foregroundStyle(YinqiTheme.secondary)
            HStack(alignment: .firstTextBaseline, spacing: 2) {
                Text(value)
                    .font(.system(size: 28, weight: .bold).monospacedDigit())
                    .tracking(-0.6)
                    .foregroundStyle(YinqiTheme.primary)
                Text(unit)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(YinqiTheme.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 8)
    }

    private func topArtistsSection(_ list: [MusicTasteResponse.TopArtist]) -> some View {
        let maxMin = max(1, list.first?.minutes ?? 1)
        return VStack(alignment: .leading, spacing: 12) {
            Text("最常听的歌手")
                .font(.system(size: 20, weight: .bold))
                .tracking(-0.3)
                .foregroundStyle(YinqiTheme.primary)

            VStack(spacing: 12) {
                ForEach(Array(list.prefix(8).enumerated()), id: \.element.id) { idx, item in
                    Button {
                        store.openArtistByName(item.artist, fromPlayer: false)
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack {
                                Text("\(idx + 1)")
                                    .font(.caption.weight(.bold).monospacedDigit())
                                    .foregroundStyle(idx < 3 ? YinqiTheme.primary : YinqiTheme.secondary)
                                    .frame(width: 18, alignment: .leading)
                                Text(item.artist)
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(1)
                                Spacer()
                                Text("\(item.minutes) 分钟")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(YinqiTheme.secondary)
                            }
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Capsule().fill(YinqiTheme.surfaceSubtle)
                                    Capsule()
                                        .fill(idx == 0 ? YinqiTheme.primary : YinqiTheme.primary.opacity(0.24))
                                        .frame(width: max(8, geo.size.width * CGFloat(item.minutes) / CGFloat(maxMin)))
                                }
                            }
                            .frame(height: 6)
                        }
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private func onRepeatSection(_ songs: [MusicTasteResponse.RepeatSong]) -> some View {
        let repeatList: [Song] = songs.prefix(6).map { item in
            store.database.song(id: item.songId)
                ?? Song(id: item.songId, title: item.title, artist: item.artist, album: "")
        }
        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("单曲循环")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.3)
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                if !repeatList.isEmpty {
                    Button {
                        store.player.replaceQueue(repeatList, at: 0, playSource: "library")
                        store.isPlayerPopupOpen = true
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "play.fill").font(.system(size: 10))
                            Text("播放全部").font(.caption.weight(.semibold))
                        }
                        .foregroundStyle(YinqiTheme.primary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(YinqiTheme.buttonSoft, in: .capsule)
                    }
                    .buttonStyle(.plain)
                }
            }

            ForEach(Array(songs.prefix(6).enumerated()), id: \.element.id) { idx, item in
                Button {
                    store.player.replaceQueue(repeatList, at: idx, playSource: "library")
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.title)
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            Text(item.artist)
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        Text("\(item.finished) 遍")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(YinqiTheme.primary)
                    }
                    .padding(.vertical, 6)
                }
                .buttonStyle(.plain)
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
            }
        }
    }

    @ViewBuilder
    private func timeBandsSection(_ bands: [String: [String]]) -> some View {
        let orderedKeys = ["早上", "下午", "晚上", "深夜"].filter { bands[$0]?.isEmpty == false }
        if !orderedKeys.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                Text("各时段偏好")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.3)
                    .foregroundStyle(YinqiTheme.primary)

                ForEach(orderedKeys, id: \.self) { key in
                    HStack(alignment: .center, spacing: 8) {
                        Text(key)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(YinqiTheme.secondary)
                            .frame(width: 40, alignment: .leading)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 6) {
                                ForEach(bands[key] ?? [], id: \.self) { artist in
                                    Button {
                                        store.openArtistByName(artist, fromPlayer: false)
                                    } label: {
                                        Text(artist)
                                            .font(.subheadline.weight(.medium))
                                            .foregroundStyle(YinqiTheme.primary)
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 5)
                                            .background(YinqiTheme.buttonSoft, in: .capsule)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                    }
                    .padding(.vertical, 2)
                }
            }
        }
    }

    private func forgottenFavoritesSection(_ songs: [Song]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("尘封挚爱")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.3)
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                Button {
                    store.player.replaceQueue(songs, at: 0, radioStationID: nil, radioTitle: "尘封挚爱", shuffled: true, playSource: "library")
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "play.fill").font(.system(size: 10))
                        Text("全部重温").font(.caption.weight(.semibold))
                    }
                    .foregroundStyle(YinqiTheme.primary)
                    .padding(.horizontal, 11)
                    .padding(.vertical, 5)
                    .background(YinqiTheme.buttonSoft, in: .capsule)
                }
                .buttonStyle(.plain)
            }

            VStack(spacing: 0) {
                ForEach(Array(songs.prefix(6).enumerated()), id: \.element.id) { idx, song in
                    SongRow(song: song, store: store, playSource: "library") {
                        store.player.replaceQueue(songs, at: idx, radioStationID: nil, radioTitle: "尘封挚爱", playSource: "library")
                    }
                    if idx < min(6, songs.count) - 1 {
                        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 58)
                    }
                }
            }
        }
    }

    private var recentFootprintsSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("最近听歌足迹")
                .font(.system(size: 20, weight: .bold))
                .tracking(-0.3)
                .foregroundStyle(YinqiTheme.primary)

            let recentList: [Song] = {
                var seen = Set<String>()
                return store.historyEntries.prefix(25).compactMap { entry -> Song? in
                    guard seen.insert(entry.songID).inserted else { return nil }
                    return store.database.song(id: entry.songID) ?? Song(
                        id: entry.songID, title: entry.title, artist: entry.artist, album: entry.album,
                        duration: entry.duration, coverArt: entry.resolvedCoverID, albumId: entry.albumId
                    )
                }
            }()
            VStack(spacing: 0) {
                ForEach(Array(store.historyEntries.prefix(25).enumerated()), id: \.element.id) { idx, entry in
                    let song = store.database.song(id: entry.songID) ?? Song(
                        id: entry.songID, title: entry.title, artist: entry.artist, album: entry.album,
                        duration: entry.duration, coverArt: entry.resolvedCoverID, albumId: entry.albumId
                    )
                    HStack(spacing: 8) {
                        SongRow(song: song, store: store, playSource: "library") {
                            if let targetIdx = recentList.firstIndex(where: { $0.id == entry.songID }) {
                                store.player.replaceQueue(recentList, at: targetIdx, playSource: "library")
                            }
                        }
                        if let rel = Self.relativeTimeLabel(entry.at) {
                            Text(rel)
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(YinqiTheme.tertiary)
                                .fixedSize()
                        }
                    }
                    if idx < min(25, store.historyEntries.count) - 1 {
                        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 58)
                    }
                }
            }
        }
    }

    static func relativeTimeLabel(_ raw: String?) -> String? {
        HistoryTime.relativeTimeLabel(raw)
    }
}
